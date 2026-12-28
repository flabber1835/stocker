import assert from "node:assert/strict"
import test from "node:test"
import { rings, yawAt, scoreAt } from "./motion.mjs"

test("the newest close stays at the outer rim until an accepted close replaces it", () => {
  const history = Array.from({ length: 16 }, (_, i) => ({ date: i, affected: 16 - i }))
  const disc = rings(history)
  assert.deepEqual(
    disc.map((d) => d.date),
    [8, 9, 10, 11, 12, 13, 14, 15]
  )
  assert.equal(disc.at(-1), history.at(-1))
  const next = rings([...history, { date: 16, affected: 17 }])
  assert.deepEqual(next.slice(0, 7), disc.slice(1))
  assert.equal(next.at(-1).affected, 17)
  assert.equal(history.length, 16)
})

test("steady six degrees a second with no replay, including at the minute boundary", () => {
  const tau = Math.PI * 2
  for (let ms = 0; ms < 121000; ms += 250) {
    const angle = (yawAt(ms + 250) - yawAt(ms) + tau) % tau
    assert.ok(Math.abs(angle - tau / 240) < 1e-12)
    assert.equal(yawAt(ms, true), yawAt(0))
  }
  assert.equal(yawAt(60000), yawAt(0))
})

test("rollover preserves all votes and the lanes of continuing helpers", () => {
  const scores = Array.from({ length: 60 }, (_, i) => i + 62)
  const next = { first: 63, scores: scores.map((n) => n + 1) }
  const prior = { first: 62, scores }
  assert.equal(scoreAt(next, 62), 122)
  for (let i = 63; i < 122; i++) assert.equal(scoreAt(prior, i), scoreAt(next, i))
  assert.equal(new Set(scores.map((n) => scoreAt(next, n))).size, 60)
})
