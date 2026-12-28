import { open, readFile } from "node:fs/promises"
import { createServer } from "node:http"
import { isAbsolute } from "node:path"
import { companyLabels } from "../mobile/names.mjs"

const assets = new Map([
  ["/", ["index.html", "text/html; charset=utf-8"]],
  ["/theme.css", ["../mobile/theme.css", "text/css"]],
  ["/mobile.css", ["../mobile/mobile.css", "text/css"]],
  ["/C64_Pro_Mono-STYLE.woff2", ["../mobile/C64_Pro_Mono-STYLE.woff2", "font/woff2"]],
  ["/app.css", ["app.css", "text/css"]],
  ["/app.mjs", ["app.mjs", "text/javascript"]],
  ["/readout.mjs", ["readout.mjs", "text/javascript"]],
  ["/disc.mjs", ["disc.mjs", "text/javascript"]],
  ["/motion.mjs", ["motion.mjs", "text/javascript"]],
  ["/icon.svg", ["icon.svg", "image/svg+xml"]],
  ["/app.webmanifest", ["app.webmanifest", "application/manifest+json"]]
])
const headers = {
  "Cache-Control": "no-store",
  "Content-Security-Policy":
    "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff"
}

function shape(value, fields) {
  const keys = fields.split(" ")
  return (
    !!value &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    Object.keys(value).length === keys.length &&
    keys.every((key) => Object.hasOwn(value, key))
  )
}
const ticker = (value) => typeof value === "string" && /^[A-Z0-9./_-]{1,24}$/.test(value)
const date = (value) =>
  typeof value === "string" &&
  /^\d{4}-\d{2}-\d{2}$/.test(value) &&
  Number.isFinite(Date.parse(value)) &&
  new Date(value).toISOString().startsWith(value)
const list = (values, size) =>
  Array.isArray(values) && values.length === size && Object.keys(values).length === size

function fresh(value, now) {
  if (
    typeof value !== "string" ||
    !/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,9})?(?:Z|\+00:00)$/.test(value) ||
    !date(value.slice(0, 10))
  )
    return false
  const age = now - Date.parse(value)
  return age >= -30000 && age < 45 * 60000
}

function ballot(row, i, days) {
  return (
    shape(row, "date first affected scores") &&
    date(row.date) &&
    (!i || days[i - 1].date < row.date) &&
    Number.isSafeInteger(row.first) &&
    row.first >= 0 &&
    list(row.scores, 60) &&
    row.scores.every(Number.isSafeInteger) &&
    row.affected === row.scores.filter((score) => score < -2000).length
  )
}

function slot(row) {
  if (
    !shape(row, "symbol action cooldown") ||
    !Number.isSafeInteger(row.cooldown) ||
    row.cooldown < 0 ||
    row.cooldown > 21
  )
    return false
  if (row.symbol === null) return row.action === (row.cooldown ? "COOL" : "-")
  return (
    ticker(row.symbol) && !row.cooldown && ["HOLD", "OPEN", "CLOSE", "ADD", "TRIM", "-"].includes(row.action)
  )
}

export function validView(view, now = Date.now()) {
  if (!shape(view, "session nextOpen target attention observed days slots activity risk activityGap rebalance"))
    return false
  const { session, nextOpen, target, attention, observed, days, slots, activity, risk, activityGap, rebalance } = view
  return (
    date(session) &&
    date(nextOpen) &&
    nextOpen > session &&
    fresh(observed, now) &&
    session <= observed.slice(0, 10) &&
    typeof attention === "boolean" &&
    shape(risk, "peer rates warned") &&
    typeof risk.peer === "boolean" &&
    typeof risk.rates === "boolean" &&
    risk.warned === (risk.peer || risk.rates) &&
    (activityGap === null || (date(activityGap) && activityGap <= session)) &&
    (rebalance === "none" ||
      (target > 0 && (rebalance === "band" || (rebalance === "resizeConflict" && attention)))) &&
    Number.isFinite(target) &&
    target >= 0 &&
    target <= 1 &&
    list(days, 16) &&
    days.every(ballot) &&
    days.at(-1).date === session &&
    list(slots, 20) &&
    slots.every(slot) &&
    Array.isArray(activity) &&
    activity.length <= 60 &&
    list(activity, activity.length) &&
    activity.every(
      (row, i) =>
        shape(row, "day symbol side shares") &&
        date(row.day) &&
        row.day <= (i ? activity[i - 1].day : session) &&
        ticker(row.symbol) &&
        ["BUY", "SELL"].includes(row.side) &&
        typeof row.shares === "string" &&
        /^\d{1,30}(\.\d{1,30})?$/.test(row.shares) &&
        Number(row.shares) > 0
    )
  )
}

async function snapshot(path) {
  const file = await open(path, "r")
  try {
    const info = await file.stat()
    if (!info.isFile() || info.size > 128 * 1024) return null
    const data = JSON.parse(await file.readFile("utf8"))
    return validView(data) ? data : null
  } finally {
    await file.close()
  }
}

export function settings(env) {
  const {
    STOCKER_MOBILE_LOGIN: login,
    STOCKER_MOBILE_ORIGIN: origin,
    STOCKER_MOBILE_VIEW: path,
    STOCKER_MOBILE_SEC_CONTACT: secContact
  } = env
  const url = new URL(origin)
  if (
    url.protocol !== "https:" ||
    url.origin !== origin ||
    url.port !== "8444" ||
    !url.hostname.endsWith(".ts.net") ||
    !login?.trim() ||
    !isAbsolute(path)
  )
    throw Error("Check private Aegis Max display settings")
  return { origin, login, host: url.host, path, secContact }
}

export function displayServer(config) {
  const server = createServer({ requestTimeout: 15000, headersTimeout: 10000 }, async (req, res) => {
    const reply = (status, data = "", type = "text/plain") =>
      res.writeHead(status, { ...headers, "Content-Type": type }).end(data)
    const h = req.headers
    if (
      req.socket.remoteAddress !== "127.0.0.1" ||
      h.host !== config.host ||
      h["tailscale-user-login"] !== config.login ||
      (h.origin !== undefined && h.origin !== config.origin)
    )
      return reply(403)
    if (req.method !== "GET") return reply(405)
    try {
      if (req.url === "/view.json") {
        const view = await snapshot(config.path)
        if (!view) return reply(503)
        label(view)
        return reply(200, JSON.stringify(view), "application/json")
      }
      const asset = assets.get(req.url)
      if (!asset) return reply(404)
      return reply(200, await readFile(new URL(asset[0], import.meta.url)), asset[1])
    } catch {
      return reply(503)
    }
  })
  const label = companyLabels(server, config.secContact)
  return server
}

if (import.meta.main) displayServer(settings(process.env)).listen(8186, "127.0.0.1")
