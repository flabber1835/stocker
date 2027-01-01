// Caller authenticates the release, the earlier launcher's postflight,
// private folders, exclusive writer lock and time window. Only a successful
// paired result can use the held witness path.
// No CLI or default sender. Never write to the source or select a close.
import { lstatSync, readdirSync, realpathSync, writeFileSync } from "node:fs"
import { join, resolve } from "node:path"
import { base, heldCommand, noticeCommand, raw, sources } from "./review.mjs"
import { checkedCapture, checkedDay, checkedNotices, verifyWitness } from "./witness.mjs"

const { check, command, encode, hash, limit } = await import(new URL("pipe.mjs", base))
const { json, load, pins, readObjects, scrub } = await import(new URL("store.mjs", base))
const build = "2b99cf621e3b5470918117c94202f169de60c571"
const failure = "C548.24.69.07"
const conflict = "Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate"
const token = value => typeof value === "string" && /^[a-f0-9]{32}$/.test(value)

function members(folder, names) {
  check(lstatSync(folder).isDirectory() && realpathSync.native(folder) === resolve(folder) &&
    JSON.stringify(readdirSync(folder).sort()) === JSON.stringify(names))
}

function equal(dir, name, text) {
  const expected = Buffer.from(text)
  check(raw(dir, name, expected.length).equals(expected))
}

function previous({ pairedProgram, pairedPrivate, notices }, pkg) {
  const body = raw(pairedProgram, "release.json", 8192)
  check(hash(body) === pkg.paired)
  const old = JSON.parse(body)
  check(old.version === 1 && old.build === build && old.run === pkg.pairedRun &&
    old.claim === pkg.claim && old.receipt === pkg.receipt)
  const runs = [pkg.run, old.run, old.claim, old.prior, old.reviewRun, old.replayRun, old.diagnosticRun]
  check(runs.every(token) && new Set(runs).size === runs.length)
  if (notices) {
    // The launcher proves the history of slots. The original and current
    // publication hashes are separate pins, even when their values coincide.
    check(old.selection === pkg.historicalSelection && typeof old.sid === "string" &&
      old.sid === pkg.sid && (!Object.hasOwn(pkg, "result") || pkg.result === failure))
    for (const name of ["selection", "ops", "capture", "review", "replay", "diagnostic"]) {
      check(typeof old[name] === "string" && /^[a-f0-9]{64}$/.test(old[name]))
      if (name !== "selection") check(old[name] === pkg[name])
    }
    for (const name of ["prior", "reviewRun", "replayRun", "diagnosticRun"]) check(old[name] === pkg[name])
  } else {
    check(old.selection === pkg.selection && ["R548.ONE.63.60", "R548.TWO.63.60"].includes(pkg.result))
  }
  members(pairedPrivate, ["rate.claim", "rate.code"])
  equal(pairedPrivate, "rate.claim", old.run)
  equal(pairedPrivate, "rate.code", notices ? failure : pkg.result)
}

function inspect(paths, pkg) {
  previous(paths, pkg)
  const { root, folder, directory } = paths
  const row = load(root, json(join(folder, "settings.json")).seed)
  const published = json(join(root, "published.json"))
  const selected = pins(row.result)
  check(row.source === "seed" && row.result.books === 63 && row.result.next === "2026-12-31" &&
    published.source === "seed" && published.held === true && published.trading === false &&
    JSON.stringify(pins(published)) === JSON.stringify(selected))
  // json() requires byte-canonical files. Match the Windows proof, not
  // the temporary hash of the pair of objects in the 5.48 comparison.
  const current = raw(root, "current.json", 1 << 20)
  const receipt = raw(root, "published.json", 8192)
  check(current.equals(Buffer.from(JSON.stringify(row))) && receipt.equals(Buffer.from(JSON.stringify(published))) &&
    hash(Buffer.concat([current, Buffer.from("|"), receipt])) === pkg.selection)
  check(!readdirSync(root).some(name => /\.(pending|ahead)$/i.test(name)) &&
    !lstatSync(join(root, "shared", "2026-12-31.sha256"), { throwIfNoEntry: false }))
  members(directory, ["capture.claim", "capture.code", "review.bin", "review.json"])
  equal(directory, "capture.claim", pkg.claim)
  equal(directory, "capture.code", conflict)
  const custody = { wire: raw(directory, "review.bin", limit), receipt: raw(directory, "review.json", 4096),
    receiptSha256: pkg.receipt, claim: pkg.claim, selected, result: pkg.result }
  return { row, custody, modules: sources(pkg, hash, paths.notices) }
}

function prepare(paths, pkg) {
  const { row, custody, modules } = inspect(paths, pkg)
  const { files, digest } = paths.notices ? checkedCapture(custody) : checkedDay(custody)
  const shared = readObjects(join(paths.root, "shared"), row)
  const args = paths.notices ? noticeCommand(command, modules.pins) : heldCommand(command, modules.pins, pkg.result)
  const input = encode({ pins: custody.selected, digest }, modules.code, shared, files)
  return { args, input, wirePin: JSON.parse(custody.receipt).sha256 }
}

export function transferHeld(options) {
  return exchange(options, false)
}

export function transferNotices(options) {
  return exchange(options, true)
}

function exchange({ root, folder, directory, output, pairedProgram, pairedPrivate,
  pkg: supplied, before, clock, transfer }, notices) {
  let stage = 10
  try {
    const paths = { root, folder, directory, pairedProgram, pairedPrivate, notices }
    const pkg = { ...supplied, files: { ...supplied.files } }
    const start = clock()
    check(typeof transfer === "function" && Number.isSafeInteger(start) && Number.isSafeInteger(pkg.latest) &&
      before === String(pkg.latest) && start < pkg.latest)
    stage = 11
    const { args, input, wirePin } = prepare(paths, pkg)
    stage = 12
    const marker = notices ? "notice.claim" : "held.claim"
    // The 5.53 worker already created its exclusive claim under the writer lock.
    if (!notices) {
      members(output, [])
      writeFileSync(join(output, marker), pkg.run, { flag: "wx", mode: 0o600, flush: true })
    }
    function claim() {
      members(output, [marker])
      equal(output, marker, pkg.run)
    }
    claim()
    const launch = clock()
    const remaining = 1200000 - (launch - start)
    check(Number.isSafeInteger(launch) && launch >= start && launch < pkg.latest && remaining > 0)
    stage = 13
    const response = transfer(args, input, notices ? 8192 : 1024, Math.min(remaining, 1000000))
    stage = 14
    const { row, custody } = inspect(paths, pkg)
    check(hash(custody.receipt) === pkg.receipt && hash(custody.wire) === wirePin)
    scrub(join(root, "shared"), row)
    claim()
    stage = 15
    const record = notices ? checkedNotices(response) : verifyWitness(response, custody)
    const end = clock()
    check(Number.isSafeInteger(end) && end >= launch && end - start < 1200000)
    return record
  } catch {
    if (notices) return "C553." + stage
    throw Error("C552." + stage)
  }
}
