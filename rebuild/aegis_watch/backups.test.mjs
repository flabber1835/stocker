import test from "node:test"
import assert from "node:assert/strict"
import { spawnSync } from "node:child_process"
import { link, mkdir, mkdtemp, readFile, realpath, rmdir, symlink, unlink, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { dueSlot, verifiedBackup } from "./backups.mjs"
import { inspect } from "../tools/aegis_recovery_point.mjs"

const minute = 60_000
const now = Date.parse("2026-12-30T01:13:00Z")
const slot = dueSlot(now, 0)
const name = "aegis-20261230T011005Z-0123456789abcdef.aegis"

test("Pacific weekdays use local wall time in summer and winter, including UTC rollover", () => {
  for (const [kind, date, utc] of [
    ["morning", "2026-03-06", "2026-03-06T16:20:00Z"],
    ["morning", "2026-03-09", "2026-03-09T15:20:00Z"],
    ["evening", "2026-10-30", "2026-10-31T00:10:00Z"],
    ["evening", "2026-11-02", "2026-11-03T01:10:00Z"]
  ]) {
    const start = Date.parse(utc)
    const expected = { kind, date, start, deadline: start + 30 * minute }
    assert.deepEqual(dueSlot(start, start - 1), expected)
    assert.deepEqual(dueSlot(start + 35 * minute + 537, start - 1), expected)
    assert.equal(dueSlot(start - 1, start - 2), null)
    assert.equal(dueSlot(start + minute, start), null)
    assert.equal(dueSlot(start + minute, start + 1), null)
  }
  assert.equal(dueSlot(slot.start - 1, 0).kind, "morning")
  assert.equal(slot.kind, "evening")
  assert.equal(slot.date, "2026-12-29")
  assert.equal(dueSlot(Date.parse("2026-12-30T08:00:00Z"), 0), null)
  assert.equal(dueSlot(Date.parse("2026-03-07T19:00:00Z"), 0), null)
  assert.equal(dueSlot(Date.parse("2026-03-08T19:00:00Z"), 0), null)
  assert.equal(dueSlot(now, NaN), null)
})

async function fixture(t, filename = name) {
  const root = await mkdtemp(join(await realpath(tmpdir()), "aegis-watch-"))
  const receipts = join(root, "receipts")
  await mkdir(receipts)
  const paths = {
    status: join(root, "status.json"),
    seal: join(receipts, filename + ".json"),
    drill: join(receipts, filename + ".verified.json"),
    split: join(receipts, filename + ".split.json")
  }
  t.after(async () => {
    for (const path of Object.values(paths)) {
      try { await unlink(path) } catch (err) { if (err.code !== "ENOENT") throw err }
    }
    await rmdir(receipts)
    await rmdir(root)
  })
  async function prepare(changes = {}, patches = {}) {
    const common = {
      name: filename, sha256: "a".repeat(64), bytes: 1000, utc: "2026-12-30T01:10:04.8990000Z",
      close: "2026-12-29", held: false, lineage: "b".repeat(64)
    }
    const result = {
      status: "verified", phase: "complete", utc: common.utc, mode: "Backup", ...common,
      stale: false, newer_evidence: false, opening: "2026-12-29", shadow: "2026-12-28",
      comparison: "offline", trading_enabled: false, verified_utc: "2026-12-30T01:11:09.9931100Z",
      ...changes
    }
    const seal = { status: "sealed", ...Object.fromEntries(Object.keys(common).map(key => [key, result[key]])) }
    const split = {
      status: "verified", name: result.name, source_sha256: result.sha256, shared_sha256: "c".repeat(64),
      account_sha256: "d".repeat(64), close: result.close, lineage: result.lineage,
      recovery_hold: true, trading_enabled: false, completed_utc: result.verified_utc
    }
    const records = { status: { ...result, split }, seal, drill: { ...result, phase: "drill" }, split }
    for (const [part, path] of Object.entries(paths)) {
      await writeFile(path, JSON.stringify({ ...records[part], ...patches[part] }))
    }
  }
  return { paths, prepare, root }
}

test("host loss after a late close or next opening is uncovered even with an on-time backup", async t => {
  const { prepare, root } = await fixture(t)
  const day = "2026-12-29"
  const late = "2026-12-30T02:21:00Z" // 18:21 Pacific, after the evening slot
  const fill = "2026-12-30T14:35:00Z"
  const point = (close, opening, event) => inspect([root, close, opening, event], Date.parse(event))
  await prepare({ close: "2026-12-28" })
  assert.equal(await verifiedBackup(root, slot, now), true)
  assert.equal((await point(day, day, late)).reason, "session_mismatch")
  await prepare()
  assert.equal((await point(day, "2026-12-30", fill)).reason, "session_mismatch")
  assert.equal((await point(day, day, fill)).reason, "backup_predates_event")
})

test("recovery coverage depends on the start tick, not a later successful drill", async t => {
  const { prepare, root } = await fixture(t)
  await prepare()
  const point = event => inspect([root, "2026-12-29", "2026-12-29", event], now)
  const at = "2026-12-30T01:10:04"
  assert.equal((await point(at + ".899Z")).status, "covered")
  assert.equal((await point(at + ".8990001Z")).reason, "backup_predates_event")
  assert.equal((await point("UNKNOWN")).reason, "reconciliation_required")
  for (const event of ["", at + ".Z", at + "Z ", at + "+00:00", at + ".12345678Z",
                       "2026-12-30T01:13:00.0000001Z", "2026-12-30T24:00:00Z", "2026-02-29T01:00:00Z"]) {
    assert.deepEqual(await point(event), { status: "uncovered", reason: "invalid_input", trading_enabled: false })
  }
})

test("offline check refuses invalid inputs, conflicting split evidence and missing receipts", async t => {
  const { paths, prepare, root } = await fixture(t)
  const args = [root, "2026-12-29", "2026-12-29", "2026-12-30T01:00:00Z"]
  await prepare()
  for (const values of [args.slice(0, 3), [...args, "extra"], [".", ...args.slice(1)],
                        [root, "2026-02-29", ...args.slice(2)], [root, args[1], "UNKNOWN", args[3]]])
    assert.equal((await inspect(values, now)).status, "uncovered")
  await prepare({}, { split: { trading_enabled: true } })
  assert.deepEqual(await inspect(args, now), { status: "uncovered", reason: "unverified_evidence", trading_enabled: false })
  for (const file of Object.values(paths)) {
    await prepare()
    await unlink(file)
    assert.equal((await inspect(args, now)).reason, "unverified_evidence")
  }
})

test("a manual recovery point proves local coverage only and the CLI emits no private details", async t => {
  const { paths, prepare, root } = await fixture(t, name.replace("20261230T011005", "20201230T032105"))
  const day = "2020-12-29"
  const utc = "2020-12-30T03:21:04.0000000Z"
  const verified_utc = "2020-12-30T03:23:04.0000000Z"
  await prepare({ utc, verified_utc, close: day, opening: day, shadow: day })
  const after = Date.parse(verified_utc)
  assert.equal(await verifiedBackup(root, dueSlot(after, 0), after), false)
  const original = await readFile(paths.status)
  const tool = fileURLToPath(new URL("../tools/aegis_recovery_point.mjs", import.meta.url))
  for (const [event, code, expected] of [
    ["2020-12-30T02:21:00Z", 0, { status: "covered", reason: "matched", close: day, opening: day,
      started_utc: utc, completed_utc: verified_utc }],
    ["UNKNOWN", 1, { status: "uncovered", reason: "reconciliation_required" }],
    ["private", 1, { status: "uncovered", reason: "invalid_input" }]
  ]) {
    const run = spawnSync(process.execPath, [tool, root, day, day, event], { encoding: "utf8", windowsHide: true })
    assert.equal(run.stderr, "")
    assert.equal(run.status, code)
    assert.deepEqual(JSON.parse(run.stdout), { ...expected, trading_enabled: false })
  }
  assert.deepEqual(await readFile(paths.status), original)
  assert.equal(await verifiedBackup(root, dueSlot(after, 0), after), false)
})

test("only a clean, complete offline Backup and its exact independent receipts qualify", async t => {
  const { paths, prepare, root } = await fixture(t)
  await prepare()
  assert.equal(await verifiedBackup(root, slot, now), true)
  for (const changes of [
    { phase: "cleanup" }, { status: "attention" }, { mode: "Drill" }, { mode: "Migration" },
    { mode: "Compare" }, { held: true }, { trading_enabled: true }, { stale: true },
    { newer_evidence: true }, { comparison: "matched" }, { migratedFrom: name },
    { opening: "2026-12-30" }, { close: "2026-02-29" }, { shadow: "bad" },
    { sha256: "a".repeat(63) }, { bytes: -1 }, { bytes: "123" }, { lineage: "G".repeat(64) },
    { held: 0 }, { newer_evidence: undefined }, { trading_enabled: "false" }
  ]) {
    await prepare(changes)
    assert.equal(await verifiedBackup(root, slot, now), false, JSON.stringify(changes))
  }
  for (const patches of [
    { drill: { phase: "complete" } }, { drill: { held: true } }, { seal: { status: "verified" } },
    { seal: { sha256: "c".repeat(64) } }, { drill: { bytes: 999 } }, { seal: { name: "other" } },
    { seal: { lineage: "a".repeat(64) } }, { seal: { close: "2026-12-28" } },
    { drill: { verified_utc: "2026-12-30T01:11:09.9931101Z" } },
    { split: { source_sha256: "f".repeat(64) } }, { split: { account_sha256: "e".repeat(64) } },
    { status: { split: undefined } }
  ]) {
    await prepare({}, patches)
    assert.equal(await verifiedBackup(root, slot, now), false, JSON.stringify(patches))
  }
  for (const path of Object.values(paths)) {
    await prepare()
    await unlink(path)
    assert.equal(await verifiedBackup(root, slot, now), false)
  }
})

test("matching split records must independently qualify by the same deadline", async t => {
  const { paths, prepare, root } = await fixture(t)
  await prepare()
  const original = JSON.parse(await readFile(paths.status, "utf8"))
  for (const changes of [
    { status: "market" }, { status: "attention" }, { recovery_hold: false }, { trading_enabled: true },
    { name: "other" }, { lineage: "a".repeat(64) }, { source_sha256: "e".repeat(64) },
    { shared_sha256: "d".repeat(64) }, { account_sha256: null }, { close: "2026-12-28" },
    { completed_utc: "2026-12-30T01:11:09.9931099Z" }, { completed_utc: "2026-12-30T01:40:00.0000001Z" }
  ]) {
    const split = { ...original.split, ...changes }
    await writeFile(paths.status, JSON.stringify({ ...original, split }))
    await writeFile(paths.split, JSON.stringify(split))
    assert.equal(await verifiedBackup(root, slot, slot.deadline + minute), false)
  }
})

test("out-of-window, inverted, imprecise and future timestamps cannot qualify", async t => {
  const { prepare, root } = await fixture(t)
  const at = "2026-12-30T01:"
  await prepare({ utc: at + "10:00.0000000Z", verified_utc: at + "40:00.0000000Z" })
  assert.equal(await verifiedBackup(root, slot, slot.deadline), true)
  for (const change of [
    { utc: at + "09:59.9999999Z" }, { utc: at + "10:06.0000000Z" },
    { utc: at + "10:00.0Z" }, { utc: at + "10:00.0000000+00:00" },
    { utc: "2026-12-29T16:20:00.0000000Z" }, { verified_utc: at + "10:04.8990001Z" },
    { verified_utc: at + "10:04.8989999Z" }, { verified_utc: at + "40:00.0000001Z" },
    { verified_utc: "2026-11-31T01:12:00.0000000Z" }
  ]) {
    await prepare(change)
    assert.equal(await verifiedBackup(root, slot, slot.deadline + minute), false)
  }
  await prepare({ verified_utc: at + "13:00.0000001Z" })
  assert.equal(await verifiedBackup(root, slot, now), false)
  await prepare()
  assert.equal(await verifiedBackup(root, { ...slot, kind: "morning" }, now), false)
  assert.equal(await verifiedBackup(root, slot, now + 86_400_000), false)
})

test("only a valid generation for this run can select the receipts", async t => {
  for (const stamp of ["010959", "011099", "011500", "011206", "011005"]) {
    const { paths, prepare, root } = await fixture(t)
    const changed = name.replace("011005", stamp)
    paths.seal = join(root, "receipts", changed + ".json")
    paths.drill = join(root, "receipts", changed + ".verified.json")
    paths.split = join(root, "receipts", changed + ".split.json")
    const late = stamp === "011500" ? {
      utc: "2026-12-30T01:15:00.0000000Z", verified_utc: "2026-12-30T01:16:00.0000000Z"
    } : {}
    await prepare({ name: changed, ...late })
    assert.equal(await verifiedBackup(root, slot, slot.deadline), stamp === "011005")
  }
})

test("reject duplicate fields, malformed evidence, extra bytes, links and alternate paths", async t => {
  const { paths, prepare, root } = await fixture(t)
  await prepare()
  assert.equal(await verifiedBackup(root + "/.", slot, now), false)
  const alias = root + "-alias"
  await symlink(root, alias, "junction")
  try { assert.equal(await verifiedBackup(alias, slot, now), false) } finally { await unlink(alias) }
  const hard = join(root, "duplicate")
  await link(paths.seal, hard)
  try { assert.equal(await verifiedBackup(root, slot, now), false) } finally { await unlink(hard) }
  const original = await readFile(paths.status, "utf8")
  for (const raw of ["{", " ".repeat(4097), '{"status":"failed",' + original.slice(1), original + "\n"]) {
    await writeFile(paths.status, raw)
    assert.equal(await verifiedBackup(root, slot, now), false)
  }
})
