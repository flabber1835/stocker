export const SUBDIVISIONS = 32
const sweep = 322.5
const bins = 8192

// The projector supplies strictly increasing ISO dates. Measure the calendar
// from the last accepted close, independently of the phone's clock and zone.
export function calendar(rows) {
  const sessions = rows.map(row => new Date(row.date + "T00:00:00Z")).reverse()
  const days = sessions.map(date => (sessions[0] - date) / 86400000)
  const stops = days.map(age => sweep * age / days.at(-1))
  const last = stops.length - 1

  // In newest-first order, the session after a break is the newer of the
  // two closes bordering the gap. Leave room for labels at both endpoints.
  const labels = new Set([0])
  let previous = 0
  for (let i = 1; i < last; i++) {
    if (days[i + 1] - days[i] === 1 || stops[i] - previous < 35 || sweep - stops[i] < 35) continue
    labels.add(i)
    previous = stops[i]
  }
  labels.add(last)

  // Degrees counterclockwise from noon. Never select an invented session
  // inside a weekend, holiday or the short seam to the right of noon.
  function nearest(degrees) {
    if (degrees > (360 + sweep) / 2) return 0
    for (let i = 1; i <= last; i++) {
      if (degrees <= (stops[i - 1] + stops[i]) / 2) return i - 1
    }
    return last
  }

  // The canvas samples interpolated light in chronological order, oldest
  // first. Compute the mapping once per history instead of per frame.
  const samples = new Uint16Array(bins)
  let older = 1
  for (let i = 0; i < bins; i++) {
    const degrees = i * 360 / bins
    if (degrees > sweep) {
      samples[i] = (last - nearest(degrees)) * SUBDIVISIONS
      continue
    }
    while (degrees > stops[older]) older++
    const fraction = (degrees - stops[older - 1]) / (stops[older] - stops[older - 1])
    samples[i] = Math.round((last - (older - 1 + fraction)) * SUBDIVISIONS)
  }

  // Canvas atan2 angles run clockwise from the right. Offset a quarter turn
  // to noon and wrap using the power-of-two lookup size.
  function slot(angle) {
    return samples[Math.round(-angle * bins / (2 * Math.PI) - bins / 4) & (bins - 1)]
  }
  return { stops, nearest, slot, days, sessions, labels }
}

// A caption for the artwork only. Scores use thousandths of a percentage point.
export function describe(rows) {
  const { affected, scores } = rows.at(-1)
  const prior = rows.at(-2).affected
  if (affected >= 40 && affected - prior >= 20) return "Shocked"
  if (affected >= 20) return "Stressed"
  if (prior >= 20) return "Stabilizing"
  if (affected >= 6 || scores.filter(value => value < -1500).length >= 20) return "Fragile"
  if (rows.slice(-5, -1).some(row => row.affected >= 20)) return "Recovering"
  if (scores.filter(value => value > 2000).length >= 40) return "Overheated"
  if (scores.filter(value => value > 1000).length >= 30) return "Warming"
  return "Calm"
}
