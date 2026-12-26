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

// The journal and the plan are separate. Preserve expanded fill details
// across polls when the rows have not changed.
const lastRows = new WeakMap()
function table(id, columns, rows, empty, label) {
  const host = el(id)
  const currentRows = JSON.stringify([rows,empty,label])
  if (lastRows.get(host) === currentRows) return
  if (!rows.length) {
    lastRows.delete(host)
    return host.replaceChildren(text("p", empty))
  }
  const tab = document.createElement("table")
  tab.setAttribute("aria-label",label)
  const heading = tab.createTHead().insertRow()
  for (const column of columns) {
    const cell = text("th",column)
    if (!column) cell.setAttribute("aria-label","Company")
    heading.append(cell)
  }
  const body = tab.createTBody()
  for (const values of rows) {
    const line = body.insertRow()
    for (const [i,value] of values.entries()) {
      const column = columns[i]
      const cell = column === "Shares" ? shares(value,line,values[1]) : text("td",value)
      if (column === "Action" || column === "Trade") {
        line.className = value.toLowerCase()
        cell.replaceChildren(text("span",value))
      }
      line.append(cell)
    }
  }
  host.replaceChildren(tab)
  lastRows.set(host,currentRows)
}

function slotRow(slot, plan) {
  if (slot.cooldown) return ["----",slot.cooldown+(slot.cooldown===1 ? " session" : " sessions"),"COOL"]
  const symbol = slot.symbol ?? slot.entry
  if (!symbol) return ["----","Cash","-"]
  let trade = "-"
  if (slot.exit) trade = "CLOSE"
  else if (slot.entry) trade = "OPEN"
  else if (slot.intent) trade = slot.intent
  else if (plan.previous !== undefined) {
    const change = Number(plan.target) - Number(plan.previous)
    trade = change > 0 ? "ADD" : change < 0 ? "TRIM" : "HOLD"
  }
  return [symbol,slot.company ?? "-",trade]
}

let openAt = NaN
let planDay
function countdown() {
  const seconds = Math.ceil((openAt-Date.now())/1000)
  const pair = n => String(n).padStart(2,"0")
  const value = seconds > 0 ?
    "OPEN IN "+pair(Math.floor(seconds/3600))+"h "+pair(Math.floor(seconds/60)%60)+"m "+pair(seconds%60)+"s" :
    planDay ? "PLAN "+planDay : ""
  if (el("countdown").textContent !== value) el("countdown").textContent = value
}

function exposure(target) {
  const percent = value => Math.round(Number(value)*100)+"%"
  const levels = ["0","0.55","1"].map(value => {
    const tag = text("span",percent(value))
    if (value === target) tag.className = "selected"
    return tag
  })
  el("meter").setAttribute("aria-label",target ? "Target exposure "+percent(target) : "Target unavailable")
  el("meter").replaceChildren(levels[0],text("i",""),levels[1],text("i",""),levels[2])
}

function display({plan, health, fills, nextOpen}) {
  planDay = plan?.opening
  openAt = !planDay || nextOpen?.slice(0,10) === planDay ? Date.parse(nextOpen) : NaN
  countdown()
  exposure(plan?.target)
  el("dates").textContent = plan ? "Close "+plan.close+" / Plan "+plan.opening : ""
  table("slots",["Ticker","","Trade"],plan?.slots.map(slot => slotRow(slot,plan)) ?? [],
    "Plan unavailable",plan ? "Wealth Core plan for "+plan.opening : "")
  const unavailable = activeUntil ? "Opening in progress" : "Journal unavailable"
  table("fills", ["Date","Ticker","Action","Shares"], fills?.map(
    f => [f.day,f.symbol,f.side,f.shares]) ?? [], fills ? "No recent fills" : unavailable,"Confirmed fills")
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
    issues[0].name+" "+issues[0].detail+(issues.length>1 ? " +"+(issues.length-1) : "") :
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
  openAt = NaN
  el("clock").textContent = ""
  el("dates").textContent = ""
  el("health").replaceChildren()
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
    if (!validView(view,now,{allowNames:true})) throw Error()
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
setInterval(() => {
  if (!fresh()) {
    if (!el("display").hidden) unavailable()
  } else if (!document.hidden && !el("display").hidden) countdown()
},1000)
refresh()
