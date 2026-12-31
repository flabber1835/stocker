import { test } from "node:test"
import { createHash } from "node:crypto"
import assert from "node:assert/strict"
import { command, exitCode, inspect, verify } from "./ops.mjs"

const bytes = x => Buffer.from(JSON.stringify(x))
const held = { version: 1, held: true, trading: false, bound: false }
const now = Date.parse("2026-12-31T16:04:00Z")
const market = { close: "2026-12-30", next: "2026-12-31", shared_sha256: "a".repeat(64),
  lineage: "b".repeat(64), deadline: Date.parse("2026-12-31T21:45:00Z"), target: .55 }
const request = { boot: now - 7200000, mode: "session", support: "s", expected: "sampleAccount",
  provider: { key: "private-key-marker", secret: "private-secret-marker" } }
const evidence = { ...held, identity: true, roth: "owner", assets: 2, positions: 0, orders: 0,
  activities: 0, missing: 6, obligations: "unknown", funding: "unknown", clock: "outside", marks: 2, issue: "obligations" }
const asset = (symbol, id) => ({ symbol, id: "aaaaaaaa-cccc-4eee-8111-" + id.toString().padStart(12, "0") })
const mark = a => ({ asset_id: a.id, symbol: a.symbol, session: market.close, raw_close: "98.123456789" })
const assets = [asset("AAA", 1), asset("BIL", 2)]
const model = { ...market, target: "0.55", blocked: false, portfolio: "isolated-marker",
  assets, receipt: "c".repeat(64), marks: { one: mark(assets[0]), two: mark(assets[1]), other: mark(asset("OTHER", 3)) } }

function fixture() {
  const io = {
    events: [], time: now, current: { result: market, source: "seed" }, receipts: [], inputs: [],
    raw: { evidence: { ...evidence }, value: { cents: -15413, kind: "intraday",
      date: market.next, timestamp: now - 60000 }, detail: "none" },
    clock: () => io.time, read: () => io.current, cached: () => io.cache,
    save: value => { io.cache = value },
    receipt: (pin, raw) => { assert.equal(pin, market.shared_sha256); io.receipts.push(JSON.parse(raw)) },
    publish: value => { io.latest = JSON.parse(value) }, objects: () => new Map([["input", Buffer.from("stage")]]),
    transfer: (mode, input) => {
      io.events.push(mode)
      io.inputs.push(input)
      const read = mode === "read"
      assert.equal(input.includes("private-secret-marker"), read)
      assert.equal(input.includes("sampleAccount"), read)
      assert.equal(input.includes("execution.py"), mode === "drill")
      assert.equal(input.includes("isolated-marker"), mode === "drill")
      assert.equal(input.includes("observer.py"), read)
      assert.equal(input.includes("evidence.py"), read)
      if (mode === "project") return bytes(io.model ?? model)
      if (mode === "drill") return bytes(io.drill ?? { held: true, trading: false, scenarios: 25 })
      assert.ok(input.includes('"basis":"prior-close-v1"'))
      assert.ok(input.includes('"raw_close":"98.123456789"'))
      assert.equal(input.includes('"symbol":"OTHER"'), false)
      assert.equal(input.includes("/v2/stocks/quotes"), false)
      assert.equal(input.includes("data.alpaca.markets"), false)
      io.after?.()
      return bytes(io.raw)
    }
  }
  return io
}

test("the launcher preserves the 5.9 startup assertions and mode separation", () => {
  for (const mode of ["project", "drill", "read"]) {
    const args = command(mode)
    assert.equal(args.includes("--net"), mode !== "read")
    assert.equal(args.at(-1), mode === "read" ? "session" : "project")
    assert.match(args.at(-2), /sys\.addaudithook\(portable\._offline\)/)
    assert.match(args.at(-2), /sys\.flags\.isolated/)
    assert.ok(args.join(" ").length < 30000)
  }
  assert.throws(() => command("opening"))
})

test("paired, redacted, fresh read and generation cache never include provider or account data", () => {
  const io = fixture()
  const first = inspect(request, io)
  assert.equal(first.session.result, "available")
  assert.deepEqual(io.latest.value, io.raw.value)
  assert.equal(first.evidence.issue, "obligations")
  assert.deepEqual(io.cache.model.marks, [model.marks.one, model.marks.two])
  assert.equal(io.cache.model.lineage, market.lineage)
  assert.equal(io.cache.model.receipt, model.receipt)
  assert.equal(io.cache.model.shared_sha256, market.shared_sha256)
  assert.equal(io.receipts.length, 1)
  assert.equal(io.receipts[0].kind, "operations")
  assert.equal(inspect(request, io).drill.checked, now)
  assert.deepEqual(io.events, ["project", "drill", "read", "read"])
  assert.ok(io.inputs.at(-1).every(byte => byte === 0))
  assert.doesNotMatch(JSON.stringify([io.receipts, io.cache, first]), /private-|sampleAccount|-15413|isolated-marker/)
  inspect({ ...request, boot: request.boot + 1 }, io)
  assert.equal(io.events.filter(m => m === "project").length, 2)
})

test("opening time requalifies, but never submits", () => {
  const io = fixture()
  io.time = Date.parse("2026-12-31T14:33:00Z")
  io.raw.value.timestamp = io.time
  for (let i = 0; i < 2; ++i) assert.equal(inspect(request, io).drill.trading, false)
  assert.equal(io.events.filter(m => m === "drill").length, 2)
})

test("missing, stale or ambiguous close prices fail before any credentialed read", () => {
  for (const change of [
    m => { delete m.marks.two }, m => { delete m.marks.one }, m => { delete m.marks },
    m => { m.marks.one.raw_close = "0.0" }, m => { m.marks.two.raw_close = 95.0 },
    m => { m.marks.one.raw_close = "0.0000000001" }, m => { m.marks.two.session = market.next },
    m => { m.marks.two.symbol = "BBB" }, m => { m.marks.one.asset_id = assets[1].id },
    m => { m.marks.extra = { ...m.marks.one, symbol: "NEW" } },
    m => { m.marks.extra = { ...m.marks.two, asset_id: asset("BIL", 9).id } },
    m => { m.receipt = "0".repeat(64) },
  ]) {
    const io = fixture()
    io.model = structuredClone(model)
    change(io.model)
    assert.throws(() => inspect(request, io))
    assert.deepEqual(io.events, ["project"])
    assert.equal(io.latest, null)
  }
})

test("legacy cache cannot satisfy the prior-close observation", () => {
  const io = fixture()
  const digest = x => createHash("sha256").update(bytes(x)).digest("hex")
  io.cache = { key: digest([request.boot, io.current]), model: {} }
  inspect(request, io)
  assert.deepEqual(io.events, ["project", "drill", "read"])
  const { key, model: cached, drill } = io.cache
  cached.marks[0].session = "2026-12-29"
  io.cache.seal = digest([key, cached, drill])
  assert.throws(() => inspect(request, io))
  assert.equal(io.events.filter(m => m === "read").length, 1)
})

test("identity contradictions survive generation changes, cache corruption blocks refresh", () => {
  const io = fixture()
  inspect(request, io)
  io.after = () => { io.current = { ...io.current, source: "independent" } }
  assert.throws(() => inspect(request, io), err => exitCode(err) === 64)
  assert.equal(io.latest, null)
  io.raw = { conflict: true }
  assert.throws(() => inspect(request, io), err => exitCode(err) === 61)
  assert.equal(io.latest, null)
  io.cache.model.assets[0].symbol = "XYZ"
  assert.throws(() => inspect(request, io), err => exitCode(err) === 64)
})

test("guard altered projection, simulated authority, failed drill, stale, invalid and leaking results", () => {
  for (const change of [
    io => { io.model = { ...model, blocked: true } },
    io => { io.model = { ...model, lineage: "0".repeat(64) } },
    io => { io.drill = { held: true, trading: true, scenarios: 25 } },
    io => { io.drill = { held: true, trading: false, scenarios: 0 } },
    io => { io.raw.evidence.extra = "private" },
    io => { io.raw.detail = "private" },
    io => { io.raw.value.timestamp -= 600000 },
    io => { io.after = () => { io.time += 70001 } }
  ]) {
    const io = fixture()
    change(io)
    assert.throws(() => inspect(request, io))
    assert.equal(io.latest, null)
  }
})

test("ambiguous activity and overflow keep the compatible public issue", () => {
  const io = fixture()
  io.raw = { evidence, value: { issue: "cashflow" }, detail: "activity_page" }
  assert.equal(inspect(request, io).session.result, "unavailable")
  assert.equal(io.latest.issue, "cashflow")
  const large = fixture()
  large.raw.value.cents = -999950
  assert.equal(inspect(request, large).evidence.detail, "unavailable")
  assert.equal(large.latest.issue, "unavailable")
})

test("only a complete, unbound, current report may say observed", () => {
  const ready = { ...evidence, missing: 0, obligations: "clear", clock: "opening", issue: "none", funding: "observed" }
  verify(ready, 2)
  for (const changed of [{ missing: 1 }, { marks: 1 }, { quotes: 2 }, { orders: 1 }, { obligations: "unknown" }, { held: false },
    { activities: -1 }, { identity: false }, { positions: 1 }, { bound: true }, { clock: "outside" }]) {
    assert.throws(() => verify({ ...ready, ...changed }, 2))
  }
})
