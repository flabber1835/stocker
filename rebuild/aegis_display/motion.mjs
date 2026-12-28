// The newest of the eight completed sessions is always at the rim.
export function rings(days) {
  return days.slice(-8)
}

// Elapsed time controls only the angle. One helper lane passes per second.
export function yawAt(elapsed, reduced = false) {
  const ms = reduced ? 0 : Math.max(0, elapsed)
  const full = 2 * Math.PI
  return (4.4 + full * ((ms % 60000) / 60000)) % full
}

// A new helper inherits the retired helper's lane on the next close.
// Every ring retains all 60 votes. Continuing helpers stay in their lanes.
export function scoreAt(row, lane) {
  return row.scores[(((lane - row.first) % 60) + 60) % 60]
}
