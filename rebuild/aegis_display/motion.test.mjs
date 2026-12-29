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

test("each strand takes its hue from the score, with strict amber and warning thresholds", () => {
  const scores = [1100, 0, -500, -1500, -1501, -2000, -2001, ...Array(53).fill(1100)]
  const first = { first: 59, scores, affected: 1 }
  const next = { first: 60, scores: [...scores.slice(1), 1100], affected: 1 }
  const { colors } = sensorField([first, next])
  const [pearl, gold, amber, orange, edge, red] = colors
  const blue = colors[59]
  assert.ok(blue[2] > blue[1] && blue[1] > blue[0])
  assert.ok(Math.max(...pearl) - Math.min(...pearl) < 30)
  assert.ok(gold[0] > gold[1] && gold[1] > gold[2])
  assert.ok(gold[1] > amber[1] && amber[1] > orange[1])
  assert.ok(orange[1] > edge[1] && edge[1] > red[1])
  assert.ok(red[0] > 4 * Math.max(red[1], red[2]))
  assert.deepEqual(colors.slice(0, 60), colors.slice(-60))
})

test("moving the same warning to a different close moves its red hue with it", () => {
  const row = value => ({ first: 0, scores: Array(60).fill(value), affected: value < -2000 ? 60 : 0 })
  const forward = sensorField([row(-2500), row(2500)]).colors
  const reversed = sensorField([row(2500), row(-2500)]).colors
  assert.notDeepEqual(forward[0], forward.at(-1))
  assert.deepEqual(forward[0], reversed.at(-1))
  assert.deepEqual(forward.at(-1), reversed[0])
  assert.deepEqual(forward[60 * SUBDIVISIONS / 2], sensorField([row(0), row(0)]).colors[0])
})
