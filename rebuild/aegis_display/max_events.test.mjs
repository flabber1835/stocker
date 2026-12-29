import assert from "node:assert/strict"
import { test } from "node:test"
import { reduce, validHealth } from "./max_events.mjs"

const observed = "2026-12-29T00:01:00Z"
const snapshot = (stamp = observed) => ({
  health: { observed: stamp, issues: [], filled: null }, now: Date.parse(stamp),
  view: { observed: stamp, session: "2026-12-28", nextOpen: "2026-12-29", target: .55, attention: false,
    risk: { peer: false, rates: true, warned: true },
    reviews: { issuers: 20, actions: 4, cusips: 251, other: 0 },
    paper: { observed: stamp, plan: { status: "ready" }, fills: [] } }
})

test("fresh, bounded heartbeat and dated positive receipts only", () => {
  const { health: h, now } = snapshot()
  assert(validHealth(h, now))
  assert(validHealth({ ...h, filled: { day: "2026-12-28", count: 20 } }, now))
  assert(!validHealth(h, now + 240000))
  assert(!validHealth(h, now - 30001))
  for (const delta of [{ issues: ["future"] }, { issues: ["open","open"] }, { secret: "no" },
    { observed: "invalid" }, { filled: { day: "2026-12-29", count: 2 } },
    ...[0, -1, 101, "2", 0.5].map(count => ({ filled: { day: "2026-12-28", count } }))])
    assert(!validHealth({ ...h, ...delta }, now))
})

test("onboarding and repeated reads never replay history or page for routine notices", () => {
  const sample = snapshot()
  sample.view.paper.fills = [{ day: "2026-12-28" }]
  const start = reduce(null, sample)
  assert.deepEqual(start.events, [])
  assert.deepEqual(start.active, ["risk"])
  assert.deepEqual(start.state.issues, [])
  assert.deepEqual(reduce(start.state, sample), start)
  assert(!JSON.stringify(start.state).includes("cusips"))
})

test("separate close, exposure, signal changes and plan availability with restart deduplication", () => {
  const prior = reduce(null, snapshot())
  const sample = snapshot("2026-12-29T22:22:00Z")
  const { view } = sample
  view.session = "2026-12-29"
  view.nextOpen = "2026-12-30"
  view.target = 1
  view.risk = { peer: false, rates: false, warned: false }
  const book = view.paper
  view.paper = null
  const closed = reduce(prior.state, sample)
  assert.deepEqual(closed.events, ["close", "exposure", "clear"])
  assert.deepEqual(closed.active, [])
  assert.deepEqual(reduce(closed.state, sample).events, [])
  view.paper = book
  const plan = reduce(closed.state, sample)
  assert.deepEqual(plan.events, ["plan"])
  assert.deepEqual(reduce(JSON.parse(JSON.stringify(plan.state)), sample).events, [])
  view.session = "2026-12-30"
  view.nextOpen = "2026-12-31"
  view.risk.peer = view.risk.warned = true
  assert.deepEqual(reduce(plan.state, sample).events, ["close", "risk", "plan"])
})

test("a proposal, pending plan, blocked close and prior executions cannot create fills", () => {
  const s = snapshot()
  s.view.paper.plan.status = "pending"
  const start = reduce(null, s)
  s.view.paper.plan.status = "ready"
  s.view.paper.fills = [{ day: "2026-12-24" }]
  s.view.attention = true
  const blocked = reduce(start.state, s)
  assert.deepEqual(blocked.events, ["problem"])
  assert.deepEqual(blocked.state.issues, ["close"])
  s.view.attention = false
  assert.deepEqual(reduce(blocked.state, s).events, ["plan", "resolved"])
  const midnight = snapshot("2026-12-29T04:59:30Z")
  midnight.now += 60000
  midnight.health.filled = { day: "2026-12-28", count: 3 }
  assert(!reduce(start.state, midnight).events.includes("fill"))
})

test("verified order count and partial broker executions for the same open alert once per change", () => {
  const s = snapshot("2026-12-29T14:32:00Z")
  const book = s.view.paper
  s.view.paper = null
  const start = reduce(null, s)
  assert.deepEqual(start.state.issues, [])
  s.health.filled = { day: "2026-12-29", count: 20 }
  const batch = reduce(start.state, s)
  assert.deepEqual(batch.events, ["fill"])
  assert.deepEqual(reduce(batch.state, s).events, [])
  s.view.paper = book
  book.plan.status = "past"
  book.fills = Array(23).fill({ day: "2026-12-29" })
  const late = reduce(batch.state, s)
  assert.deepEqual(late.events, [])
  s.health.filled = null
  const fallback = reduce(start.state, s)
  assert.deepEqual(fallback.events, ["fill"])
  book.fills.push(book.fills[0])
  assert.deepEqual(reduce(fallback.state, s).events, ["fill"])
  s.health.filled = { day: "2026-12-29", count: 21 }
  assert.deepEqual(reduce(batch.state, s).events, ["fill"])
})

test("active incidents remain visible across outages and recover only from fresh evidence", () => {
  const s = snapshot()
  const start = reduce(null, s)
  s.health.issues = ["open", "corporate"]
  const corporate = reduce(start.state, s)
  assert.deepEqual(corporate.events, ["corporate"])
  assert.deepEqual(corporate.active, ["risk","corporate"])
  assert.deepEqual(reduce(corporate.state, s).events, [])
  const stale = reduce(corporate.state, { ...s, health: null, view: null })
  assert.deepEqual(stale.state.issues, ["corporate","display","monitor","open"])
  assert.deepEqual(stale.events, ["problem"])
  s.health.issues = []
  const good = reduce(stale.state, s)
  assert.deepEqual(good.events, ["resolved"])
  for (const code of ["preflight","recover","open","close","schedule","hold","paper"]) {
    s.health.issues = [code]
    assert.deepEqual(reduce(good.state, s).events, ["problem"])
  }
})

test("defer ready announcements while a newer worker hold applies and restore active risk", () => {
  const s = snapshot()
  const offline = reduce(null, { ...s, view: null })
  s.health.issues = ["hold", "preflight"]
  const blocked = reduce(offline.state, s)
  assert.deepEqual(blocked.events, ["risk","problem"])
  assert.equal(blocked.state.planUntil, null)
  s.health.issues = []
  const stale = reduce(blocked.state, s)
  assert.deepEqual(stale.events, ["resolved"])
  assert.equal(stale.state.planUntil, null)
  s.now += 1000
  s.view.paper.observed = new Date(s.now).toISOString()
  const release = reduce(stale.state, s)
  assert.deepEqual(release.events, ["plan"])
  assert.equal(release.state.planUntil, s.view.nextOpen)
  s.health.issues = ["hold"]
  s.health.observed = new Date(s.now).toISOString().replace(".000Z", "Z")
  const stopped = reduce(release.state, s)
  s.health.issues = []
  assert.deepEqual(reduce(stopped.state, s).events, ["resolved"])
  s.view.paper.plan.status = "past"
  assert.equal(reduce(release.state, s).state.planUntil, null)
  s.health.observed = { toString: null }
  assert.deepEqual(reduce(release.state, s).state.issues, ["monitor"])
})

test("expired, rolled-back, missing and blocked observations cannot signal a healthy plan", () => {
  const s = snapshot()
  const start = reduce(null, s)
  const rollback = snapshot("2026-12-29T00:00:59Z")
  const bad = reduce(start.state, rollback)
  assert.deepEqual(bad.state.issues, ["display","monitor"])
  for (const status of ["blocked","unavailable"]) {
    s.view.paper.plan.status = status
    assert.deepEqual(reduce(start.state, s).state.issues, ["plan"])
  }
  s.view.paper = null
  assert.deepEqual(reduce(start.state, s).state.issues, ["paper"])
  const after = snapshot("2026-12-29T15:06:00Z")
  after.view.paper = null
  assert.deepEqual(reduce(start.state, after).state.issues, ["paper"])
})
