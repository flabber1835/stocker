import assert from "node:assert/strict"
import test from "node:test"
import { readout } from "./readout.mjs"

function labels(observed, overrides = {}, at = Date.parse(observed)) {
  return readout({
    observed,
    paper: null,
    reviews: { actions: 0, issuers: 0, cusips: 0, other: 0 },
    nextOpen: "2026-12-28",
    days: [{ affected: 0 }],
    risk: { peer: false, rates: false, warned: false },
    ...overrides
  }, at)
}

test("zero votes coexist with Treasury or persistent peer alerts", () => {
  for (const peer of [false, true]) {
    for (const rates of [false, true]) {
      const info = labels("2026-12-24T20:00:00Z", {risk: { peer, rates, warned: peer || rates }})
      assert.equal(info.votes, "0/60 warn")
      assert.equal(info.peer, peer ? "Peer on" : "Peer off")
      assert.equal(info.rates, rates ? "Rate on" : "Rate off")
      assert.equal(info.warning, peer || rates ? "Risk alert" : "No alert")
    }
  }
})

test("stale open labels follow Eastern time, independent of a fresh projection", () => {
  const at = "2026-12-28T14:29:59Z"
  assert.equal(labels(at).opening, "Next open 12/28")
  const passed = labels(at, {}, Date.parse(at) + 1000)
  assert.equal(passed.opening, "Open passed 12/28")
  assert.equal(passed.checked, "Checked 09:29 ET")
  assert.equal(passed.passed, true)
  assert.equal(passed.late, false)
  assert.match(passed.plan, /Open passed/)
  assert.equal(labels("2026-07-06T13:30:00Z", { nextOpen: "2026-07-06" }).passed, true)
  assert.equal(labels("2026-12-28T22:19:59Z").late, false)
  const late = labels("2026-12-28T22:20:00Z", { attention: true, rebalance: "resizeConflict" })
  assert.equal(late.opening, "Close late 12/28")
  assert.match(late.status, /conflict.*withheld.*review.*Waiting/)
  assert.throws(() => labels(at, {}, Date.parse(at) + 45 * 60000), /expired/)
})

function snapshot(observed) {
  return {
    observed, first: "2026-12-24",
    fills: [{ day: "2026-12-24", symbol: "XYZ", side: "BUY", shares: "1" }],
    positions: [{ symbol: "XYZ", shares: "1" }],
    plan: {
      opening: "2026-12-28", status: "ready",
      orders: [{ symbol: "ZZZ", side: "BUY", amount: "3", unit: "USD", conditional: false }]
    }
  }
}

test("nonblocking reviews never imply a blocked close or hide proposals", () => {
  const at = "2026-12-28T14:29:59Z"
  const paper = snapshot(at)
  const reviews = { actions: 4, cusips: 1, issuers: 0, other: 2 }
  const info = labels(at, { paper, reviews, rebalance: "band" })
  assert.equal(info.status, "")
  assert.match(info.checks, /nonblocking.*corporate actions 4.*CUSIPs 1.*other 2/)
  assert.equal(info.plan, "")
  assert.deepEqual(info.paper, paper)
  const blocked = labels(at, { paper, reviews, attention: true })
  assert.match(blocked.status, /Close needs review/)
  assert.doesNotMatch(blocked.checks, /nonblocking/)
  assert.match(blocked.plan, /blocked/)
  assert.deepEqual(blocked.paper.plan.orders, [])
  assert.deepEqual(blocked.paper.fills, paper.fills)
  assert.equal(paper.plan.orders.length, 1)
})

test("hide pre-open broker data between polls and restore actual fills at the first post-open read", () => {
  for (const at of ["2026-12-28T14:29:59Z", "2026-07-06T13:29:59Z"]) {
    const paper = snapshot(at)
    paper.plan.opening = at.slice(0, 10)
    const input = { paper, nextOpen: paper.plan.opening }
    assert.equal(labels(at, input).paper.plan.orders.length, 1)
    const info = labels(at, input, Date.parse(at) + 1000)
    assert.match(info.plan, /Waiting for post-open PAPER update/)
    assert.equal(info.paper, null)
    assert.equal(info.paperTime, "PAPER unavailable")
    const opened = new Date(Date.parse(at) + 1000).toISOString()
    paper.observed = opened
    const after = labels(opened, input)
    assert.deepEqual(after.paper.plan.orders, [])
    assert.deepEqual(after.paper.fills, paper.fills)
    assert.deepEqual(after.paper.positions, paper.positions)
    assert.equal(after.paperTime, "PAPER 09:30 ET")
    assert.equal(paper.plan.orders.length, 1)
  }
})

test("a verified flat cold start cannot be shown as flat at 09:32 or 09:52 from a pre-open reading", () => {
  const paper = snapshot("2026-12-28T14:19:00Z")
  paper.positions = []
  paper.fills = []
  for (const at of ["2026-12-28T14:32:00Z", "2026-12-28T14:52:00Z"]) {
    for (const evidence of [paper, null]) {
      const info = labels(at, { paper: evidence })
      assert.equal(info.paper, null)
      assert.match(info.plan, /Waiting for post-open PAPER update/)
    }
  }
  paper.observed = "2026-12-28T14:53:00Z"
  const verified = labels(paper.observed, { paper })
  assert.deepEqual(verified.paper.positions, [])
  assert.deepEqual(verified.paper.fills, [])
  assert.doesNotMatch(verified.plan, /post-open PAPER update/)
})

test("broker timeouts cannot turn into empty portfolios, and an empty proposal needs a ready plan", () => {
  const at = "2026-12-28T14:10:00Z"
  const paper = snapshot("2026-12-28T13:26:00Z")
  assert.equal(labels(at, { paper }).paperTime, "PAPER 08:26 ET")
  const stale = labels(at, { paper }, Date.parse(at) + 60000)
  assert.equal(stale.paper, null)
  assert.equal(stale.paperTime, "PAPER unavailable")
  assert.match(stale.plan, /unavailable/)
  assert.equal(labels(at).paper, null)
  paper.plan.orders = []
  assert.equal(labels(at, { paper }).plan, "No trades planned.")
  for (const status of ["pending", "blocked", "unavailable"]) {
    paper.plan.status = status
    assert.match(labels(at, { paper }).plan, /Waiting|blocked|unavailable/)
  }
})
