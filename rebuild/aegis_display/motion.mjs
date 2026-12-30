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

// All light shares the same hue. Older scores still shape the strands.
const palette = [
  [-2000, [255, 12, 9]],
  [-1350, [250, 12, 34]],
  [-700, [225, 14, 96]],
  [0, [123, 42, 255]],
  [780, [53, 74, 255]],
  [1350, [18, 83, 255]],
  [2000, [11, 70, 255]],
  [2600, [12, 50, 246]]
]

function scoreColor(score) {
  for (let i = 1; i < palette.length; i++) {
    const [high, end] = palette[i]
    if (score > high) continue
    const [low, start] = palette[i - 1]
    const t = Math.max(0, (score - low) / (high - low))
    return start.map((channel, j) => Math.round(channel + t * (end[j] - channel)))
  }
  return palette.at(-1)[1]
}

function stress(rows) {
  const [oldest, prior, latest] = rows.slice(-3).map(row =>
    row.scores.reduce((sum, score) => sum + score, 0) / LANES
  )
  const weighted = (oldest + 3 * prior + 6 * latest) / 10
  // Falling scores mean rising stress. Saturate at a one-point move.
  const trend = Math.max(-1, Math.min(1, (oldest - latest) / 1000))
  return { color: scoreColor(weighted), trend }
}

// Compute the field once per history. Interpolation is visual only.
// The warning counts remain untouched.
export function sensorField(rows) {
  const scores = rows.map(row =>
    Array.from({ length: LANES }, (_, lane) => scoreAt(row, lane))
  )
  const samples = (rows.length - 1) * SUBDIVISIONS + 1
  const heat = new Float32Array(samples * LANES)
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
      total += value
    }
    consensus[sample] = brightness(-total / (1000 * LANES))
    warnings[sample] = (rows[left].affected * (1 - blend) + rows[right].affected * blend) / LANES
  }
  return { heat, consensus, warnings, ...stress(rows) }
}
