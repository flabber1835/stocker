// In each period, sit on the latest data, retreat by eight closes and return.
// Sample elapsed time rather than integrating frame counts or running intervals.
export const period = 5000
export const stepMs = 150
export const depth = 8
export const rest = period - 2 * depth * stepMs

export function phase(elapsed, reduced = false) {
  const ms = reduced ? 0 : Math.max(0, elapsed)
  const yaw = (4.4 + (2 * Math.PI * (ms % 90000)) / 90000) % (2 * Math.PI)
  const tick = Math.max(0, ((ms % period) - rest) / stepMs)
  const leg = Math.floor(tick)
  const start = depth - Math.abs(depth - leg)
  const end = depth - Math.abs(depth - leg - 1)
  const t = Math.min(1, (tick - leg) / 0.78)
  const age = start + (end - start) * t * t * (3 - 2 * t)
  const back = Math.round(age)
  // Offset is the displacement of the selected ring, in ring widths.
  return { yaw, back, offset: age - back }
}

// A new helper inherits the retired helper's lane on the next close.
// Every ring retains all 60 votes. Continuing helpers stay in their lanes.
export function scoreAt(row, lane) {
  return row.scores[(((lane - row.first) % 60) + 60) % 60]
}
