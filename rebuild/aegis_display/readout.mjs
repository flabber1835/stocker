// The model's scheduled open follows the New York exchange clock. Neither
// that timestamp nor the read-only projector establishes an execution.
const clock = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hourCycle: "h23",
  hour: "2-digit",
  minute: "2-digit"
})

export function eastern(timestamp) {
  const p = Object.fromEntries(clock.formatToParts(timestamp).map(({ type, value }) => [type, value]))
  return [p.year, p.month, p.day].join("-") + "T" + p.hour + ":" + p.minute
}

export const shelfLife = 45 * 60000

export function current(stamp, now) {
  return Number.isFinite(stamp) && now - stamp < shelfLife && stamp - now <= 30000
}

// Check again in the browser between polls, including after background suspension.
// Opening trades can change even an empty book before the next broker poll.
export function account(view, now) {
  const paper = view.paper
  if (!paper || !current(Date.parse(paper.observed), now)) return null
  const at = eastern(Math.max(now, Date.parse(view.observed), Date.parse(paper.observed)))
  const opening = view.nextOpen + "T09:30"
  const passed = at >= opening
  if (passed && eastern(Date.parse(paper.observed)) < opening) return null
  if (passed || view.attention)
    return { ...paper, plan: { status: passed ? "past" : "blocked", opening: view.nextOpen, orders: [] } }
  return paper
}

function preview(paper, attention, passed, late) {
  if (passed && !late && !paper) return "Open passed. Waiting for post-open PAPER update."
  if (passed) return "Open passed. Waiting for the next close."
  if (attention) return "Plan blocked pending close review."
  if (!paper) return "Plan unavailable. No current PAPER snapshot."
  const { status, orders } = paper.plan
  if (status === "ready") return orders.length ? "" : "No trades planned."
  return {
    pending: "Waiting for the PAPER plan.",
    blocked: "PAPER plan blocked.",
    unavailable: "PAPER plan unavailable.",
    past: "Open passed. Waiting for the next close."
  }[status]
}

export function readout(view, now = Date.now()) {
  const { nextOpen, observed, attention, rebalance, risk, days, reviews } = view
  const stamp = Date.parse(observed)
  if (!current(stamp, now)) throw Error("Projection expired")
  const paper = account(view, now)
  const at = eastern(Math.max(now, stamp, paper ? Date.parse(paper.observed) : 0))
  const passed = at >= nextOpen + "T09:30" || paper?.plan.status === "past"
  const late = at >= nextOpen + "T17:20"
  const notices = []
  if (rebalance === "resizeConflict") notices.push("Band and target change conflict. Actions withheld.")
  if (attention) notices.push("Close needs review.")
  if (late) notices.push("Waiting for the " + nextOpen + " close.")
  const checks = [
    [reviews.actions, "corporate actions"],
    [reviews.issuers, "issuers"],
    [reviews.cusips, "CUSIPs"],
    [reviews.other, "other"]
  ].filter(([count]) => count).map(([count, name]) => name + " " + count)
  return {
    votes: days.at(-1).affected + "/60 warn",
    peer: risk.peer ? "Peer on" : "Peer off",
    rates: risk.rates ? "Rate on" : "Rate off",
    warning: risk.warned ? "Risk alert" : "No alert",
    checked: "Checked " + eastern(stamp).slice(-5) + " ET",
    opening: (late ? "Close late " : passed ? "Open passed " : "Next open ") + nextOpen.slice(5).replace("-", "/"),
    passed,
    late,
    status: notices.join(" "),
    checks: checks.length ? "Pending checks" + (attention ? "" : " (nonblocking)") + " · " + checks.join(" / ") : "",
    paper,
    paperTime: paper ? "PAPER " + eastern(Date.parse(paper.observed)).slice(-5) + " ET" : "PAPER unavailable",
    plan: preview(paper, attention, passed, late)
  }
}
