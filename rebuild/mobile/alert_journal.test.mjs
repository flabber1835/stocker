import test from "node:test"
import assert from "node:assert/strict"
import {mkdtempSync,rmdirSync,unlinkSync} from "node:fs"
import {tmpdir} from "node:os"
import {join} from "node:path"
import {openAlerts} from "./alert_journal.mjs"
import {validView} from "./view.mjs"

function journal(t) {
  const folder = mkdtempSync(join(tmpdir(),"rc1-alerts-"))
  const path = join(folder,"test.db")
  let alerts = openAlerts(path)
  t.after(() => {
    alerts.close()
    unlinkSync(path)
    rmdirSync(folder)
  })
  return {alerts,path,restart:() => {
    alerts.close()
    alerts = openAlerts(path)
    return alerts
  }}
}

const first = {endpoint:"device-one"}
const second = {endpoint:"device-two"}
const view = (minute,ids=[],other={}) => ({
  version:2,observed:new Date(Date.UTC(2026,11,18,12,minute)).toISOString(),
  plan:{close:"2026-12-17",opening:"2026-12-18",changes:[],holdings:[],target:"1"},
  fills:ids.map(id => ({id,day:"2026-12-18",symbol:"TEST",shares:"1",side:"buy"})),
  health:[{name:"test",ok:true,detail:"private"}],...other
})

test("a healthy view is silent and each missing input starts a new incident",async t => {
  const {alerts:a} = journal(t)
  a.subscribe(first)
  const sent = []
  const send = async (_,notice) => { sent.push(notice.kind); return 201 }
  a.observe(view(0))
  assert.equal((await a.deliver(send)).sent,0)
  for (const [i,field] of ["plan","fills"].entries()) {
    a.observe(view(2*i+1,[],{[field]:null}))
    await a.deliver(send)
    a.observe(view(2*i+2))
    await a.deliver(send)
  }
  assert.deepEqual(sent,["problem","resolved","problem","resolved"])
})

test("one incident and recovery across missing fields, stale views and restarts",async t => {
  const j = journal(t)
  let a = j.alerts
  const sent = []
  const deliver = () => a.deliver(async (sub,notice) => { sent.push(notice); return 201 })
  a.subscribe(first)
  a.observe(view(0))
  a.observe(view(1,[],{health:[{name:"test",ok:false,detail:"private"}]}))
  await deliver()
  a = j.restart()
  a.observe(null)
  a.observe(view(1))
  for (const [i,field] of ["plan","fills"].entries()) {
    a.observe(view(i+2,[],{[field]:null}))
    await deliver()
  }
  a.observe(view(5))
  await deliver()
  a.observe(view(2,[],{plan:null}))
  await deliver()
  assert.deepEqual(sent,[{kind:"problem",tag:"stocker-health"},{kind:"resolved",tag:"stocker-health"}])
})

test("a proven opening preserves incidents and the fill baseline until verification or loss",async t => {
  let time = Date.parse("2026-12-18T14:32:00Z")
  t.mock.method(Date,"now",() => time)
  const {alerts:a} = journal(t)
  const sent = []
  a.subscribe(first)
  const poll = async v => {
    a.observe(v)
    await a.deliver(async (_,notice) => { sent.push(notice.kind); return 201 })
  }
  const active = () => view(0,[],{observed:new Date(time).toISOString(),fills:null,
    health:[{name:"Alpaca fills",ok:true,detail:"Opening in progress",
             activeUntil:new Date(time+360000).toISOString()}]})
  await poll(view(0))
  await poll(active())
  time += 60000
  await poll({...view(0,["new"]),observed:new Date(time).toISOString()})
  assert.deepEqual(sent,["fill"])
  time += 60000
  await poll(active())
  await poll({...active(),health:[{name:"Alpaca fills",ok:false,detail:"Unavailable"}]})
  time += 60000
  await poll(active())
  assert.deepEqual(sent,["fill","problem"])
  await poll({...view(0,["new"]),observed:new Date(time).toISOString()})
  time += 60000
  const failed = active()
  failed.health.push({name:"Disk",ok:false,detail:"Check storage"})
  await poll(failed)
  assert.deepEqual(sent,["fill","problem","resolved","problem"])
})

test("a progress report expires early, respects New York time and cannot accompany actual fills",() => {
  for (const [day,hour] of [["2026-12-18","14"],["2026-06-18","13"]]) {
    const stamp = minute => day+"T"+hour+":"+minute+":00+00:00"
    const now = Date.parse(stamp(39))
    const plan = {opening:day,close:"2026-06-17",target:"1",slots:Array.from({length:20},(_,i)=>({
      number:i+1,symbol:null,shares:null,exit:false,entry:null,cooldown:0}))}
    const check = {name:"Alpaca fills",ok:true,detail:"Opening in progress",activeUntil:stamp(45)}
    const v = view(0,[],{observed:stamp(39),plan,fills:null,health:[check]})
    assert.ok(validView(v,now+359999))
    assert.ok(!validView(v,now+360000))
    assert.ok(!validView({...v,fills:[]},now))
    assert.ok(!validView({...v,observed:stamp(38)},now))
    assert.ok(!validView({...v,observed:stamp(44),health:[{...check,activeUntil:stamp(46)}]},now+300000))
    assert.ok(!validView({...v,health:[check,check]},now))
    assert.ok(!validView({...v,health:[{...check,ok:false}]},now))
  }
})

test("initial fill history is silent per device and fresh IDs coalesce",async t => {
  const j = journal(t)
  let a = j.alerts
  const sent = []
  const deliver = () => a.deliver(async ({endpoint},notice) => {
    if (notice.kind === "fill") sent.push([endpoint,notice])
    return 200
  })
  a.subscribe(first)
  a.observe(view(0,[],{fills:null}))
  a.observe(view(1,["old"]))
  await deliver()
  a.subscribe(first)
  a.subscribe(second)
  a.observe(view(2,["old","new","new","another"]))
  await deliver()
  a = j.restart()
  a.observe(view(3))
  a.observe(view(4,["new","old"]))
  await deliver()
  a.observe(view(5,["fresh"]))
  await deliver()
  const fill = {kind:"fill",tag:"stocker-fill"}
  assert.deepEqual(sent,[["device-one",fill],["device-one",fill],["device-two",fill]])
})

test("persist retry limits and backoff after failures",async t => {
  let now = Date.now()
  t.mock.method(Date,"now",() => now)
  const j = journal(t)
  const a = j.alerts
  a.subscribe(first)
  a.observe(null)
  const reject = async () => { throw Object.assign(Error("synthetic outage"),{statusCode:200}) }
  assert.equal((await a.deliver(reject)).failed,1)
  const b = j.restart()
  assert.equal((await b.deliver(reject)).failed,0)
  now += 60000
  assert.equal((await b.deliver(async () => 503)).failed,1)
  now += 300000
  assert.equal((await b.deliver(reject)).failed,1)
  now += 300000
  const c = j.restart()
  c.observe(null)
  assert.equal((await c.deliver(reject)).failed,0)
  assert.equal(c.has(first.endpoint),true)
  assert.equal(c.unconfirmed(first.endpoint),true)
  c.subscribe(first)
  c.subscribe(second)
  c.observe(view(0,[],{plan:null}))
  assert.equal((await c.deliver(async sub => sub.endpoint === second.endpoint ? 201 : 503)).sent,1)
  assert.equal(c.unconfirmed(second.endpoint),false)
  c.observe(view(1,["fresh"],{plan:null}))
  assert.equal((await c.deliver(async () => 201)).sent,2)
  assert.equal(c.unconfirmed(first.endpoint),true)
  c.observe(view(2))
  assert.equal(c.unconfirmed(first.endpoint),true)
  assert.equal((await c.deliver(async () => 201)).sent,2)
  assert.equal(c.unconfirmed(first.endpoint),false)
})

test("an interrupted final claim survives restart until acceptance or opt out",async t => {
  let now = Date.now()
  t.mock.method(Date,"now",() => now)
  const j = journal(t)
  const a = j.alerts
  a.subscribe(first)
  a.observe(null)
  for (const delay of [60000,300000]) {
    await a.deliver(async () => 503)
    now += delay
  }
  assert.equal(a.unconfirmed(first.endpoint),false)
  const {promise,resolve} = Promise.withResolvers()
  const interrupted = a.deliver(() => promise)
  const b = j.restart()
  resolve(201)
  await assert.rejects(interrupted)
  assert.equal(b.unconfirmed(first.endpoint),true)
  b.unsubscribe(first.endpoint)
  b.subscribe(first)
  assert.equal(b.unconfirmed(first.endpoint),false)
})

test("a lost acknowledgment cannot trigger an immediate resend on restart",async t => {
  let now = Date.now()
  t.mock.method(Date,"now",() => now)
  const j = journal(t)
  j.alerts.subscribe(first)
  j.alerts.observe(null)
  const {promise,resolve} = Promise.withResolvers()
  const interrupted = j.alerts.deliver(() => promise)
  const b = j.restart()
  resolve(201)
  await assert.rejects(interrupted)
  assert.equal((await b.deliver(async () => 201)).sent,0)
  now += 60000
  assert.equal((await b.deliver(async () => 201)).sent,1)
  assert.equal((await b.deliver(async () => 201)).sent,0)
})

test("concurrent claims, expired devices and replacements",async t => {
  const {alerts:a,path} = journal(t)
  const b = openAlerts(path)
  try {
    a.subscribe(first)
    a.subscribe(second)
    a.observe(null)
    const sent = []
    const send = async sub => {
      sent.push(sub.endpoint)
      if (sub.endpoint === first.endpoint) {
        b.unsubscribe(first.endpoint)
        b.subscribe(first)
        return 410
      }
      throw {statusCode:404}
    }
    await Promise.all([a.deliver(send),b.deliver(send)])
    assert.deepEqual(sent.sort(),[first.endpoint,second.endpoint])
    assert.equal(a.has(first.endpoint),true)
    assert.equal(a.has(second.endpoint),false)
    a.observe(null)
    assert.equal((await a.deliver(async () => 410)).expired,1)
    assert.equal(a.has(first.endpoint),false)
  } finally {
    b.close()
  }
})

test("device and history limits never evict a current registration or replay retired days",async t => {
  assert.throws(() => openAlerts("relative.db"))
  const {alerts:a} = journal(t)
  assert.throws(() => a.subscribe({...first,extra:"x".repeat(8192)}))
  for (let i=0;i<32;i++) a.subscribe({endpoint:"device-"+i})
  assert.throws(() => a.subscribe(second))
  assert.equal(a.has("device-0"),true)
  a.observe(view(0))
  for (let i=1;i<=11;i++) {
    const data = view(i,["fill-"+i])
    data.fills[0].day = "2026-12-"+String(i).padStart(2,"0")
    a.observe(data)
  }
  assert.equal((await a.deliver(async () => 200)).sent,32)
  const old = view(12,["fill-1"])
  old.fills[0].day = "2026-12-01"
  a.observe(old)
  assert.equal((await a.deliver(async () => 200)).sent,0)
  assert.throws(() => a.observe(view(13,Array(2049).fill("too many"))))
  a.observe(view(13,["last"]))
  assert.equal((await a.deliver(async () => 200)).sent,32)
})
