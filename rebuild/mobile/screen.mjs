import {current, openingUntil, validView} from "./view.mjs"
const el = id => document.getElementById(id)
const text = (tag, value) => {
  const node = document.createElement(tag)
  node.textContent = value
  return node
}

function shares(value, line, ticker) {
  if (value.length <= 7) return text("td",value)
  const fraction = value.split(".")[1]
  if (!fraction) return text("td",value)
  const digits = Math.max(0,Math.min(3,5-value.indexOf(".")))
  const format = new Intl.NumberFormat("en-US",{useGrouping:false,maximumFractionDigits:digits})
  const short = Number(value)<0.001 ? "<0.001" : "≈"+format.format(value)
  const cell = document.createElement("td")
  const button = text("button",short)
  button.type = "button"
  button.setAttribute("aria-label",ticker+" "+short+" shares, exact quantity")
  button.setAttribute("aria-expanded","false")
  const detail = document.createElement("tr")
  detail.className = "exact"
  const full = text("td",ticker+" "+value+" shares")
  full.colSpan = 4
  detail.append(full)
  button.onclick = () => {
    if (detail.isConnected) detail.remove()
    else line.after(detail)
    button.setAttribute("aria-expanded",String(detail.isConnected))
  }
  cell.append(button)
  return cell
}

const lastRows = new WeakMap()
function table(id, columns, rows, empty) {
  const host = el(id)
  // Preserve focus and expanded quantities across unchanged polling results.
  const currentRows = JSON.stringify([columns,rows,empty])
  if (lastRows.get(host) === currentRows) return
  if (!rows.length) {
    lastRows.delete(host)
    return host.replaceChildren(text("p", empty))
  }
  const tab = document.createElement("table")
  const heading = tab.createTHead().insertRow()
  for (const label of columns) heading.append(text("th",label))
  const body = tab.createTBody()
  for (const values of rows) {
    const line = body.insertRow()
    for (const [i,value] of values.entries()) {
      const column = columns[i]
      const cell = column === "Shares" ? shares(value,line,values[1]) : text("td",value)
      if (column === "Action") line.className = value.toLowerCase()
      if (column === "Action" || (id === "slots" && i === 3))
        cell.replaceChildren(text("span",value))
      line.append(cell)
    }
  }
  host.className = "scroll"
  host.replaceChildren(tab)
  lastRows.set(host,currentRows)
}

const date = day => new Date(day).toLocaleDateString("en-US",
  {month:"short",day:"numeric",timeZone:"UTC"})

function slotRow(slot) {
  const action = [slot.exit ? "Exit" : "",slot.entry ? "Enter "+slot.entry : ""].filter(Boolean)
  const next = action.join(" / ") || (slot.cooldown ? slot.cooldown+(slot.cooldown===1 ? " session" : " sessions") : "—")
  const label = slot.cooldown ? "Cooldown" : slot.symbol ?? "Cash"
  return [String(slot.number).padStart(2,"0"),label,slot.shares ?? "—",next]
}

function display({plan, health, fills}) {
  el("close").textContent = plan ? "Close "+date(plan.close) : ""
  el("opening").textContent = plan ? "Plan "+date(plan.opening) : ""
  el("allocation").textContent = plan ? "Target "+Math.round(Number(plan.target)*100)+"%" : ""
  el("meter").replaceChildren(...Array.from({length:plan ? 20 : 0},(_,i) => {
    const tick = text("span","")
    if (i < Number(plan.target)*20) tick.className = "on"
    return tick
  }))
  table("slots",["Slot","Ticker","Shares",plan ? date(plan.opening) : ""],
        plan?.slots.map(slotRow) ?? [],"Plan unavailable")
  if (plan) Array.from(el("slots").querySelectorAll("tbody tr:not(.exact)")).forEach((row,i) => {
    const s = plan.slots[i]
    row.className = s.exit ? "exit" : s.entry ? "entry" : s.symbol ? "" : "cash"
  })
  const unavailable = activeUntil ? "Opening in progress" : "Journal unavailable"
  table("fills", ["Date","Ticker","Action","Shares"], fills?.map(
    f => [f.day,f.symbol,f.side,f.shares]) ?? [], fills ? "No recent fills" : unavailable)
  el("health").replaceChildren(...health.map(check => {
    const row = text("div","")
    row.className = "stat"
    const result = text("b",check.detail)
    if (check.ok !== true) result.className = "issue"
    row.append(text("span",check.name),result)
    return row
  }))
  const issues = health.filter(c => !c.ok)
  el("status").textContent = issues.length ?
    issues[0].name+" · "+issues[0].detail+(issues.length>1 ? " (+"+(issues.length-1)+")" : "") :
    !plan ? "Plan unavailable" : !fills ? unavailable : ""
  el("display").hidden = false
}

let observed = NaN
let activeUntil = 0
const fresh = () => current(observed) && (!activeUntil || Date.now() < activeUntil)
let pending = false
function unavailable(message="No current data") {
  el("display").hidden = true
  el("status").textContent = message
  el("clock").textContent = ""
}

async function refresh() {
  if (!fresh()) unavailable()
  if (pending || document.hidden) return
  pending = true
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(),10000)
  try {
    const response = await fetch("/view.json",{cache:"no-store",signal:controller.signal})
    if (!response.ok) throw Error()
    const view = await response.json()
    const now = Date.now()
    if (!validView(view,now)) throw Error()
    const stamp = Date.parse(view.observed)
    if (stamp < observed) return unavailable("Older report received. Waiting for current data.")
    observed = stamp
    activeUntil = openingUntil(view,now)
    display(view)
    el("clock").textContent = "As of "+new Date(observed).toLocaleString("en-US",
      {month:"short",day:"numeric",year:"numeric",hour:"numeric",minute:"2-digit",timeZoneName:"short"})
  } catch { unavailable() }
  finally { clearTimeout(timeout); pending = false }
}

document.addEventListener("visibilitychange",refresh)
window.addEventListener("pageshow",refresh)
setInterval(refresh,60000)
setInterval(() => { if (!fresh()) unavailable() },1000)
refresh()
