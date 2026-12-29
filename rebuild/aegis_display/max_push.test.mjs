import assert from "node:assert/strict"
import { once } from "node:events"
import { createECDH, randomBytes } from "node:crypto"
import { mkdtemp, rm, writeFile } from "node:fs/promises"
import { request } from "node:http"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"
import { displayServer } from "./server.mjs"
import { configure, monitor, readHealth, sender } from "./max_push.mjs"
import { kinds, openQueue } from "./max_queue.mjs"

const origin = "https://max.example.ts.net:8444"
const config = { origin, login: "owner", host: new URL(origin).host }
function pair() {
  const ecdh = createECDH("prime256v1")
  const key = ecdh.generateKeys().toString("base64url")
  const bytes = ecdh.getPrivateKey()
  return { AEGIS_MAX_PUSH_PUBLIC: key,
           AEGIS_MAX_PUSH_PRIVATE: Buffer.concat([Buffer.alloc(32 - bytes.length), bytes]).toString("base64url") }
}
function subscription() {
  return { endpoint: "https://web.push.apple.com/example",
           keys: { p256dh: pair().AEGIS_MAX_PUSH_PUBLIC, auth: randomBytes(16).toString("base64url") } }
}
async function fixture(t) {
  const dir = await mkdtemp(join(tmpdir(), "aegis-max-test-"))
  const queue = openQueue(join(dir, "aegis.sqlite"))
  t.after(async () => {
    queue.close()
    await rm(dir, { force: true, recursive: true })
  })
  return { dir, queue }
}

test("dedicated sender only sends fixed templates through the allowed provider", async () => {
  const contact = "example@example.org"
  const { AEGIS_MAX_PUSH_PUBLIC: key, AEGIS_MAX_PUSH_PRIVATE: secret } = pair()
  const env = { AEGIS_MAX_PUSH_PUBLIC: key, AEGIS_MAX_PUSH_PRIVATE: secret }
  assert.equal(await configure({}, config), null)
  await assert.rejects(configure({ ...env, AEGIS_MAX_PUSH: "1" }, { ...config, path: "/other/state/view.json" }))
  assert.throws(() => sender(env, "no", {}))
  assert.throws(() => sender({ ...env, AEGIS_MAX_PUSH_PUBLIC: pair().AEGIS_MAX_PUSH_PUBLIC }, contact, {}))
  const received = []
  const library = { sendNotification: async (...args) => {
    received.push(args)
    return { statusCode: 201 }
  } }
  const adapter = sender(env, contact, library)
  const target = subscription()
  assert.equal(adapter.key, key)
  for (const kind of kinds) {
    const tag = "aegis-max-" + kind
    assert.equal(await adapter.send(target, { kind, tag, private: "redact" }), 201)
    const [device, body, opts] = received.at(-1)
    assert.deepEqual(device, target)
    assert.deepEqual(JSON.parse(body), { kind, tag })
    assert.deepEqual(opts.vapidDetails, { publicKey: key, privateKey: secret, subject: "mailto:" + contact })
    assert.equal(opts.TTL, 600)
    assert.equal(opts.timeout, 10000)
  }
  const notice = { kind: "test", tag: "aegis-max-test" }
  await assert.rejects(adapter.send(target, { ...notice, tag: "x" }))
  await assert.rejects(adapter.send(target, { kind: "other", tag: "aegis-max-other" }))
  await assert.rejects(adapter.send({ ...target, endpoint: "https://other.test/example" }, notice))
  assert.equal(received.length, kinds.length)
  library.sendNotification = async () => { throw Object.assign(Error(), { statusCode: 410 }) }
  assert.equal(await adapter.send(target, notice), 410)
  library.sendNotification = async () => { throw Object.assign(Error(), { statusCode: 201 }) }
  assert.equal(await adapter.send(target, notice), 0)
  library.sendNotification = async () => { throw Error() }
  assert.equal(await adapter.send(target, notice), 0)
})

test("monitor works with no browser clients and retains failures through independent outages", async t => {
  const { dir, queue } = await fixture(t)
  const path = join(dir, "health.json")
  await writeFile(path, "{}" + " ".repeat(4097))
  assert.equal(await readHealth(path), null)
  const now = new Date().toISOString().slice(0, 19) + "Z"
  const view = { observed: now, session: "2026-12-28", nextOpen: "2026-12-29", target: .55, attention: false,
    risk: { peer: false, rates: true }, paper: { observed: now, plan: { status: "past" }, fills: [] } }
  const events = []
  const push = { queue, health: path, send: async (_, row) => { events.push(row.kind); return 201 } }
  const cycle = monitor(push, async () => view)
  const heartbeat = new Date(Date.parse(now) - 120000).toISOString().slice(0, 19) + "Z"
  await writeFile(path, JSON.stringify({ observed: heartbeat, issues: [], filled: null }))
  await cycle.baseline()
  assert.equal(cycle.status().healthAt, Date.parse(heartbeat))
  assert.ok(cycle.status().healthAt < Date.parse(cycle.status().updated))
  queue.subscribe(subscription())
  await Promise.all([cycle.tick(), cycle.tick()])
  assert.deepEqual(events, ["risk"])
  await writeFile(path, "unavailable")
  await cycle.tick()
  assert.deepEqual(cycle.status().issues, ["monitor"])
  assert.equal(cycle.status().healthAt, null)
  await cycle.tick()
  assert.deepEqual(events, ["risk","problem"])
  await writeFile(path, JSON.stringify({ observed: now, issues: ["corporate"], filled: null }))
  await cycle.tick()
  await writeFile(path, JSON.stringify({ observed: now, issues: [], filled: null }))
  await cycle.tick()
  assert.deepEqual(events, ["risk","problem","corporate","resolved"])
  assert.deepEqual(cycle.status().issues, [])
  assert.equal(cycle.status().healthAt, Date.parse(now))
})

test("plan delivery limits provider lifetime at the New York open", async t => {
  const clock = t.mock.method(Date, "now", () => Date.parse("2026-12-29T14:29:30Z"))
  const sent = []
  const client = sender(pair(), "example@example.org", { sendNotification: async (_, payload, options) => {
    sent.push(options.TTL)
    return { statusCode: 201 }
  } })
  const message = { kind: "plan", tag: "aegis-max-plan" }
  await client.send(subscription(), message, "2026-12-29")
  clock.mock.mockImplementation(() => Date.parse("2026-12-29T14:30:00Z"))
  await client.send(subscription(), message, "2026-12-29")
  assert.deepEqual(sent, [25])
})

test("private same-origin alerts route with bounded requests and per-device opt-out", async t => {
  const { dir, queue } = await fixture(t)
  const target = subscription()
  const push = { key: pair().AEGIS_MAX_PUSH_PUBLIC, queue, health: join(dir, "missing"),
                 send: async () => 201 }
  const server = displayServer({ ...config, path: join(dir, "missing") }, push)
  server.listen(0, "127.0.0.1")
  await once(server, "listening")
  try {
    function call(path, body, more = {}, method = body ? "POST" : "GET") {
      const headers = { host: config.host, "tailscale-user-login": config.login, origin,
                        "content-type": "application/json", ...more }
      if (headers.origin === null) delete headers.origin
      return new Promise((resolve, reject) => {
        const req = request({ hostname: "127.0.0.1", port: server.address().port, path, method, headers }, res => {
          const chunks = []
          res.on("data", data => chunks.push(data))
          res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString() }))
        })
        req.on("error", reject)
        req.end(body ? JSON.stringify(body) : undefined)
      })
    }
    for (const url of ["/alerts.json", "/alerts/subscribe", "/push_worker.js", "/push_ui.mjs"]) {
      for (const headers of [{ host: "other" }, { "tailscale-user-login": "" }, { origin: "https://other.test" }])
        assert.equal((await call(url, undefined, headers)).status, 403)
    }
    for (const path of ["/max_push.mjs","/max_queue.mjs","/push/queue/aegis.sqlite","/health.json","/alerts/debug"])
      assert.equal((await call(path)).status, 404)
    const alerts = await call("/alerts.json")
    assert.equal(alerts.status, 200)
    assert.equal(alerts.headers["cache-control"], "no-store")
    const data = JSON.parse(alerts.body)
    assert.deepEqual(Object.keys(data).sort(), ["healthAt","issues","key","updated"])
    assert.equal(data.healthAt, null)
    assert.equal(data.key, push.key)
    assert.equal((await call("/alerts.json", {})).status, 405)
    assert.equal((await call("/alerts/status")).status, 405)
    assert.equal((await call("/push_worker.js")).headers["content-type"], "text/javascript")
    assert.equal((await call("/push_ui.mjs")).status, 200)
    const route = "/alerts/subscribe"
    for (const headers of [{ origin: null }, { origin: "null" }, { origin: "" }, { "content-type": "text/plain" }])
      assert.equal((await call(route, target, headers)).status, 403)
    assert.equal((await call(route, { ...target, extra: "x".repeat(8200) })).status, 413)
    for (const endpoint of ["https://other.test/o", "http://web.push.apple.com/a", "https://user@web.push.apple.com/path"])
      assert.equal((await call(route, { ...target, endpoint })).status, 400)
    assert.equal((await call(route, { ...target, keys: { ...target.keys, p256dh: Buffer.concat([Buffer.from([4]),Buffer.alloc(64)]).toString("base64url") } })).status, 400)
    const post = async name => JSON.parse((await call("/alerts/" + name, target)).body)
    assert.equal((await post("test")).queued, false)
    assert.deepEqual(await post("subscribe"), { subscribed: true, queued: false, deliveryUnconfirmed: false })
    assert.equal((await post("status")).subscribed, true)
    assert.equal((await post("test")).queued, true)
    assert.equal((await post("test")).queued, false)
    assert.equal((await post("unsubscribe")).subscribed, false)
    assert.equal((await post("status")).subscribed, false)
  } finally {
    await new Promise(resolve => server.close(resolve))
  }
})
