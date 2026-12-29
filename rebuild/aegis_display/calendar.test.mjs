import assert from "node:assert/strict"
import test from "node:test"
import { calendar, describe, SUBDIVISIONS } from "./calendar.mjs"

// A Thursday after New Year, with a longer break immediately before it.
const ages = [0, 2, 3, 6, 7, 8, 9, 10, 13, 14, 15, 16, 17, 20, 21, 22]
const rows = ages.map(age => ({ date: new Date(Date.UTC(2031, 0, 2 - age)).toISOString().slice(0, 10) })).reverse()

test("noon stays at the accepted close and calendar spacing spans holidays and year boundaries", () => {
  const { sessions, days, stops, labels, nearest } = calendar(rows)
  assert.equal(sessions[0].toISOString(), "2031-01-02T00:00:00.000Z")
  assert.equal(sessions[1].toISOString(), "2030-12-31T00:00:00.000Z")
  assert.deepEqual(days, ages)
  assert.equal(stops[0], 0)
  assert.equal(stops.at(-1), 322.5)
  assert.deepEqual([...labels], [0, 2, 7, 12, 15])
  assert.equal(nearest(0.9 * 322.5 / 22), 0)
  assert.equal(nearest(1.1 * 322.5 / 22), 1)
  assert.equal(nearest(341), 15)
  assert.equal(nearest(342), 0)
})

test("clockwise labels mark the beginning of each trading run, including a holiday-shortened week", () => {
  const december = [4, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21, 22, 23, 24, 28]
  const dates = december.map(day => ({ date: "2026-12-" + String(day).padStart(2, "0") }))
  const { sessions, labels } = calendar(dates)
  const clockwise = [...labels].reverse().map(i => sessions[i].getUTCDate())
  assert.deepEqual(clockwise, [4, 7, 14, 21, 28])
})

test("all 16 touch stops and 60-strand light samples agree as time advances clockwise", () => {
  const { stops, slot, nearest } = calendar(rows)
  const at = degrees => slot((-90 - degrees) * Math.PI / 180)
  assert.equal(slot(Math.atan2(-1, 0)), 480)
  assert.equal(at(341), 0)
  assert.equal(at(342), 480)
  for (const [index, stop] of stops.entries()) {
    assert.equal(nearest(stop), index)
    const sample = (15 - index) * SUBDIVISIONS
    assert.equal(at(stop), sample)
    if (index) assert.equal(at((stop + stops[index - 1]) / 2), sample + SUBDIVISIONS / 2)
  }
  assert.ok(slot(Math.PI) > slot(Math.PI / 2))
  assert.ok(slot(Math.PI / 2) > slot(0))
})

function ballot(count = 0, value = -2001) {
  const scores = Array(60).fill(0).fill(value, 0, count)
  return { scores, affected: scores.filter(score => score < -2000).length }
}

test("a sharp jump takes precedence over sustained stress and its immediate retreat", () => {
  assert.equal(describe([ballot(20), ballot(40)]), "Shocked")
  assert.equal(describe([ballot(21), ballot(40)]), "Stressed")
  assert.equal(describe([ballot(), ballot(39)]), "Stressed")
  assert.equal(describe([ballot(20), ballot(20)]), "Stressed")
  assert.equal(describe([ballot(20), ballot(19)]), "Stabilizing")
  assert.equal(describe([ballot(19), ballot(6)]), "Fragile")
  assert.equal(describe([ballot(19), ballot(5)]), "Calm")
})

test("fragility overrides recovery, and recovery lasts through the fourth subsequent close", () => {
  const history = [ballot(20), ballot(), ballot(), ballot()]
  assert.equal(describe([...history, ballot(20, -1501)]), "Fragile")
  assert.equal(describe([...history, ballot(19, -1501)]), "Recovering")
  assert.equal(describe([...history, ballot(40, 2001)]), "Recovering")
  assert.equal(describe([...history, ballot(), ballot(20, -1500)]), "Calm")
})

test("positive captions require strict score thresholds and sufficient breadth", () => {
  assert.equal(describe([ballot(), ballot(40, 2001)]), "Overheated")
  assert.equal(describe([ballot(), ballot(39, 2001)]), "Warming")
  assert.equal(describe([ballot(), ballot(40, 2000)]), "Warming")
  assert.equal(describe([ballot(), ballot(30, 1001)]), "Warming")
  assert.equal(describe([ballot(), ballot(29, 1001)]), "Calm")
  assert.equal(describe([ballot(), ballot(30, 1000)]), "Calm")
})
