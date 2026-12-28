import { createDisc } from "./disc.mjs"
import { readout } from "./readout.mjs"

// Keep the table and exact-share behavior of the Paper display.
const el = (id) => document.getElementById(id)
const text = (tag, value) => {
  const node = document.createElement(tag)
  node.textContent = value
  return node
}

function shares(value, line, ticker) {
  if (value.length <= 7) return text("td", value)
  const fraction = value.split(".")[1]
  if (!fraction) return text("td", value)
  const digits = Math.max(0, Math.min(3, 5 - value.indexOf(".")))
  const format = new Intl.NumberFormat("en-US", { useGrouping: false, maximumFractionDigits: digits })
  const short = Number(value) < 0.001 ? "<0.001" : "≈" + format.format(value)
  const cell = document.createElement("td")
  const button = text("button", short)
  button.type = "button"
  button.setAttribute("aria-label", ticker + " " + short + " shares, exact quantity")
  button.setAttribute("aria-expanded", "false")
  const detail = document.createElement("tr")
  detail.className = "exact"
  const full = text("td", ticker + " " + value + " shares")
  full.colSpan = 4
  detail.append(full)
  button.onclick = () => {
    if (detail.isConnected) detail.remove()
    else line.after(detail)
    button.setAttribute("aria-expanded", String(detail.isConnected))
  }
  cell.append(button)
  return cell
}

// Preserve expanded quantity details
// across polls when the rows have not changed.
const lastRows = new WeakMap()
function table(id, columns, rows, empty, label) {
  const host = el(id)
  const currentRows = JSON.stringify([columns, rows, empty, label])
  if (lastRows.get(host) === currentRows) return
  if (!rows.length) {
    lastRows.delete(host)
    return host.replaceChildren(text("p", empty))
  }
  const tab = document.createElement("table")
  tab.setAttribute("aria-label", label)
  if (id === "fills") tab.createCaption().textContent = label
  const heading = tab.createTHead().insertRow()
  for (const column of columns) {
    const cell = text("th", column)
    if (!column) cell.setAttribute("aria-label", "Company")
    heading.append(cell)
  }
  const body = tab.createTBody()
  for (const values of rows) {
    const line = body.insertRow()
    for (const [i, value] of values.entries()) {
      const column = columns[i]
      const cell = column === "Shares" ? shares(value, line, values[1]) : text("td", value)
      if (column === "Action" || (id === "slots" && i === 2)) {
        line.className = value.toLowerCase()
        cell.replaceChildren(text("span", value))
      }
      line.append(cell)
    }
  }
  host.replaceChildren(tab)
  lastRows.set(host, currentRows)
}

const disc = createDisc(document.querySelector("canvas"))
const time = document.querySelector("time")
const percent = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 2 })

function slotRow({ symbol, action, cooldown, company }) {
  if (cooldown) return ["----", cooldown + (cooldown === 1 ? " session" : " sessions"), "COOL"]
  if (!symbol) return ["----", "Cash", "-"]
  return [symbol, company ?? "-", action]
}

function show(view) {
  const { days, session, target, risk, slots, activity } = view
  const info = readout(view)
  for (const key of ["votes", "peer", "rates", "warning", "checked", "opening", "plan", "status", "omission"])
    el(key).textContent = info[key]
  el("votes").classList.toggle("warn", days.at(-1).affected > 0)
  el("peer").classList.toggle("warn", risk.peer)
  el("rates").classList.toggle("warn", risk.rates)
  el("warning").classList.toggle("warn", risk.warned)
  el("opening").classList.toggle("warn", info.late)
  time.dateTime = session
  time.textContent = "Model " + session
  el("target").textContent = percent.format(target) + " target"
  table("slots", ["Ticker", "", info.passed ? "Prior" : "Plan"], slots.map(slotRow), "", info.plan)
  table(
    "fills",
    ["Date", "Ticker", "Action", "Shares"],
    activity.map((row) => [row.day, row.symbol, row.side, row.shares]),
    info.omission ? "No confirmed changes to show" : "No recent model activity",
    info.activityLabel
  )
  el("display").hidden = false
  el("reading").hidden = false
  disc(days)
}

let pending = false,
  observed = 0,
  latest,
  timer

// Update labels at the exchange minute boundary, independently of network polls.
function tick() {
  clearTimeout(timer)
  if (!latest || document.hidden) return
  try {
    show(latest)
    timer = setTimeout(tick, Math.min(60000 - (Date.now() % 60000), observed + 45 * 60000 - Date.now()))
  } catch {
    unavailable()
  }
}
function unavailable() {
  clearTimeout(timer)
  latest = undefined
  disc([])
  el("display").hidden = true
  el("reading").hidden = true
  el("status").textContent = "No current model data"
  const canvas = document.querySelector("canvas")
  canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height)
}

async function refresh() {
  if (latest) tick()
  if (document.hidden || pending) return
  pending = true
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 10000)
  try {
    const response = await fetch("/view.json", { cache: "no-store", signal: controller.signal })
    if (!response.ok) throw Error()
    const view = await response.json()
    const stamp = Date.parse(view.observed)
    if (!Number.isFinite(stamp) || stamp < observed) throw Error()
    observed = stamp
    latest = view
    tick()
  } catch {
    unavailable()
  } finally {
    clearTimeout(timeout)
    pending = false
  }
}
document.addEventListener("visibilitychange", refresh)
window.addEventListener("pageshow", refresh)
setInterval(refresh, 60000)
refresh()
