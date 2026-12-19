import assert from "node:assert/strict"
import test from "node:test"
import {validView} from "../mobile/view.mjs"
import {collect,encode} from "./host_view.mjs"

const args = ["/home/user/release","a".repeat(40),"/home/user/state","/home/user/report.json","disabled"]
const health = ["manager","database","timers","services","close","backup","opening"].map(
  name => ({name,ok:true,detail:"ready"}))
const report = {version:1,observed:new Date(Date.now()-60000).toISOString(),fills:[],plan:null,
                account:{cash:"789.40",equity:"789.40",positions:[]},health:[{name:"Data",ok:true,detail:"✓"}]}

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
    assert.ok(validView(view) && !view.health[0].ok && view.account === null)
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
    assert.deepEqual(view.account,report.account)
    assert.equal(view.observed,report.observed)
    assert.equal(view.health.length,9)
    assert.deepEqual(calls.map(c => c.timeout),[5,90,30,30])
    for (const c of calls.slice(1,3)) {
      assert.deepEqual(c.params.slice(0,11),["--distribution","Ubuntu","--user","stocker-rc1","--cd","/",
        "--exec","/usr/bin/env","-i","PATH=/usr/bin:/bin","/usr/bin/timeout"])
    }
    assert.deepEqual(calls[1].params.slice(-3),["--config",args[3],"--stdout"])
    assert.equal(calls[2].params.includes("--opening"),mode === "opening")
    assert.equal(calls[3].params.at(-1).endsWith("Test-RC1Capacity.ps1"),true)
    assert.match(encode(view),/^[\x20-\x7e]+$/)
    assert.deepEqual(JSON.parse(encode(view)),view)
  }
})

test("missing reports replace financial values, other failures stay visible", async () => {
  const error = new Error("private contents")
  for (const mobile of [error,{...report,observed:"2000-01-01T00:00:00Z"},
      {...report,extra:"private contents"},Buffer.from("{")]) {
    const view = await collect(args,fake({mobile}).run)
    assert.ok(validView(view) && !view.health[0].ok)
    assert.deepEqual([view.account,view.fills,view.plan],[null,null,null])
    assert.ok(!encode(view).includes("private"))
  }
  for (const checks of [error,health.slice(0,-1),[{name:"private contents"}],[]]) {
    const view = await collect(args,fake({health:checks,storage:error}).run)
    assert.ok(validView(view))
    assert.deepEqual(view.account,report.account)
    assert.deepEqual(view.health.map(c => c.ok),[true,false,false])
    assert.ok(!encode(view).includes("private"))
  }
  assert.equal(JSON.parse(encode({...report,health:Array(9000).fill(health[0])})).account,null)
})
