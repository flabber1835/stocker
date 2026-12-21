import assert from "node:assert/strict"
import test from "node:test"
import {validView} from "../mobile/view.mjs"
import {collect,encode} from "./host_view.mjs"

const args = ["/home/user/release","a".repeat(40),"/home/user/state","/home/user/report.json","disabled"]
const health = ["manager","database","timers","services","close","backup","opening","issuers"].map(
  name => ({name,ok:true,detail:"ready"}))
const slots = Array.from({length:20},(_,i) => ({
  number:i+1,symbol:i === 0 ? "ABC" : null,shares:i === 0 ? "7.5" : null,exit:false,
  entry:i === 1 ? "XYZ" : null,cooldown:i === 2 ? 3 : 0
}))
const report = {version:2,observed:new Date(Date.now()-60000).toISOString(),fills:[],
                plan:{close:"2026-12-18",opening:"2026-12-21",target:"0.55",slots},
                health:[{name:"Wealth Core",ok:true,detail:"✓"}]}

function fake(changes={}) {
  const calls = []
  const results = {list:Buffer.from("Other\r\nUbuntu\r\n","utf16le"),health,mobile:report,storage:"",...changes}
  const run = async (file,params,timeout) => {
    const name = params[0] === "--list" ? "list" : params.includes("--stdout") ? "mobile" :
      file.endsWith("wsl.exe") ? "health" : "storage"
    calls.push({name,params,timeout})
    const result = results[name]
    if (result instanceof Error) throw result
    return Buffer.isBuffer(result) ? result : Buffer.from(JSON.stringify(result))
  }
  return {calls,run}
}

test("stopped or unknown distributions never receive commands", async () => {
  for (const list of [Buffer.from("Ubuntu-Test\n"),Buffer.alloc(0),new Error("sensitive")]) {
    const {run,calls} = fake({list})
    const view = await collect(args,run)
    assert.ok(validView(view) && !view.health[0].ok && !Object.hasOwn(view,"account"))
    assert.deepEqual(calls.map(c => c.name),["list"])
  }
  const {run,calls} = fake()
  await collect(["/home/../other",...args.slice(1)],run)
  assert.equal(calls.length,0)
})

test("bounded projections retain observation time and expect disabled opening", async () => {
  for (const mode of ["disabled","opening"]) {
    const {run,calls} = fake({list:Buffer.from("Ubuntu\n")})
    const view = await collect([...args.slice(0,-1),mode],run)
    assert.ok(validView(view))
    assert.deepEqual(view.plan,report.plan)
    assert.ok(!Object.hasOwn(view,"account"))
    assert.equal(view.observed,report.observed)
    assert.equal(view.health.length,10)
    assert.deepEqual(calls.map(c => c.timeout),[5,90,30,30])
    for (const c of calls.slice(1,3)) {
      assert.deepEqual(c.params.slice(0,11),["--distribution","Ubuntu","--user","stocker-rc1","--cd","/",
        "--exec","/usr/bin/env","-i","PATH=/usr/bin:/bin","/usr/bin/timeout"])
    }
    assert.deepEqual(calls[1].params.slice(-5),["--config",args[3],"--state",args[2],"--stdout"])
    assert.equal(calls[2].params.includes("--opening"),mode === "opening")
    assert.equal(calls[3].params.at(-1).endsWith("Test-RC1Capacity.ps1"),true)
    assert.match(encode(view),/^[\x20-\x7e]+$/)
    assert.deepEqual(JSON.parse(encode(view)),view)
  }
})

test("isolated display publisher keeps the installed runtime and health probe", async () => {
  const publisher = "/home/user/display-abc"
  const mobile = {...report,nextOpen:new Date(Date.now()+3600000).toISOString(),
                  plan:{...report.plan,previous:"1"}}
  const {run,calls} = fake({mobile})
  const view = await collect([...args,publisher],run)
  assert.equal(view.nextOpen,mobile.nextOpen)
  assert.deepEqual(view.plan,mobile.plan)
  assert.equal(calls[1].params.at(-6),publisher+"/rebuild/deploy/mobile.py")
  assert.equal(calls[1].params.at(-8),args[0]+"/.venv/bin/python")
  assert.deepEqual(calls[2].params.slice(-3),[args[0]+"/rebuild/deploy/health_probe.py",args[1],args[2]])
  for (const invalid of ["relative","/root/../user","/root bad","/home/user\n"]) {
    const bad = fake()
    assert.equal((await collect([...args,invalid],bad.run)).plan,null)
    assert.equal(bad.calls.length,0)
  }
})

test("issuer maintenance reaches mobile health independently of the close", async () => {
  const warning = {name:"issuers",ok:false,detail:"Check issuer data"}
  const view = await collect(args,fake({health:[...health.slice(0,-1),warning]}).run)
  assert.deepEqual(view.health.filter(c=>!c.ok),[warning])
  assert.deepEqual(view.plan,report.plan)
})

test("journal state mismatch cannot display another installation's health",async () => {
  const mobile = Object.assign(new Error("private path"),{code:78})
  const view = await collect(args,fake({mobile}).run)
  assert.ok(validView(view) && view.plan === null && view.fills === null)
  assert.deepEqual(view.health,[{name:"Dell",ok:false,detail:"Journal configuration mismatch"}])
})

test("missing reports replace stale plans, other failures stay visible", async () => {
  const error = new Error("private contents")
  for (const mobile of [error,{...report,observed:"2000-01-01T00:00:00Z"},
      {...report,extra:"private contents"},{...report,account:null},{...report,account:"private contents"},
      {...report,version:1,plan:null,account:null},{...report,plan:{...report.plan,slots:slots.slice(1)}},
      {...report,plan:{...report.plan,slots:[...slots].reverse()}},Buffer.from("{")]) {
    const view = await collect(args,fake({mobile}).run)
    assert.ok(validView(view) && !view.health[0].ok)
    assert.deepEqual([view.version,view.fills,view.plan],[2,null,null])
    assert.ok(!Object.hasOwn(view,"account"))
    assert.ok(!encode(view).includes("private"))
  }
  for (const checks of [error,health.slice(0,-1),[{name:"private contents"}],[]]) {
    const view = await collect(args,fake({health:checks,storage:error}).run)
    assert.ok(validView(view))
    assert.deepEqual(view.plan,report.plan)
    assert.deepEqual(view.health.map(c => c.ok),[true,false,false])
    assert.ok(!encode(view).includes("private"))
  }
  for (const input of [{...report,health:Array(9000).fill(health[0])},{...report,account:null}]) {
    const safe = JSON.parse(encode(input))
    assert.ok(validView(safe) && safe.plan === null && !Object.hasOwn(safe,"account"))
  }
})
