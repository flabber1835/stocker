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
  const observed = new Date().toISOString().slice(0, 19) + "Z"
  return {
    session: "2024-04-22",
    nextOpen: "2024-04-23",
    target: 0.19762613109878113,
    risk: { peer: false, rates: true, warned: true },
    reviews: { actions: 4, issuers: 0, cusips: 0, other: 0 },
    rebalance: "none",
    attention: false,
    observed,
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
    paper: {
      observed,
      first: "2024-04-19",
      positions: [{ symbol: "XYZ", shares: "32" }],
      plan: { opening: "2024-04-23", status: "past", orders: [] },
      fills: [
        { day: "2024-04-22", symbol: "ABC", side: "SELL", shares: "0.045" },
        { day: "2024-04-19", symbol: "XYZ", side: "BUY", shares: "32" }
      ]
    }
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
  assert.equal(validView({ ...good, attention: true, paper: null }), true)
  assert.equal(validView({ ...good, attention: true, rebalance: "resizeConflict" }), true)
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
    (v) => (v.activity = []),
    (v) => delete v.reviews,
    (v) => (v.reviews.actions = 100001),
    (v) => (v.reviews.issuers = true),
    (v) => (v.reviews.cusips = -1),
    (v) => (v.reviews.other = 1.5),
    (v) => (v.reviews.secret = ""),
    (v) => delete v.paper,
    (v) => (v.paper.secret = "x"),
    (v) => (v.paper.first = "2024-04-20"),
    (v) => (v.paper.observed = "2021-01-01T00:00:00Z"),
    (v) => (v.paper.observed = "broken"),
    (v) => (v.paper.observed = "2099-01-01T00:00:00Z"),
    (v) => (v.paper.positions[0].shares = 0.1),
    (v) => (v.paper.positions[0].symbol = "*"),
    (v) => (v.paper.positions[0].symbol = "7"),
    (v) => (v.paper.fills[0].symbol = "A/A"),
    (v) => (v.paper.positions[0].cost = "200"),
    (v) => v.paper.positions.push(v.paper.positions[0]),
    (v) => (v.paper.positions = v.slots),
    (v) => (v.paper.positions = Array.from({ length: 33 }, (_, i) => ({ symbol: "X" + i, shares: "1" }))),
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
    (v) => (v.paper.fills[0].id = 1),
    (v) => v.paper.fills.reverse(),
    (v) => (v.paper.fills[0].day = "2099-12-23"),
    (v) => (v.paper.fills[0].side = "HOLD"),
    (v) => (v.paper.fills[0].shares = "0"),
    (v) => (v.paper.fills[0].shares = "2e5"),
    (v) => (v.paper.fills = Array(61).fill(v.paper.fills[0]))
  ]) {
    const input = projection()
    change(input)
    assert.equal(validView(input), false, String(change))
  }
})

test("fills start with the mandate, independent of the model close, bounded by New York observation", () => {
  const v = projection()
  v.observed = v.paper.observed = "2024-04-24T03:59:58Z"
  const now = Date.parse(v.observed)
  v.paper.fills[0].day = v.nextOpen
  assert.equal(validView(v, now), true)
  v.paper.fills[0].day = "2024-04-24"
  assert.equal(validView(v, now), false)
  assert.equal(validView(v, now + 3000), false)
  v.observed = v.paper.observed = "2024-04-24T04:00:01Z"
  assert.equal(validView(v, now), false)
  assert.equal(validView(v, now + 3000), true)
  v.paper.fills[1].day = "2024-04-18"
  assert.equal(validView(v, now + 3000), false)
})

test("only a ready, aligned plan carries proposals, with proceeds-dependent USD buys explicitly flagged", () => {
  const v = projection()
  v.observed = v.paper.observed = "2024-04-22T22:25:00Z"
  const now = Date.parse(v.observed)
  const plan = v.paper.plan
  const buy = { symbol: "AAA", side: "BUY", unit: "USD", amount: "5000.01", conditional: false }
  const sell = { symbol: "BBB", side: "SELL", unit: "SHARES", amount: "5.001", conditional: false }
  const contingent = { ...buy, symbol: "CCC", conditional: true }
  for (const status of ["pending", "blocked", "past", "unavailable", "ready"]) {
    plan.status = status
    assert.equal(validView(v, now), true)
    plan.orders = [buy]
    assert.equal(validView(v, now), status === "ready")
    plan.orders = []
  }
  plan.orders = [buy, sell, contingent, { ...contingent, symbol: "DDD", amount: null }]
  assert.equal(validView(v, now), true)
  for (const patch of [
    { status: "in_progress" }, { opening: v.session }, { secret: 0 }, { orders: new Array(1) },
    { orders: Array.from({ length: 65 }, (_, i) => ({ ...buy, symbol: "T" + i })) },
    { orders: [buy, buy] }, { orders: null }
  ]) {
    const input = structuredClone(v)
    Object.assign(input.paper.plan, patch)
    assert.equal(validView(input, now), false, JSON.stringify(patch))
  }
  for (const invalid of [
    { ...buy, unit: "SHARES" }, { ...sell, unit: "USD" }, { ...buy, account: "x" },
    { ...buy, side: "OPEN" }, { ...buy, amount: null }, { ...sell, conditional: true },
    { ...buy, amount: "0" }, { ...buy, amount: 100 }, { ...buy, amount: "-2.4" },
    { ...buy, conditional: 1 }, { ...contingent, amount: "TBD" }, { ...buy, symbol: "Z_4" }
  ]) {
    plan.orders = [invalid]
    assert.equal(validView(v, now), false, JSON.stringify(invalid))
  }
})

test("prior to the mandate only an observed flat account can accompany a preview", () => {
  const v = projection()
  v.observed = v.paper.observed = "2024-04-23T03:30:00Z"
  const now = Date.parse(v.observed)
  v.paper.first = v.nextOpen
  v.paper.fills = []
  assert.equal(validView(v, now), false)
  v.paper.positions = []
  assert.equal(validView(v, now), true)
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
  good.paper.plan = {
    status: "ready", opening: good.nextOpen,
    orders: [{ symbol: "XYZ", side: "SELL", unit: "SHARES", amount: "1", conditional: false }]
  }
  await writeFile(path, JSON.stringify(good))
  const past = JSON.parse((await get("/view.json")).data)
  assert.deepEqual(past.paper.plan, { status: "past", opening: good.nextOpen, orders: [] })
  assert.deepEqual(past.paper.fills, good.paper.fills)
  good.paper.observed = "2021-01-01T00:00:00Z"
  await writeFile(path, JSON.stringify(good))
  assert.deepEqual(JSON.parse((await get("/view.json")).data), { ...good, paper: null })
  assert.equal((await get("/theme.css")).status, 200)
  const page = await get("/")
  assert.equal(page.headers["referrer-policy"], "no-referrer")
  const html = page.data.toString()
  const crown = html.match(/<header class="cp-crown">([\s\S]*?)<\/header>/)[1]
  assert.match(crown, /class="cp-logo"[\s\S]*id="automation"[^>]*>Trading unavailable/)
  assert.match(crown, /Exposure: <span class="cp-value"><span class="cp-amount"><\/span>%/)
  assert.match(html, /<button class="cp-center" type="button" aria-describedby="model-summary">/)
  assert.doesNotMatch(html, /cp-(orbit|marks|range|state|past)|type="range"|market word|Drag the rim/)
  assert.equal((await get("/dial.mjs")).status, 404)
  for (const name of ["app", "readout", "calendar", "corona", "motion", "holdings", "push_ui"]) {
    const asset = await get("/" + name + ".mjs")
    assert.equal(asset.status, 200, name)
    assert.equal(asset.headers["content-type"], "text/javascript")
  }
  assert.equal((await get("/forum.svg")).headers["content-type"], "image/svg+xml")
  assert.equal((await get("/calendar.test.mjs")).status, 404)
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
