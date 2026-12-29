import { SUBDIVISIONS } from "./calendar.mjs"

export const LANES = 60

// A new helper inherits the retired helper's lane on the next close.
// Every close retains all 60 votes. Continuing helpers stay in their lanes.
export function scoreAt(row, lane) {
  return row.scores[(((lane - row.first) % LANES) + LANES) % LANES]
}

// Compress extreme moves smoothly. The projector uses 1,000 units per
// percentage point. Negative scores contribute more light and longer rays.
const brightness = (value) => 0.5 + Math.atan((value - 0.5) * 0.85) / Math.PI

// One color scale for every lane and date, in projector units. Keep the
// two strict cutoffs intact even one unit either side of a boundary.
const palette = [
  [-2000, [255, 78, 8]],
  [-1501, [255, 116, 12]],
  [-1500, [255, 154, 14]],
  [-500, [255, 197, 70]],
  [0, [245, 247, 255]],
  [500, [25, 222, 255]],
  [1000, [0, 145, 255]],
  [1500, [28, 78, 255]],
  [2500, [143, 69, 255]]
]
const warningRed = [255, 16, 39]

function scoreColor(score) {
  if (score < -2000) return warningRed
  for (let i = 1; i < palette.length; i++) {
    const [high, end] = palette[i]
    if (score > high) continue
    const [low, start] = palette[i - 1]
    const t = (score - low) / (high - low)
    return start.map((channel, j) => Math.round(channel + t * (end[j] - channel)))
  }
  return palette.at(-1)[1]
}

// Compute the field once per history. Interpolation is visual only. The
// dial still selects actual closes and the warning counts remain untouched.
export function sensorField(rows) {
  const scores = rows.map(row =>
    Array.from({ length: LANES }, (_, lane) => scoreAt(row, lane))
  )
  const samples = (rows.length - 1) * SUBDIVISIONS + 1
  const heat = new Float32Array(samples * LANES)
  const colors = new Array(samples * LANES)
  const consensus = new Float32Array(samples)
  const warnings = new Float32Array(samples)
  for (let sample = 0; sample < samples; sample++) {
    const position = sample / SUBDIVISIONS
    const left = Math.min(rows.length - 2, Math.floor(position))
    const right = left + 1
    const u = position - left
    const blend = u * u * (3 - 2 * u)
    let total = 0
    for (let lane = 0; lane < LANES; lane++) {
      const value = scores[left][lane] * (1 - blend) + scores[right][lane] * blend
      heat[sample * LANES + lane] = brightness(-value / 1000)
      colors[sample * LANES + lane] = scoreColor(value)
      total += value
    }
    consensus[sample] = brightness(-total / (1000 * LANES))
    warnings[sample] = (rows[left].affected * (1 - blend) + rows[right].affected * blend) / LANES
  }
  return { heat, colors, consensus, warnings }
}
