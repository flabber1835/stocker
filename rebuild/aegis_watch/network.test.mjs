import assert from "node:assert/strict"
import test from "node:test"
import { heartbeat, signal, validateId, validateOrigin } from "./network.mjs"

const origin = "https://test-node.tail-example.ts.net:8444"
const id = "00000000-0000-4000-8000-aaaaaaaaaaaa"
const now = Date.parse("2026-12-30T02:30:00Z")
const fresh = { key: "B" + "a".repeat(86), updated: "2026-12-30T02:29:40Z", issues: [], healthAt: now - 60000 }
const headers = { "content-type": "application/json", "cache-control": "no-store" }

function observation(change) {
  return new Response(JSON.stringify({ ...fresh, ...change }), { headers })
}

test("only fixed path components and the canonical dashboard origin are accepted", async () => {
  assert.equal(validateOrigin(origin), origin)
  assert.equal(validateId(id), id)
  let attempts = 0
  const never = () => { attempts++ }
  for (const bad of [null, [], "", origin + "/", origin.toUpperCase(), origin + " ", origin + "#",
    origin + "?x", origin.replace("https:", "http:"), origin.replace("8444", "9443"),
    origin.replace("//", "//login@"), origin.replace("ts.net", "ts.net.example"),
    origin.replace("test-node", "_bad"), origin.replace("test-node", "-bad"),
    origin.replace("test-node", "a".repeat(64)), "https://ts.net:8444"]) {
    assert.throws(() => validateOrigin(bad), /^Error: Invalid dashboard origin$/)
    assert.equal(await heartbeat(bad, now, never), false)
  }
  for (const bad of [null, [id], id + "\n", id.toUpperCase(), id + "/fail", id + "?x", "https://example.com",
    id.replace("-4", "-3"), id.replace("-8", "-0")]) {
    assert.throws(() => validateId(bad), /^Error: Invalid check identifier$/)
    assert.equal(await signal(bad, "success", never), false)
  }
  for (const outcome of ["start", "LOG", "log?x", "", null, ["success"], undefined])
    assert.equal(await signal(id, outcome, never), false)
  assert.equal(attempts, 0)
})

test("separate private read and empty success, failure and log POSTs, each bounded to seven seconds", async t => {
  const calls = []
  const timeouts = []
  t.mock.method(AbortSignal, "timeout", ms => {
    timeouts.push(ms)
    return new AbortController().signal
  })
  const transport = async (url, options) => {
    calls.push({ url, options })
    return options.method === "GET" ? observation({}) : new Response("OK")
  }
  assert.equal(await heartbeat(origin, now, transport), true)
  assert.equal(await signal(id, "success", transport), true)
  assert.equal(await signal(id, "fail", transport), true)
  assert.equal(await signal(id, "log", transport), true)
  assert.deepEqual(timeouts, [7000, 7000, 7000, 7000])
  assert.deepEqual(calls.map(c => c.url), [
    origin + "/alerts.json", "https://hc-ping.com/" + id, "https://hc-ping.com/" + id + "/fail",
    "https://hc-ping.com/" + id + "/log"
  ])
  for (const [i, { options }] of calls.entries()) {
    assert.ok(options.signal instanceof AbortSignal)
    assert.deepEqual(options, { method: i ? "POST" : "GET", cache: "no-store",
      credentials: "omit", redirect: "error", signal: options.signal })
  }
})

test("both clocks must be current, a trading issue is independent of liveness", async () => {
  const check = (change, at = now) => heartbeat(origin, at, async () => observation(change))
  for (const issue of ["hold", "schedule", "paper", "plan", "corporate", "open", "close",
    "recover", "preflight"])
    assert.equal(await check({ issues: [issue] }), true)
  assert.equal(await check({ healthAt: now - 239999, updated: "2026-12-30T02:28:30Z" }), true)
  assert.equal(await check({ healthAt: now + 30000, updated: "2026-12-30T02:30:30Z" }), true)
  for (const healthAt of [now - 240000, now + 30001, null, undefined, "0", now - 0.5])
    assert.equal(await check({ healthAt }), false)
  for (const updated of ["2026-12-30T02:28:29Z", "2026-12-30T02:30:31Z", "2026-12-30T02:30:00.123Z",
    "2026-12-30T02:30:00", null, "", now, undefined])
    assert.equal(await check({ updated }), false)
  for (const issues of [null, undefined, ["monitor"], ["hold", "monitor"], ["display"], ["display", "hold"],
    ["unknown"], ["paper", "paper"], [1]])
    assert.equal(await check({ issues }), false)
  for (const change of [{ key: null }, { key: "bad" }, { key: undefined }, { extra: true }])
    assert.equal(await check(change), false)
  assert.equal(await check({}, String(now)), false)
})

test("redirects, transport errors and malformed provider acknowledgements never imply delivery", async () => {
  for (const body of ["OK", "OK\n", "OK\r\n"])
    assert.equal(await signal(id, "success", async () => new Response(body)), true)
  for (const response of [
    () => { throw Error("private diagnostics") },
    () => { throw new DOMException("late", "TimeoutError") },
    () => new Response("OK", { status: 202 }),
    () => new Response("OK", { status: 302 }),
    () => new Response("OK", { headers: { "content-length": "65" } }),
    () => new Response("OK", { headers: { "content-length": "invalid" } }),
    () => ({ status: 200, redirected: true, headers: new Headers(), body: new Response("OK").body }),
    () => new Response("ok"), () => new Response("OK?"), () => new Response(" OK"),
    () => new Response(new ReadableStream({ start(controller) { controller.error(Error("failed")) } }))
  ]) assert.equal(await signal(id, "fail", response), false)
})

test("reject cached or invalid dashboard observations, including a duplicate field", async () => {
  const valid = JSON.stringify(fresh)
  for (const response of [
    () => { throw Error("private diagnostics") },
    () => new Response(valid, { headers, status: 403 }),
    () => new Response(valid, { headers: { "content-type": "application/json" } }),
    () => new Response(valid, { headers: { ...headers, "content-type": "text/html" } }),
    () => new Response(valid, { headers: { ...headers, "content-length": "4097" } }),
    () => new Response('{"healthAt":0,' + valid.slice(1), { headers }),
    () => new Response(null, { headers }), () => new Response("{", { headers }),
    () => new Response(Uint8Array.of(0xff), { headers })
  ]) assert.equal(await heartbeat(origin, now, response), false)
})

test("stop reading streamed responses as soon as the received bytes exceed either limit", async () => {
  for (const limit of [64, 4096]) {
    let canceled = false
    let pulls = 0
    const response = () => new Response(new ReadableStream({
      pull(controller) {
        if (++pulls > 4) return controller.close()
        controller.enqueue(new Uint8Array(limit / 2 + 1))
      },
      cancel() { canceled = true }
    }), { headers })
    const ok = limit === 64 ? await signal(id, "success", response) : await heartbeat(origin, now, response)
    assert.equal(ok, false)
    assert.equal(canceled, true)
  }
})
