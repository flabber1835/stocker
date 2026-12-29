import assert from "node:assert/strict"
import test from "node:test"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"
import {controls} from "./push_ui.mjs"

const key = Buffer.from([4, ...Array(64).fill(250)]).toString("base64url")
const device = {endpoint: "private", keys: {auth: "secret"}}
const scope = "https://example.invalid:8444/"
const html = readFileSync(new URL("index.html", import.meta.url), "utf8")

async function fixture(options = {}) {
  const calls = [], requests = []
  const ui = {on: {hidden:true}, off: {hidden:true}, test: {hidden:true}, guide: {}, health: {}, status: {},
    automation: {dataset: {}}}
  const notifications = {
    permission: options.permission ?? (options.existing ? "granted" : "default"),
    async requestPermission() {
      calls.push("prompt")
      return notifications.permission = options.refuse ? "denied" : "granted"
    }
  }
  const local = {
    options: {applicationServerKey: options.oldKey ?? Buffer.from(key, "base64url")},
    toJSON: () => device,
    async unsubscribe() {
      calls.push("local off")
      if (options.stuck) return false
      subscription = null
      return true
    }
  }
  let subscription = options.existing ? local : null
  const registration = {
    scope, active: {scriptURL: scope + (options.foreign ? "other.js" : "push_worker.js")},
    pushManager: {
      getSubscription: async () => subscription,
      async subscribe(config) {
        calls.push(["local on", config.userVisibleOnly, Buffer.from(config.applicationServerKey).toString("base64url")])
        return subscription = local
      }
    }
  }
  const worker = {
    getRegistration: async () => {
      await options.lookup
      return options.existing ? registration : undefined
    },
    async register(path, config) { calls.push([path, config.scope, config.updateViaCache]) },
    ready: Promise.resolve(registration)
  }
  async function fetcher(path, settings) {
    requests.push({path, settings})
    if (options.offline) throw Error("private")
    if (path === "/alerts.json") return {ok:true, json:async () => ({
      key: options.disabled ? null : options.invalid ?? key, issues: options.issues ?? [],
      updated: new Date().toISOString(), healthAt: options.healthAt
    })}
    const verb = path.split("/").pop()
    calls.push(verb)
    if (verb === "status") await options.barrier
    return {ok:!options.rejected, json:async () => ({
      subscribed: options.expired ? false : verb !== "unsubscribe",
      deliveryUnconfirmed: !!options.unconfirmed, queued: options.malformed ? "private" : verb === "test"
    })}
  }
  const refresh = controls(ui, options.unsupported ? null : worker, notifications, fetcher, options.tab)
  await refresh()
  return {ui, calls, requests, refresh}
}

test("enable requires consent and sends a single subscription on a double tap", async () => {
  assert.match(html, /src="\/push_ui.mjs"/)
  assert.match(html, /Add to Home Screen/)
  const {ui, calls, requests} = await fixture()
  assert.deepEqual(calls, [["/push_worker.js", "/", "none"]])
  assert.ok(!ui.on.hidden && ui.test.hidden && ui.off.hidden)
  await Promise.all([ui.on.onclick(), ui.on.onclick()])
  assert.ok(ui.on.hidden && !ui.test.hidden && !ui.off.hidden)
  assert.equal(ui.status.textContent, "Alerts on.")
  await Promise.all([ui.test.onclick(), ui.test.onclick()])
  assert.match(ui.status.textContent, /^Test queued/)
  await ui.off.onclick()
  assert.equal(ui.status.textContent, "Alerts off.")
  assert.ok(!ui.on.hidden && ui.test.hidden && ui.off.hidden)
  assert.deepEqual(calls.slice(1), ["prompt", ["local on", true, key], "subscribe", "test", "local off", "unsubscribe"])
  assert.deepEqual(requests.map(r=>r.path), ["/alerts.json","/alerts/subscribe","/alerts/test","/alerts/unsubscribe"])
  for (const {path, settings} of requests) {
    assert.equal(settings.cache, "no-store")
    assert.equal(settings.redirect, "error")
    assert.equal(settings.mode, "same-origin")
    if (path === "/alerts.json") continue
    assert.equal(settings.referrerPolicy, "same-origin")
    assert.equal(settings.referrer, "/")
    assert.equal(settings.method, "POST")
    assert.equal(settings.headers["Content-Type"], "application/json")
    assert.deepEqual(JSON.parse(settings.body), device)
  }
})

test("Home Screen instructions, missing push support and permission denial never subscribe", async () => {
  for (const options of [{tab:true}, {unsupported:true}, {permission:"denied"}, {disabled:true},
                         {invalid:"invalid"}, {invalid:Buffer.alloc(65).toString("base64url")}]) {
    const {ui, calls} = await fixture(options)
    assert.ok(ui.on.hidden && ui.test.hidden && ui.off.hidden)
    if (options.tab || options.unsupported) assert.equal(ui.guide.hidden, false)
    await ui.on.onclick()
    await ui.test.onclick()
    assert.deepEqual(calls, [])
  }
  const {ui,calls} = await fixture({refuse:true})
  await ui.on.onclick()
  assert.match(ui.status.textContent, /device settings/)
  assert.deepEqual(calls.slice(1), ["prompt"])
})

test("health remains visible without a dashboard or push API, only known messages are shown", async () => {
  const options = {unsupported:true, issues:["hold","open","corporate","schedule"]}
  const {ui,refresh} = await fixture(options)
  assert.equal(ui.health.hidden,false)
  assert.match(ui.health.textContent, /PAPER trading on hold.*opening run.*Corporate action.*scheduled runs/)
  options.issues = ["private"]
  await refresh()
  assert.match(ui.health.textContent, /unavailable/)
  assert.doesNotMatch(JSON.stringify(ui), /private/)
  options.issues = []
  await refresh()
  assert.equal(ui.health.hidden,true)
})

test("the automation label follows the scheduler heartbeat, independent of device enrollment", async t => {
  const now = Date.now()
  t.mock.timers.enable({apis:["Date","setTimeout"], now})
  const options = {unsupported:true, healthAt:now - 180000}
  const {ui,refresh} = await fixture(options)
  function expectState(value) {
    assert.equal(ui.automation.textContent, "Autonomous trading " + value)
    assert.equal(ui.automation.dataset.state, value)
  }
  expectState("enabled")
  t.mock.timers.tick(59999)
  await refresh()
  expectState("enabled")
  t.mock.timers.tick(1)
  expectState("unavailable")
  for (const healthAt of [null, "invalid", now - 180000, Date.now() + 30001]) {
    options.healthAt = healthAt
    await refresh()
    expectState("unavailable")
  }
  options.healthAt = Date.now()
  for (const issues of [["schedule"], ["hold","monitor"], ["open"], ["close"], ["paper"], ["bogus"]]) {
    options.issues = issues
    await refresh()
    expectState("unavailable")
  }
  options.issues = ["hold","open"]
  await refresh()
  expectState("disabled")
  options.issues = []
  await refresh()
  expectState("enabled")
  // A suspended timer must not leave "enabled" visible while a new poll is pending.
  t.mock.timers.setTime(Date.now() + 240000)
  const resumed = refresh()
  expectState("unavailable")
  await resumed
  options.healthAt = Date.now()
  await refresh()
  expectState("enabled")
  options.offline = true
  await refresh()
  expectState("unavailable")
})

test("a stalled device lookup cannot delay new hold evidence", async t => {
  t.mock.timers.enable({apis:["Date","setTimeout"], now:Date.now()})
  const options = {permission:"denied",healthAt:Date.now()}
  const {ui,refresh} = await fixture(options)
  assert.equal(ui.automation.dataset.state,"enabled")
  let release
  options.lookup = new Promise(resolve => { release = resolve })
  const pending = refresh()
  await new Promise(resolve => setImmediate(resolve))
  options.issues = ["hold"]
  await refresh()
  assert.equal(ui.automation.dataset.state,"disabled")
  release()
  await pending
  assert.equal(ui.automation.dataset.state,"disabled")
  t.mock.timers.tick(240000)
  assert.equal(ui.automation.dataset.state,"unavailable")
})

test("server status recovers without prompting, a late poll cannot undo device removal", async () => {
  const options = {existing:true,unconfirmed:true}
  const {ui,calls,refresh} = await fixture(options)
  assert.deepEqual(calls,["status"])
  assert.match(ui.status.textContent,/Delivery unconfirmed/)
  options.unconfirmed = false
  await Promise.all([refresh(),refresh()])
  assert.equal(ui.status.textContent,"Alerts on.")
  let release
  options.barrier = new Promise(resolve => { release = resolve })
  const pending = refresh()
  await new Promise(resolve => setImmediate(resolve))
  await ui.off.onclick()
  release()
  await pending
  assert.deepEqual(calls,["status","status","status","local off","unsubscribe"])
  assert.equal(ui.status.textContent,"Alerts off.")
  assert.ok(ui.off.hidden && ui.test.hidden)
})

test("an offline or disabled server never prevents an enrolled device from opting out", async () => {
  for (const options of [{existing:true,offline:true},{existing:true,disabled:true}]) {
    const {ui,calls} = await fixture(options)
    assert.ok(!ui.off.hidden && !ui.off.disabled)
    await ui.off.onclick()
    assert.equal(calls[0],"local off")
    assert.ok(ui.off.hidden)
    if (options.offline) assert.match(ui.status.textContent,/Server removal unconfirmed/)
  }
  const {ui,calls} = await fixture({existing:true,stuck:true})
  await ui.off.onclick()
  assert.ok(!ui.off.hidden)
  assert.deepEqual(calls,["status","local off"])
})

test("an expired enrollment, foreign worker or mismatched key requires a new explicit action", async () => {
  for (const options of [{foreign:true}, {oldKey:Buffer.alloc(65)}]) {
    const {ui,calls} = await fixture({existing:true,...options})
    assert.deepEqual(calls,[])
    assert.ok(ui.on.hidden && ui.test.hidden)
    if (options.oldKey) {
      assert.match(ui.status.textContent,/key changed/)
      await ui.off.onclick()
      assert.ok(!ui.on.hidden)
    }
  }
  const {ui,calls} = await fixture({existing:true,expired:true})
  assert.deepEqual(calls,["status"])
  assert.ok(!ui.on.hidden && ui.test.hidden)
})

test("do not claim enrollment or test delivery on missing or malformed acknowledgements", async () => {
  for (const option of ["offline","rejected","malformed"]) {
    const options = {}
    const {ui} = await fixture(options)
    options[option] = true
    await ui.on.onclick()
    assert.ok(ui.test.hidden && !ui.off.hidden)
    assert.doesNotMatch(JSON.stringify(ui), /private|secret|Alerts on/)
    options[option] = false
    await ui.on.onclick()
    options[option] = true
    await ui.test.onclick()
    assert.match(ui.status.textContent, /Test unconfirmed/)
  }
})

test("the worker shows only the ten fixed alerts, never caches or opens payload URLs", async () => {
  const listeners = {}, shown = [], actions = []
  let pages = [], done
  const self = {
    addEventListener:(name,fn) => { listeners[name] = fn },
    registration:{scope, showNotification:(title,options) => shown.push({title,options})},
    clients:{matchAll:async () => pages,openWindow:url => actions.push(url)}
  }
  runInNewContext(readFileSync(new URL("push_worker.js",import.meta.url),"utf8"),{self})
  assert.deepEqual(Object.keys(listeners).sort(),["notificationclick","push"])
  const push = data => listeners.push({data:{json:()=>data},waitUntil(){}})
  const kinds = ["close","plan","exposure","risk","clear","fill","corporate","problem","resolved","test"]
  for (const kind of kinds) push({kind,tag:"aegis-max-"+kind})
  for (const data of [null, {}, {kind:"unknown",tag:"aegis-max-unknown"}, {kind:"fill",tag:"aegis-max-test"},
                      {kind:"test",tag:"aegis-max-test",body:"private"}]) push(data)
  listeners.push({data:null})
  assert.deepEqual(shown.map(row=>row.options.tag),kinds.map(kind=>"aegis-max-"+kind))
  assert.ok(shown.every(row => row.title==="Aegis Max" && row.options.body && !row.options.body.includes("private")))
  const click = {notification:{data:{url:"https://elsewhere.invalid/"},close:()=>actions.push("closed")},
                 waitUntil:promise=>{done=promise}}
  pages = [{url:scope+"other",focus:()=>actions.push("wrong")}]
  listeners.notificationclick(click)
  await done
  pages.push({url:scope,focus:()=>actions.push("focus")})
  listeners.notificationclick(click)
  await done
  assert.deepEqual(actions,["closed","/","closed","focus"])
})
