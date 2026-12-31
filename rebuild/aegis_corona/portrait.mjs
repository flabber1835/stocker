// Narrow evidence boundary shared by the offline projector and the read-only renderer.
const keys = (v, names) => v && typeof v === "object" && !Array.isArray(v) &&
  Object.keys(v).sort().join(" ") === names
const digest = v => typeof v === "string" && /^[a-f0-9]{64}$/.test(v)
const integer = Number.isSafeInteger

function date(value) {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) &&
    Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value
}

export { slot as validSlot }
function slot(s) {
  if (!keys(s, "action cooldown symbol")) {
    if (!keys(s, "action company cooldown symbol") || s.action !== "HOLD" ||
        typeof s.company !== "string" || s.company !== s.company.trim() ||
        !/^[\p{L}\p{N} &()'.,+:/®™–-]{1,120}$/u.test(s.company)) return false
  }
  if (s.action === "COOL") return s.symbol === null && integer(s.cooldown) && s.cooldown >= 1 && s.cooldown <= 21
  if (s.cooldown !== 0) return false
  if (s.action === "-") return s.symbol === null
  return s.action === "HOLD" && typeof s.symbol === "string" && /^[A-Z][A-Z0-9.\-]{0,14}$/.test(s.symbol)
}

function history(days, close) {
  if (!Array.isArray(days) || days.length !== 16) return false
  let previous
  for (const day of days) {
    if (!keys(day, "affected date first scores") || !date(day.date) ||
      !integer(day.first) || day.first < 0 || !Array.isArray(day.scores) || day.scores.length !== 60 ||
      !day.scores.every(integer) || day.affected !== day.scores.filter(v => v < -2000).length ||
      (previous && (previous.date >= day.date || day.first < previous.first || day.first > previous.first + 1)))
      return false
    previous = day
  }
  return previous.date === close
}

export function validPortrait(row, status, published, now) {
  return Boolean(keys(row, "boot close days deadline lineage shared_sha256 slots target version") &&
    row.version === 1 && status?.version === 1 && status.held === true && status.trading === false &&
    status.bound === false && status.voters === 60 && status.boot === row.boot && integer(row.boot) &&
    row.boot > 0 && integer(now) && integer(status.observed) && row.boot <= status.observed &&
    status.observed <= now && now - status.observed < 150000 && date(row.close) &&
    row.close === status.close && row.close === status.due && row.close === published?.close &&
    published.held === true && published.trading === false && published.source === status.source &&
    ["seed", "independent", "replay"].includes(status.source) &&
    row.lineage === published.lineage && row.shared_sha256 === published.shared_sha256 &&
    digest(row.lineage) && digest(row.shared_sha256) && integer(row.deadline) && now < row.deadline &&
    Number.isFinite(row.target) && row.target >= 0 && row.target <= 1 && row.target === status.target &&
    Array.isArray(row.slots) && row.slots.length === 20 && row.slots.every(slot) && history(row.days, row.close))
}
