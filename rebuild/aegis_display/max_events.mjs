// Only accept the projection that passed the dashboard's validator. Never infer
// a trade from the vote disc, a proposed order, a balance or a model holding.
import { eastern } from "./readout.mjs"

const healthFlags = new Set(["monitor", "close", "preflight", "open", "recover", "corporate", "hold", "schedule", "paper"])
const fourMinutes = 240000

function shape(row, fields) {
  return row && typeof row === "object" && !Array.isArray(row) &&
    Object.keys(row).length === fields.length && fields.every(k => Object.hasOwn(row, k))
}

export function validHealth(row, now) {
  if (!shape(row, ["observed", "issues", "filled"]) ||
      typeof row.observed !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(row.observed)) return false
  const stamp = Date.parse(row.observed)
  if (!Number.isFinite(stamp) || new Date(stamp).toISOString().replace(".000Z", "Z") !== row.observed ||
      now - stamp >= fourMinutes || stamp - now > 30000) return false
  const { issues, filled } = row
  return Array.isArray(issues) && new Set(issues).size === issues.length &&
    issues.every(k => healthFlags.has(k)) &&
    (filled === null || (shape(filled, ["day", "count"]) && filled.day === eastern(stamp).slice(0, 10) &&
      Number.isSafeInteger(filled.count) && filled.count >= 1 && filled.count <= 100))
}

// Keep only small watermarks, dates and flags in the delivery database.
export function reduce(previous, { view, health, now, missedHold = false }) {
  const state = { ...previous }
  const events = new Set()
  const active = []
  const issues = new Set()
  const et = eastern(now)
  const today = et.slice(0, 10)
  const healthyInput = validHealth(health, now) && Date.parse(health.observed) >= (state.healthAt ?? 0)
  if (healthyInput) {
    state.healthAt = Date.parse(health.observed)
    state.worker = health.issues
  } else issues.add("monitor")
  for (const name of state.worker ?? []) issues.add(name)

  if (issues.has("hold") || missedHold) {
    state.awaitingClear = true
    delete state.ready
  }
  if (state.awaitingClear && healthyInput && !issues.has("hold")) {
    state.clearedAt = state.healthAt
    delete state.awaitingClear
  }

  function recordFills(day, count, source) {
    // Verified completions and individual broker executions can describe the
    // same opening. Never compare the number of partial fills to the number
    // of completed orders. A later rise within one source is new evidence.
    if (day !== today || !count || day < (state.fills?.day ?? "")) return
    const prior = state.fills?.day === day ? state.fills : null
    if (!prior || (prior[source] && count > prior[source])) events.add("fill")
    state.fills = { ...prior, day, [source]: Math.max(prior?.[source] ?? 0, count) }
  }
  if (healthyInput && health.filled) recordFills(health.filled.day, health.filled.count, "orders")

  const priorPlan = state.planUntil ?? state.pausedPlan
  delete state.pausedPlan
  state.planUntil = null
  if (!view || Date.parse(view.observed) < (state.viewAt ?? 0) || view.session < (state.session ?? "")) {
    issues.add("display")
    for (const item of state.modelIssues ?? []) issues.add(item)
  } else {
    const { session, nextOpen, risk, paper, attention } = view
    const first = !state.session
    const changed = session !== state.session
    const target = Math.round(view.target * 10000)
    const signature = Number(risk.peer) + 2 * Number(risk.rates)
    const model = []
    if (attention) model.push("close")
    if (attention || issues.has("hold") || paper?.plan.status === "blocked")
      delete state.ready
    if (first && previous && signature) events.add("risk")
    if (changed && !first) {
      events.add("close")
      if (target !== state.target) events.add("exposure")
      if (signature !== state.signal) events.add(signature ? "risk" : "clear")
    }
    state.session = session
    state.viewAt = Date.parse(view.observed)
    state.target = target
    state.signal = signature
    const waiting = today === nextOpen && et >= nextOpen + "T09:30" && et < nextOpen + "T10:06"
    // A newly published close changes lineage before the independent PAPER
    // observer runs. Give it through the normal 17:42 projection cycle.
    const switching = today === session && et >= session + "T17:20" && et < session + "T17:47"
    if (paper && Date.parse(paper.observed) >= (state.paperAt ?? 0)) {
      state.paperAt = Date.parse(paper.observed)
      const { plan, fills } = paper
      if (plan.status === "ready" && !attention && !issues.size && et < nextOpen + "T09:30"
          && !state.awaitingClear && state.paperAt > (state.clearedAt ?? 0)) {
        state.planUntil = nextOpen
        if (nextOpen > (state.ready ?? "")) {
          events.add("plan")
          state.ready = nextOpen
        }
      }
      if (plan.status === "blocked" || plan.status === "unavailable") model.push("plan")
      recordFills(today, fills.filter(row => row.day === today).length, "executions")
    } else if (!waiting && !switching) model.push("paper")
    for (const item of model) issues.add(item)
    state.modelIssues = model
  }

  // A transient outage pauses existing per-device retries. Withdrawn plans are discarded.
  if (!state.planUntil && priorPlan && state.ready === priorPlan && et < priorPlan + "T09:30"
      && (!view || (view.nextOpen === priorPlan && (!view.paper || view.paper.plan.status === "ready")))
      && !state.awaitingClear && issues.size && [...issues].every(k => ["display","monitor","paper"].includes(k)))
    state.pausedPlan = priorPlan

  if (state.signal) active.push("risk")
  const before = new Set(previous?.issues ?? [])
  if (issues.has("corporate")) {
    active.push("corporate")
    if (!before.has("corporate")) events.add("corporate")
  }
  const other = [...issues].filter(name => name !== "corporate")
  if (other.length && !issues.has("corporate")) active.push("problem")
  if (other.some(name => !before.has(name)) && !events.has("corporate")) events.add("problem")
  if (before.size && !issues.size) events.add("resolved")
  state.issues = [...issues].sort()
  return { state, events: previous ? [...events] : [], active }
}
