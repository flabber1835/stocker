import { createDisc } from "./disc.mjs"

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
  const currentRows = JSON.stringify([rows, empty, label])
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
      if (column === "Action" || column === "Trade") {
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
const marketClock = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hourCycle: "h23",
  hour: "2-digit",
  minute: "2-digit"
})

function due(nextOpen) {
  const now = Object.fromEntries(marketClock.formatToParts().map((p) => [p.type, p.value]))
  return [now.year, now.month, now.day].join("-") + "T" + now.hour + ":" + now.minute >= nextOpen + "T17:20"
}

function slotRow({ symbol, action, cooldown, company }) {
  if (cooldown) return ["----", cooldown + (cooldown === 1 ? " session" : " sessions"), "COOL"]
  if (!symbol) return ["----", "Cash", "-"]
  return [symbol, company ?? "-", action]
}

function show(view) {
  const { days, session, nextOpen, target, attention, slots, activity } = view
  const n = days.at(-1).affected
  el("votes").textContent = n + "/60 warnings"
  el("votes").classList.toggle("warn", n > 0)
  time.dateTime = session
  time.textContent = "Model " + session
  el("target").textContent = percent.format(target) + " target"
  el("plan").textContent = "Next open " + nextOpen
  el("status").textContent = attention
    ? "Close needs review"
    : due(nextOpen)
      ? "Waiting for the " + nextOpen + " close"
      : ""
  table("slots", ["Ticker", "", "Trade"], slots.map(slotRow), "", "Model positions for " + nextOpen)
  table(
    "fills",
    ["Date", "Ticker", "Action", "Shares"],
    activity.map((row) => [row.day, row.symbol, row.side, row.shares]),
    "No recent model activity",
    "Model share changes"
  )
  el("display").hidden = false
  disc(days)
}

let pending = false,
  observed = 0
function unavailable() {
  disc([])
  el("display").hidden = true
  el("votes").textContent = ""
  el("status").textContent = "No current model data"
  const canvas = document.querySelector("canvas")
  canvas.getContext("2d").clearRect(0, 0, canvas.width, canvas.height)
}

async function refresh() {
  if (document.hidden || pending) return
  if (observed && Date.now() - observed >= 45 * 60000) unavailable()
  pending = true
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 10000)
  try {
    const response = await fetch("/view.json", { cache: "no-store", signal: controller.signal })
    if (!response.ok) throw Error()
    const view = await response.json()
    const stamp = Date.parse(view.observed)
    if (!Number.isFinite(stamp) || stamp < observed) throw Error()
    show(view)
    observed = stamp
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
