import assert from "node:assert/strict"
import {EventEmitter,once} from "node:events"
import {mkdtemp,rm,writeFile} from "node:fs/promises"
import {tmpdir} from "node:os"
import {join} from "node:path"
import test from "node:test"
import {companyLabels} from "./names.mjs"
import {prepareDisplay,snapshot} from "./server.mjs"
import {validView} from "./view.mjs"

const directory = "https://www.sec.gov/files/company_tickers_exchange.json"
const contact = "demo@example.com"
const day = 86400000
const body = JSON.stringify({fields:["cik","name","ticker","exchange"],data:[
  [1,"Example , Inc.","ABC","NYSE"],[2,"Second Capital Ltd.","DEF-A","Nasdaq"],
  [3,"Third","XYZ-A","NYSE"],[4,"Conflict","xyz.a","Nasdaq"],
  [5,"Not held","OTHER",null],[6,"Bad\nname","BAD",null]
]})
const response = (raw=body) => ({url:directory,status:200,body:new Response(raw).body})

test("no issuer request without a separate valid contact",t => {
  const fetch = t.mock.method(globalThis,"fetch",assert.fail)
  for (const value of [undefined,"",contact+"\nother"]) {
    const server = new EventEmitter()
    const label = companyLabels(server,value)
    server.emit("listening")
    const plan = {slots:[{symbol:"ABC"}]}
    label(plan)
    assert.equal(plan.slots[0].company,undefined)
    server.emit("close")
  }
  assert.equal(fetch.mock.callCount(),0)
})

test("bulk names enrich only held and planned rows on the private response",async t => {
  const root = await mkdtemp(join(tmpdir(),"display-names-"))
  t.after(() => rm(root,{recursive:true}))
  const path = join(root,"view.json")
  const slots = Array.from({length:20},(_,i) => ({
    number:i+1,symbol:null,shares:null,entry:null,exit:false,cooldown:0
  }))
  Object.assign(slots[0],{symbol:"ABC",shares:"1",exit:true})
  slots[1].entry = "DEF.A"
  slots[2].entry = "XYZ.A"
  slots[3].entry = "BAD"
  slots[4].cooldown = 2
  const view = {version:2,observed:new Date().toISOString(),fills:[],
    health:[{name:"Collection",ok:true,detail:"Current"}],
    plan:{close:"2026-12-18",opening:"2026-12-21",target:"0.55",slots}}
  await writeFile(path,JSON.stringify(view))
  const fetch = t.mock.method(globalThis,"fetch",async () => response())
  const server = await prepareDisplay({STOCKER_MOBILE_SEC_CONTACT:contact,
    STOCKER_MOBILE_LOGIN:"fixture",STOCKER_MOBILE_ORIGIN:"https://display.example.ts.net",
    STOCKER_MOBILE_VIEW:path})
  t.after(() => server.close())
  server.listen(0,"127.0.0.1")
  await once(server,"listening")
  await new Promise(resolve => setImmediate(resolve))
  const headers = {host:"display.example.ts.net","tailscale-user-login":"fixture"}
  const req = {method:"GET",url:"/view.json",headers,socket:{remoteAddress:"127.0.0.1"}}
  const expected = structuredClone(view)
  expected.plan.slots[0].company = "Example"
  expected.plan.slots[1].company = "Second Capital"
  assert.equal(validView(expected),false)
  assert.equal(validView(expected,Date.now(),{allowNames:true}),true)
  for (let i=0;i<2;i++) {
    const res = {writeHead:status => ({end:body => ({status,body})})}
    const result = await server.listeners("request")[0](req,res)
    assert.equal(result.status,200)
    assert.deepEqual(JSON.parse(result.body),expected)
  }
  assert.deepEqual(await snapshot(path),view)
  assert.equal(fetch.mock.callCount(),1)
  const [url,options] = fetch.mock.calls[0].arguments
  assert.equal(url,directory)
  assert.equal(options.redirect,"error")
  assert.ok(options.signal instanceof AbortSignal)
  assert.deepEqual(options.headers,{Accept:"application/json","User-Agent":"Stocker-RC1-display/1.0 ("+contact+")"})
  assert.equal(options.body,undefined)
})

test("failed reads cannot renew labels or publish partial data",async t => {
  let now = 10*day
  t.mock.method(Date,"now",() => now)
  const timer = t.mock.method(globalThis,"setInterval",() => ({unref(){}}))
  let get = response
  t.mock.method(globalThis,"fetch",async () => get())
  const server = new EventEmitter()
  const label = companyLabels(server,contact)
  const read = () => {
    const plan = {slots:[{symbol:"ABC"}]}
    label(plan)
    return plan.slots[0].company
  }
  assert.equal(read(),undefined)
  await server.listeners("listening")[0]()
  assert.equal(read(),"Example")
  const [refresh,ms] = timer.mock.calls[0].arguments
  assert.equal(ms,day)
  now += day
  const changed = body.replace("Example","Changed")
  for (get of [
    () => { throw Error("offline") },
    () => ({...response(changed),status:503}),
    () => ({...response(changed),url:"https://other.example/"}),
    () => response(changed+" ".repeat(2*1024*1024)),
    () => response(changed.replace("exchange","extra")),
    () => response(changed.replace('"OTHER",null','"OTHER",false'))
  ]) {
    await refresh()
    assert.equal(read(),"Example")
  }
  now += 2*day
  assert.equal(read(),undefined)
  get = () => response(changed)
  await refresh()
  assert.equal(read(),"Changed")
  now -= day
  assert.equal(read(),undefined)
  label(null)
})
