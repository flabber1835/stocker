// Only AegisSvc runs this process. No listener, order construction or submission.
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const program = "C:\\ProgramData\\AegisMaxRoth59"
const support = "C:\\ProgramData\\AegisMaxRoth55"
const root = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth55"
const staging = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth59"
const installed = fileURLToPath(import.meta.url) === join(program, "reader.mjs")
const modulePath = (source, name) => new URL(installed ? name : "../" + source + "/" + name, import.meta.url)
const { check, encode, hash } = await import(modulePath("aegis_roth", "pipe.mjs"))
const { json, pins, readObjects, write } = await import(modulePath("aegis_roth", "store.mjs"))
const { snapshot, exchange, checkModel } = await import(modulePath("aegis_ira", "runner.mjs"))
const { bells, sessionUntil } = await import(modulePath("aegis_corona", "bells.mjs"))

const bytes = x => Buffer.from(JSON.stringify(x))
const fields = (x, names) => x && typeof x === "object" && !Array.isArray(x) &&
  Object.keys(x).sort().join(" ") === names
const code = names => new Map(names.map(n => [n, readFileSync(modulePath("aegis_ira", n))]))
const count = (n, low, high) => Number.isSafeInteger(n) && n >= low && n <= high
const reasons = ["none", "input", "response", "stale", "missing", "identity", "subtype", "restriction",
  "obligations", "configuration", "positions", "orders", "incomplete", "changed", "asset", "transport", "funding"]

// Never turn an illustrated, cash-only proposal into an executable plan.
export function checkOpening(report, model) {
  check(fields(report, "assets blockers bound funding held identity legs obligations orders positions reason result roth trading version window") &&
    report.version === 1 && report.held === true && report.trading === false && report.bound === false &&
    typeof report.identity === "boolean" && ["owner", "broker", "unknown"].includes(report.roth) &&
    report.identity === (report.roth !== "unknown") &&
    ["unknown", "present", "clear"].includes(report.obligations) && reasons.includes(report.reason) &&
    ["unknown", "before", "inside", "after"].includes(report.window) &&
    ["unchecked", "model_blocked", "unfunded", "insufficient", "illustrated"].includes(report.funding) &&
    count(report.positions, -1, 100000) && count(report.orders, -1, 499) &&
    count(report.assets, 0, model.assets.length) && Array.isArray(report.legs) &&
    Array.isArray(report.blockers))
  const required = ["emergency_hold", "authority", "settlement", "reconciliation", "broker_clock", "quotes"]
  if (model.source !== "independent") required.push("independent_close")
  if (report.roth !== "broker") required.push("roth")
  if (report.obligations !== "clear") required.push("obligations")
  if (report.window !== "inside") required.push("window")
  if (report.blockers.includes("cash_power")) required.push("cash_power")
  if (report.result === "blocked") required.push("observation")
  check(JSON.stringify(required) === JSON.stringify(report.blockers))
  if (report.result === "blocked") {
    check(report.legs.length === 0 && report.funding !== "illustrated" && report.reason !== "none")
    if (["input", "subtype", "identity", "changed"].includes(report.reason)) check(report.identity === false)
    return
  }
  check(report.result === "illustrated" && report.reason === "none" && report.funding === "illustrated" &&
    report.identity && report.roth !== "unknown" && report.positions === 0 && report.orders === 0 &&
    report.obligations !== "present" && report.assets === model.assets.length &&
    !required.includes("cash_power") && count(report.legs.length, 1, model.assets.length))
  const symbols = new Set(), ids = new Set()
  for (const leg of report.legs) {
    check(fields(leg, "id notional symbol") && typeof leg.notional === "string" &&
      /^[1-9][0-9]{0,15}\.[0-9]{2}$/.test(leg.notional) &&
      typeof leg.symbol === "string" && /^[A-Z][A-Z0-9.]{0,14}$/.test(leg.symbol) &&
      typeof leg.id === "string" && /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(leg.id) &&
      model.assets.some(a => a.id === leg.id && a.symbol === leg.symbol) &&
      !symbols.has(leg.symbol) && !ids.has(leg.id))
    symbols.add(leg.symbol)
    ids.add(leg.id)
  }
  const needsSleeve = Number(model.target) < 1
  check(symbols.has("BIL") === needsSleeve &&
    model.assets.every(a => symbols.has(a.symbol) || (a.symbol === "BIL" && !needsSleeve)))
}

function receive(request, model, transfer) {
  const { mode, expected, provider } = request
  const names = mode === "session" ? ["observer.py", "session.py"] :
    ["observer.py", "sizing.py", "guard.py", "opening.py"]
  const header = encode({ expected, provider }, code(names))
  const body = bytes(model)
  const length = Buffer.alloc(4)
  length.writeUInt32BE(body.length)
  const input = Buffer.concat([header, length, body])
  header.fill(0)
  try {
    const raw = transfer(mode, input)
    check(Buffer.isBuffer(raw) && raw.length > 0 && raw.length <= (mode === "session" ? 1024 : 8192))
    const result = JSON.parse(raw)
    check(raw.equals(bytes(result)))
    return result
  } finally { input.fill(0) }
}

class IdentityConflict extends Error {}
export function readerExit(error) {
  return error instanceof IdentityConflict ? 61 : 59
}

export function inspect(request, { read, objects, publish, transfer = exchange, clock = Date.now }) {
  check(fields(request, "boot expected mode provider support") && ["opening", "session"].includes(request.mode) &&
    typeof request.expected === "string" && /^[A-Za-z0-9]{6,32}$/.test(request.expected) &&
    fields(request.provider, "key secret") && typeof request.provider.key === "string" &&
    typeof request.provider.secret === "string" && Number.isSafeInteger(request.boot) && request.boot > 0)
  const { mode, boot } = request
  const held = { version: 1, held: true, trading: false, bound: false }
  // On a failed refresh the previous value must not remain eligible.
  publish(mode, "null")
  const row = read()
  const { result: market, source } = row
  const selected = hash(bytes(row))
  const unchanged = () => check(hash(bytes(read())) === selected)
  const frame = { ...held, boot, ...pins(market), source }
  if (mode === "session") {
    const start = clock()
    const deadline = Math.min(start + 90000, market.deadline)
    const value = receive(request, { deadline }, transfer)
    // Preserve an explicit contradiction even if the generation also changed.
    if (fields(value, "issue") && value.issue === "identity") throw new IdentityConflict()
    unchanged()
    const checked = clock()
    check(checked >= start && checked < deadline)
    if (fields(value, "issue")) {
      check(["baseline", "history", "cashflow", "stale", "transport", "account", "unavailable"]
        .includes(value.issue))
      publish(mode, JSON.stringify({ ...frame, checked, issue: value.issue }))
      return { ...held, mode, identity: false, result: "unavailable" }
    }
    check(sessionUntil(value, checked, checked) && bells(start)?.at === bells(checked)?.at)
    if (Math.abs(value.cents) >= 999950) {
      publish(mode, JSON.stringify({ ...frame, checked, issue: "unavailable" }))
      return { ...held, mode, identity: false, result: "unavailable" }
    }
    publish(mode, JSON.stringify({ ...frame, checked, value }))
    return { ...held, mode, identity: true, result: "available" }
  }
  const raw = transfer("project", encode({ pins: pins(market) }, code(["projection.py"]), objects(row)))
  checkModel(raw, market)
  const model = { ...JSON.parse(raw), source }
  unchanged()
  const report = receive(request, model, transfer)
  checkOpening(report, model)
  unchanged()
  const checked = clock()
  check(checked < market.deadline)
  publish(mode, JSON.stringify({ ...frame, checked, next: market.next, report }))
  return { ...held, mode, identity: report.identity, result: report.result }
}

function main() {
  check(installed && process.argv.length === 2)
  const raw = readFileSync(0)
  try {
    check(raw.length > 0 && raw.length <= 8192)
    const request = JSON.parse(raw)
    const { seed, build } = json(join(support, "settings.json"))
    check(request.support === build)
    const held = () => check(readFileSync(join(program, "HOLD")).equals(Buffer.from("HELD")))
    held()
    const summary = inspect(request, {
      read() {
        held()
        return snapshot(seed, request.boot)
      },
      objects: row => readObjects(join(root, "shared"), row),
      publish(mode, body) {
        held()
        // Only the Windows worker can promote this after its final checks.
        write(join(staging, "pending-" + mode + ".json"), body)
      }
    })
    process.stdout.write(JSON.stringify(summary))
  } finally { raw.fill(0) }
}

if (import.meta.main) {
  try { main() } catch (error) { process.exitCode = readerExit(error) }
}
