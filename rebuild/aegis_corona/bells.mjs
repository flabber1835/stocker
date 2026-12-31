import { createHash } from "node:crypto"
import { readFileSync } from "node:fs"

// Pinned XNYS sessions in calendar.json, checked against closing_calendar in CI.
// If unavailable or altered, omit the countdown without interrupting host status.
const start = Date.parse("2024-01-01T00:00:00-05:00")
const expected = "0d3604cb23c27328ecf21b381a7d71407e372f8b74d4bd16c2f50c0ca2c4870f"

function schedule() {
  try {
    const text = readFileSync(new URL("./calendar.json", import.meta.url), "utf8").replaceAll("\r\n", "\n")
    if (createHash("sha256").update(text).digest("hex") === expected) return Object.freeze(JSON.parse(text))
  } catch {
    // No weekday approximation or remote lookup.
  }
  return []
}

const instants = schedule()

// Find the first strictly future bell. Even indices open a session, odd ones close it.
export function bells(now) {
  if (!Number.isSafeInteger(now) || now < start) return null
  let low = 0, high = instants.length
  while (low < high) {
    const mid = Math.floor((low + high) / 2)
    if (instants[mid] <= now) low = mid + 1
    else high = mid
  }
  return low === instants.length ? null : { open: low % 2 === 1, at: instants[low] }
}
