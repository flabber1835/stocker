import assert from "node:assert/strict"
import test from "node:test"
import { SUBDIVISIONS } from "./calendar.mjs"
import { scoreAt, sensorField } from "./motion.mjs"

test("rollover preserves all votes and the lanes of continuing helpers", () => {
  const scores = Array.from({ length: 60 }, (_, i) => i + 62)
  const next = { first: 63, scores: scores.map((n) => n + 1) }
  const prior = { first: 62, scores }
  assert.equal(scoreAt(next, 62), 122)
  for (let i = 63; i < 122; i++) assert.equal(scoreAt(prior, i), scoreAt(next, i))
  assert.equal(new Set(scores.map((n) => scoreAt(next, n))).size, 60)
})

test("every close lights its own 60 lanes, including across the rotation boundary", () => {
  const rows = Array.from({ length: 16 }, (_, i) => {
    const scores = Array(60).fill(0)
    scores[0] = -2500
    return { first: 58 + i, scores, affected: 1 }
  })
  const { heat, consensus, warnings } = sensorField(rows)
  assert.equal(heat.length, 60 * (15 * SUBDIVISIONS + 1))
  for (let i = 0; i < rows.length; i++) {
    const sample = i * SUBDIVISIONS
    const start = sample * 60
    const lanes = heat.slice(start, start + 60)
    assert.equal(lanes.filter(value => value > 0.5).length, 1)
    assert.ok(lanes[(58 + i) % 60] > 0.5)
    assert.equal(consensus[sample], consensus[0])
    assert.equal(warnings[sample], Math.fround(1 / 60))
  }
})

test("light varies smoothly between closes without changing the published rows", () => {
  const rows = Array.from({ length: 16 }, (_, i) => ({
    first: i,
    scores: Array(60).fill(i === 15 ? -3000 : 0),
    affected: i === 15 ? 60 : 0
  }))
  const before = structuredClone(rows)
  const { heat, consensus, warnings } = sensorField(rows)
  const start = 14 * SUBDIVISIONS
  const middle = start + SUBDIVISIONS / 2
  const end = start + SUBDIVISIONS
  assert.equal(warnings[start], 0)
  assert.equal(warnings[middle], 0.5)
  assert.equal(warnings[end], 1)
  assert.ok(heat[start * 60] < heat[middle * 60] && heat[middle * 60] < heat[end * 60])
  assert.ok(consensus[start] < consensus[middle] && consensus[middle] < consensus[end])
  assert.deepEqual(rows, before)
})
