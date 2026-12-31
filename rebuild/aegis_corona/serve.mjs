// Reuse the owner-only 5.5 HTTP server and its independent heartbeat.
import { join } from "node:path"
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { bells, sessionUntil } from "./bells.mjs"
import * as face from "./face.mjs"
import { createWelcome } from "./welcome.mjs"
import { validPortrait } from "./portrait.mjs"

const assets = new Map()
assets.set("/welcome-worker.js", {
  type: "text/javascript; charset=utf-8", body: readFileSync(new URL("welcome-worker.js", import.meta.url))
})
for (const size of [32, 180, 192, 512]) {
  const name = "palace-" + size + ".png"
  assets.set("/" + name, { type: "image/png", body: readFileSync(new URL(name, import.meta.url)) })
}
assets.set("/palace.webmanifest", {
  type: "application/manifest+json",
  body: JSON.stringify({
    name: face.appName, short_name: face.appName, start_url: "/", scope: "/", display: "standalone",
    theme_color: "#020309", background_color: "#020309",
    icons: [192, 512].map(size => ({
      src: "/palace-" + size + ".png", sizes: size + "x" + size, type: "image/png"
    }))
  })
})

const support = "C:\\ProgramData\\AegisMaxRoth55"
const installed = fileURLToPath(import.meta.url) === join(support, "corona", "serve.mjs")
const { createDisplay, readDisplayText } = await import(installed ? "./server.mjs" : "../aegis_roth/display.mjs")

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

export function createServer58({ origin, login, root }, boot, renderer = face, sender = null) {
  if (!Number.isSafeInteger(boot) || boot <= 0) throw Error("Missing boot")
  return createDisplay({ origin, login, root }, {
    boot, assets, sender,
    async render(status, key, snapshot) {
      const deadline = deadlineAfter(status.close)
      const row = await projected(root, status, deadline)
      let health = null
      try {
        const evidence = await record(join(root, "monitor.json"), 2048)
        if (evidence?.version === 1 && evidence.boot === boot && evidence.nonce === status.nonce &&
            evidence.observed === status.observed && evidence.close === status.close) health = evidence
      } catch { /* A previous support revision may have no separate monitor record. */ }
      const read = row && health?.reader !== "hold" ? await latestSession(root, row, status) : null
      const now = Date.now()
      const due = deadline ?? row?.deadline ?? Infinity
      const overdue = status.close !== status.due || now >= due
      const until = !overdue && read ? sessionUntil(read.value, read.checked, now) : null
      const session = until ? { kind: read.value.kind, cents: read.value.cents, date: read.value.date } : null
      const expires = Math.min(status.observed + 150000, overdue ? Infinity : due, until ?? Infinity)
      const portrait = row && !overdue ? { days: row.days, slots: row.slots } : null
      if (now >= expires) throw Error("Expired status")
      const input = { status, portrait, now, bell: bells(now), key, overdue, expires, session, health }
      const body = snapshot ? JSON.stringify(renderer.presentation(input)) : await renderer.renderFace(input)
      return { body, expires }
    },
    missing: key => renderer.renderMissing(key)
  })
}

async function latestSession(root, row, status) {
  try {
    const file = join(root, "session.json")
    const read = await record(file, 1024)
    if (Object.keys(read).sort().join(" ") !==
          "boot bound checked close held lineage shared_sha256 source trading value version" ||
        read.version !== 1 || read.boot !== status.boot || read.checked < status.boot ||
        read.trading !== false || read.bound !== false || read.held !== true ||
        read.close !== row.close || read.lineage !== row.lineage ||
        read.shared_sha256 !== row.shared_sha256 || read.source !== status.source ||
        Math.abs(read.value?.cents) >= 999950) return null
    const published = await record(join(root, "published.json"), 4096)
    if (published.close === row.close && published.lineage === row.lineage &&
        published.shared_sha256 === row.shared_sha256 && published.source === status.source &&
        published.held === true && published.trading === false &&
        JSON.stringify(await record(file, 1024)) === JSON.stringify(read)) return read
  } catch {
    // A missing, incomplete or changing account result only suppresses the reels.
  }
  return null
}

if (import.meta.main) {
  try {
    if (!installed || process.argv.length !== 3 || !/^[1-9]\d{0,15}$/.test(process.argv[2])) throw Error()
    const { origin, login } = await record(join(support, "settings.json"), 8192)
    const root = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth55"
    const sender = createWelcome(origin, process.env.AEGIS_WELCOME_KEY)
    delete process.env.AEGIS_WELCOME_KEY
    createServer58({ origin, login, root }, Number(process.argv[2]), face, sender).listen(8186, "127.0.0.1")
  } catch {
    process.exitCode = 58
  }
}
