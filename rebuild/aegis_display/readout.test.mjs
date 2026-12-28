import assert from "node:assert/strict"
import test from "node:test"
import { readout } from "./readout.mjs"

function labels(observed, overrides = {}, at = Date.parse(observed)) {
  return readout({
    observed,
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
  assert.match(passed.plan, /past open/)
  assert.equal(labels("2026-07-06T13:30:00Z", { nextOpen: "2026-07-06" }).passed, true)
  assert.equal(labels("2026-12-28T22:19:59Z").late, false)
  const late = labels("2026-12-28T22:20:00Z", { attention: true, rebalance: "resizeConflict" })
  assert.equal(late.opening, "Close late 12/28")
  assert.match(late.status, /conflict.*withheld.*review.*Waiting/)
  assert.throws(() => labels(at, {}, Date.parse(at) + 45 * 60000), /expired/)
})

test("a partial model ledger and first allocation caution are explicit", () => {
  const info = labels("2026-12-30T15:00:00Z", { activityGap: "2026-12-29", rebalance: "band" })
  assert.match(info.status, /first allocation/)
  assert.match(info.activityLabel, /partial/)
  assert.match(info.omission, /omitted.*2026-12-29/)
})
