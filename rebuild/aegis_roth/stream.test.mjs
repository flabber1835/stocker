import assert from "node:assert/strict"
import { mkdtempSync, readFileSync, realpathSync, readdirSync, rmdirSync, unlinkSync, writeFileSync } from "node:fs"
import { join } from "node:path"
import { tmpdir } from "node:os"
import { pathToFileURL } from "node:url"
import test from "node:test"
import { validPortrait } from "../aegis_corona/portrait.mjs"
import { sessionUntil } from "../aegis_corona/bells.mjs"
import { capacity, chunks, encode, hash, limit } from "./pipe.mjs"
import { monitor, observation, parseRun } from "./service.mjs"
import { maximumArchive, readObjects } from "./store.mjs"

function scratch(t) {
  const folder = realpathSync.native(mkdtempSync(join(tmpdir(), "roth-stream-")))
  t.after(() => {
    for (const leaf of readdirSync(folder)) unlinkSync(join(folder, leaf))
    rmdirSync(folder)
  })
  return folder
}

test("the streaming worker binds actual bytes, short writes, response size, deadline and exit status", async t => {
  const folder = scratch(t)
  const body = Buffer.alloc(1024 * 1024 + 7, 55)
  const sha = hash(body)
  const item = { name: sha + ".aegis", sha, size: body.length }
  const path = join(folder, item.name)
  writeFileSync(path, body)
  const small = new Map([[item.name, body]])
  const shared = { size: 1, archive: { folder, items: [item] } }
  const header = { pins: { close: "2026-12-30" } }
  const normal = encode(header, small)
  const input = encode(header, shared)
  const archive = []
  for await (const part of chunks(input.data)) archive.push(part)
  assert.deepEqual(Buffer.concat(archive), normal)
  // Test a real child in the worker. Substitute only the local JS executable
  // in this temporary fixture. No WSL registration or connection needed.
  const source = readFileSync(new URL("./pipe.mjs", import.meta.url), "utf8")
  const copy = join(folder, "fixture.mjs")
  const fixture = source.replace(/^const wsl = .*$/m, "const wsl = process.execPath")
  assert.notEqual(source, fixture)
  writeFileSync(copy, fixture)
  const { execute } = await import(pathToFileURL(copy))
  const echo = "const d=require('node:crypto').createHash('sha256');process.stdin.on('data',b=>d.update(b));"
  const run = (reply, max = 64, time = 10000) => execute(["-e", echo + "process.stdin.on('end',()=>{" +
    reply + "})"], input, max, time)
  const ok = "process.stdout.write(d.digest('hex'))"
  assert.equal(run(ok).toString(), hash(normal))
  assert.throws(() => run(ok, 63))
  assert.throws(() => run("process.exitCode=2;" + ok))
  assert.throws(() => run("setTimeout(()=>{},5000)", 64, 100))
  body[0] ^= 1
  writeFileSync(path, body)
  assert.throws(() => run(ok))
  writeFileSync(path, "short")
  assert.throws(() => encode(header, shared))
  input.fill(0)
  assert.ok(input.data[1].every(n => n === 0))
})

test("cumulative size is counted without buffering history", () => {
  const items = Array.from({length: 6}, (_, i) => ({ name: String(i).repeat(64) + ".aegis", size: 90 << 20 }))
  const result = readObjects("virtual", { objects: items })
  assert.equal(result.size, 6)
  assert.equal(result.archive.items, items)
  assert.ok(6 * items[0].size > limit && maximumArchive > 6 * items[0].size && maximumArchive < capacity)
})

test("heartbeat is separate from success of the reader, identity, model and capacity", t => {
  const folder = scratch(t)
  const put = (leaf, obj) => writeFileSync(join(folder, leaf + ".json"), JSON.stringify(obj))
  const now = Date.parse("2026-12-30T23:00:00Z")
  const selected = { shared_sha256: "a".repeat(64), close: "2026-12-30", lineage: "b".repeat(64) }
  const fields = { ...selected, version: 1, boot: now }
  const row = { objects: [], source: "seed", result: { ...selected, voters: 60, deadline: now + 86400000, target: 0.5 } }
  const receipt = { ...selected, held: true, trading: false, source: "seed", verified: new Date(now - 60_000).toISOString() }
  const fresh = when => monitor(folder, row, observation(row, now, now + when), receipt,
    { enrolled: false, incident: false })
  assert.equal(fresh(0).blocked, false)
  assert.equal(fresh(1200100).blocked, false)
  unlinkSync(join(folder, "monitor.json"))
  const health = (ms, enrolled = true, incident = false) =>
    monitor(folder, row, observation(row, now, now + ms), receipt, { enrolled, incident, validPortrait, sessionUntil })
  assert.equal(health(0).blocked, false)
  assert.equal(health(1200000).blocked, true)
  put("portrait", { ...fields, deadline: row.result.deadline, target: 0.5, slots: Array(20).fill(null),
    days: [{date: selected.close}] })
  assert.equal(health(1200001).blocked, true)
  const session = { ...fields, held: true, bound: false, trading: false, source: "seed", checked: now + 1200002 }
  put("session", { ...session, issue: "baseline" })
  assert.equal(health(1200002).blocked, true)
  put("portrait", { ...fields, deadline: row.result.deadline, target: 0.5,
    slots: Array.from({length:20}, () => ({ action: "-", cooldown: 0, symbol: null })),
    days: Array.from({length:16}, (_, i) => ({ date: "2026-12-" + (15+i), first: i, affected: 0,
      scores: Array(60).fill(1) })) })
  assert.equal(health(1200002).blocked, false)
  assert.equal(health(1200002).reader, "unavailable")
  put("session", { ...session, value: { kind: "close", cents: 200 } })
  assert.equal(health(1200002).reader, "waiting")
  const value = { date: selected.close, timestamp: Date.parse(selected.close + "T21:00:00Z"), kind: "close", cents: 200 }
  put("session", { ...session, value })
  assert.equal(health(1200002).reader, "available")
  assert.equal(health(1200003, true, true).blocked, true)
  assert.equal(health(1200004, false).blocked, true)
  assert.equal(health(1200005).blocked, false)
  row.objects = [{ size: Math.ceil(maximumArchive * 0.7) }]
  assert.equal(health(1200006).blocked, true)
  row.objects = []
  put("session", { ...session, checked: now + 2500000, issue: "transport" })
  assert.equal(health(2500000).blocked, true)
  put("session", { ...session, checked: now + 3800000, value })
  put("portrait", null)
  assert.equal(health(3800000).blocked, true)
})

test("only bounded work actions accept a positive host budget", () => {
  for (const bad of ["", "0", "-1", "1.0", "3000001", "3e3", " 7"])
    assert.throws(() => parseRun(["Market", bad]))
  assert.throws(() => parseRun(["Observe", "1", "10"]))
  assert.deepEqual(parseRun(["Market", "3000000"]), ["Market", undefined])
  for (const job of ["Backup", "Restore", "Inspect"])
    assert.deepEqual(parseRun([job, "slot", "150000"]), [job, "slot"])
})
