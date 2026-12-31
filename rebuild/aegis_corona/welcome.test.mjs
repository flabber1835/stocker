import assert from "node:assert/strict"
import { createECDH, createPublicKey, verify } from "node:crypto"
import { once } from "node:events"
import { request } from "node:http"
import test from "node:test"
import { createServer58 } from "./serve.mjs"
import { createWelcome } from "./welcome.mjs"

const origin = "https://example.ts.net:8444", login = "tester@example.invalid"
const endpoint = "https://web.push.apple.com/QWERTY_123"
const example = createECDH("prime256v1")
example.generateKeys()
const scalar = example.getPrivateKey().toString("hex").padStart(64, "0")
const secret = Buffer.from(scalar, "hex").toString("base64")
const key = example.getPublicKey().toString("base64url")

async function fixture(t, send) {
  const sender = createWelcome(origin, secret, send)
  assert.equal(sender.key, key)
  const server = createServer58({ root: process.cwd(), origin, login }, 1, undefined, sender)
  server.listen(0, "127.0.0.1")
  await once(server, "listening")
  t.after(() => new Promise(resolve => server.close(resolve)))
  return (data, override = {}, path = "/welcome", method = "POST") => new Promise((resolve, reject) => {
    const body = typeof data === "string" ? data : JSON.stringify(data)
    const headers = { host: new URL(origin).host, origin, "tailscale-user-login": login, ...override }
    if (method === "POST") {
      headers["content-type"] ??= "application/json"
      headers["content-length"] = Buffer.byteLength(body)
    }
    for (const name in headers) if (headers[name] === null) delete headers[name]
    const req = request({ hostname: "127.0.0.1", port: server.address().port, path, method, headers }, res => {
      let text = ""
      res.setEncoding("utf8")
      res.on("data", chunk => text += chunk)
      res.on("end", () => resolve({ code: res.statusCode, text }))
    })
    req.on("error", reject).end(body)
  })
}

test("protected sender key and signed empty welcome, no account data or duplicate sends", async t => {
  for (const bad of [null, undefined, "", "test", Buffer.alloc(32).toString("base64"), secret + " "])
    assert.equal(createWelcome(origin, bad), null)
  const calls = []
  const issue = await fixture(t, async (...args) => { calls.push(args); return { status: 201 } })
  assert.deepEqual(await issue("", {}, "/welcome-key", "GET"), { code: 200, text: JSON.stringify({ key }) })
  const sends = await Promise.all(Array.from({ length: 4 }, () => issue({ key, endpoint })))
  assert.deepEqual(sends.map(r => r.code).sort(), [201, 204, 204, 204])
  assert.ok(sends.every(r => r.text === ""))
  assert.equal(calls.length, 1)
  const [url, options] = calls[0]
  assert.equal(url, endpoint)
  assert.equal(options.method, "POST")
  assert.equal(options.redirect, "error")
  assert.equal(options.credentials, "omit")
  assert.equal(options.body.byteLength, 0)
  assert.equal(options.headers.TTL, "300")
  assert.deepEqual(Object.keys(options.headers).sort(), ["Authorization", "TTL", "Topic", "Urgency"])
  const match = /^vapid t=(\S+), k=(\S+)$/.exec(options.headers.Authorization)
  assert.equal(match[2], key)
  const [header, claims, signature] = match[1].split(".")
  assert.equal(JSON.parse(Buffer.from(header, "base64url")).alg, "ES256")
  const { aud, exp, sub } = JSON.parse(Buffer.from(claims, "base64url"))
  assert.equal(aud, new URL(endpoint).origin)
  assert.equal(sub, origin + "/")
  assert.ok(exp > Date.now() / 1000 && exp <= Date.now() / 1000 + 7200)
  const raw = example.getPublicKey()
  const pub = createPublicKey({ format: "jwk", key: { kty: "EC", crv: "P-256",
    x: raw.subarray(1, 33).toString("base64url"), y: raw.subarray(33).toString("base64url") } })
  assert.ok(verify("sha256", Buffer.from(header + "." + claims),
    { key: pub, dsaEncoding: "ieee-p1363" }, Buffer.from(signature, "base64url")))
})

test("only a bounded authenticated same-origin subscription can send a welcome", async t => {
  let count = 0
  const issue = await fixture(t, async () => { count++; throw Error("Unknown outcome") })
  for (const headers of [{ origin: null }, { origin: "null" }, { origin: "https://other.example" },
    { "sec-fetch-site": "cross-site" }, { "tailscale-user-login": "other" }, { host: "localhost" }])
    assert.equal((await issue({ key, endpoint }, headers)).code, 403)
  assert.equal((await issue("", { "tailscale-user-login": "other" }, "/welcome-key", "GET")).code, 403)
  for (const path of ["/", "/health.json", "/welcome?x", "/welcome-key"])
    assert.equal((await issue({ key, endpoint }, {}, path)).code, 405)
  for (const headers of [{ "content-type": "text/plain" }, { "content-encoding": "gzip" }])
    assert.equal((await issue({ key, endpoint }, headers)).code, 400)
  for (const input of ["{", "a".repeat(3000), null, {}, { key: "other", endpoint },
    { key, endpoint, message: "text" }, { key, endpoint, keys: {} },
    ...["http://web.push.apple.com/test", "https://web.push.apple.com.example/test",
      "https://web.push.apple.com@other.example/x", "https://127.0.0.1/push", endpoint + "/../abc",
      endpoint + "?x", endpoint + "#a", endpoint + "z".repeat(2048)].map(endpoint => ({ key, endpoint }))])
    assert.equal((await issue(input)).code, 400)
  assert.equal(count, 0)
  assert.equal((await issue({ key, endpoint })).code, 502)
  assert.equal((await issue({ key, endpoint })).code, 204)
  assert.equal(count, 1)
})
