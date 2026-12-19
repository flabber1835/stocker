import {current, validView} from "./view.mjs"
const el = id => document.getElementById(id)
const money = new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"})
const dollars = n => {
  if (typeof n !== "string" || !/^-?\d{1,30}(\.\d+)?$/.test(n)) throw Error("Amount unavailable")
  return money.format(n)
}
const text = (tag, value) => {
  const node = document.createElement(tag)
  node.textContent = value
  return node
}

function table(id, columns, rows, empty) {
  const host = el(id)
  if (!rows.length) return host.replaceChildren(text("p", empty))
  const tab = document.createElement("table")
  const heading = tab.createTHead().insertRow()
  for (const label of columns) heading.append(text("th",label))
  const body = tab.createTBody()
  for (const values of rows) {
    const line = body.insertRow()
    for (const value of values) line.append(text("td",value))
  }
  host.className = "scroll"
  host.replaceChildren(tab)
}

function metric(label,value,note) {
  const tile = document.createElement("section")
  tile.append(text("small",label), text("strong",value), text("footer",note))
  return tile
}

function display({account, plan, health, fills}) {
  el("metrics").replaceChildren(
    metric("Paper equity", account ? dollars(account.equity) : "—", "Broker snapshot"),
    metric("Cash", account ? dollars(account.cash) : "—", "Paper account"),
    metric("Core target", plan ? (Number(plan.target)*100).toFixed(0)+"%" : "—", "Next opening"),
    metric("Positions", account?.positions.length ?? "—", "Including bills"))
  table("positions", ["Ticker","Shares","Value"], account?.positions.map(
    p => [p.symbol,p.shares,dollars(p.value)]) ?? [], account ? "No positions." : "Account unavailable.")
  el("close").textContent = plan ? "Close "+plan.close+" / Open "+plan.opening : "Plan unavailable"
  el("holdings").textContent = plan ? "Model holdings · "+(plan.holdings.join(" · ") || "None") : ""
  table("changes", ["Symbol","Planned action"], plan?.changes.map(c => [c.symbol,c.action]) ?? [],
    plan ? "No entries or exits. Exposure can still change." : "Await a verified close.")
  table("fills", ["Session","Side","Ticker","Filled"], fills?.map(
    f => [f.day,f.side,f.symbol,f.shares]) ?? [], fills ? "No recent confirmed fills." : "Journal unavailable.")
  el("health").replaceChildren(...health.map(check => {
    const row = text("div","")
    row.className = "stat"
    const result = text("b",check.detail)
    if (check.ok !== true) result.className = "issue"
    row.append(text("span",check.name),result)
    return row
  }))
  const ok = account && plan && fills && health.length && health.every(c => c.ok === true)
  el("status").className = ok ? "ready" : ""
  el("status").textContent = ok ? "Checks passed at observation" : "Review needed · See system checks"
  el("display").hidden = false
}

let observed = NaN
let pending = false
function unavailable() {
  el("display").hidden = true
  el("status").className = ""
  el("status").textContent = "Snapshot unavailable or stale"
  el("clock").textContent = "Waiting for a current report"
}

async function refresh() {
  if (!current(observed)) unavailable()
  if (pending || document.hidden) return
  pending = el("refresh").disabled = true
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(),10000)
  try {
    const response = await fetch("/view.json",{cache:"no-store",signal:controller.signal})
    if (!response.ok) throw Error()
    const view = await response.json()
    if (!validView(view)) throw Error()
    observed = Date.parse(view.observed)
    display(view)
    el("clock").textContent = "Observed "+new Date(observed).toLocaleString()
  } catch { unavailable() }
  finally { clearTimeout(timeout); pending = el("refresh").disabled = false }
}

el("refresh").onclick = refresh
document.addEventListener("visibilitychange",refresh)
window.addEventListener("pageshow",refresh)
setInterval(refresh,60000)
setInterval(() => { if (!current(observed)) unavailable() },1000)
refresh()
