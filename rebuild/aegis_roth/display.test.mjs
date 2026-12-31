import assert from "node:assert/strict"
import { once } from "node:events"
import { link, mkdtemp, realpath, rmdir, unlink, writeFile } from "node:fs/promises"
import { request } from "node:http"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { runInNewContext } from "node:vm"
import { createDisplay, probe } from "./display.mjs"

const origin = "https://roth.example.ts.net:8444"
const login = "owner@example.test"
const observed = Date.now()
const good = {
  version: 1, observed, boot: observed - 900000, nonce: "a".repeat(32), held: true, bound: false,
  trading: false, books: 63, voters: 60, close: "2024-04-22", due: "2024-04-22", target: 0.55, source: "seed"
}
const expected = JSON.stringify({ version: 1, observed, nonce: good.nonce })

async function fixture(t) {
  const root = await realpath(await mkdtemp(join(tmpdir(), "roth-view-")))
  const config = { origin, login, root }
  const path = join(root, "status.json")
  const put = value => writeFile(path, typeof value === "string" ? value : JSON.stringify({ ...good, ...value }))
  const server = createDisplay(config)
  t.after(async () => {
    await new Promise(resolve => server.close(resolve))
    await unlink(path)
    await rmdir(root)
  })
  server.listen(0, "127.0.0.1")
  await once(server, "listening")
  function get(path = "/", override = {}, method = "GET") {
    const headers = { host: new URL(origin).host, "tailscale-user-login": login, ...override }
    return new Promise((resolve, reject) => {
      request({ hostname: "127.0.0.1", port: server.address().port, path, method, headers }, res => {
        let text = ""
        res.setEncoding("utf8")
        res.on("data", chunk => text += chunk)
        res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, text }))
      }).on("error", reject).end()
    })
  }
  return { config, get, put, path }
}

test("only the dedicated owner route serves GET requests", async t => {
  const { config, get, put } = await fixture(t)
  await put({})
  for (const change of [
    { origin: origin + "/" }, { origin: origin.replace("8444", "8445") }, { origin: "https://example.net:8444" },
    { origin: origin.replace("https:", "http:") }, { login: " " }, { root: "relative" }
  ]) assert.throws(() => createDisplay({ ...config, ...change }))
  for (const override of [
    { host: "localhost" }, { origin: "null" }, { "tailscale-user-login": "" },
    { "tailscale-user-login": [login, login] }, { "tailscale-user-login": "another" }
  ]) {
    const response = await get("/health.json", override)
    assert.equal(response.status, 403)
    assert.equal(response.text, "")
  }
  assert.equal((await get("/health.json", {}, "POST")).status, 405)
  for (const path of ["/status.json", "/alerts.json", "/health.json?x", "/../"])
    assert.equal((await get(path)).status, 404)
  const health = await get("/health.json", { origin })
  assert.equal(health.status, 200)
  assert.equal(health.text, expected)
  assert.equal(health.headers["cache-control"], "no-store")
})

test("engine verification, market currency and independent capture remain distinct", async t => {
  const { get, put, config } = await fixture(t)
  await put({ due: "2024-04-23" })
  const page = await get()
  assert.equal(page.status, 200)
  assert.match(page.headers["content-security-policy"], /default-src 'none'/)
  for (const label of ["Roth IRA", "Held", "unbound", "Trading disabled", "Running", "Overdue",
    "2024-04-22", "2024-04-23", "55%", "Independent collection pending"]) assert.ok(page.text.includes(label))
  for (const value of [good.nonce, login, config.root, "https://"]) assert.ok(!page.text.includes(value))
  assert.equal(await probe(config, async () => reply()), false)
  for (const [source, books] of [["seed", 63], ["seed", 64], ["replay", 60], ["independent", 1000]]) {
    await put({ source, books })
    const { text, status } = await get()
    assert.equal(status, 200)
    assert.ok(text.includes("Current"))
    assert.equal(text.includes("Independent collection pending"), source !== "independent")
  }
  await put(JSON.stringify(good).replace("0.55", "1.0"))
  assert.match((await get()).text, /100%/)
})

test("missing, stale, malformed and conflicting local evidence fails closed", async t => {
  const { get, put, path, config } = await fixture(t)
  assert.equal((await get()).status, 503)
  for (const change of [
    { observed: observed - 150001 }, { observed: observed + 60000 }, { boot: observed + 1 },
    { held: false }, { bound: true }, { trading: true }, { trading: 0 }, { nonce: "abc" },
    { version: 2 }, { account: "private" }, { close: "2024-02-30" }, { due: "2099-01-01" },
    { books: 62 }, { voters: 59 }, { target: "0.55" }, { target: 1.1 }, { source: "paper" },
    { source: "independent", books: 59 }, { source: "replay", books: 1001 }, { source: "replay", books: 63.1 },
    JSON.stringify(good).replace("{", '{"bound":true,'), "{", JSON.stringify(good) + " ".repeat(1025)
  ]) {
    await put(change)
    assert.equal((await get("/health.json")).status, 503, JSON.stringify(change))
    assert.equal(await probe(config, async () => reply()), false)
  }
  await put({})
  const alias = path + ".link"
  await link(path, alias)
  try { assert.equal((await get()).status, 503) } finally { await unlink(alias) }
})

function reply(body = expected, headers = {}) {
  return new Response(body, { headers: { "content-type": "application/json", "cache-control": "no-store", ...headers } })
}

test("the phone hides expired status even if the refresh stalls", async t => {
  const { get, put } = await fixture(t)
  await put({})
  const { text, headers } = await get()
  const [, nonce, script] = text.match(/<script nonce="([^"]+)">([\s\S]+?)<\/script>/)
  assert.ok(headers["content-security-policy"].includes("script-src 'nonce-" + nonce + "'"))
  const main = { hidden: true }, missing = { hidden: false }, timers = []
  runInNewContext(script, {
    document: { querySelector: name => name === "main" ? main : missing, addEventListener() {} },
    performance: { now: () => 100 }, addEventListener() {}, setTimeout: (fn, ms) => timers.push({ fn, ms })
  })
  assert.equal(main.hidden, false)
  assert.equal(missing.hidden, true)
  assert.ok(timers[0].ms <= 149900)
  timers[0].fn()
  assert.equal(main.hidden, true)
  assert.equal(missing.hidden, false)
})

test("watch only accepts a bounded, exact live response for the same observation", async t => {
  const { get, put, config } = await fixture(t)
  await put({})
  let sent
  assert.equal(await probe(config, async (url, options) => {
    sent = { url, options }
    const response = await get("/health.json")
    return new Response(response.text, { headers: response.headers, status: response.status })
  }), true)
  assert.equal(sent.url, origin + "/health.json")
  assert.deepEqual(sent.options, {
    method: "GET", redirect: "error", credentials: "omit", cache: "no-store", signal: sent.options.signal
  })
  assert.ok(sent.options.signal instanceof AbortSignal)
  for (const response of [
    reply(expected.replace(good.nonce, "b".repeat(32))), reply(expected.slice(1)), reply(expected + " "),
    reply(expected, { "cache-control": "public" }), reply(expected, { "content-length": "9999" }),
    reply(expected, { "content-type": "text/html" }), new Response("", { status: 503 })
  ]) assert.equal(await probe(config, async () => response), false)
  assert.equal(await probe(config, async () => { throw Error("timeout") }), false)
  assert.equal(await probe(config, async () => {
    await put({ nonce: "b".repeat(32) })
    return reply()
  }), false)
})
