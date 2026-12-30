import assert from "node:assert/strict"
import test from "node:test"
import { lightSampler, SUBDIVISIONS } from "./calendar.mjs"

// Sixteen closes across weekends and the December 25 holiday.
const december = [4, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21, 22, 23, 24, 28]
const rows = december.map(day => ({ date: "2026-12-" + String(day).padStart(2, "0") }))
const slot = lightSampler(rows)
const at = degrees => slot((-90 - degrees) * Math.PI / 180)

test("the corona advances clockwise to the latest close at the top and holds the nearer endpoint across the gap", () => {
  assert.equal(slot(Math.atan2(-1, 0)), 480)
  assert.ok(slot(Math.PI) > slot(Math.PI / 2))
  assert.ok(slot(Math.PI / 2) > slot(0))
  assert.equal(at(322.5), 0)
  assert.equal(at(341.2), 0)
  assert.equal(at(341.3), 480)
  assert.equal(at(360), 480)
})

test("light samples align with all 16 closes and interpolate across weekend and holiday gaps by elapsed days", () => {
  const angle = day => (28 - day) * 322.5 / 24
  for (const [index, day] of december.entries()) {
    const sample = index * SUBDIVISIONS
    assert.equal(at(angle(day)), sample)
    if (index) assert.equal(at(angle((day + december[index - 1]) / 2)), sample - SUBDIVISIONS / 2)
  }
  assert.equal(at(angle(25)), 480 - SUBDIVISIONS * 3 / 4)
  assert.equal(at(angle(27)), 480 - SUBDIVISIONS / 4)
})
