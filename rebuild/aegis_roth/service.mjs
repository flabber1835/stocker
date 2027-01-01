import { randomBytes } from "node:crypto"
import { existsSync, readFileSync } from "node:fs"
import { join, dirname } from "node:path"
import { fileURLToPath } from "node:url"
import { createDisplay, probe } from "./display.mjs"

const folder = dirname(fileURLToPath(import.meta.url))
// The display is restricted to its original read list. The three writer
// paths and the observer must share the same version of the archive reader.
const version = folder === "C:\\ProgramData\\AegisMaxRoth55" && process.argv[2] !== "Display" ? "./watch568/" : "./"
const { budget, check, remaining, transact } = await import(version + "pipe.mjs")
const { json, load, maximumArchive, nextPublication, pins, restore, scrub, seedMarket, update, weight, write } =
  await import(version + "store.mjs")
const root = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth55"

export function observation(row, boot, observed) {
  check(Number.isSafeInteger(boot) && boot > 0 && boot <= observed)
  const { books, voters, close, next, deadline, target } = row.result
  return { version: 1, observed, boot, nonce: randomBytes(16).toString("hex"), held: true, bound: false,
    trading: false, books, voters, close, due: observed >= deadline ? next : close, target, source: row.source }
}

function privateInput() {
  const raw = readFileSync(0)
  try {
    check(raw.length > 0 && raw.length <= 16384)
    return JSON.parse(raw.toString("utf8"))
  } finally { raw.fill(0) }
}

async function notify(slot) {
  const { signal, validateId } = await import("./network.mjs")
  const ids = privateInput()
  check(Object.keys(ids).sort().join(" ") === "evening heartbeat morning" &&
    new Set(Object.values(ids).map(validateId)).size === 3)
  remaining(7500)
  check(await signal(ids[slot], "success"))
}

function optional(path, maximum) {
  try { return json(path, maximum) } catch { return null }
}

const matches = (record, row) => record?.close === row.result.close &&
  record.shared_sha256 === row.result.shared_sha256 && record.lineage === row.result.lineage

export function monitor(base, row, sample, receipt, { enrolled, incident, validPortrait, sessionUntil }) {
  const { observed, nonce, boot, close, source } = sample
  const path = join(base, "monitor.json")
  const old = optional(path)
  const active = enrolled || old?.active === true
  const modelRequired = !!validPortrait || active || old?.modelRequired === true
  const previous = matches(old, row) && old.boot === boot && Number.isSafeInteger(old.observed) &&
    old.observed <= observed && [old.since, old.readerSince, old.lastRead ?? boot, old.lastModel ?? boot].every(
      n => Number.isSafeInteger(n) && n >= boot && n <= old.observed) ? old : null
  const since = previous?.since ?? observed
  const model = optional(join(base, "portrait.json"), 65536)
  const modelReady = matches(model, row) && model.deadline === row.result.deadline &&
    !!validPortrait?.(model, sample, receipt, observed)
  const current = optional(join(base, "session.json"), 1024)
  const valid = matches(current, row) && current.version === 1 && current.boot === boot &&
    current.source === source && current.held === true && current.bound === false && current.trading === false &&
    Number.isSafeInteger(current.checked) && current.checked <= observed && current.checked >= boot &&
    observed - current.checked < 600000
  const exact = field => Object.keys(current).sort().join(" ") ===
    ["boot", "bound", "checked", "close", "held", "lineage", "shared_sha256", "source", "trading", field,
      "version"].sort().join(" ")
  const available = valid && exact("value") && !!sessionUntil?.(current.value, current.checked, observed) &&
    Math.abs(current.value.cents) < 999950
  const ok = available || valid && exact("issue") && ["history", "baseline", "cashflow", "unavailable"].includes(current.issue)
  const lastRead = ok ? current.checked : previous?.lastRead ?? null
  const lastModel = modelReady ? observed : previous?.lastModel ?? null
  const readerSince = previous?.active ? previous.readerSince : observed
  const capacity = Math.floor(100 * Math.max(weight(row) / maximumArchive, row.objects.length / 5000))
  const report = optional(join(base, "collection.json"))
  const collector = matches(report, row) && report.captured === close ? report.warnings : null
  const issuer = ["current", "expired", "missing"].includes(collector?.issuer) ? collector.issuer : "unknown"
  const blocked = incident || capacity >= 70 || (modelRequired && observed - (lastModel ?? since) >= 1200000) ||
    (active && (!enrolled || observed - (lastRead ?? readerSince) >= 1200000))
  const reader = incident ? "hold" : !active ? "inactive" : !enrolled ? "absent" :
    available ? "available" : ok ? "unavailable" : "waiting"
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n : null
  const verified = Date.parse(receipt.verified)
  const health = { ...pins(row.result), version: 1, nonce, boot, observed, since, active,
    modelRequired, modelReady, reader, lastRead, lastModel, readerSince, capacity, blocked, issuer,
    verified: Number.isSafeInteger(verified) && verified > 0 && verified <= observed ? verified : null,
    near: count(collector?.near), unresolved: count(collector?.unresolved), conflicts: count(collector?.conflicts) }
  write(path, JSON.stringify(health))
  return health
}

export function parseRun([action, ...args]) {
  if (["Market", "Inspect", "Restore", "Backup"].includes(action)) {
    const n = action === "Market" ? 0 : 1
    if (args.length > n) {
      const ms = args.pop()
      check(/^[1-9]\d{0,6}$/.test(ms))
      budget(Number(ms))
    }
    check(args.length === n)
  } else check(args.length === (action === "Observe" ? 1 : 0))
  return [action, args[0]]
}

async function run(args) {
  const [action, option] = parseRun(args)
  check(folder === "C:\\ProgramData\\AegisMaxRoth55")
  const { origin, login, seed } = json(join(folder, "settings.json"))
  const config = { root, origin, login }
  if (action === "Display") {
    createDisplay(config).listen(8186, "127.0.0.1")
    return
  }
  if (action === "Seed") return seedMarket(root, seed)
  if (action === "Market") {
    const provider = privateInput()
    return update(root, seed, () => provider)
  }
  const row = load(root, seed)
  if (action === "Probe") {
    const { result } = transact("collect", pins(row.result), new Map(), new Map(), privateInput(), true)
    check(result.status === "observed" && result.close === row.result.close)
    return
  }
  if (action === "Inspect") {
    check(["manual", "close", "morning", "evening"].includes(option))
    const selected = nextPublication(root, seed, row, option !== "close")
    scrub(join(root, "shared"), selected ?? row)
    remaining()
    if (selected) console.log(selected.result.shared_sha256)
    return
  }
  if (action === "Restore") {
    check(/^[a-f0-9]{32}$/.test(option))
    restore(join(root, option), nextPublication(root, seed, row, true))
    return
  }
  if (action === "Observe") {
    scrub(join(root, "shared"), row, Number(option))
    const receipt = json(join(root, "published.json"))
    check(receipt.shared_sha256 === row.result.shared_sha256 && receipt.lineage === row.result.lineage &&
      receipt.close === row.result.close && receipt.held === true && receipt.trading === false)
    const sample = observation(row, Number(option), Date.now())
    const model = existsSync(join(folder, "corona", "portrait.mjs"))
    const health = monitor(root, row, sample, receipt, {
      validPortrait: model && (await import("./corona/portrait.mjs")).validPortrait || undefined,
      sessionUntil: model && (await import("./corona/bells.mjs")).sessionUntil || undefined,
      enrolled: existsSync("C:\\ProgramData\\AegisMaxRoth59\\session-only.txt"),
      incident: existsSync(join(root, "..", "AegisMaxRoth59", "identity.hold"))
    })
    write(join(root, "status.json"), JSON.stringify(sample))
    check(!health.blocked && await probe(config))
    await notify("heartbeat")
    return
  }
  check(action === "Backup" && ["morning", "evening"].includes(option) && Date.now() < row.result.deadline)
  await notify(option)
}

if (import.meta.main) {
  try {
    await run(process.argv.slice(2))
  } catch {
    process.exitCode = 1
  }
}
