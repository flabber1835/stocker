import assert from "node:assert/strict"
import { createHash } from "node:crypto"
import { test } from "node:test"
import { inspect as operations } from "../aegis_ops/ops.mjs"
import { command, exitCode, inspect } from "./timing.mjs"

const bytes = x => Buffer.from(JSON.stringify(x))
const hash = x => createHash("sha256").update(bytes(x)).digest("hex")
const open = 1798753620000
const now = open + 300000
const cutoff = 1798790400000
const held = { version: 1, held: true, trading: false, bound: false }

function seal(io) {
  const { model, drill } = io.cache
  const key = hash(["prior-close-v1", io.request.boot, io.row])
  io.cache = { key, model, drill, seal: hash([key, model, drill]) }
}

function fixture() {
  const request = { mode: "timing", boot: now - 7200000, support: "f".repeat(40),
    expected: "OnlyDummy123", provider: { key: "SyntheticOnly", secret: "Private-Test-Only" } }
  const seed = { close: "2026-12-30", lineage: "d".repeat(64), shared_sha256: "c".repeat(64) }
  const pins = { close: "2026-12-31", next: "2027-01-04", deadline: Date.parse("2027-01-04T21:45:00Z"),
    lineage: "a".repeat(64), shared_sha256: "b".repeat(64) }
  const row = { source: "independent", previous: { ...seed }, result: { ...pins, status: "verified",
    recovery_hold: true, trading_enabled: false, target: 0.55, voters: 60, books: 63 }, objects: [] }
  const assets = Array.from({ length: 20 }, (_, i) => ({
    id: "00000001-aaaa-4000-8000-" + String(i).padStart(12, "0"), symbol: i === 19 ? "BIL" : "X" + i
  }))
  const marks = assets.map(a => ({ asset_id: a.id, symbol: a.symbol, session: pins.close, raw_close: "98.01" }))
  const model = { assets, basis: "prior-close-v1", ...pins, receipt: "e".repeat(64), marks }
  const drill = { ...held, checked: open - 1000, issue: "none", scenarios: 25 }
  const io = { request, seed, row, cache: { model, drill }, time: now,
    result: { calls: 3, assets: 20, rows1: 12345, rows2: 12345, gzip: true,
      setup_ms: 240, account_ms: 110, headers1_ms: 90, body1_ms: 750, validate1_ms: 50,
      headers2_ms: 100, body2_ms: 230, validate2_ms: 70,
      bytes1: 4532000, bytes2: 943200, decoded2: 4532300, total_ms: 1640 },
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
  assert.match(args.at(-2), /from aegis_ira\.timing import directory_probe/)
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
    io => { io.request.provider.endpoint = "other" }, io => { io.request.owner = {} },
    io => { io.seed.lineage = "f".repeat(64) },
    io => { io.seed.close = io.row.previous.close = "2026-12-29"; seal(io) }
  ]) {
    const io = fixture()
    change(io)
    blocked(io)
    assert.equal(io.input, undefined)
  }
  for (const change of [
    (r, m, d) => { d.checked = now + 1 }, (r, m, d) => { d.checked = now - 7200001 },
    (r, m, d) => { d.trading = true }, (r, m, d) => { d.issue = "blocked" },
    r => { r.source = "seed" }, r => { r.result.recovery_hold = false },
    r => { r.previous.shared_sha256 = "e".repeat(64) }, r => { r.result.status = "unverified" },
    r => { r.result.trading_enabled = true }, (r, m) => {
      r.result.close = m.close = "2026-12-30"
      for (const mark of m.marks) mark.session = m.close
    },
    (r, m) => { r.result.next = m.next = "2027-01-05" }, (r, m) => { m.lineage = "c".repeat(64) },
    (r, m) => { r.result.deadline = ++m.deadline },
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
  for (const time of [open - 1, cutoff, cutoff + 86400000, now - 86400000]) {
    const io = fixture()
    io.time = time
    blocked(io)
    assert.equal(io.input, undefined)
  }
  for (const time of [open, cutoff - 3001]) {
    const io = fixture()
    io.time = time
    io.beforeReply = input => assert.ok(input.includes('"deadline":' + Math.min(time + 65000, cutoff)))
    assert.equal(inspect(io.request, io).held, true)
  }
  const late = fixture()
  late.time = cutoff - 3000
  blocked(late)
  assert.ok(late.input)
})

test("accept either encoding, both rounding boundaries and a full minute without a readiness verdict", () => {
  for (const edit of [
    { gzip: false, bytes2: 4532300, total_ms: 1633 },
    { bytes1: 9999999, bytes2: 9999999, decoded2: 9999999, setup_ms: 58600, total_ms: 60000 }
  ]) {
    const io = fixture()
    Object.assign(io.result, edit)
    assert.deepEqual(inspect(io.request, io), { ...held, ...io.result })
  }
})

test("reject contradictory timings, inconsistent byte counts, old reports and private or malformed output", () => {
  for (const edit of [
    { calls: 13 }, { assets: 19 }, { rows1: 19, rows2: 19 }, { rows1: 100001, rows2: 100001 },
    { rows2: 12346 }, { gzip: false }, { gzip: 1 }, { bytes2: 0 }, { bytes1: 10000000 },
    { bytes2: 10000000 }, { decoded2: 10000000 }, { decoded2: 3.5 },
    { total_ms: 1632 }, { total_ms: 1641 }, { setup_ms: 0, total_ms: 1400 },
    { body1_ms: 749.5, total_ms: 1639 }, { validate2_ms: true }, { setup_ms: 58601, total_ms: 60001 },
    { passed: false }, { cash: "private-test-only" }, { bytes1: undefined }
  ]) {
    const io = fixture()
    Object.assign(io.result, edit)
    blocked(io)
  }
  for (const raw of [Buffer.alloc(0), Buffer.alloc(1025), Buffer.from("invalid"), bytes({ conflict: false }),
    bytes({ gzip: true, ...fixture().result }), bytes({ calls: 13, assets: 20, rows1: 12345, rows2: 12345,
      setup_ms: 312, first_ms: 800, second_ms: 900, clock_ms: 200, read_ms: 1900, total_ms: 2212, passed: true })]) {
    const io = fixture()
    io.raw = raw
    blocked(io)
  }
  const io = fixture()
  io.result = { conflict: true }
  io.beforeReply = () => { io.cache = null }
  blocked(io, 61)
})
