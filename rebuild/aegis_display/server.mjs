import { open, readFile } from "node:fs/promises"
import { createServer } from "node:http"
import { isAbsolute } from "node:path"
import { account, current, eastern, shelfLife } from "./readout.mjs"
import { companyLabels } from "../mobile/names.mjs"
import { configure, monitor, route } from "./max_push.mjs"

const assets = new Map([
  ["/", ["index.html", "text/html; charset=utf-8"]],
  ["/theme.css", ["../mobile/theme.css", "text/css"]],
  ["/mobile.css", ["../mobile/mobile.css", "text/css"]],
  ["/C64_Pro_Mono-STYLE.woff2", ["../mobile/C64_Pro_Mono-STYLE.woff2", "font/woff2"]],
  ["/app.css", ["app.css", "text/css"]],
  ["/app.mjs", ["app.mjs", "text/javascript"]],
  ["/push_ui.mjs", ["push_ui.mjs", "text/javascript"]],
  ["/push_worker.js", ["push_worker.js", "text/javascript"]],
  ["/readout.mjs", ["readout.mjs", "text/javascript"]],
  ["/forum.svg", ["../mobile/forum.svg", "image/svg+xml"]],
  ["/calendar.mjs", ["calendar.mjs", "text/javascript"]],
  ["/corona.mjs", ["corona.mjs", "text/javascript"]],
  ["/dial.mjs", ["dial.mjs", "text/javascript"]],
  ["/holdings.mjs", ["holdings.mjs", "text/javascript"]],
  ["/motion.mjs", ["motion.mjs", "text/javascript"]],
  ["/icon.svg", ["icon.svg", "image/svg+xml"]],
  ["/app.webmanifest", ["app.webmanifest", "application/manifest+json"]]
])
const headers = {
  "Cache-Control": "no-store",
  "Content-Security-Policy":
    "default-src 'self'; worker-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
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
  return current(Date.parse(value), now)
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

const quantity = (value) =>
  typeof value === "string" && /^\d{1,30}(\.\d{1,30})?$/.test(value) && Number(value) > 0
const paperSymbol = (value) => typeof value === "string" && /^[A-Z][A-Z0-9.-]{0,14}$/.test(value)
const bounded = (rows, limit) => Array.isArray(rows) && rows.length <= limit && list(rows, rows.length)

function order(row) {
  if (!shape(row, "symbol side amount unit conditional") || !paperSymbol(row.symbol)) return false
  if (row.side === "SELL")
    return row.unit === "SHARES" && row.conditional === false && quantity(row.amount)
  return (
    row.side === "BUY" &&
    row.unit === "USD" &&
    typeof row.conditional === "boolean" &&
    (quantity(row.amount) || (row.conditional && row.amount === null))
  )
}

function broker(paper, opening, now) {
  if (paper === null) return true
  if (!shape(paper, "observed first positions fills plan")) return false
  const { observed, first, positions, fills, plan } = paper
  if (!fresh(observed, now) || !/T\d\d:\d\d:\d\dZ$/.test(observed)) return false
  const last = eastern(Math.min(Date.parse(observed), now)).slice(0, 10)
  return (
    date(first) && first <= opening &&
    bounded(positions, 32) &&
    (last >= first || !positions.length) &&
    positions.every(row => shape(row, "symbol shares") && paperSymbol(row.symbol) && quantity(row.shares)) &&
    new Set(positions.map(row => row.symbol)).size === positions.length &&
    bounded(fills, 60) &&
    fills.every((row, i) =>
      shape(row, "day symbol side shares") &&
      date(row.day) && row.day >= first && row.day <= (i ? fills[i - 1].day : last) &&
      paperSymbol(row.symbol) && ["BUY", "SELL"].includes(row.side) && quantity(row.shares)
    ) &&
    shape(plan, "status opening orders") && plan.opening === opening &&
    ["ready", "pending", "blocked", "past", "unavailable"].includes(plan.status) &&
    bounded(plan.orders, plan.status === "ready" ? 64 : 0) && plan.orders.every(order) &&
    new Set(plan.orders.map(row => row.side + "/" + row.symbol)).size === plan.orders.length
  )
}

export function validView(view, now = Date.now()) {
  if (!shape(view, "session nextOpen target attention observed days slots risk rebalance reviews paper"))
    return false
  const { session, nextOpen, target, attention, observed, days, slots, risk, rebalance, reviews, paper } = view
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
    shape(reviews, "actions issuers cusips other") &&
    Object.values(reviews).every(count => Number.isSafeInteger(count) && count >= 0 && count <= 100000) &&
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
    broker(paper, nextOpen, now)
  )
}

async function snapshot(path) {
  const file = await open(path, "r")
  try {
    const info = await file.stat()
    if (!info.isFile() || info.size > 128 * 1024) return null
    const data = JSON.parse(await file.readFile("utf8"))
    const now = Date.now()
    // Expiring broker evidence must not blank a separately fresh model.
    const observed = data?.paper?.observed
    if (typeof observed === "string" && now - Date.parse(observed) >= shelfLife) data.paper = null
    if (!validView(data, now)) return null
    data.paper = account(data, now)
    return data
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

export function displayServer(config, push = null) {
  const cycle = push && monitor(push, () => snapshot(config.path))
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
    try {
      if (push && (req.url === "/alerts.json" || req.url.startsWith("/alerts/")))
        return await route(req, reply, config.origin, push, cycle)
      if (req.method !== "GET") return reply(405)
      if (req.url === "/view.json") {
        const view = await snapshot(config.path)
        if (!view) return reply(503)
        if (cycle) await cycle.applyStatus(view)
        label(view)
        if (view.paper) label({ slots: [...view.paper.positions, ...view.paper.plan.orders] })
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
  if (push) server.once("listening", () => {
    const timer = setInterval(cycle.tick, 20000).unref()
    server.once("close", () => clearInterval(timer))
    void cycle.tick()
  })
  return server
}

if (import.meta.main) {
  const config = settings(process.env)
  displayServer(config, await configure(process.env, config)).listen(8186, "127.0.0.1")
}
