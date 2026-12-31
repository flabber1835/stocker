import assert from "node:assert/strict"
import { createHash } from "node:crypto"
import { test } from "node:test"
import { inspect as operations } from "../aegis_ops/ops.mjs"
import { command, exitCode, inspect } from "./timing.mjs"

const bytes = x => Buffer.from(JSON.stringify(x))
const hash = x => createHash("sha256").update(bytes(x)).digest("hex")
const now = Date.parse("2026-12-31T17:12:00Z")
const cutoff = Date.parse("2026-12-31T20:58:00Z")
const held = { version: 1, held: true, trading: false, bound: false }

function seal(io) {
  const { model, drill } = io.cache
  const key = hash(["prior-close-v1", io.request.boot, io.row])
  io.cache = { key, model, drill, seal: hash([key, model, drill]) }
}

function fixture() {
  const request = { mode: "timing", boot: now - 7200000, support: "f".repeat(40),
    expected: "OnlyDummy123", provider: { key: "SyntheticOnly", secret: "Private-Test-Only" } }
  const pins = { close: "2026-12-30", next: "2026-12-31", deadline: Date.parse("2026-12-31T21:45:00Z"),
    lineage: "a".repeat(64), shared_sha256: "b".repeat(64) }
  const row = { source: "seed", previous: null, result: { ...pins, status: "verified",
    recovery_hold: true, trading_enabled: false, target: 0.55, voters: 60, books: 63 }, objects: [] }
  const assets = Array.from({ length: 20 }, (_, i) => ({
    id: "00000001-aaaa-4000-8000-" + String(i).padStart(12, "0"), symbol: i === 19 ? "BIL" : "X" + i
  }))
  const marks = assets.map(a => ({ asset_id: a.id, symbol: a.symbol, session: pins.close, raw_close: "98.01" }))
  const model = { assets, basis: "prior-close-v1", ...pins, receipt: "e".repeat(64), marks }
  const drill = { ...held, checked: now - 60000, issue: "none", scenarios: 25 }
  const io = { request, row, cache: { model, drill }, time: now,
    result: { calls: 13, assets: 20, rows1: 12345, rows2: 12345, setup_ms: 312, first_ms: 800, second_ms: 900,
      clock_ms: 200, read_ms: 1900, total_ms: 2212, passed: true },
    read: () => io.row, cached: () => io.cache, clock: () => io.time,
    transfer(input) {
      assert.equal(io.input, undefined)
      io.input = input
      io.beforeReply?.(input)
      io.time += 3000
      return io.raw ?? bytes(io.result)
    }
  }
  seal(io)
  return io
}

function blocked(io, code = 64) {
  assert.throws(() => inspect(io.request, io), error => exitCode(error) === code)
  if (io.input) assert.ok(io.input.every(x => x === 0))
}

test("only the verified session boot and the four timing modules are used, with no private command arguments", () => {
  const args = command()
  assert.equal(args.at(-1), "session")
  assert.ok(!args.includes("--net") && args.join(" ").length < 30000)
  assert.equal(args[args.indexOf("/usr/bin/timeout") + 3], "63s")
  assert.match(args.at(-2), /sys\.flags\.isolated/)
  assert.match(args.at(-2), /from aegis_ira\.timing import measure/)
  const io = fixture()
  for (const value of [io.request.expected, ...Object.values(io.request.provider)]) {
    assert.ok(!args.join(" ").includes(value))
  }
  io.beforeReply = input => {
    let pos = 0
    function sized(n) {
      const length = input.readUIntBE(pos, n)
      pos += n + length
      return input.subarray(pos - length, pos)
    }
    assert.deepEqual(JSON.parse(sized(2)), { expected: io.request.expected, provider: io.request.provider })
    assert.equal(input.readUInt32BE(pos), 4)
    pos += 4
    for (const name of ["observer", "session", "evidence", "timing"]) {
      assert.equal(sized(1).toString(), name + ".py")
      assert.ok(sized(4).length > 0)
    }
    assert.deepEqual(JSON.parse(sized(4)), { ...io.cache.model, deadline: now + 65000 })
    assert.equal(pos, input.length)
  }
  assert.equal(JSON.stringify(inspect(io.request, io)), JSON.stringify({ ...held, ...io.result }))
  assert.ok(io.input.every(x => x === 0))
})

test("the 5.15 operations serializer produces a usable cache without a second projection", () => {
  const io = fixture()
  const { model } = io.cache
  const saved = new Error("end before the account read")
  assert.throws(() => operations({ ...io.request, mode: "session" }, {
    clock: io.clock, read: io.read, cached: () => null, objects: () => new Map(),
    publish() {}, receipt() {},
    transfer(mode) {
      if (mode === "project") return bytes({ ...model, target: "0.55", blocked: false, marks: { ...model.marks } })
      assert.equal(mode, "drill")
      return bytes({ held: true, trading: false, scenarios: 25 })
    },
    save(value) { io.cache = JSON.parse(bytes(value)); throw saved }
  }), error => error === saved)
  assert.deepEqual(inspect(io.request, io), { ...held, ...io.result })
})

test("refuse changed or unsealed selection, stale drills and foreign reference data before the guest", () => {
  for (const change of [
    io => { io.cache = null }, io => { io.request.boot++ }, io => { io.cache.seal = "e".repeat(64) },
    io => { io.cache.model.marks[0].raw_close = "105" }, io => { io.row.objects.push({}) },
    io => { io.request.mode = "opening" }, io => { io.request.expected = "" },
    io => { io.request.provider.endpoint = "other" }, io => { io.request.owner = {} }
  ]) {
    const io = fixture()
    change(io)
    blocked(io)
    assert.equal(io.input, undefined)
  }
  for (const change of [
    (r, m, d) => { d.checked = now + 1 }, (r, m, d) => { d.checked = now - 7200001 },
    (r, m, d) => { d.trading = true }, (r, m, d) => { d.issue = "blocked" },
    r => { r.source = "independent" }, r => { r.result.recovery_hold = false },
    r => { r.result.trading_enabled = true }, (r, m) => { r.result.close = m.close = "2026-12-29" },
    (r, m) => { r.result.next = m.next = "2027-01-04" }, (r, m) => { m.lineage = "c".repeat(64) },
    (r, m) => { m.basis = "other" }, (r, m) => { m.deadline++ }, (r, m) => { m.receipt = "0".repeat(64) },
    (r, m) => { m.assets.pop(); m.marks.pop() }, (r, m) => { m.marks[0].raw_close = "0" },
    (r, m) => { m.assets[1] = m.assets[0]; m.marks[1] = m.marks[0] },
    (r, m) => { m.marks.reverse() }, (r, m) => { m.marks[0].session = "2026-12-29" }
  ]) {
    const io = fixture()
    change(io.row, io.cache.model, io.cache.drill)
    seal(io)
    blocked(io)
    assert.equal(io.input, undefined)
  }
})

test("selection, cache and clock must remain valid through completion", () => {
  for (const change of [
    io => { io.row.result.target = 1 }, io => { io.cache.drill.checked++; seal(io) },
    io => { io.time -= 3001 }, io => { io.time += 62000 }
  ]) {
    const io = fixture()
    io.beforeReply = () => change(io)
    blocked(io)
  }
  for (const time of [cutoff, cutoff + 86400000, now - 86400000]) {
    const io = fixture()
    io.time = time
    blocked(io)
    assert.equal(io.input, undefined)
  }
  const io = fixture()
  io.time = cutoff - 1
  assert.equal(inspect(io.request, io).held, true)
})

test("only the fresh read decides the two-second limit and both rounding boundaries are inclusive", () => {
  for (const [read_ms, total_ms] of [[1898, 2209], [1899, 2211], [1900, 2211], [2000, 2312], [2001, 2313]]) {
    const io = fixture()
    Object.assign(io.result, { clock_ms: Math.max(read_ms - 1700, 200), read_ms, total_ms, passed: read_ms <= 2000 })
    assert.deepEqual(inspect(io.request, io), { ...held, ...io.result })
  }
})

test("reject contradictory timings, the old cold report and private or malformed output", () => {
  for (const edit of [
    { calls: 14 }, { assets: 19 }, { rows1: 19, rows2: 19 }, { rows1: 100001, rows2: 100001 },
    { rows2: 12346 }, { read_ms: 1897, total_ms: 2209 }, { read_ms: 1901, total_ms: 2213 },
    { total_ms: 2210 }, { total_ms: 2213 }, { setup_ms: 0, total_ms: 1900 },
    { first_ms: 0 }, { second_ms: 1.5 }, { clock_ms: true }, { setup_ms: 63101, total_ms: 65001 },
    { clock_ms: 301, read_ms: 2001, total_ms: 2313 }, { passed: false }, { cash: "private-test-only" },
    { setup_ms: undefined, read_ms: undefined, total_ms: 1900 }
  ]) {
    const io = fixture()
    Object.assign(io.result, edit)
    blocked(io)
  }
  for (const raw of [Buffer.alloc(0), Buffer.alloc(1025), Buffer.from("invalid"), bytes({ conflict: false }),
    bytes({ passed: true, ...fixture().result })]) {
    const io = fixture()
    io.raw = raw
    blocked(io)
  }
  const io = fixture()
  io.result = { conflict: true }
  io.beforeReply = () => { io.cache = null }
  blocked(io, 61)
})
