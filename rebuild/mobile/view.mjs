// The screen and the local HTTP service share the same allowlist.
function shape(obj, names) {
  return obj && typeof obj === "object" && !Array.isArray(obj) &&
    Object.keys(obj).length === names.split(" ").length &&
    names.split(" ").every(name => Object.hasOwn(obj,name))
}
const short = s => typeof s === "string" && !!s.trim() && s.length <= 160
const symbol = s => short(s) && /^[A-Z0-9./_-]{1,24}$/.test(s)
const decimal = n => short(n) && /^\d{1,30}(\.\d+)?$/.test(n)
function slot(row,index) {
  return shape(row,"cooldown entry exit number shares symbol") && row.number === index+1 &&
    typeof row.exit === "boolean" && Number.isSafeInteger(row.cooldown) && row.cooldown >= 0 && row.cooldown <= 21 &&
    (row.symbol === null ? row.shares === null && !row.exit :
      symbol(row.symbol) && decimal(row.shares) && Number(row.shares)>0) &&
    (row.entry === null || symbol(row.entry) && !row.symbol) &&
    (!row.cooldown || (!row.symbol && !row.entry))
}
const day = s => short(s) && /^\d{4}-\d\d-\d\d$/.test(s) &&
  Number.isFinite(Date.parse(s)) && new Date(s).toISOString().startsWith(s)
const list = (values, valid) => Array.isArray(values) && values.every(valid)
export function current(stamp, now = Date.now()) {
  const age = now - stamp
  return age >= -30000 && age < 900000
}
export function validView(v, now = Date.now()) {
  if (!shape(v,"fills health observed plan version") || v.version !== 2 ||
      !short(v.observed) || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)$/.test(v.observed) ||
      !day(v.observed.slice(0,10)) || !current(Date.parse(v.observed),now)) return false
  const {fills:f, health:h, plan:p} = v
  return list(h,c => shape(c,"detail name ok") && short(c.name) && short(c.detail) &&
      typeof c.ok === "boolean") && h.length > 0 &&
    (p === null || (shape(p,"close opening slots target") && day(p.close) &&
      day(p.opening) && p.close < p.opening && ["0","0.55","1"].includes(p.target) &&
      list(p.slots,slot) && p.slots.length === 20)) &&
    (f === null || list(f,r => shape(r,"day id shares side symbol") && short(r.id) &&
      day(r.day) && symbol(r.symbol) && decimal(r.shares) && Number(r.shares)>0 &&
      short(r.side) && /^(buy|sell)$/i.test(r.side)))
}
