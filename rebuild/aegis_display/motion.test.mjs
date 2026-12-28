import assert from "node:assert/strict"
import test from "node:test"
import { phase, period, rest, stepMs, scoreAt } from "./motion.mjs"

test("the disc traverses consecutive trading dates, both ways, every five seconds", () => {
  assert.equal(period, 5000)
  const targets = [0, 1, 2, 3, 4, 5, 6, 7, 8, 7, 6, 5, 4, 3, 2, 1, 0]
  for (const cycle of [0, 1, 12]) {
    const base = cycle * period
    assert.equal(phase(base + rest - 1).back, 0)
    for (const [i, expected] of targets.entries()) {
      const state = phase(base + rest + i * stepMs)
      assert.equal(state.back, expected)
      assert.equal(state.offset, 0)
    }
    const sequence = []
    for (let ms = 0; ms < period; ms += 37) {
      const { back, offset } = phase(base + ms)
      assert.ok(Math.abs(offset) <= 0.5)
      assert.ok(back + offset >= 0 && back + offset <= 8)
      if (sequence.at(-1) !== back) sequence.push(back)
    }
    assert.deepEqual(sequence, targets)
  }
})

test("rotation continues at the turn and rest, reduced motion holds the latest", () => {
  assert.ok(phase(100).yaw > phase(0).yaw)
  assert.ok(phase(5001).yaw > phase(4999).yaw)
  assert.deepEqual(phase(3750, true), phase(0))
})

test("rollover preserves all votes and the lanes of continuing helpers", () => {
  const scores = Array.from({ length: 60 }, (_, i) => i + 62)
  const next = { first: 63, scores: scores.map((n) => n + 1) }
  const prior = { first: 62, scores }
  assert.equal(scoreAt(next, 62), 122)
  for (let i = 63; i < 122; i++) assert.equal(scoreAt(prior, i), scoreAt(next, i))
  assert.equal(new Set(scores.map((n) => scoreAt(next, n))).size, 60)
})
