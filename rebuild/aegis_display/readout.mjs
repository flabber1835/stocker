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

function eastern(timestamp) {
  const p = Object.fromEntries(clock.formatToParts(timestamp).map(({ type, value }) => [type, value]))
  return [p.year, p.month, p.day].join("-") + "T" + p.hour + ":" + p.minute
}

export function readout(view, now = Date.now()) {
  const { nextOpen, observed, attention, rebalance, activityGap, risk, days } = view
  const stamp = Date.parse(observed)
  if (!Number.isFinite(stamp) || now - stamp >= 45 * 60000 || stamp - now > 30000)
    throw Error("Projection expired")
  const at = eastern(Math.max(now, stamp))
  const passed = at >= nextOpen + "T09:30"
  const late = at >= nextOpen + "T17:20"
  const notices = []
  if (rebalance === "resizeConflict") notices.push("Band and target change conflict. Actions withheld.")
  else if (rebalance === "band") notices.push("Band rebalance. Check first allocation.")
  if (attention) notices.push("Close needs review.")
  if (late) notices.push("Waiting for the " + nextOpen + " close.")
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
    plan: (passed ? "Model plan for the past open on " : "Model plan for the open on ") + nextOpen,
    activityLabel: activityGap ? "Model changes (partial)" : "Model share changes",
    omission: activityGap ? "Some changes omitted. Last gap " + activityGap + "." : ""
  }
}
