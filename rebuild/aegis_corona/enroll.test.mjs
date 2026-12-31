import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import test from "node:test"
import { runInNewContext } from "node:vm"

const classic = readFileSync(new URL("./enroll.mjs", import.meta.url), "utf8").replace(/^export /gm, "")
const worker = readFileSync(new URL("./welcome-worker.js", import.meta.url), "utf8")
const origin = "https://dashboard.invalid"
const endpoint = "https://push.invalid/one-device"
const raw = Uint8Array.from({ length: 65 }, (_, i) => i ? 255 - i : 4)
const key = Buffer.from(raw).toString("base64url")
const turn = () => new Promise(resolve => setImmediate(resolve))

function setup(change = {}, storage = new Map()) {
  const listeners = new Set(), writes = [], calls = [], options = []
  const stats = { prompts: 0, subscribes: 0, locks: 0, keyGets: 0, registrations: 0 }
  const door = {
    dataset: { view: "door" },
    addEventListener(name, fn, capture) { if (capture && name === "click") listeners.add(fn) },
    removeEventListener(name, fn) { if (name === "click") listeners.delete(fn) }
  }
  const sub = {
    endpoint, options: { applicationServerKey: raw.buffer },
    getKey() { throw Error("Subscription secrets must never be accessed") },
    toJSON() { throw Error("Do not serialize the subscription") },
    unsubscribe() { throw Error("Unrelated subscriptions must not be touched") }
  }
  const active = { scriptURL: origin + "/welcome-worker.js", state: "activated" }
  const reg = {
    active, scope: origin + "/welcome/",
    pushManager: {
      async getSubscription() { return change.existing ? sub : null },
      async subscribe(input) {
        stats.subscribes++
        options.push(input)
        if (change.subscribeError) throw Error("No subscription")
        return sub
      }
    }
  }
  const navigator = {
    standalone: !!change.ios,
    serviceWorker: {
      async getRegistrations() { return change.installed ? [reg] : [] },
      async register(script, opts) {
        stats.registrations++
        calls.push({ script, ...opts })
        if (change.workerError) throw Error("Not supported")
        return reg
      }
    },
    locks: { request(_name, fn) { stats.locks++; return fn() } }
  }
  const window = {
    isSecureContext: true, PushManager: class {}, atob, btoa, location: { origin },
    matchMedia: mode => ({ matches: mode === "(display-mode: standalone)" && !change.tab && !change.ios }),
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem(k, v) {
        if (change.noStorage) throw Error("Storage denied")
        storage.set(k, v)
      }
    },
    Notification: {
      permission: change.permission || "default",
      requestPermission() {
        stats.prompts++
        if (change.permissionError) return Promise.reject(Error("Permission refused"))
        return Promise.resolve(change.answer || "granted")
      }
    },
    async fetch(path, input) {
      calls.push({ path, ...input })
      if (path === "/welcome-key") {
        stats.keyGets++
        if (change.keyError) throw Error("Offline")
        return { status: 200, headers: new Headers({ "content-type": "application/json; charset=utf-8" }),
          json: async () => ({ key }), ...change.response }
      }
      if (path !== "/welcome") throw Error("Invalid route")
      writes.push(input)
      if (change.postError) throw Error("Lost acknowledgement")
      return { status: 201, text: async () => "", ...change.post }
    }
  }
  const enroll = runInNewContext(classic + "\nenrollWelcome", { window, navigator, URL, setTimeout, clearTimeout })
  const mount = () => enroll(door)
  const tap = (trusted = true) => { for (const fn of [...listeners]) fn({ isTrusted: trusted }) }
  return { door, window, navigator, reg, sub, calls, options, stats, storage, writes, mount, tap }
}

test("installed first entry tap requests synchronously even before key preparation completes", async () => {
  for (const ios of [true, false]) {
    const f = setup({ ios })
    f.mount()
    f.tap(false)
    f.door.dataset.view = "flat"
    f.tap()
    assert.equal(f.stats.prompts, 0)
    f.door.dataset.view = "door"
    f.tap()
    assert.equal(f.stats.prompts, 1)
    f.tap()
    await turn()
    assert.equal(f.stats.registrations, 1)
    assert.deepEqual(f.calls[1], { script: "/welcome-worker.js", scope: "/welcome/", updateViaCache: "none" })
    assert.deepEqual(f.calls.map(c => c.path), ["/welcome-key", undefined, "/welcome"])
    assert.equal(f.stats.subscribes, 1)
    assert.equal(f.options[0].userVisibleOnly, true)
    assert.deepEqual(Array.from(f.options[0].applicationServerKey), Array.from(raw))
    assert.equal(f.writes.length, 1)
    const [post] = f.writes
    assert.equal(post.method, "POST")
    assert.equal(post.headers["Content-Type"], "application/json")
    assert.deepEqual(JSON.parse(post.body), { endpoint, key })
    for (const req of [f.calls[0], post]) {
      assert.equal(req.credentials, "same-origin")
      assert.equal(req.mode, "same-origin")
      assert.equal(req.referrerPolicy, "same-origin")
      assert.equal(req.redirect, "error")
      assert.equal(req.cache, "no-store")
    }
    assert.deepEqual([...f.storage.values()], ["1", "accepted"])
    const next = setup({}, f.storage)
    next.mount()
    next.tap()
    await turn()
    assert.equal(next.calls.length + next.stats.prompts, 0)
  }
})

test("a prepared subscription starts in the gesture and an existing matching registration is reused", async () => {
  for (const [permission, existing] of [["granted", true], ["granted", false], ["default", false]]) {
    const f = setup({ permission, existing, installed: true, post: { status: 204 } })
    delete f.navigator.locks
    f.mount()
    await turn()
    assert.equal(f.writes.length, 0)
    f.tap()
    assert.equal(f.stats.subscribes, existing ? 0 : 1)
    await turn()
    assert.equal(f.stats.prompts + f.stats.registrations, 0)
    assert.equal(f.writes.length, 1)
    assert.deepEqual([...f.storage.values()], ["1", "accepted"])
  }
})

test("simultaneous installed windows and duplicate handlers share the same attempt", async () => {
  const first = setup()
  const second = setup({}, first.storage)
  first.mount()
  second.mount()
  first.mount()
  await turn()
  first.tap()
  second.tap()
  await turn()
  assert.equal(first.stats.prompts + second.stats.prompts, 0)
  assert.equal(first.stats.subscribes + second.stats.subscribes, 1)
  assert.equal(first.writes.length + second.writes.length, 1)
})

test("a stale tab cannot post after another tab commits or after leaving standalone mode", async () => {
  const a = setup()
  const b = setup({}, a.storage)
  a.mount()
  b.mount()
  await turn()
  a.tap()
  // Both taps obtain permission before either subscription resolves.
  a.storage.delete("aegis.welcome.offered.v1")
  b.tap()
  assert.equal(a.stats.subscribes + b.stats.subscribes, 2)
  await turn()
  assert.equal(a.writes.length + b.writes.length, 1)
  const early = setup()
  early.mount()
  early.tap()
  early.window.matchMedia = () => ({ matches: false })
  await turn()
  assert.equal(early.stats.subscribes + early.writes.length, 0)
})

test("unsupported, denied, insecure and ordinary tab views do nothing", async () => {
  runInNewContext(classic + "\nenrollWelcome({})", {})
  for (const alter of [
    f => { f.window.Notification.permission = "denied" }, f => { f.window.isSecureContext = false },
    f => { f.window.matchMedia = () => ({ matches: false }) }, f => { delete f.window.PushManager },
    f => { delete f.window.Notification }, f => { delete f.navigator.serviceWorker },
    f => { delete f.window.localStorage }
  ]) {
    const f = setup()
    alter(f)
    f.mount()
    f.tap()
    await turn()
    assert.equal(f.stats.prompts + f.calls.length, 0)
  }
})

test("dismissal and errors never trigger another prompt", async () => {
  for (const init of [{ answer: "denied" }, { answer: "default" }, { permissionError: true }]) {
    const f = setup(init)
    f.mount()
    f.tap()
    f.tap()
    await turn()
    const later = setup({}, f.storage)
    later.mount()
    later.tap()
    await turn()
    assert.equal(f.stats.prompts, 1)
    assert.equal(f.stats.subscribes + later.stats.prompts + later.writes.length, 0)
  }
})

test("prepared refusal, dismissal or a late denied state cannot prompt on a later launch", async () => {
  for (const denied of [true, false]) {
    const first = setup({ subscribeError: true })
    first.mount()
    await turn()
    if (denied) first.window.Notification.permission = "denied"
    first.tap()
    assert.equal(first.stats.subscribes, denied ? 0 : 1)
    first.tap()
    await turn()
    const later = setup({}, first.storage)
    later.mount()
    later.tap()
    await turn()
    assert.equal(first.stats.prompts + later.stats.prompts + later.stats.subscribes, 0)
    assert.equal(first.writes.length + later.writes.length, 0)
    assert.equal(first.stats.subscribes, denied ? 0 : 1)
  }
})

test("invalid keys, worker collisions or unavailable storage cannot prompt or subscribe", async () => {
  for (const change of [
    { keyError: true }, { response: { status: 503 } }, { response: { redirected: true } },
    { response: { json: async () => ({ key: key + "=" }) } },
    { response: { json: async () => ({ key: "A".repeat(87) }) } },
    { response: { json: async () => ({ key, extra: 1 }) } },
    { workerError: true }, { noStorage: true },
    { installed: true, unrelated: true }, { installed: true, existing: true }, { installed: true, waiting: true }
  ]) {
    const f = setup(change)
    if (change.unrelated) f.reg.active.scriptURL = origin + "/other.js"
    if (change.waiting) f.reg.waiting = { scriptURL: origin + "/other.js" }
    if (change.existing) f.sub.options.applicationServerKey = new ArrayBuffer(65)
    f.mount()
    await turn()
    f.tap()
    await turn()
    assert.equal(f.stats.prompts + f.stats.subscribes + f.writes.length, 0)
    if (change.installed) assert.equal(f.stats.registrations, 0)
  }
})

test("new worker activation is awaited without relying on a controller of the dashboard", async () => {
  const f = setup()
  let changed
  f.reg.installing = {
    ...f.reg.active, state: "installing",
    addEventListener(_, fn) { changed = fn }, removeEventListener() { changed = null }
  }
  delete f.reg.active
  f.mount()
  f.tap()
  await turn()
  assert.equal(f.stats.subscribes, 0)
  f.reg.installing.state = "activated"
  changed()
  await turn()
  assert.equal(f.writes.length, 1)
  assert.equal(changed, null)
})

test("unverified endpoints and rejected or ambiguous sends never replay", async () => {
  for (const change of [
    { subscribeError: true }, { mismatch: true }, { endpoint: "http://push.invalid" },
    { endpoint: "https://person@push.invalid/" }, { endpoint: "https://push.invalid/a#b" },
    { post: { status: 429 } }, { post: { redirected: true } }, { postError: true },
    { post: { text: async () => "bad response" } }
  ]) {
    const f = setup(change)
    if (change.mismatch) f.sub.options.applicationServerKey = null
    if (change.endpoint) f.sub.endpoint = change.endpoint
    f.mount()
    f.tap()
    await turn()
    f.mount()
    f.tap()
    await turn()
    assert.equal(f.writes.length, change.post || change.postError ? 1 : 0)
    assert.ok(![...f.storage.values()].includes("accepted"))
  }
})

test("notification-only worker displays the fixed greeting every time and ignores all payloads", async () => {
  const handlers = new Map(), titles = []
  const self = { addEventListener: (name, fn) => handlers.set(name, fn),
    registration: { async showNotification(...args) { titles.push(args) } } }
  runInNewContext(worker, { self })
  assert.deepEqual([...handlers.keys()], ["push"])
  for (let i = 0; i < 2; ++i) {
    let done
    handlers.get("push")({ waitUntil(p) { done = p }, get data() { assert.fail() } })
    assert.ok(done)
    await done
  }
  assert.deepEqual(titles, [["Welcome to Caesar’s Palace"], ["Welcome to Caesar’s Palace"]])
})
