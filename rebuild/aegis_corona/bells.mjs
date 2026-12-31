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

// A fresh read of a stale broker point cannot restart its clock. Overnight the
// latest regular close is valid only until the next exchange opening.
export function sessionUntil(value, checked, now) {
  if (!value || Object.keys(value).sort().join(" ") !== "cents date kind timestamp" ||
      !Number.isSafeInteger(value.cents) || !Number.isSafeInteger(value.timestamp) ||
      !Number.isSafeInteger(checked) || checked > now || now - checked >= 360000) return null
  const next = bells(now)
  if (!next) return null
  const boundary = instants[instants.indexOf(next.at) - 1]
  if (!boundary || checked < boundary || value.date !== new Date(boundary).toISOString().slice(0, 10)) return null
  const stamp = value.timestamp
  if (next.open) {
    if (value.kind !== "intraday" || stamp < boundary || stamp > checked ||
        stamp % 60000 !== 0 || now - stamp >= 360000) return null
    return Math.min(stamp + 360000, next.at)
  }
  return value.kind === "close" && stamp === boundary ? Math.min(checked + 360000, next.at) : null
}
