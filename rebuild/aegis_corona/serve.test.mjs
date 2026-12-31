import assert from "node:assert/strict"
import { once } from "node:events"
import { link, mkdtemp, realpath, rmdir, unlink, writeFile } from "node:fs/promises"
import { request } from "node:http"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { createServer58 } from "./serve.mjs"

const origin = "https://roth.example.ts.net:8444", login = "owner@example.test"
const now = Date.parse("2026-12-31T14:31:00Z"), boot = now - 900_000
const deadline = Date.parse("2026-12-31T21:45:00Z")
const close = "2026-12-30"
const status = {
  version: 1, observed: now, boot, nonce: "1".repeat(32), held: true, bound: false, trading: false,
  books: 63, voters: 60, close, due: close, target: 0.55, source: "seed"
}
const pins = { close, lineage: "2".repeat(64), shared_sha256: "3".repeat(64) }
const published = { ...pins, source: "seed", held: true, trading: false }
const portrait = {
  ...pins, version: 1, boot, target: 0.55, deadline,
  days: Array.from({ length: 16 }, (_, i) => ({
    date: "2026-12-" + (15 + i), affected: 0, first: i, scores: Array(60).fill(1)
  })),
  slots: Array.from({ length: 20 }, () => ({ action: "-", symbol: null, cooldown: 0 }))
}

async function fixture(t, real = false) {
  const state = { now, views: [] }
  t.mock.method(Date, "now", () => state.now)
  const root = await realpath(await mkdtemp(join(tmpdir(), "roth-page-")))
  const server = createServer58({ root, origin, login }, boot, real ? undefined : {
    async renderFace(view) {
      state.views.push(view)
      await state.during?.()
      return '<main data-corona="58">Held</main>'
    },
    renderMissing: key => '<style nonce="' + key + '"></style>Unavailable'
  })
  const path = name => join(root, name + ".json")
  const put = (name, value) => writeFile(path(name), typeof value === "string" ? value : JSON.stringify(value))
  t.after(async () => {
    await new Promise(resolve => server.close(resolve))
    for (const name of ["status", "portrait", "published"]) await unlink(path(name))
    await rmdir(root)
  })
  await put("status", status)
  await put("published", published)
  await put("portrait", portrait)
  server.listen(0, "127.0.0.1")
  await once(server, "listening")
  function get(url = "/", override = {}, method = "GET") {
    const headers = { host: new URL(origin).host, "tailscale-user-login": login, ...override }
    return new Promise((resolve, reject) => {
      request({ hostname: "127.0.0.1", port: server.address().port, path: url, method, headers }, res => {
        const parts = []
        res.on("data", part => parts.push(part))
        res.on("end", () => {
          const bytes = Buffer.concat(parts)
          resolve({ code: res.statusCode, body: bytes.toString(), bytes, headers: res.headers })
        })
      }).on("error", reject).end()
    })
  }
  return { state, get, put, path }
}

test("authenticated health is bound to the current observer and never interpolates arbitrary text", async t => {
  const { get, put, path } = await fixture(t, true)
  const health = { ...status, reader: "hold", verified: now - 100, capacity: 26, issuer: "<script>unsafe" }
  try {
    await put("monitor", health)
    const page = await get()
    assert.ok(page.body.includes("Identity hold") && page.body.includes("26%"))
    assert.ok(!page.body.includes("unsafe"))
    await put("monitor", { ...health, nonce: "0".repeat(32) })
    assert.ok(!(await get()).body.includes("Identity hold"))
    assert.equal((await get("/monitor.json")).code, 404)
  } finally { await unlink(path("monitor")) }
})

test("only a fresh matching Roth session reaches the private door", async t => {
  const { get, put, path } = await fixture(t, true)
  const value = { date: "2026-12-31", cents: 12345, kind: "intraday", timestamp: now }
  const sample = { ...published, version: 1, boot, bound: false, checked: now, value }
  await put("session", sample)
  try {
    const page = await get()
    assert.ok(page.body.includes('"result":{"kind":"intraday","cents":12345}'))
    assert.ok(page.body.includes('<dt>Roth session</dt><dd>2026-12-31</dd>'))
    assert.ok(page.body.includes('<dt>Verified close</dt><dd>2026-12-30</dd>'))
    for (const s of [pins.lineage, pins.shared_sha256, status.nonce]) assert.ok(!page.body.includes(s))
    for (const change of [{ boot: boot + 1 }, { checked: now + 1 }, { checked: now - 360000 },
      { lineage: "c".repeat(64) }, { close: value.date }, { source: "independent" }, { held: false },
      { bound: true }, { trading: true }, { account: 42 }, { value: { ...value, cents: 999950 } },
      { value: { ...value, kind: "close" } }, { value: { ...value, timestamp: now - 360000 } },
      { value: { ...value, dollars: 12345 } }, { value: null }]) {
      await put("session", { ...sample, ...change })
      const reply = await get()
      assert.equal(reply.code, 200)
      assert.ok(reply.body.includes('"result":null'))
      assert.ok(reply.body.includes('data-model="ready"'))
    }
    await put("session", "null")
    assert.ok((await get()).body.includes('"result":null'))
    assert.equal((await get("/session.json")).code, 404)
    assert.equal((await get("/opening.json")).code, 404)
    assert.equal((await get("/health.json")).code, 200)
  } finally { await unlink(path("session")) }
})

test("the real dashboard renders in place without exporting private evidence", async t => {
  const { get, put } = await fixture(t, true)
  const page = await get()
  assert.equal(page.code, 200)
  for (const text of ['data-corona="58"', 'data-model="ready"', 'Unavailable']) assert.ok(page.body.includes(text))
  for (const text of [login, status.nonce, pins.lineage, pins.shared_sha256]) assert.ok(!page.body.includes(text))
  await put("status", { ...status, boot: boot - 1 })
  const unavailable = await get()
  assert.equal(unavailable.code, 503)
  assert.ok(unavailable.body.includes("Roth status unavailable"))
  assert.ok(!unavailable.body.includes('data-model="ready"'))
})

test("authenticated Home Screen and browser assets are fixed, private and independent of stale readings", async t => {
  const { get, put } = await fixture(t, true)
  const page = await get()
  for (const item of ["apple-touch-icon", "/palace-32.png", "/palace-180.png", "/palace.webmanifest",
    "enrollWelcome(document.querySelector", "worker-src 'self'", "manifest-src 'self'", "img-src 'self'"])
    assert.ok((page.body + page.headers["content-security-policy"]).includes(item))
  await put("status", { ...status, observed: now - 150001 })
  const manifest = await get("/palace.webmanifest")
  assert.equal(manifest.headers["content-type"], "application/manifest+json")
  const { name, short_name, display, scope, start_url, icons } = JSON.parse(manifest.body)
  assert.equal(name, "Caesar's Palace")
  assert.equal(short_name, name)
  assert.deepEqual([display, scope, start_url], ["standalone", "/", "/"])
  assert.deepEqual(icons.map(i => i.src), ["/palace-192.png", "/palace-512.png"])
  const unavailable = await get("/")
  assert.equal(unavailable.code, 503)
  for (const { body } of [page, unavailable]) {
    const head = body.split("</head>")[0]
    assert.equal(head.split("<title>").length, 2)
    assert.ok(head.includes(`<title>${name}</title>`))
    assert.equal(head.split("apple-mobile-web-app-title").length, 2)
    assert.ok(head.includes(`<meta name="apple-mobile-web-app-title" content="${name}">`))
    assert.ok(body.includes("width=device-width,initial-scale=1,viewport-fit=cover"))
    for (const edge of ["top", "right", "bottom", "left"]) assert.ok(body.includes("env(safe-area-inset-" + edge))
  }
  for (const size of [32, 180, 192, 512]) {
    const path = "/palace-" + size + ".png"
    const { code, bytes, headers } = await get(path)
    assert.equal(code, 200)
    assert.equal(headers["content-type"], "image/png")
    assert.equal(bytes.subarray(0, 8).toString("hex"), "89504e470d0a1a0a")
    assert.equal(bytes.readUInt32BE(16), size)
    assert.equal(bytes.readUInt32BE(20), size)
    assert.equal((await get(path, { "tailscale-user-login": "someone-else" })).code, 403)
    assert.equal((await get(path + "?x")).code, 404)
  }
  assert.equal((await get("/welcome-worker.js")).headers["content-type"], "text/javascript; charset=utf-8")
  for (const url of ["/welcome-worker.js", "/palace.webmanifest"])
    assert.equal((await get(url, { origin: "https://other.example" })).code, 403)
  assert.equal((await get("/palace-128.png")).code, 404)
  assert.equal((await get("/welcome-key")).code, 404)
})

test("refresh observes the same private projection, age, owner and generation checks", async t => {
  const { get, put } = await fixture(t, true)
  const headers = { accept: "application/json" }
  const reply = await get("/", headers)
  assert.equal(reply.headers.vary, "Accept")
  assert.equal(reply.headers["content-type"], "application/json")
  assert.equal(reply.headers["cache-control"], "no-store")
  assert.ok((await get()).headers["content-security-policy"].includes("connect-src 'self'"))
  const page = JSON.parse(reply.body)
  assert.equal(page.version, 515)
  assert.equal(page.ttl, 150000)
  assert.deepEqual(page.model, { days: portrait.days, slots: portrait.slots })
  assert.equal(page.result, null)
  for (const s of [status.nonce, login, pins.lineage, pins.shared_sha256, "<script", "checked", "boot"])
    assert.ok(!reply.body.includes(s))
  assert.equal((await get("/", { ...headers, "tailscale-user-login": "other" })).code, 403)
  assert.equal((await get("/", { ...headers, origin: "https://other.example" })).code, 403)
  await put("published", { ...published, lineage: "c".repeat(64) })
  assert.equal(JSON.parse((await get("/", headers)).body).model, null)
  await put("status", { ...status, observed: now - 150001 })
  const expired = await get("/", headers)
  assert.equal(expired.code, 503)
  assert.equal(expired.body, "")
})

test("the existing owner boundary and exact heartbeat bypass projection and rendering", async t => {
  const { state, get } = await fixture(t)
  for (const invalid of [0, -1, null, String(boot), NaN, boot + 0.5])
    assert.throws(() => createServer58({}, invalid), /boot/)
  assert.equal((await get("/", { "tailscale-user-login": "other" })).code, 403)
  assert.equal((await get("/", { host: "localhost" })).code, 403)
  assert.equal((await get("/", { origin: "https://other.example" })).code, 403)
  assert.equal((await get("/", {}, "POST")).code, 405)
  for (const url of ["/portrait.json", "/published.json", "/status.json", "/settings.json", "/?demo=1"])
    assert.equal((await get(url)).code, 404)
  const health = await get("/health.json")
  assert.equal(health.code, 200)
  assert.equal(health.headers["content-type"], "application/json")
  assert.equal(health.headers["cache-control"], "no-store")
  assert.equal(health.body, JSON.stringify({ version: 1, observed: now, nonce: status.nonce }))
  assert.equal(state.views.length, 0)
})

test("only validated model fields reach the render callback with the next regular bell", async t => {
  const { state, get } = await fixture(t)
  const reply = await get()
  assert.equal(reply.code, 200)
  assert.equal(reply.headers["cache-control"], "no-store")
  assert.equal(reply.headers["content-type"], "text/html; charset=utf-8")
  const [view] = state.views
  assert.deepEqual(view.portrait, { days: portrait.days, slots: portrait.slots })
  assert.deepEqual(view.status, status)
  assert.equal(view.now, now)
  assert.equal(view.overdue, false)
  assert.equal(view.expires, now + 150_000)
  assert.deepEqual(view.bell, { open: true, at: Date.parse("2026-12-31T21:00:00Z") })
  for (const directive of ["script-src", "style-src"])
    assert.ok(reply.headers["content-security-policy"].includes(directive + " 'nonce-" + view.key + "'"))
  await get()
  assert.notEqual(state.views[1].key, view.key)
})

test("untrusted or mismatched model evidence disappears without losing the status", async t => {
  const { state, get, put, path } = await fixture(t)
  async function basic() {
    assert.equal((await get()).code, 200)
    assert.equal(state.views.at(-1).portrait, null)
  }
  for (const [name, value] of [["published", published], ["portrait", portrait]]) {
    await unlink(path(name))
    await basic()
    for (const bad of ["{", JSON.stringify(value).replace("{", '{"close":"2026-12-10",'),
      { ...value, lineage: "4".repeat(64) }, { ...value, shared_sha256: "5".repeat(64) }]) {
      await put(name, bad)
      await basic()
    }
    await put(name, value)
    const alias = path(name) + ".link"
    await link(path(name), alias)
    try { await basic() } finally { await unlink(alias) }
  }
  for (const change of [{ boot: boot - 1 }, { deadline: deadline + 1 }, { target: 1 },
    { days: portrait.days.slice(1) }, { slots: portrait.slots.slice(1) }, { funds: 33 },
    { days: portrait.days.map(day => ({ ...day, scores: Array(5000).fill(1) })) }]) {
    await put("portrait", { ...portrait, ...change })
    await basic()
  }
  await put("portrait", portrait)
  for (const change of [{ source: "independent" }, { trading: true }, { note: "x".repeat(4096) }]) {
    await put("published", { ...published, ...change })
    await basic()
  }
  assert.equal((await get("/health.json")).code, 200)
})

test("never show a previous boot, expired observation or a status changed mid-request", async t => {
  const { state, get, put } = await fixture(t)
  for (const change of [{ observed: now - 150001 }, { boot: boot - 1 }, { trading: true }, { bound: true }]) {
    await put("status", { ...status, ...change })
    const reply = await get()
    assert.equal(reply.code, 503)
    assert.match(reply.body, /Unavailable/)
    assert.ok(reply.headers["content-security-policy"].includes(reply.body.match(/nonce="([^"]+)"/)[1]))
    assert.equal((await get("/health.json")).code, 503)
  }
  assert.equal(state.views.length, 0)
  await put("status", status)
  state.during = () => put("status", { ...status, nonce: "f".repeat(32) })
  assert.equal((await get()).code, 503)
  state.during = () => { state.now += 150000 }
  assert.equal((await get()).code, 503)
})

test("the projection expires at the collection deadline even between observer ticks", async t => {
  const { state, get, put } = await fixture(t)
  state.now = deadline - 1
  await put("status", { ...status, observed: state.now })
  assert.equal((await get()).code, 200)
  assert.equal(state.views.at(-1).expires, deadline)
  assert.ok(state.views.at(-1).portrait)
  state.now = deadline
  assert.equal((await get()).code, 200)
  assert.equal(state.views.at(-1).overdue, true)
  assert.equal(state.views.at(-1).portrait, null)
  assert.equal((await get("/health.json")).code, 200)
  await put("status", { ...status, observed: deadline, due: "2026-12-31" })
  assert.equal((await get()).code, 200)
  assert.equal(state.views.at(-1).overdue, true)
  assert.equal(state.views.at(-1).portrait, null)
})
