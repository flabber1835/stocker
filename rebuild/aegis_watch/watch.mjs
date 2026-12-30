// Standalone Windows observer. Durable state contains no addresses or identifiers.
import { lstat, open, realpath, rename, unlink } from "node:fs/promises"
import { dirname, join } from "node:path"
import { dueSlot, verifiedBackup } from "./backups.mjs"
import { heartbeat, signal, validateId, validateOrigin } from "./network.mjs"

function requireValid(test) {
  if (!test) throw Error("Invalid monitor settings or evidence")
}

async function read(path) {
  const info = await lstat(path)
  requireValid(info.isFile() && info.nlink === 1 && info.size <= 4096 && await realpath(path) === path)
  const handle = await open(path, "r")
  try {
    const buffer = Buffer.alloc(4097)
    const { bytesRead } = await handle.read(buffer)
    const after = await handle.stat()
    requireValid(after.ino === info.ino && after.dev === info.dev && after.ctimeMs === info.ctimeMs &&
      after.size === bytesRead && bytesRead === info.size && after.nlink === 1)
    const text = buffer.subarray(0, bytesRead).toString("utf8")
    const result = JSON.parse(text)
    requireValid(JSON.stringify(result) === text)
    return result
  } finally {
    await handle.close()
  }
}

async function settings(root, now) {
  const config = await read(join(root, "settings.json"))
  requireValid(Object.keys(config).sort().join(",") === "evening,heartbeat,installedAt,morning,origin")
  const { origin, installedAt, heartbeat, morning, evening } = config
  validateOrigin(origin)
  requireValid(new Set([heartbeat, morning, evening].map(validateId)).size === 3)
  requireValid(Number.isSafeInteger(installedAt) && installedAt > 0 && installedAt <= now)
  return config
}

async function previous(path, now) {
  let state
  try {
    state = await read(path)
  } catch (error) {
    if (error.code !== "ENOENT") throw error
    return { lastHeartbeat: 0, morning: null, evening: null }
  }
  const { lastHeartbeat, checkedAt } = state
  requireValid(Number.isSafeInteger(lastHeartbeat) && Number.isSafeInteger(checkedAt) &&
    lastHeartbeat >= 0 && lastHeartbeat <= checkedAt && checkedAt <= now)
  for (const kind of ["morning", "evening"]) {
    const ack = state[kind]
    if (ack === null) continue
    const slot = dueSlot(ack.start, 0)
    requireValid(slot?.kind === kind && slot.start === ack.start && ack.start <= checkedAt &&
      ["success", "fail"].includes(ack.outcome))
  }
  return state
}

async function commit(path, report) {
  const temp = path + ".tmp"
  try {
    await unlink(temp)
  } catch (error) {
    if (error.code !== "ENOENT") throw error
  }
  const file = await open(temp, "wx", 0o600)
  try {
    await file.writeFile(JSON.stringify(report))
    await file.sync()
  } finally {
    await file.close()
  }
  await rename(temp, path)
}

async function pulse(config, report, now, transport) {
  if (report.lastHeartbeat && now - report.lastHeartbeat < 270_000) return "current"
  if (!await heartbeat(config.origin, now, transport)) return "unavailable"
  if (!await signal(config.heartbeat, "success", transport)) return "undelivered"
  report.lastHeartbeat = now
  return "sent"
}

async function backup(config, report, root, now, transport) {
  const slot = dueSlot(now, config.installedAt)
  if (!slot) return "inactive"
  const { kind, start, deadline } = slot
  if (report[kind]?.start === start) return report[kind].outcome
  const verified = await verifiedBackup(join(dirname(root), "AegisMaxBackup"), slot, now)
  if (!verified && now < deadline) return "waiting"
  const outcome = verified ? "success" : "fail"
  if (!await signal(config[kind], outcome, transport)) return "undelivered"
  report[kind] = { start, outcome }
  return outcome
}

export async function run(root, args, now, transport = fetch) {
  requireValid(Number.isSafeInteger(now) && Array.isArray(args) &&
    (args.length === 0 || (args.length === 1 && ["--check", "--probe-backups"].includes(args[0]))))
  const config = await settings(root, now)
  if (args[0] === "--check") return { ready: await heartbeat(config.origin, now, transport) }
  if (args[0] === "--probe-backups") {
    const morning = await signal(config.morning, "log", transport)
    const evening = await signal(config.evening, "log", transport)
    return { ready: morning && evening, morning, evening }
  }
  const path = join(root, "state", "report.json")
  const { lastHeartbeat, morning, evening } = await previous(path, now)
  const report = { checkedAt: now, lastHeartbeat, morning, evening }
  report.heartbeat = await pulse(config, report, now, transport)
  report.backup = await backup(config, report, root, now, transport)
  report.ready = ["current", "sent"].includes(report.heartbeat) &&
    !["fail", "undelivered"].includes(report.backup)
  await commit(path, report)
  return report
}

if (import.meta.main) {
  try {
    const result = await run(dirname(import.meta.dirname), process.argv.slice(2), Date.now())
    if (process.argv.length > 2) console.log(JSON.stringify(result))
    if (!result.ready) process.exitCode = 1
  } catch {
    console.error("External monitor failed")
    process.exitCode = 1
  }
}
