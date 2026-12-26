import test from "node:test"
import assert from "node:assert/strict"
import {readFileSync} from "node:fs"
import {runInNewContext} from "node:vm"
import {alerts} from "./alerts.mjs"

const key = Buffer.from([4,...Array(64).fill(250)]).toString("base64url")
const device = {endpoint:"private device",keys:{auth:"fixture"}}
const html = readFileSync(new URL("index.html",import.meta.url),"utf8")

async function fixture({existing=false,permission="granted",server=true,offline=false,warning=()=>false}={}) {
  const events = [], requests = []
  const ui = {panel:{},on:{},off:{},status:{}}
  const subscription = {toJSON:() => device,unsubscribe:async () => { events.push("local off"); return true }}
  const registration = {pushManager:{
    getSubscription:async () => existing ? subscription : null,
    subscribe:async options => {
      events.push("local on")
      assert.ok(options.userVisibleOnly)
      assert.equal(Buffer.from(options.applicationServerKey).toString("base64url"),key)
      return subscription
    }
  }}
  const worker = {
    getRegistration:async () => existing ? registration : undefined,
    register:async (url,options) => {
      events.push("register")
      assert.equal(url,"/worker.js")
      assert.equal(options.scope,"/")
    },
    ready:Promise.resolve(registration)
  }
  const notifications = {permission:"default",requestPermission:async () => {
    events.push("prompt"); return permission
  }}
  const request = async (url,options) => {
    requests.push(url)
    assert.equal(options.cache,"no-store")
    if (typeof offline === "function" ? offline() : offline) throw Error(device.endpoint)
    if (url === "/alerts.json") return {ok:server,status:server ? 200 : 404,json:async () => ({key})}
    assert.equal(options.method,"POST")
    // WebKit can send a null Origin when a POST inherits no-referrer.
    assert.equal(options.mode,"same-origin")
    assert.equal(options.redirect,"error")
    assert.equal(options.referrerPolicy,"same-origin")
    assert.equal(options.referrer,"/")
    assert.equal(options.headers["Content-Type"],"application/json")
    assert.deepEqual(JSON.parse(options.body),device)
    events.push(url)
    return {ok:server,json:async () => ({subscribed:!url.endsWith("/unsubscribe"),deliveryUnconfirmed:warning()})}
  }
  const refresh = await alerts(ui,worker,notifications,request)
  return {ui,events,requests,refresh}
}

test("a new device recovers settings without prompting or registering",async t => {
  let time = 0, offline = true
  t.mock.method(Date,"now",() => time)
  const {ui,events,requests,refresh} = await fixture({offline:()=>offline})
  assert.equal(ui.on.hidden,false)
  assert.equal(ui.on.textContent,"Retry alerts")
  await refresh()
  assert.equal(requests.length,1)
  time += 60000
  await Promise.all([refresh(),refresh()])
  assert.equal(requests.length,2)
  time += 60000
  await refresh()
  assert.equal(requests.length,2)
  offline = false
  await ui.on.onclick()
  assert.equal(ui.on.textContent,"Enable alerts")
  await refresh()
  assert.equal(requests.length,3)
  assert.deepEqual(events,[])
})

test("single enrollment after explicit consent, even on a double tap",async () => {
  assert.equal(html.split('src="/alerts.mjs"').length,2)
  const {ui,events,requests} = await fixture()
  assert.deepEqual(events,[])
  assert.deepEqual(requests,["/alerts.json"])
  assert.ok(!ui.on.hidden && ui.off.hidden)
  await Promise.all([ui.on.onclick(),ui.on.onclick()])
  assert.deepEqual(events,["prompt","register","local on","/alerts/subscribe"])
  assert.ok(ui.on.hidden && !ui.off.hidden)
  await ui.off.onclick()
  assert.deepEqual(events.slice(-2),["local off","/alerts/unsubscribe"])
  assert.ok(ui.off.hidden && !ui.on.hidden)
})

test("existing subscription checks status silently once and never re-subscribes",async () => {
  const {ui,events,requests} = await fixture({existing:true})
  assert.deepEqual(requests,["/alerts.json","/alerts/status"])
  assert.deepEqual(events,["/alerts/status"])
  assert.ok(ui.on.hidden && !ui.off.hidden)
})

test("an enrolled phone starting offline recovers its delivery warning without a restart",async () => {
  let disconnected = true
  const {ui,requests,events,refresh} = await fixture({existing:true,offline:()=>disconnected,warning:()=>true})
  assert.match(ui.status.textContent,/status unavailable/i)
  disconnected = false
  await Promise.all([refresh(),refresh()])
  assert.deepEqual(requests,["/alerts.json","/alerts.json","/alerts/status"])
  assert.deepEqual(events,["/alerts/status"])
  assert.match(ui.status.textContent,/delivery unconfirmed/i)
  assert.ok(ui.on.hidden && !ui.off.hidden)
})

test("registration stays enabled while delivery is unconfirmed and updates without a new prompt",async () => {
  let warning = true
  const {ui,events,refresh} = await fixture({existing:true,warning:()=>warning})
  assert.match(ui.status.textContent,/delivery unconfirmed/i)
  assert.ok(ui.on.hidden && !ui.off.hidden)
  warning = false
  await refresh()
  assert.equal(ui.status.textContent,"Alerts on")
  assert.deepEqual(events,["/alerts/status","/alerts/status"])
  warning = true
  await Promise.all([refresh(),ui.off.onclick()])
  assert.equal(ui.status.textContent,"Alerts off")
})

test("denial and disabled enrollment cannot start a subscription",async () => {
  const {ui,events} = await fixture({permission:"denied"})
  await ui.on.onclick()
  assert.deepEqual(events,["prompt"])
  const disabled = await fixture({server:false})
  assert.ok(disabled.ui.panel.hidden)
  assert.deepEqual(disabled.events,[])
})

test("local opt-out survives a disabled or unreachable server",async () => {
  for (const failure of [{offline:true},{server:false}]) {
    const {ui,events} = await fixture({...failure,existing:true})
    assert.ok(!ui.off.hidden && !ui.off.disabled)
    assert.deepEqual(events,[])
    await ui.off.onclick()
    assert.equal(events[0],"local off")
    assert.ok(ui.off.hidden)
    assert.match(ui.status.textContent,/unconfirmed/)
    assert.ok(!JSON.stringify(ui).includes(device.endpoint))
  }
})

test("worker shows only generic alerts, opens the root or focuses it, and never handles fetch",async () => {
  const listeners = {}, shown = [], actions = []
  let pages = []
  const self = {
    addEventListener:(name,fn) => { listeners[name] = fn },
    registration:{scope:"https://test.invalid/",showNotification:(title,options) => shown.push({title,options})},
    clients:{matchAll:async () => pages,openWindow:url => actions.push(url)}
  }
  runInNewContext(readFileSync(new URL("worker.js",import.meta.url),"utf8"),{self})
  assert.deepEqual(Object.keys(listeners).sort(),["notificationclick","push"])
  for (const kind of ["problem","resolved","fill","unknown"]) {
    listeners.push({data:{json:() => ({kind,tag:"evt-"+kind})},waitUntil(){}})
  }
  listeners.push({data:{json:() => ({kind:"fill",tag:"evt",body:"private"})},waitUntil(){}})
  listeners.push({data:null})
  assert.equal(shown.length,3)
  assert.deepEqual(shown.map(row => row.options.tag),["evt-problem","evt-resolved","evt-fill"])
  assert.ok(shown.every(row => row.title === "Caesar’s Palace" && !row.options.body.includes("private")))
  let done
  const click = {notification:{close:() => actions.push("closed")},waitUntil:promise => { done=promise }}
  listeners.notificationclick(click)
  await done
  pages = [{url:self.registration.scope,focus:() => actions.push("focused")}]
  listeners.notificationclick(click)
  await done
  assert.deepEqual(actions,["closed","/","closed","focused"])
})
