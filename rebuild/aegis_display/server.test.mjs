import assert from "node:assert/strict"
import { createHash } from "node:crypto"
import { once } from "node:events"
import { existsSync } from "node:fs"
import { mkdtemp, rm, rmdir, writeFile } from "node:fs/promises"
import { request } from "node:http"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { displayServer, settings, validView } from "./server.mjs"

const origin = "https://display.example.ts.net:8444"
const env = {
  STOCKER_MOBILE_ORIGIN: origin,
  STOCKER_MOBILE_LOGIN: "owner",
  STOCKER_MOBILE_VIEW: join(tmpdir(), "view.json")
}

function projection() {
  return {
    session: "2024-04-22",
    nextOpen: "2024-04-23",
    target: 0.19762613109878113,
    risk: { peer: false, rates: true, warned: true },
    activityGap: null,
    rebalance: "none",
    attention: false,
    observed: new Date().toISOString(),
    days: Array.from({ length: 16 }, (_, i) => ({
      date: "2024-04-" + String(i + 1 + 2 * Math.floor(i / 5)).padStart(2, "0"),
      first: 62,
      affected: 1,
      scores: [-2001, -2000, ...Array(58).fill(0)]
    })),
    slots: [
      { symbol: null, action: "COOL", cooldown: 21 },
      { symbol: null, action: "-", cooldown: 0 },
      ...Array.from({ length: 18 }, (_, i) => ({ symbol: "SYM" + i, action: "HOLD", cooldown: 0 }))
    ],
    activity: [
      { day: "2024-04-22", symbol: "ABC", side: "SELL", shares: "0.045" },
      { day: "2024-04-19", symbol: "XYZ", side: "BUY", shares: "32" }
    ]
  }
}

test("private display requires its dedicated HTTPS origin and absolute snapshot", () => {
  assert.equal(settings(env).host, "display.example.ts.net:8444")
  for (const value of [
    origin + "/",
    origin + "/test",
    "http://display.example.ts.net:8444",
    "https://display.example.ts.net:8443",
    "https://outside.test:8444"
  ])
    assert.throws(() => settings({ ...env, STOCKER_MOBILE_ORIGIN: value }))
  assert.throws(() => settings({ ...env, STOCKER_MOBILE_LOGIN: "" }))
  assert.throws(() => settings({ ...env, STOCKER_MOBILE_VIEW: "relative" }))
})

test("reject stale observations, inconsistent ballots and unexpected fields at every level", () => {
  const good = projection()
  const stamp = Date.parse(good.observed)
  assert.equal(validView(good, stamp + 45 * 60000 - 1), true)
  assert.equal(validView(good, stamp + 45 * 60000), false)
  assert.equal(validView(good, stamp - 30001), false)
  assert.equal(validView({ ...good, attention: true, activity: [] }), true)
  assert.equal(validView({ ...good, attention: true, activityGap: good.session, rebalance: "resizeConflict" }), true)
  assert.equal(validView({ ...good, rebalance: "band" }), true)
  for (const change of [
    (v) => (v.account = {}),
    (v) => (v.session = "2024-04-23"),
    (v) => (v.nextOpen = "2024-04-31"),
    (v) => (v.nextOpen = v.session),
    (v) => (v.observed = "bad"),
    (v) => (v.observed = "2024-02-30T00:00:00Z"),
    (v) => (v.target = "0.55"),
    (v) => (v.target = NaN),
    (v) => (v.target = 1.01),
    (v) => (v.attention = 1),
    (v) => delete v.risk,
    (v) => (v.risk.warned = false),
    (v) => (v.risk.peer = 0),
    (v) => (v.risk.rates = "true"),
    (v) => (v.risk.secret = "x"),
    (v) => (v.activityGap = v.nextOpen),
    (v) => delete v.activityGap,
    (v) => (v.rebalance = "resizeConflict"),
    (v) => (v.rebalance = "unexpected"),
    (v) => v.days.pop(),
    (v) => v.days.reverse(),
    (v) => (v.days[0].date = v.days[1].date),
    (v) => (v.days[0].secret = 0),
    (v) => (v.days[0].first = -1),
    (v) => (v.days[0].affected = 2),
    (v) => v.days[0].scores.pop(),
    (v) => (v.days[0].scores[4] = 0.1),
    (v) => (v.days[0].scores[4] = Infinity),
    (v) => v.slots.pop(),
    (v) => (v.slots[2].company = "extra"),
    (v) => (v.slots[0].cooldown = 22),
    (v) => (v.slots[0].action = "OPEN"),
    (v) => (v.slots[2].symbol = "<x>"),
    (v) => (v.slots[2].action = "BUY"),
    (v) => (v.activity[0].id = 1),
    (v) => v.activity.reverse(),
    (v) => (v.activity[0].day = v.nextOpen),
    (v) => (v.activity[0].side = "HOLD"),
    (v) => (v.activity[0].shares = "0"),
    (v) => (v.activity[0].shares = "2e5"),
    (v) => (v.activity = Array(61).fill(v.activity[0]))
  ]) {
    const input = projection()
    change(input)
    assert.equal(validView(input), false, String(change))
  }
})

test("serve only authorized, allowlisted GETs and fresh sanitized data on loopback", async (t) => {
  const dir = await mkdtemp(join(tmpdir(), "aegis-display-"))
  const path = join(dir, "view.json")
  const config = settings({ ...env, STOCKER_MOBILE_VIEW: path })
  const server = displayServer(config)
  t.after(async () => {
    if (server.listening) await new Promise((resolve) => server.close(resolve))
    await rm(path, { force: true })
    await rmdir(dir)
  })
  server.listen(0, "127.0.0.1")
  await once(server, "listening")
  const get = (url, headers = {}, method = "GET") =>
    new Promise((resolve, reject) => {
      const req = request(
        {
          host: "127.0.0.1",
          port: server.address().port,
          path: url,
          method,
          headers: { host: config.host, "tailscale-user-login": config.login, ...headers }
        },
        (res) => {
          const chunks = []
          res.on("data", (part) => chunks.push(part))
          res.on("end", () =>
            resolve({ status: res.statusCode, headers: res.headers, data: Buffer.concat(chunks) })
          )
        }
      )
      req.on("error", reject)
      req.end()
    })
  for (const headers of [
    { host: "other" },
    { "tailscale-user-login": "other" },
    { origin: "https://other.test" }
  ])
    assert.equal((await get("/view.json", headers)).status, 403)
  for (const url of ["/server.mjs", "/../mobile/names.mjs", "/view.json?q", "/alerts.json", "/index.html"])
    assert.equal((await get(url)).status, 404)
  assert.equal((await get("/view.json", {}, "POST")).status, 405)
  assert.equal((await get("/view.json")).status, 503)
  const good = projection()
  for (const malformed of [
    "{",
    JSON.stringify({ ...good, account: "private" }),
    JSON.stringify({ ...good, observed: "2021-01-01T00:00:00Z" }),
    JSON.stringify(good) + " ".repeat(130 * 1024)
  ]) {
    await writeFile(path, malformed)
    const result = await get("/view.json")
    assert.equal(result.status, 503)
    assert.equal(result.data.length, 0)
  }
  await writeFile(path, JSON.stringify(good))
  const result = await get("/view.json", { origin })
  assert.equal(result.status, 200)
  assert.equal(result.headers["cache-control"], "no-store")
  assert.match(result.headers["content-security-policy"], /frame-ancestors 'none'/)
  assert.deepEqual(JSON.parse(result.data), good)
  assert.equal((await get("/theme.css")).status, 200)
  assert.equal((await get("/readout.mjs")).status, 200)
  const name = "C64_Pro_Mono-STYLE.woff2"
  const font = await get("/" + name)
  if (existsSync(new URL("../mobile/" + name, import.meta.url))) {
    assert.equal(font.status, 200)
    assert.equal(
      createHash("sha256").update(font.data).digest("hex"),
      "c61ff9e64e3ae6742ec168181d5ee92dc4b570bed77b8a2c70bd4e062a419834"
    )
  } else assert.equal(font.status, 503)
})
