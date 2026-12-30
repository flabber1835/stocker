// Offline only. A matching receipt never resolves broker uncertainty or authorizes trading.
import { pathToFileURL } from "node:url"
import { day, recoveryEvidence, timestamp } from "../aegis_watch/backups.mjs"

function report(reason, point) {
  return { status: reason === "matched" ? "covered" : "uncovered", reason, ...point, trading_enabled: false }
}

export async function inspect(args, now = Date.now()) {
  if (!Array.isArray(args) || args.length !== 4 || !args.every(x => typeof x === "string"))
    return report("invalid_input")
  const [root, close, opening, event] = args
  if (event === "UNKNOWN") return report("reconciliation_required")
  let last
  try {
    const match = /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,7}))?Z$/.exec(event)
    if (!match || !Number.isSafeInteger(now) ||
        ![close, opening].every(value => day(value) && !value.startsWith("0000") && value <= event.slice(0, 10)))
      return report("invalid_input")
    last = timestamp(match[1] + "." + (match[2] ?? "").padEnd(7, "0") + "Z")
    if (last > BigInt(now) * 10_000n) return report("invalid_input")
  } catch {
    return report("invalid_input")
  }

  const point = await recoveryEvidence(root, now)
  if (!point) return report("unverified_evidence")
  if (point.close !== close || point.opening !== opening) return report("session_mismatch", point)
  if (timestamp(point.started_utc) < last) return report("backup_predates_event", point)
  return report("matched", point)
}

if (import.meta.main ?? (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url)) {
  const result = await inspect(process.argv.slice(2))
  console.log(JSON.stringify(result))
  process.exitCode = result.status === "covered" ? 0 : 1
}
