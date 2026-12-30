export const SUBDIVISIONS = 32
const sweep = 322.5
const bins = 8192

// Measure elapsed UTC days back from the latest accepted close.
export function lightSampler(rows) {
  const sessions = rows.map(row => new Date(row.date + "T00:00:00Z")).reverse()
  const days = sessions.map(date => (sessions[0] - date) / 86400000)
  const stops = days.map(age => sweep * age / days.at(-1))
  const last = stops.length - 1

  // The canvas samples interpolated light in chronological order, oldest
  // first. Compute the mapping once per history instead of per frame.
  const samples = new Uint16Array(bins)
  let older = 1
  for (let i = 0; i < bins; i++) {
    const degrees = i * 360 / bins
    if (degrees > sweep) {
      // Use the closer endpoint in the gap between oldest and latest.
      samples[i] = degrees > (360 + sweep) / 2 ? last * SUBDIVISIONS : 0
      continue
    }
    while (degrees > stops[older]) older++
    const fraction = (degrees - stops[older - 1]) / (stops[older] - stops[older - 1])
    samples[i] = Math.round((last - (older - 1 + fraction)) * SUBDIVISIONS)
  }

  // Canvas atan2 angles run clockwise from the right. Offset a quarter turn
  // to the top and wrap using the power-of-two lookup size.
  return function slot(angle) {
    return samples[Math.round(-angle * bins / (2 * Math.PI) - bins / 4) & (bins - 1)]
  }
}
