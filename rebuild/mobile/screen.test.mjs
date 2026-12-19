import assert from "node:assert/strict"
import test from "node:test"
import {readFileSync} from "node:fs"

test("the installed app and its page share a name and show the PAPER mode", () => {
  const read = name => readFileSync(new URL(name,import.meta.url),"utf8")
  const app = JSON.parse(read("app.webmanifest"))
  assert.equal(app.short_name,"Caesar’s Palace")
  assert.equal(app.name,app.short_name+" · PAPER")
  assert.ok(read("index.html").includes("<title>"+app.name+"</title>"))
  assert.ok(read("index.html").includes("<b>"+app.short_name+"</b>"))
})

test("separates cash, model, journal and missing observations", async t => {
  const nodes = new Map()
  class Element {
    children = []
    append(...c) { this.children.push(...c) }
    replaceChildren(...c) { this.children = c }
    createTHead() { return new Element() }
    createTBody() { return new Element() }
    insertRow() { return new Element() }
  }
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, new Element())
    return nodes.get(id)
  }
  const view = {version:1, observed:new Date().toISOString(), fills:[],
    health:[{name:"Collection",ok:true,detail:"Current"}],
    account:{cash:"500.10",equity:"874.20",positions:[]},
    plan:{close:"2026-12-18",opening:"2026-12-21",target:"0.55",holdings:["ABC"],changes:[]}}
  const listeners = []
  globalThis.document = {createElement:() => new Element(),getElementById:node,addEventListener(){}}
  globalThis.window = {addEventListener(){}}
  t.mock.method(globalThis,"setInterval",fn => listeners.push(fn))
  t.mock.method(globalThis,"fetch",async () => ({ok:true,json:async () => view}))
  await import("./screen.mjs")
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(node("display").hidden,false)
  assert.deepEqual(node("metrics").children.map(n => n.children[1].textContent),
    ["$874.20","$500.10","55%",0])
  const stamp = Date.now()
  let time = stamp - 60000
  t.mock.method(Date,"now",() => time)
  listeners[1]()
  assert.ok(node("display").hidden)
  time = stamp
  for (const bad of [
    {observed:view.observed.slice(0,-1)}, {plan:{...view.plan,target:"1.5"}},
    {fills:[{day:"2026-12-18",symbol:"ABC",side:"watch",shares:"1",id:"1"}]},
    {account:{...view.account,positions:[{value:"50",symbol:"ABC",shares:"-1"}]}},
    {health:[{ok:true}]}, {health:[]}
  ]) {
    const before = {...view}
    Object.assign(view,bad)
    await node("refresh").onclick()
    assert.equal(node("display").hidden,true)
    Object.assign(view,before)
  }
  view.account = null
  await node("refresh").onclick()
  assert.equal(node("metrics").children[0].children[1].textContent,"—")
  assert.match(node("status").textContent,/Review needed/)
  time = stamp + 901000
  listeners[1]()
  assert.ok(node("display").hidden)
  await node("refresh").onclick()
  assert.ok(node("display").hidden)
})
