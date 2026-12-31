import assert from "node:assert/strict"
import test from "node:test"
import { inspect, checkOpening, readerExit } from "./reader.mjs"
import { launch } from "../aegis_ira/runner.mjs"
import { sessionUntil } from "../aegis_corona/bells.mjs"

const time = Date.parse
const now = time("2026-12-31T17:00:00Z")
const close = "2026-12-30"
const pins = { close, shared_sha256: "a".repeat(64), lineage: "b".repeat(64) }
const market = { ...pins, next: "2026-12-31", deadline: time("2026-12-31T21:45:00Z"), target: 0.6 }
const row = { source: "seed", result: market }
const boot = now - 86400000
const value = { date: market.next, kind: "intraday", timestamp: now - 60000, cents: 1200 }
const held = { version: 1, held: true, trading: false, bound: false }
const assets = ["AAA", "BIL"].map((symbol, i) => ({ id: "a0000000-0000-0000-0000-00000000000" + i, symbol }))
const model = { ...market, target: "0.6", assets }
const blockers = ["emergency_hold","authority","settlement","reconciliation","broker_clock","quotes",
  "independent_close","roth","window"]
const report = { ...held, result: "illustrated", reason: "none", funding: "illustrated", identity: true,
  window: "after", roth: "owner", positions: 0, orders: 0, obligations: "clear", assets: 2,
  legs: assets.map(a => ({ ...a, notional: "12.30" })), blockers }
const provider = { key: "synthetic-key", secret: "synthetic-secret" }
const request = mode => ({ mode, boot, expected: "00000005", provider, support: "c".repeat(40) })
const bytes = o => Buffer.from(JSON.stringify(o))

function run(mode, answer, changeAt = 0, end = now + 500) {
  let reads = 0
  const calls = [], buffers = [], writes = []
  const result = inspect(request(mode), {
    read: () => ++reads === changeAt ? { ...row, source: "independent" } : row,
    objects: () => new Map([["archive", Buffer.from("synthetic-archive")]]),
    clock: () => reads <= 1 ? now : end,
    transfer(step, raw) {
      calls.push(step)
      buffers.push(raw)
      assert.equal(raw.includes("synthetic-archive"), step === "project")
      assert.equal(raw.includes(provider.secret), step !== "project")
      assert.equal(raw.includes("00000005"), step !== "project")
      if (step === "project") return bytes(model)
      assert.equal(raw.includes("opening.py"), mode === "opening")
      assert.equal(raw.includes("session.py"), mode === "session")
      assert.equal(raw.includes(pins.lineage), mode === "opening")
      return Buffer.isBuffer(answer) ? answer : bytes(answer)
    },
    publish(key, body) {
      assert.equal(key, mode)
      for (const s of [provider.key, provider.secret, "00000005"]) assert.ok(!body.includes(s))
      writes.push(JSON.parse(body))
    }
  })
  assert.equal(writes[0], null)
  assert.equal(writes.length, 2)
  assert.ok(buffers.at(-1).every(n => n === 0))
  assert.deepEqual(calls, mode === "opening" ? ["project", "opening"] : ["session"])
  return { result, saved: writes[1] }
}

test("private account observations never cross into the offline projection or stdout", () => {
  for (const mode of ["session", "opening"]) {
    const args = launch(mode)
    assert.equal(args.at(-1), mode)
    assert.ok(!args.includes("--net") && args.includes("90s") && args.includes("--no-new-privs"))
    assert.ok(!args.join(" ").includes(provider.secret))
  }
  for (const mode of ["submit","execute","approval"]) assert.throws(() => launch(mode))
  const session = run("session", value)
  assert.deepEqual(session.saved, { ...held, ...pins, boot, checked: now + 500, source: "seed", value })
  assert.deepEqual(session.result, { ...held, mode: "session", identity: true, result: "available" })
  const plan = run("opening", report)
  assert.deepEqual(plan.saved.report, report)
  assert.deepEqual(plan.result, { ...held, mode: "opening", identity: true, result: "illustrated" })
  assert.equal(run("session", { issue: "baseline" }).result.result, "unavailable")
  assert.throws(() => run("session", { issue: "identity" }), error => readerExit(error) === 61)
  assert.throws(() => run("session", { issue: "bogus" }), error => readerExit(error) === 59)
  assert.equal(readerExit(new Error("identity")), 59)
  assert.equal(run("session", { ...value, cents: -999950 }).result.result, "unavailable")
  const denied = { ...report, identity: false, roth: "unknown", legs: [], result: "blocked",
    reason: "identity", funding: "unchecked", blockers: [...blockers,"observation"] }
  assert.equal(run("opening", denied).result.identity, false)
  assert.throws(() => run("opening", { ...denied, identity: true, reason: "transport" }))
  assert.throws(() => run("opening", { ...denied, identity: true, roth: "owner", reason: "input" }))
})

test("unknown evidence or a changing generation cannot publish a result", () => {
  assert.throws(() => run("session", value, 2))
  for (const at of [2,3]) assert.throws(() => run("opening", report, at))
  for (const bad of [null, { issue: "other" }, { ...value, id: 123 }, { ...value, cents: "1200" },
    bytes(value).subarray(1), Buffer.from('{"cents":0,' + JSON.stringify(value).slice(1))]) {
    assert.throws(() => run("session", bad))
  }
  assert.throws(() => run("session", value, 0, now + 90000))
  assert.throws(() => run("session", value, 0, now - 1))
  for (const bad of [{ held: false }, { bound: true }, { trading: true }, { uuid: "x" },
    { assets: 0 }, { positions: 1 }, { orders: 1 }, { identity: false }, { obligations: "unknown" },
    { result: "blocked" }, { blockers: [] }, { blockers: blockers.slice(1) },
    { legs: [] }, { legs: report.legs.slice(0,1) }, { legs: Array(2).fill(report.legs[0]) }]) {
    assert.throws(() => checkOpening({ ...report,...bad }, { ...model, source: "seed" }))
  }
  for (const bad of [{ notional: "0.99" }, { symbol: "ZZZ" }, { id: "x" },
    { notional: 12.3 }, { side: "buy" }, { notional: "1.234" }]) {
    assert.throws(() => run("opening", { ...report, legs: [{ ...report.legs[0], ...bad },report.legs[1]] }))
  }
})

test("prior close, holiday, early close, stale intraday and both session boundaries", () => {
  assert.equal(sessionUntil(value, now, now), value.timestamp + 360000)
  assert.equal(sessionUntil(value, now, value.timestamp + 360000), null)
  const open = time("2026-12-31T14:30:00Z"), stop = time("2026-12-31T21:00:00Z")
  const overnight = { ...value, date: close, kind:"close", timestamp: time("2026-12-30T21:00:00Z") }
  assert.equal(sessionUntil(overnight, open-1, open-1), open)
  assert.equal(sessionUntil(overnight, open-1, open), null)
  assert.equal(sessionUntil({ ...value, timestamp: open }, open, open), open + 360000)
  assert.equal(sessionUntil({ ...value, timestamp: stop-60000 }, stop-5000, stop), null)
  for (const bad of [{ date: close }, { kind: "close" }, { timestamp: now - 1 },
    { timestamp: now + 60000 }, { timestamp: now - 360000 }, { cents: 0.1 }]) {
    assert.equal(sessionUntil({ ...value,...bad }, now, now), null)
  }
  const holiday = time("2027-01-01T18:00:00Z")
  const last = { ...value, timestamp: stop, kind: "close" }
  assert.equal(sessionUntil(last, holiday, holiday), holiday + 360000)
  assert.equal(sessionUntil(last, holiday, holiday + 360000), null)
  assert.equal(sessionUntil(last, holiday + 1, holiday), null)
  const early = time("2026-11-27T18:00:00Z")
  assert.equal(sessionUntil({ ...last, date: "2026-11-27", timestamp: early }, early, early), early + 360000)
})
