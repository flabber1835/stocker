import { calendar, describe } from "./calendar.mjs"
import { createCorona } from "./corona.mjs"
import { createDial } from "./dial.mjs"
import { createHoldings } from "./holdings.mjs"
import { readout, eastern, shelfLife } from "./readout.mjs"

// Keep the table and exact-share behavior of the Paper display.
const el = (id) => document.getElementById(id)
const text = (tag, value) => {
  const node = document.createElement(tag)
  node.textContent = value
  return node
}

function shares(value, line, ticker, columns, unit = "") {
  if (value.length <= 7) return text("td", value + unit)
  const fraction = value.split(".")[1]
  if (!fraction) return text("td", value + unit)
  const digits = Math.max(0, Math.min(3, 5 - value.indexOf(".")))
  const format = new Intl.NumberFormat("en-US", { useGrouping: false, maximumFractionDigits: digits })
  const short = Number(value) < 0.001 ? "<0.001" : "≈" + format.format(value)
  const cell = document.createElement("td")
  const button = text("button", short + unit)
  button.type = "button"
  button.setAttribute("aria-label", ticker + " " + short + " shares, exact quantity")
  button.setAttribute("aria-expanded", "false")
  const detail = document.createElement("tr")
  detail.className = "exact"
  const full = text("td", ticker + " " + value + " shares")
  full.colSpan = columns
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
      const sale = column === "Amount" && values[2] === "SELL"
      const cell = column === "Shares" || sale
        ? shares(value, line, values[columns.indexOf("Ticker")], columns.length, sale ? " sh" : "")
        : text("td", value)
      if (column === "Action") {
        line.className = value === "SELL" ? "sell" : "buy"
        cell.replaceChildren(text("span", value))
      }
      line.append(cell)
    }
  }
  host.replaceChildren(tab)
  lastRows.set(host, currentRows)
}

const time = document.querySelector("time")
const percent = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 2 })

// The projection can refresh several times without a new model close.
// Retain the clock selection, animation phase and active tile across polls.
function createPortrait(screen) {
  const canvas = screen.querySelector(".cp-sky")
  const holdings = createHoldings(screen)
  const reduced = matchMedia("(prefers-reduced-motion: reduce)")
  let playing = !reduced.matches, visible = false, seconds = 0, last, frame
  let history, paint, sync, events

  function animate(now) {
    if (last === undefined || now - last >= 49) {
      if (last !== undefined) seconds += Math.min(0.1, (now - last) / 1000)
      last = now
      try {
        paint(seconds)
        holdings.paint(seconds)
      } catch {
        clear()
        return
      }
    }
    frame = requestAnimationFrame(animate)
  }

  function schedule() {
    cancelAnimationFrame(frame)
    last = undefined
    sync?.(playing)
    if (playing && visible && paint && !document.hidden) frame = requestAnimationFrame(animate)
  }
  function toggle() {
    playing = !playing
    schedule()
  }
  reduced.addEventListener("change", () => {
    playing = !reduced.matches
    schedule()
  })
  document.addEventListener("visibilitychange", schedule)
  new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting
    schedule()
  }).observe(screen)

  function clear() {
    screen.hidden = true
    events?.abort()
    history = paint = sync = undefined
    schedule()
    holdings.update([])
    canvas.width = 0
  }

  function update({ days, slots, risk, target, attention }, late) {
    screen.hidden = false
    screen.toggleAttribute("data-review", attention || late)
    screen.querySelector(".cp-amount").textContent = percent.format(target).replace("%", "")
    screen.querySelector(".cp-notice").textContent =
      risk.peer && risk.rates ? "Peer + rate alert" : risk.peer ? "Peer alert" : risk.rates ? "Rate alert" : ""
    holdings.update(slots)
    const key = JSON.stringify(days)
    if (history === key) return
    history = key
    screen.querySelector(".cp-state").textContent = describe(days)
    events?.abort()
    events = new AbortController()
    const scene = calendar(days)
    sync = createDial(screen, scene, toggle, events.signal)
    paint = createCorona(canvas, days, scene.slot)
    paint(seconds)
    schedule()
  }
  return { update, clear }
}

let portrait

// Preserve exact amounts, including sub-cent precision if supplied.
function orderRow({ symbol, company, side, conditional, amount }) {
  let value = amount
  if (side === "BUY") {
    if (amount === null) value = "TBD"
    else {
      const [whole, fraction = ""] = amount.split(".")
      value = "$" + whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + "." + fraction.padEnd(2, "0")
    }
  }
  return [symbol, company ?? "", side + (conditional ? "*" : ""), value]
}

function showPaper(view, info) {
  const { paper } = info
  // A cached proposal cannot reappear after a hold clears.
  const panel = el("plan-panel")
  panel.hidden = !el("stop-banner").hidden ||
    (paper?.plan.status === "ready" && Date.parse(paper.observed) <= Number(panel.dataset.after))
  const orders = paper?.plan.orders ?? []
  const sells = orders.filter(row => row.side === "SELL").length
  const buys = orders.length - sells
  const count = (n, label) => n ? n + " " + label + (n === 1 ? "" : "s") : ""
  el("paper").textContent = info.paperTime
  el("date").textContent = view.nextOpen
  el("count").textContent = [count(buys, "buy"), count(sells, "sell")].filter(Boolean).join(" / ")
  el("kind").textContent = view.rebalance === "band" ? "Proposed · Band" : "Proposed"
  el("terms").textContent = orders.some(row => row.conditional)
    ? "* Depends on sale proceeds. Dollar amounts marked * are caps. TBD is set after sales."
    : ""
  table("orders", ["Ticker", "", "Action", "Amount"], orders.map(orderRow), info.plan, "Proposed PAPER trades")
  const stamp = paper && eastern(Date.parse(paper.observed))
  el("asof").textContent = stamp ? stamp.slice(5).replace("-", "/").replace("T", " ") + " ET" : ""
  el("since").textContent = paper ? "From " + paper.first : ""
  const missing = "No current broker snapshot."
  table(
    "slots", ["Ticker", "", "Shares"],
    (paper?.positions ?? []).map(row => [row.symbol, row.company ?? "", row.shares]),
    paper ? "No open positions." : missing, "Alpaca PAPER positions"
  )
  table(
    "fills", ["Date", "Ticker", "Action", "Shares"],
    (paper?.fills ?? []).map(row => [row.day, row.symbol, row.side, row.shares]),
    paper ? "No fills since the cold start." : missing, "Alpaca PAPER fills"
  )
}

function show(view, now) {
  const { days, session, target, risk } = view
  const info = readout(view, now)
  for (const key of ["votes", "peer", "rates", "warning", "checked", "opening", "status", "checks"])
    el(key).textContent = info[key]
  el("votes").classList.toggle("warn", days.at(-1).affected > 0)
  el("peer").classList.toggle("warn", risk.peer)
  el("rates").classList.toggle("warn", risk.rates)
  el("warning").classList.toggle("warn", risk.warned)
  el("opening").classList.toggle("warn", info.late)
  time.dateTime = session
  time.textContent = "Model " + session
  el("target").textContent = percent.format(target) + " target"
  showPaper(view, info)
  el("display").hidden = false
  el("reading").hidden = false
  // Canvas resources can run out on a phone. Keep the verified data visible
  // and allow the next poll to retry the artwork independently.
  try {
    portrait ??= createPortrait(el("portrait"))
    portrait.update(view, info.late)
  } catch {
    portrait?.clear()
  }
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
    const now = Date.now()
    show(latest, now)
    const expires = Date.parse(latest.paper?.observed) + shelfLife
    const next = Math.min(now + 60000 - (now % 60000), observed + shelfLife, expires > now ? expires : Infinity)
    timer = setTimeout(tick, Math.max(0, next - Date.now()))
  } catch {
    unavailable()
  }
}
function unavailable() {
  clearTimeout(timer)
  latest = undefined
  portrait?.clear()
  el("display").hidden = true
  el("reading").hidden = true
  el("paper").textContent = "PAPER unavailable"
  el("status").textContent = "No current dashboard data"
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
