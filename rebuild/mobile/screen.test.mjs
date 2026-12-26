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
  assert.ok(read("index.html").includes('src="/forum.svg" width="272" height="112" alt="'+app.short_name+'"'))
  assert.match(read("forum.svg"),/viewBox="0 0 272 112" shape-rendering="crispEdges"/)
})

test("shows 20 ordered slots and the next action, hides invalid or stale views", async t => {
  const nodes = new Map()
  class Element {
    children = []
    setAttribute(key,value) { this[key] = value }
    after(row) { this.next = row; row.isConnected = true }
    remove() { this.isConnected = false }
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
  Object.assign(slots[0],{symbol:"ABC",shares:"8",exit:true,company:"Example"})
  slots[1].entry = "DEF"
  slots[1].company = "New Co"
  slots[2].cooldown = 4
  Object.assign(slots[3],{symbol:"HI",shares:"0.000000001"})
  let time = Date.parse("2026-12-21T14:10:00Z")
  t.mock.method(Date,"now",() => time)
  const view = {version:2, nextOpen:"2026-12-21T14:30:00+00:00", observed:new Date(time).toISOString(), fills:[],
    health:[{name:"Collection",ok:true,detail:"Current"}],
    plan:{close:"2026-12-18",opening:"2026-12-21",target:"0.55",previous:"0.55",slots}}
  const listeners = []
  globalThis.document = {createElement:() => new Element(),getElementById:node,addEventListener(){}}
  globalThis.window = {addEventListener(){}}
  t.mock.method(globalThis,"setInterval",fn => listeners.push(fn))
  t.mock.method(globalThis,"fetch",async () => ({ok:true,json:async () => view}))
  await import("./screen.mjs")
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(node("display").hidden,false)
  const heading = () => node("slots").children[0].head.children[0].children.map(c => c.textContent)
  assert.deepEqual(heading(),["Ticker","","Trade"])
  assert.equal(node("dates").textContent,"Close 2026-12-18 / Plan 2026-12-21")
  assert.equal(node("countdown").textContent,"OPEN IN 00h 20m 00s")
  time += 1000
  listeners[1]()
  assert.equal(node("countdown").textContent,"OPEN IN 00h 19m 59s")
  time = Date.parse("2026-12-21T14:29:59Z")
  view.observed = new Date(time).toISOString()
  await listeners[0]()
  time += 1000
  listeners[1]()
  assert.equal(node("countdown").textContent,"PLAN 2026-12-21")
  view.nextOpen = "2026-12-22T14:30:00+00:00"
  time = Date.parse("2026-12-21T17:00:00Z")
  view.observed = new Date(time).toISOString()
  view.fills = [{day:"2026-12-21",symbol:"ABC",side:"sell",shares:"8",id:"1"}]
  await listeners[0]()
  assert.equal(node("fills").querySelectorAll()[0].children[0].textContent,"2026-12-21")
  assert.equal(node("fills").querySelectorAll()[0].className,"sell")
  assert.equal(node("fills").querySelectorAll()[0].children[2].children[0].textContent,"sell")
  assert.match(node("dates").textContent,/Plan 2026-12-21$/)
  assert.equal(node("countdown").textContent,"PLAN 2026-12-21")
  time = Date.parse("2026-12-21T22:20:00Z")
  view.observed = new Date(time).toISOString()
  Object.assign(view.plan,{close:"2026-12-21",opening:"2026-12-22"})
  await listeners[0]()
  assert.match(node("dates").textContent,/Plan 2026-12-22$/)
  assert.equal(node("countdown").textContent,"OPEN IN 16h 10m 00s")
  delete view.nextOpen
  const rows = () => node("slots").querySelectorAll()
  const row = i => rows()[i].children.map(cell=>cell.textContent)
  assert.equal(rows().length,20)
  assert.equal(rows()[0].className,"close")
  assert.equal(rows()[1].className,"open")
  assert.equal(rows()[0].children[2].children[0].textContent,"CLOSE")
  assert.equal(rows()[1].children[2].children[0].textContent,"OPEN")
  assert.deepEqual(row(0),["ABC","Example","CLOSE"])
  assert.deepEqual(row(1),["DEF","New Co","OPEN"])
  assert.deepEqual(row(2),["----","4 sessions","COOL"])
  assert.deepEqual(row(3),["HI","-","HOLD"])
  for (const intent of ["TRIM","ADD","HOLD"]) {
    slots[3].intent = intent
    await listeners[0]()
    assert.deepEqual(row(3),["HI","-",intent])
  }
  slots[1].intent = "TRIM"
  await listeners[0]()
  assert.equal(node("display").hidden,true)
  delete slots[1].intent
  delete slots[3].intent
  await listeners[0]()
  assert.deepEqual(row(19),["----","Cash","-"])
  assert.match(node("clock").textContent,/^As of /)
  view.fills[0].shares = "36.123456789"
  view.fills[0].side = "BUY"
  await listeners[0]()
  assert.equal(node("fills").querySelectorAll()[0].className,"buy")
  const fill = () => node("fills").querySelectorAll()[0]
  const quantity = () => fill().children[3].children[0]
  assert.equal(quantity().textContent,"≈36.123")
  quantity().onclick()
  assert.equal(fill().next.children[0].textContent,"ABC 36.123456789 shares")
  assert.equal(fill().next.children[0].colSpan,4)
  await listeners[0]()
  assert.equal(quantity()["aria-expanded"],"true")
  quantity().onclick()
  assert.equal(quantity()["aria-expanded"],"false")
  quantity().onclick()
  view.fills[0].shares = "0.000000001"
  await listeners[0]()
  assert.equal(quantity()["aria-expanded"],"false")
  assert.equal(quantity().textContent,"<0.001")
  quantity().onclick()
  assert.equal(fill().next.children[0].textContent,"ABC 0.000000001 shares")
  for (const [target,trade] of [["0","TRIM"],["1","ADD"],["0.55","HOLD"]]) {
    view.plan.target = target
    await listeners[0]()
    const indicators = node("meter").children.filter(n=>n.className==="selected")
    const expected = {"0":"0%","0.55":"55%","1":"100%"}[target]
    assert.deepEqual(indicators.map(n=>n.textContent),[expected])
    assert.equal(node("meter")["aria-label"],"Target exposure "+expected)
    assert.deepEqual([0,2,4].map(i=>node("meter").children[i].textContent),["0%","55%","100%"])
    assert.equal(row(3)[2],trade)
    assert.deepEqual([row(0)[2],row(1)[2],row(2)[2]],["CLOSE","OPEN","COOL"])
  }
  delete view.plan.previous
  await listeners[0]()
  assert.equal(row(3)[2],"-")
  const stamp = Date.now()
  time = stamp - 60000
  listeners[1]()
  assert.ok(node("display").hidden)
  time = stamp
  for (const bad of [
    {observed:view.observed.slice(0,-1)}, {plan:{...view.plan,target:"1.5"}},
    {fills:[{day:"2026-12-18",symbol:"ABC",side:"watch",shares:"1",id:"1"}]},
    {account:null}, {version:1}, {plan:{...view.plan,previous:"0.5"}},
    {plan:{...view.plan,slots:slots.with(2,{...slots[2],company:"Fake"})}},
    {plan:{...view.plan,slots:slots.with(0,{...slots[0],company:"Bad\nName"})}},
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
  assert.equal(node("meter").children.some(c=>c.className==="selected"),false)
  assert.equal(node("dates").textContent,"")
  view.nextOpen = new Date(time+3600000).toISOString()
  await listeners[0]()
  assert.equal(node("countdown").textContent,"OPEN IN 01h 00m 00s")
  for (const next of [view.observed,"not a date",false]) {
    view.nextOpen = next
    await listeners[0]()
    assert.equal(node("display").hidden,true)
  }
  delete view.nextOpen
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
  assert.equal(node("health").children.length,0)
  assert.equal(node("dates").textContent,"")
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
