import assert from "node:assert/strict"
import { createECDH } from "node:crypto"
import { mkdir, mkdtemp, readdir, rm, writeFile } from "node:fs/promises"
import { Server } from "node:http"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { qualifyRoute } from "./support_route.mjs"

const modules = join(import.meta.dirname, "..", "aegis_display")
const origin = "https://display.example.ts.net:8444"

function projection() {
  return {
    session: "2024-04-16", nextOpen: "2024-04-17", target: 0.55,
    risk: { peer: false, rates: false, warned: false }, attention: false,
    reviews: { actions: 0, issuers: 0, cusips: 0, other: 0 }, rebalance: "none",
    observed: new Date().toISOString(), paper: null,
    days: Array.from({ length: 16 }, (_, i) => ({
      date: "2024-04-" + String(i + 1).padStart(2, "0"),
      first: 1, affected: 0, scores: Array(60).fill(0)
    })),
    slots: Array(20).fill({ symbol: null, action: "-", cooldown: 0 })
  }
}

async function fixture(t) {
  const root = await mkdtemp(join(tmpdir(), "support-route-"))
  t.after(() => rm(root, { recursive: true, force: true }))
  const display = join(root, "AegisMax")
  const watch = join(root, "AegisMaxWatch")
  const view = join(display, "state", "view.json")
  const sender = join(display, "push", "sender.env")
  await mkdir(join(display, "state"), { recursive: true })
  await mkdir(join(display, "push"))
  await mkdir(watch)
  const pair = createECDH("prime256v1")
  pair.generateKeys()
  const bytes = pair.getPrivateKey()
  await writeFile(sender, [
    "AEGIS_MAX_PUSH=1",
    "AEGIS_MAX_PUSH_PUBLIC=" + pair.getPublicKey().toString("base64url"),
    "AEGIS_MAX_PUSH_PRIVATE=" + Buffer.concat([Buffer.alloc(32 - bytes.length), bytes]).toString("base64url")
  ].join("\n"))
  await writeFile(join(display, "display.env"), [
    "STOCKER_MOBILE_ORIGIN=" + origin, "STOCKER_MOBILE_LOGIN=fixture-owner",
    "STOCKER_MOBILE_SEC_CONTACT=owner@example.invalid", "STOCKER_MOBILE_VIEW='" + view + "'"
  ].join("\n"))
  await writeFile(join(watch, "settings.json"), JSON.stringify({ origin }))
  await writeFile(view, JSON.stringify(projection()))
  const fetch = t.mock.method(globalThis, "fetch", () => { throw Error("unexpected external call") })
  t.after(() => assert.equal(fetch.mock.callCount(), 0))
  return { root, display, watch, view, sender }
}

test("the service route checks both denials and a synthetic local login without opening the queue", async t => {
  const { root, display } = await fixture(t)
  const seen = []
  const emit = Server.prototype.emit
  t.mock.method(Server.prototype, "emit", function (name, ...args) {
    if (name === "request") seen.push([this.address().address, args[0].url, args[0].headers["tailscale-user-login"]])
    return emit.call(this, name, ...args)
  })
  await qualifyRoute(root, modules)
  assert.equal(seen.length, 3)
  assert.ok(seen.every(([address, url]) => address === "127.0.0.1" && url === "/view.json"))
  assert.equal(seen[0][2], undefined)
  assert.equal(seen[1][2], "unrecognized")
  assert.match(seen[2][2], /^[0-9a-f-]{36}$/)
  assert.deepEqual(await readdir(join(display, "push")), ["sender.env"])
})

test("an accepted unrecognized login fails qualification", async t => {
  const { root } = await fixture(t)
  const emit = Server.prototype.emit
  t.mock.method(Server.prototype, "emit", function (name, ...args) {
    if (name === "request" && args[0].headers["tailscale-user-login"] === "unrecognized") {
      args[1].writeHead(200, { "Cache-Control": "no-store" }).end()
      return true
    }
    return emit.call(this, name, ...args)
  })
  await assert.rejects(qualifyRoute(root, modules), /qualification failed/)
})

test("expiry, mismatched origin and unusable sender settings all fail closed", async t => {
  const { root, watch, view, sender } = await fixture(t)
  await writeFile(view, JSON.stringify({ ...projection(), observed: "2024-04-16T10:00:00Z" }))
  await assert.rejects(qualifyRoute(root, modules))
  await writeFile(view, JSON.stringify(projection()))
  await writeFile(join(watch, "settings.json"), JSON.stringify({ origin: "https://other.example.ts.net:8444" }))
  await assert.rejects(qualifyRoute(root, modules))
  await writeFile(join(watch, "settings.json"), JSON.stringify({ origin }))
  await writeFile(sender, "AEGIS_MAX_PUSH=1")
  await assert.rejects(qualifyRoute(root, modules))
})
