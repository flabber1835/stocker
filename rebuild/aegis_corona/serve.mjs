// Reuse the owner-only 5.5 HTTP server and its independent heartbeat.
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { bells } from "./bells.mjs"
import * as face from "./face.mjs"
import { validPortrait } from "./portrait.mjs"

const support = "C:\\ProgramData\\AegisMaxRoth55"
const installed = fileURLToPath(import.meta.url) === join(support, "corona", "serve.mjs")
const { createDisplay, readDisplayText } = await import(installed ? "../display.mjs" : "../aegis_roth/display.mjs")

async function record(path, limit) {
  const text = await readDisplayText(path, limit)
  const row = JSON.parse(text)
  if (JSON.stringify(row) !== text) throw Error("Invalid display evidence")
  return row
}

// Between the collection deadline and the next observer tick, the previously
// current status can still be fresh. Never extend the model through that gap.
function deadlineAfter(close) {
  const next = bells(Date.parse(close + "T23:59:59Z"))
  const end = next && bells(next.at)
  return end?.open ? end.at + 45 * 60_000 : null
}

async function projected(root, status, deadline) {
  if (status.close !== status.due) return null
  try {
    const path = join(root, "published.json")
    const before = await record(path, 4096)
    const row = await record(join(root, "portrait.json"), 65536)
    const after = await record(path, 4096)
    if (JSON.stringify(before) === JSON.stringify(after) &&
        (deadline === null || row.deadline === deadline) && validPortrait(row, status, after, Date.now())) return row
  } catch {
    // A missing or changing projection cannot take down the status page.
  }
  return null
}

export function createServer58({ origin, login, root }, boot, renderer = face) {
  if (!Number.isSafeInteger(boot) || boot <= 0) throw Error("Missing boot")
  return createDisplay({ origin, login, root }, {
    boot,
    async render(status, key) {
      const deadline = deadlineAfter(status.close)
      const row = await projected(root, status, deadline)
      const now = Date.now()
      const due = deadline ?? row?.deadline ?? Infinity
      const overdue = status.close !== status.due || now >= due
      const expires = Math.min(status.observed + 150000, overdue ? Infinity : due)
      const portrait = row && !overdue ? { days: row.days, slots: row.slots } : null
      if (now >= expires) throw Error("Expired status")
      const body = await renderer.renderFace({ status, portrait, now, bell: bells(now), key, overdue, expires })
      return { body, expires }
    },
    missing: key => renderer.renderMissing(key)
  })
}

if (import.meta.main) {
  try {
    if (!installed || process.argv.length !== 3 || !/^[1-9]\d{0,15}$/.test(process.argv[2])) throw Error()
    const { origin, login } = await record(join(support, "settings.json"), 8192)
    const root = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth55"
    createServer58({ origin, login, root }, Number(process.argv[2])).listen(8186, "127.0.0.1")
  } catch {
    process.exitCode = 58
  }
}
