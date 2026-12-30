// This reader has no NAS access. It checks only the Windows runner's local proof.
import { lstat, open, realpath } from "node:fs/promises"
import { isAbsolute, join, resolve } from "node:path"
import { isDeepStrictEqual } from "node:util"

const pacific = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/Los_Angeles", weekday: "short", year: "numeric",
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
})
const minute = 60_000
const morning = 8 * 60 + 20
const evening = 17 * 60 + 10

const pacificParts = now => Object.fromEntries(pacific.formatToParts(now).map(p => [p.type, p.value]))
const calendarDate = parts => parts.year + "-" + parts.month + "-" + parts.day

export function dueSlot(now, installedAt) {
  if (![now, installedAt].every(Number.isSafeInteger) || installedAt < 0 || now <= installedAt) return null
  const parts = pacificParts(now)
  if (["Sat", "Sun"].includes(parts.weekday)) return null
  const time = Number(parts.hour) * 60 + Number(parts.minute)
  if (time < morning) return null
  const kind = time >= evening ? "evening" : "morning"
  // Daylight saving transitions occur on Sundays, outside either weekday slot.
  const start = now - now % minute - (time - (kind === "morning" ? morning : evening)) * minute
  if (installedAt >= start) return null
  return { kind, date: calendarDate(parts), start, deadline: start + 30 * minute }
}

const maxBytes = 4096
const hash = value => typeof value === "string" && /^[a-f0-9]{64}$/.test(value)
const generation = /^aegis-(\d{8}T\d{2}[0-5]\d[0-5]\dZ)-[a-f0-9]{16}\.aegis$/

function check(ok) {
  if (!ok) throw Error("Missing backup proof")
}

function regular(info) {
  return info.isFile() && info.nlink === 1 && info.size > 0 && info.size <= maxBytes
}

async function record(path) {
  const before = await lstat(path)
  check(regular(before) && await realpath(path) === path)
  const file = await open(path, "r")
  try {
    const buffer = Buffer.alloc(maxBytes + 1)
    const { bytesRead } = await file.read(buffer)
    const after = await file.stat()
    check(regular(after) && after.dev === before.dev && after.ino === before.ino &&
      before.size === bytesRead && after.size === bytesRead && before.ctimeMs === after.ctimeMs)
    const raw = buffer.subarray(0, bytesRead).toString("utf8")
    const parsed = JSON.parse(raw)
    // The Windows runner emits compact JSON. Reject duplicate keys and trailing data.
    check(JSON.stringify(parsed) === raw)
    return parsed
  } finally {
    await file.close()
  }
}

export function day(value) {
  return typeof value === "string" && /^\d{4}-\d\d-\d\d$/.test(value) &&
    new Date(value + "T00:00:00Z").toISOString().slice(0, 10) === value
}

// Windows emits seven fractional digits. Keep 100 ns ticks for boundary comparisons.
const ticks = ms => BigInt(ms) * 10_000n
export function timestamp(value) {
  check(typeof value === "string")
  const match = /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)\.(\d{7})Z$/.exec(value)
  check(match)
  const second = new Date(match[1] + "Z")
  check(second.toISOString() === match[1] + ".000Z")
  return ticks(second.getTime()) + BigInt(match[2])
}

function archiveTime(ms) {
  return new Date(Number(ms / 10_000n)).toISOString().slice(0, 19).replace(/[-:]/g, "") + "Z"
}

function validate(row, slot, now) {
  const { utc, verified_utc, name, sha256, bytes, close, opening, shadow, lineage } = row
  const started = timestamp(utc)
  const verified = timestamp(verified_utc)
  check(verified >= started && verified <= ticks(now))
  if (slot) check(started >= ticks(slot.start) && started < ticks(slot.start + 5 * minute) &&
    verified <= ticks(slot.deadline))
  const match = typeof name === "string" && generation.exec(name)
  check(match && archiveTime(started) <= match[1] && match[1] <= archiveTime(verified))
  check(hash(sha256) && hash(lineage) && Number.isSafeInteger(bytes) && bytes >= 25 &&
    bytes <= 16 * 2 ** 30 + 32 * 2 ** 20 + 23)
  const date = slot?.date ?? calendarDate(pacificParts(Date.parse(utc)))
  check([close, opening, shadow].every(value => day(value) && value <= date))
  const common = { name, sha256, bytes, utc, close, held: false, lineage }
  check(isDeepStrictEqual(row, {
    ...common, status: "verified", phase: "complete", mode: "Backup",
    stale: false, newer_evidence: false, opening, shadow, comparison: "offline",
    trading_enabled: false, verified_utc
  }))
  return { status: "sealed", ...common }
}

// A local recovery point can be off schedule. Only verifiedBackup qualifies a slot.
export async function recoveryEvidence(root, now, slot = null) {
  try {
    check(isAbsolute(root) && !/^[\\/]{2}/.test(root) && resolve(root) === root)
    const path = join(root, "status.json")
    const status = await record(path)
    const { split, ...full } = status
    const seal = validate(full, slot, now)
    const base = join(root, "receipts", status.name)
    check(isDeepStrictEqual(await record(base + ".json"), seal))
    check(isDeepStrictEqual(await record(base + ".verified.json"), { ...full, phase: "drill" }))
    const { shared_sha256, account_sha256, completed_utc } = split
    check(hash(shared_sha256) && hash(account_sha256) && shared_sha256 !== account_sha256)
    const completed = timestamp(completed_utc)
    check(completed >= timestamp(full.verified_utc) && completed <= ticks(now))
    if (slot) check(completed <= ticks(slot.deadline))
    check(isDeepStrictEqual(split, {
      status: "verified", name: full.name, source_sha256: full.sha256, shared_sha256, account_sha256,
      lineage: full.lineage, close: full.close, recovery_hold: true, trading_enabled: false, completed_utc
    }))
    check(isDeepStrictEqual(await record(base + ".split.json"), split))
    check(isDeepStrictEqual(await record(path), status))
    return { close: full.close, opening: full.opening, started_utc: full.utc, completed_utc }
  } catch {
    return null
  }
}

export async function verifiedBackup(root, slot, now) {
  try {
    check(slot && isDeepStrictEqual(slot, dueSlot(now, 0)))
    return (await recoveryEvidence(root, now, slot)) !== null
  } catch {
    return false
  }
}
