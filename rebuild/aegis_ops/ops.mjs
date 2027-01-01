// Service only. Two disjoint guest packages share the pinned, non-trading launcher.
import { existsSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const program = "C:\\ProgramData\\AegisMaxRoth515"
const previous = "C:\\ProgramData\\AegisMaxRoth511"
const original = "C:\\ProgramData\\AegisMaxRoth59"
const support = "C:\\ProgramData\\AegisMaxRoth55"
const base = "C:\\Users\\AegisSvc\\AppData\\Local"
const root = join(base, "AegisMaxRoth55")
const staging = join(base, "AegisMaxRoth515")
const basis = "prior-close-v1"
const installed = fileURLToPath(import.meta.url) === join(program, "ops.mjs")
function location(folder, name, prior = true) {
  return new URL(installed ? (prior ? "../AegisMaxRoth59/" : "./") + name :
    "../" + folder + "/" + name, import.meta.url)
}
const { check, encode, execute, hash } = await import(location("aegis_roth", "pipe.mjs"))
const { json, pins, readObjects, write } = await import(location("aegis_roth", "store.mjs"))
const { snapshot, launch, checkModel } = await import(location("aegis_ira", "runner.mjs"))
const { bells, sessionUntil } = await import(location("aegis_corona", "bells.mjs"))
const projectionReader = await import(installed ? "../AegisMaxRoth55/watch568/pipe.mjs" : "../aegis_roth/pipe.mjs")
const held = { version: 1, held: true, trading: false, bound: false }
const bytes = x => Buffer.from(JSON.stringify(x))
const same = (a, b) => bytes(a).equals(bytes(b))
const fields = (v, names) => v && typeof v === "object" && !Array.isArray(v) &&
  Object.keys(v).sort().join(" ") === names
const count = (n, lo, hi) => Number.isSafeInteger(n) && n >= lo && n <= hi
const sessionIssues = ["baseline", "history", "cashflow", "stale", "transport", "account", "unavailable"]
const offline = ["sizing", "guard", "guard_journal", "guard_recovery", "execution",
  "execution_recovery", "broker", "transition", "vault", "qualification"]
const online = ["observer", "session", "evidence"]
function code(names, prior = false) {
  return new Map(names.map(n => [n + ".py", readFileSync(location("aegis_ira", n + ".py", prior))]))
}

export function command(mode) {
  check(["project", "drill", "read"].includes(mode))
  const args = launch(mode === "read" ? "session" : "project")
  const pos = args.indexOf("/usr/bin/timeout")
  check(pos > 0 && args.includes("--net") === (mode !== "read"))
  args[pos + 3] = mode === "project" ? "65s" : mode === "drill" ? "25s" : "65s"
  if (mode === "project") return projectionReader.readerCommand(args)
  if (mode !== "project") {
    // Inherit all startup checks, scratch lifecycle and network isolation.
    const guest = readFileSync(new URL("ops_entry.py", import.meta.url), "utf8").replaceAll("\r\n", "\n")
    const entry = args.at(-2)
    const start = entry.indexOf('if __name__ == "__main__":')
    check(start > entry.indexOf("def main():") && start === entry.lastIndexOf('if __name__ == "__main__":'))
    args[args.length - 2] = entry.slice(0, start) + guest + "\n\n" + entry.slice(start)
  }
  return args
}

function exchange(mode, input) {
  try {
    const output = execute(command(mode), mode === "project" ? projectionReader.readerInput(input) : input,
      mode === "project" ? 524288 : 1024,
      mode === "drill" ? 32000 : 73000)
    check(output.length > 0)
    return output
  } finally { input.fill(0) }
}

function payload(mode, body, request, transfer) {
  const network = mode === "read"
  const header = network ? encode({ expected: request.expected, provider: request.provider }, code(online)) :
    encode({}, code(offline))
  const length = Buffer.alloc(4)
  length.writeUInt32BE(body.length)
  const input = Buffer.concat([header, length, body])
  header.fill(0)
  try {
    const raw = transfer(mode, input)
    check(Buffer.isBuffer(raw) && raw.length <= 1024)
    const value = JSON.parse(raw)
    check(raw.equals(bytes(value)))
    return value
  } finally { input.fill(0) }
}

class IdentityConflict extends Error {}
export const exitCode = error => error instanceof IdentityConflict ? 61 : 64

export function verify(e, size) {
  check(fields(e, "activities assets bound clock funding held identity issue marks missing obligations orders positions roth trading version") &&
    e.version === 1 && e.held === true && e.trading === false && e.bound === false &&
    typeof e.identity === "boolean" && ["unknown", "broker", "owner"].includes(e.roth) &&
    e.identity === (e.roth !== "unknown") &&
    count(e.missing, -1, 31) && count(e.assets, 0, size) && count(e.marks, 0, e.assets) && count(e.activities, -1, 99) &&
    count(e.orders, -1, 499) && count(e.positions, -1, 100000) &&
    ["unknown", "present", "clear"].includes(e.obligations) &&
    ["unknown", "discrepancy", "empty", "observed"].includes(e.funding) &&
    ["unknown", "closed", "outside", "opening"].includes(e.clock) &&
    ["input", "response", "changed", "restriction", "configuration", "asset", "positions", "orders",
      "activities", "obligations", "funding", "clock", "window", "marks", "stale", "transport", "none"].includes(e.issue))
  if (e.issue === "none" || e.funding === "observed") {
    check(e.identity && e.assets === size && e.marks === size &&
      e.obligations === "clear" && e.missing === 0 && !e.positions && !e.orders && !e.activities &&
      e.funding === "observed" && (e.clock === "opening" ? e.issue === "none" :
        e.clock !== "unknown" && e.issue === "window"))
  }
}

function windowAt(market, now) {
  const opening = bells(Date.parse(market.close + "T23:59:59Z"))
  check(opening && !opening.open && new Date(opening.at).toISOString().slice(0, 10) === market.next)
  return now >= opening.at + 120000 && now < opening.at + 900000
}

function checkReferences(model, market) {
  check(fields(model, "assets basis close deadline lineage marks next receipt shared_sha256") &&
    model.basis === basis && model.close === market.close && model.next === market.next &&
    model.deadline === market.deadline && model.lineage === market.lineage &&
    model.shared_sha256 === market.shared_sha256 && [model.receipt, model.lineage, model.shared_sha256]
      .every(id => typeof id === "string" && /^[0-9a-f]{64}$/.test(id) && id !== "0".repeat(64)) &&
    Array.isArray(model.assets) && count(model.assets.length, 1, 21) &&
    Array.isArray(model.marks) && model.marks.length === model.assets.length &&
    new Set(model.assets.map(a => a.id)).size === model.assets.length &&
    new Set(model.assets.map(a => a.symbol)).size === model.assets.length &&
    model.assets.some(a => a.symbol === "BIL") && bytes(model).length <= 8192)
  for (const [i, mark] of model.marks.entries()) {
    const asset = model.assets[i]
    check(fields(asset, "id symbol") && fields(mark, "asset_id raw_close session symbol") &&
      typeof asset.id === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(asset.id) &&
      /[1-9a-f]/.test(asset.id) && typeof asset.symbol === "string" && /^[A-Z][A-Z0-9.]{0,14}$/.test(asset.symbol) &&
      mark.asset_id === asset.id && mark.symbol === asset.symbol && mark.session === model.close &&
      typeof mark.raw_close === "string" && /^[0-9]{1,11}(?:\.[0-9]{1,9})?$/.test(mark.raw_close) &&
      /[1-9]/.test(mark.raw_close))
  }
}

function references(projection, market) {
  const { assets, close, next, deadline, shared_sha256, lineage, receipt } = projection
  check(projection.marks && typeof projection.marks === "object" && !Array.isArray(projection.marks))
  const all = Object.values(projection.marks)
  const marks = assets.map(a => {
    const matches = all.filter(m => m.asset_id === a.id || m.symbol === a.symbol)
    check(matches.length === 1)
    return matches[0]
  })
  const model = { assets, basis, close, next, deadline, shared_sha256, lineage, receipt, marks }
  checkReferences(model, market)
  return model
}

function qualify(io, row, boot, now, unchanged) {
  const { result: market } = row
  const key = hash(bytes([basis, boot, row]))
  const inWindow = windowAt(market, now)
  const cache = io.cached()
  if (cache && cache.key === key && !inWindow) {
    const { model, drill } = cache
    checkReferences(model, market)
    check(cache.seal === hash(bytes([key, model, drill])) &&
      fields(drill, "bound checked held issue scenarios trading version") &&
      same(drill, { ...held, checked: drill.checked, issue: "none", scenarios: drill.scenarios }) &&
      count(drill.checked, boot, now) && count(drill.scenarios, 1, 1000))
    return { model, drill }
  }
  const raw = io.transfer("project", encode({ pins: pins(market) }, code(["projection"], true), io.objects(row)))
  checkModel(raw, market)
  const projection = JSON.parse(raw)
  check(projection.blocked === false)
  const model = references(projection, market)
  unchanged()
  const proof = payload("drill", raw, null, io.transfer)
  unchanged()
  const checked = io.clock()
  check(checked >= now && checked < model.deadline && fields(proof, "held scenarios trading") &&
    proof.held === true && proof.trading === false && count(proof.scenarios, 1, 1000))
  const drill = { ...held, checked, issue: "none", scenarios: proof.scenarios }
  const receipt = bytes({ ...held, kind: "operations", ...pins(market), checked, scenarios: proof.scenarios })
  // One immutable receipt per generation. Forced rechecks cannot replace it.
  io.receipt(market.shared_sha256, receipt)
  io.save({ key, model, drill, seal: hash(bytes([key, model, drill])) })
  return { model, drill }
}

export function inspect(request, io) {
  const { boot } = request
  check(fields(request, "boot expected mode provider support") && request.mode === "session" &&
    typeof request.expected === "string" && /^[A-Za-z0-9]{6,32}$/.test(request.expected) &&
    fields(request.provider, "key secret") && typeof request.provider.key === "string" &&
    typeof request.provider.secret === "string" && Number.isSafeInteger(boot) && boot > 0)
  io.publish("null")
  const row = io.read()
  const selected = hash(bytes(row))
  const unchanged = () => check(hash(bytes(io.read())) === selected)
  const { result: market, source } = row
  const { model, drill } = qualify(io, row, boot, io.clock(), unchanged)
  unchanged()
  const start = io.clock()
  const deadline = Math.min(start + 70000, market.deadline)
  check(deadline > start)
  const data = payload("read", bytes({ ...model, deadline }), request, io.transfer)
  if (data?.conflict === true || data?.value?.issue === "identity" ||
      data?.evidence?.issue === "identity") throw new IdentityConflict()
  unchanged()
  const checked = io.clock()
  check(checked >= start && checked < deadline && fields(data, "detail evidence value"))
  const { value, detail } = data
  verify(data.evidence, model.assets.length)
  const evidence = { ...data.evidence, detail, checked }
  const frame = { ...held, boot, ...pins(market), source, checked }
  const session = { ...held, mode: "session", identity: false, result: "unavailable" }
  if (fields(value, "issue")) {
    check(sessionIssues.includes(value.issue) && (detail === value.issue ||
      value.issue === "cashflow" && ["activity_page", "unexplained_activity", "ambiguous_activity",
        "history_flow", "transfer_visibility", "pending_amount"].includes(detail)))
    io.publish(JSON.stringify({ ...frame, issue: value.issue }))
  } else {
    check(detail === "none" && sessionUntil(value, checked, checked) && bells(start)?.at === bells(checked)?.at)
    if (Math.abs(value.cents) >= 999950) {
      evidence.detail = "unavailable"
      io.publish(JSON.stringify({ ...frame, issue: "unavailable" }))
    } else {
      io.publish(JSON.stringify({ ...frame, value }))
      session.identity = true
      session.result = "available"
    }
  }
  return { session, evidence, drill }
}

function main() {
  check(installed && process.argv.length === 2)
  const raw = readFileSync(0)
  try {
    check(raw.length > 0 && raw.length <= 8192)
    const request = JSON.parse(raw)
    const { seed, build } = json(join(support, "settings.json"))
    check(request.support === build)
    const checkHeld = () => {
      for (const dir of [original, previous, program]) check(readFileSync(join(dir, "HOLD")).equals(Buffer.from("HELD")))
    }
    const path = join(staging, "projection.json")
    const summary = inspect(request, {
      transfer: exchange, clock: Date.now,
      read() { checkHeld(); return snapshot(seed, request.boot) },
      objects: row => readObjects(join(root, "shared"), row),
      cached() { return existsSync(path) ? json(path, 16384) : null },
      save(cache) { checkHeld(); write(path, bytes(cache)) },
      receipt(selection, receipt) {
        checkHeld()
        const marker = join(staging, selection + ".receipt.json")
        if (existsSync(marker)) {
          const saved = json(marker, 256)
          check(fields(saved, "sha") && typeof saved.sha === "string" && /^[0-9a-f]{64}$/.test(saved.sha))
          const record = json(join(staging, "receipt-" + saved.sha + ".json"), 4096)
          check(hash(bytes(record)) === saved.sha && record.shared_sha256 === selection)
        } else {
          const sha = hash(receipt)
          write(join(staging, "receipt-" + sha + ".json"), receipt)
          write(marker, bytes({ sha }))
        }
      },
      publish(body) {
        checkHeld()
        write(join(base, "AegisMaxRoth59", "pending-session.json"), body)
      }
    })
    process.stdout.write(JSON.stringify(summary))
  } finally { raw.fill(0) }
}

if (import.meta.main) {
  try { main() } catch (error) { process.exitCode = exitCode(error) }
}
