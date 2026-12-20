import assert from "node:assert/strict"
import test from "node:test"
import {readFileSync} from "node:fs"

test("the book precedes the journal without a broker panel or refresh control", () => {
  const read = name => readFileSync(new URL(name,import.meta.url),"utf8")
  const app = JSON.parse(read("app.webmanifest"))
  assert.equal(app.short_name,"Caesar’s Palace")
  assert.equal(app.name,app.short_name)
  assert.doesNotMatch(read("index.html"),/refresh|64 \/ PAPER|Paper holdings/i)
  assert.doesNotMatch(read("index.html"),/Alpaca|Equity|Account/)
  assert.match(read("index.html"),/Wealth Core[\s\S]+Trading journal/)
  assert.ok(read("index.html").includes("<title>"+app.name+"</title>"))
  assert.ok(read("index.html").includes("<b>"+app.short_name+"</b>"))
})

test("shows 20 ordered slots and the next action, hides invalid or stale views", async t => {
  const nodes = new Map()
  class Element {
    children = []
    append(...c) { this.children.push(...c) }
    replaceChildren(...c) { this.children = c }
    createTHead() { return this.head = new Element() }
    createTBody() { return this.body = new Element() }
    insertRow() { const r = new Element(); this.append(r); return r }
    querySelectorAll() { return this.children[0].body.children }
  }
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, new Element())
    return nodes.get(id)
  }
  const slots = Array.from({length:20},(_,i)=>({number:i+1,symbol:null,shares:null,
    entry:null,exit:false,cooldown:0}))
  Object.assign(slots[0],{symbol:"ABC",shares:"8",exit:true})
  slots[1].entry = "DEF"
  slots[2].cooldown = 4
  let time = Date.parse("2026-12-21T14:10:00Z")
  t.mock.method(Date,"now",() => time)
  const view = {version:2, observed:new Date(time).toISOString(), fills:[],
    health:[{name:"Collection",ok:true,detail:"Current"}],
    plan:{close:"2026-12-18",opening:"2026-12-21",target:"0.55",slots}}
  const listeners = []
  globalThis.document = {createElement:() => new Element(),getElementById:node,addEventListener(){}}
  globalThis.window = {addEventListener(){}}
  t.mock.method(globalThis,"setInterval",fn => listeners.push(fn))
  t.mock.method(globalThis,"fetch",async () => ({ok:true,json:async () => view}))
  await import("./screen.mjs")
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(node("display").hidden,false)
  const heading = () => node("slots").children[0].head.children[0].children[3].textContent
  assert.equal(heading(),"Dec 21")
  time = Date.parse("2026-12-21T17:00:00Z")
  view.observed = new Date(time).toISOString()
  view.fills = [{day:"2026-12-21",symbol:"ABC",side:"sell",shares:"8",id:"1"}]
  await listeners[0]()
  assert.equal(node("fills").querySelectorAll()[0].children[0].textContent,"2026-12-21")
  assert.equal(heading(),"Dec 21")
  time = Date.parse("2026-12-21T22:20:00Z")
  view.observed = new Date(time).toISOString()
  Object.assign(view.plan,{close:"2026-12-21",opening:"2026-12-22"})
  await listeners[0]()
  assert.equal(heading(),"Dec 22")
  const rows = node("slots").querySelectorAll()
  const row = i => rows[i].children.map(cell=>cell.textContent)
  assert.equal(rows.length,20)
  assert.deepEqual(row(0),["01","ABC","8","Exit"])
  assert.deepEqual(row(1),["02","Cash","—","Enter DEF"])
  assert.deepEqual(row(2),["03","Cooldown","—","4 sessions"])
  assert.equal(row(19)[0],"20")
  assert.equal(node("allocation").textContent,"Target 55%")
  assert.match(node("clock").textContent,/^As of /)
  slots[0].shares = "36.123456789"
  slots[3].shares = "0.000000001"
  slots[3].symbol = "HI"
  await listeners[0]()
  const quantity = i => node("slots").querySelectorAll()[i].children[2].children[0]
  assert.equal(quantity(0).children[0].textContent,"≈36.123")
  assert.equal(quantity(0).children[1].textContent,"36.123456789")
  assert.equal(quantity(3).children[0].textContent,"<0.001")
  quantity(0).open = true
  await listeners[0]()
  assert.ok(quantity(0).open)
  slots[0].shares = "36.234567891"
  await listeners[0]()
  assert.ok(!quantity(0).open)
  assert.equal(quantity(0).children[1].textContent,"36.234567891")
  for (const [target,ticks] of [["0",0],["1",20],["0.55",11]]) {
    view.plan.target = target
    await listeners[0]()
    assert.equal(node("meter").children.length,20)
    assert.equal(node("meter").children.filter(n => n.className === "on").length,ticks)
  }
  const stamp = Date.now()
  time = stamp - 60000
  listeners[1]()
  assert.ok(node("display").hidden)
  time = stamp
  for (const bad of [
    {observed:view.observed.slice(0,-1)}, {plan:{...view.plan,target:"1.5"}},
    {fills:[{day:"2026-12-18",symbol:"ABC",side:"watch",shares:"1",id:"1"}]},
    {account:null}, {version:1},
    ...[slots.slice(1),slots.toReversed(),slots.with(1,slots[0]),
      slots.with(2,{...slots[2],cooldown:22}),slots.with(0,{...slots[0],shares:"-1"}),
      slots.with(0,{...slots[0],entry:"DEF"})].map(items=>({plan:{...view.plan,slots:items}})),
    {health:[{ok:true}]}, {health:[]}
  ]) {
    const before = {...view}
    Object.assign(view,bad)
    await listeners[0]()
    assert.equal(node("display").hidden,true)
    delete view.account
    Object.assign(view,before)
  }
  view.plan = null
  await listeners[0]()
  assert.equal(node("slots").children[0].textContent,"Plan unavailable")
  assert.match(node("status").textContent,/Plan unavailable/)
  // A healthy but older report cannot clear a newer warning, even on a second poll.
  view.plan = {close:"2026-12-18",opening:"2026-12-21",target:"1",slots}
  view.observed = new Date(stamp-300000).toISOString()
  for (let i=0;i<2;i++) {
    await listeners[0]()
    assert.equal(node("display").hidden,true)
    assert.match(node("status").textContent,/Older report/)
  }
  view.observed = new Date(stamp+1).toISOString()
  await listeners[0]()
  assert.equal(node("display").hidden,false)
  assert.equal(node("status").textContent,"")
  time = stamp + 901000
  listeners[1]()
  assert.ok(node("display").hidden)
  await listeners[0]()
  assert.ok(node("display").hidden)
  const year = new Date(stamp).getUTCFullYear()+1
  Object.assign(view.plan,{close:year+"-01-07",opening:year+"-01-08"})
  view.observed = year+"-01-08T14:42:00Z"
  time = Date.parse(view.observed)
  view.fills = null
  view.health = [{name:"Alpaca fills",ok:true,detail:"Opening in progress",activeUntil:year+"-01-08T14:45:00Z"}]
  await listeners[0]()
  assert.equal(node("status").textContent,"Opening in progress")
  assert.equal(node("fills").children[0].textContent,"Opening in progress")
  time += 180000
  listeners[1]()
  assert.ok(node("display").hidden)
})
