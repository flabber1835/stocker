// Caller authenticates the release, the earlier launcher's postflight,
// private folders, exclusive writer lock and time window. Each witness
// requires its own specific prior outcome.
// No CLI or default sender. Never write to the source or select a close.
import { lstatSync, readdirSync, realpathSync, writeFileSync } from "node:fs"
import { join, resolve } from "node:path"
import { base, duplicateCommand, heldCommand, inventoryCommand, noticeCommand, spinCommand, spinWitnessCommand,
  raw, sources, watchCommand } from "./review.mjs"
import { checkedCapture, checkedDay, checkedNotices, checkedSpin, duplicatePrior, spinResult,
  verifyDuplicateWitness, verifyInventory, verifySpinWitness, verifyWatchWitness, verifyWitness } from "./witness.mjs"

const { check, command, encode, hash, limit } = await import(new URL("pipe.mjs", base))
const { json, load, pins, readObjects, scrub } = await import(new URL("store.mjs", base))
const build = "2b99cf621e3b5470918117c94202f169de60c571"
const failure = "C548.24.69.07"
const noticeBuild = "3a0d3b9ba35434953f4d0341bb9ae612ea261ae0"
const spinBuild = "3e45c824bd2cf8fec199d6b5c992ef16a6b965bc"
const affected = "R553|FLEX:spin_offs:2027-01-04:B:CHANGED:0001:other"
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

// PowerShell writes .NET ticks as an integer larger than Number.MAX_SAFE_INTEGER.
// Compare the exact decimal tokens across the authenticated manifests.
export function spinManifest(body) {
  return JSON.parse(body, (key, value, context) => {
    if (key !== "boot") return value
    check(typeof value === "number" && /^[1-9][0-9]{17}$/.test(context.source))
    return context.source
  })
}

function previousDiagnostic(paths, pkg, parent, key, buildId, result) {
  const folder = paths[key + "Private"]
  const body = raw(paths[key + "Program"], "release.json", 8192)
  check(hash(body) === pkg[key])
  const old = spinManifest(body)
  check(old.version === 1 && old.build === buildId && old.run === pkg[key + "Run"] &&
    typeof old.selection === "string" && /^[a-f0-9]{64}$/.test(old.selection) &&
    old.selection === pkg[key + "Selection"] && Number.isSafeInteger(old.latest) &&
    Number.isSafeInteger(parent.latest) && parent.latest <= old.latest && old.latest <= pkg.latest &&
    typeof old.boot === "string" && old.boot === parent.boot && token(old.engine) && old.engine === parent.engine)
  for (const name of ["boot", "engine", "sid", "ops", "claim", "receipt", "prior", "capture",
    "review", "reviewRun", "replay", "replayRun", "diagnostic", "diagnosticRun", "paired", "pairedRun",
    "historicalSelection"]) check(old[name] === pkg[name])
  members(folder, [key + ".claim", key + ".code"])
  equal(folder, key + ".claim", old.run)
  equal(folder, key + ".code", result)
  return old
}

function requiresSpin(mode) {
  return mode === spinWitness || mode === duplicate || mode === inventory || mode === watch
}

function previousSpin(paths, pkg, notice) {
  if (paths.mode === spinWitness) spinResult(pkg.result)
  else duplicatePrior(pkg.result)
  // The authenticated launcher completion has no run ID. The caller must
  // independently pin it to this release, not infer success from spin.code.
  const record = { held: true, trading: false, bound: false, code: pkg.result }
  check(hash(Buffer.from(JSON.stringify(record))) === pkg.spinCompletion)
  const old = previousDiagnostic(paths, pkg, notice, "spin", spinBuild, pkg.result)
  check(!Object.hasOwn(old, "result") && old.notice === pkg.notice &&
    old.noticeRun === pkg.noticeRun && old.noticeSelection === pkg.noticeSelection)
  for (const name of ["ops", "capture", "review", "replay", "diagnostic", "historicalSelection",
    "noticeSelection", "spinSelection"]) check(pkg[name] !== "0".repeat(64))
}

function previous(paths, pkg) {
  const { pairedProgram, pairedPrivate, mode } = paths
  const body = raw(pairedProgram, "release.json", 8192)
  check(hash(body) === pkg.paired)
  const withSpin = requiresSpin(mode)
  const withNotice = mode === spin || withSpin
  const old = withNotice ? spinManifest(body) : JSON.parse(body)
  check(old.version === 1 && old.build === build && old.run === pkg.pairedRun &&
    old.claim === pkg.claim && old.receipt === pkg.receipt)
  const runs = [pkg.run, old.run, old.claim, old.prior, old.reviewRun, old.replayRun, old.diagnosticRun]
  if (withNotice) runs.push(pkg.noticeRun)
  if (withSpin) runs.push(pkg.spinRun)
  check(runs.every(token) && new Set(runs).size === runs.length)
  if (mode !== held) {
    // The launcher proves the history of slots. The original and current
    // publication hashes are separate pins, even when their values coincide.
    check(old.selection === pkg.historicalSelection && typeof old.sid === "string" &&
      old.sid === pkg.sid && (withSpin || !Object.hasOwn(pkg, "result") || pkg.result === failure))
    for (const name of ["selection", "ops", "capture", "review", "replay", "diagnostic"]) {
      check(typeof old[name] === "string" && /^[a-f0-9]{64}$/.test(old[name]))
      if (name !== "selection") check(old[name] === pkg[name])
    }
    for (const name of ["prior", "reviewRun", "replayRun", "diagnosticRun"]) check(old[name] === pkg[name])
    if (withNotice) {
      const notice = previousDiagnostic(paths, pkg, old, "notice", noticeBuild, affected)
      if (withSpin) previousSpin(paths, pkg, notice)
    }
  } else {
    check(old.selection === pkg.selection && ["R548.ONE.63.60", "R548.TWO.63.60"].includes(pkg.result))
  }
  members(pairedPrivate, ["rate.claim", "rate.code"])
  equal(pairedPrivate, "rate.claim", old.run)
  equal(pairedPrivate, "rate.code", mode === held ? pkg.result : failure)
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
  return { row, custody, modules: sources(pkg, hash, paths.mode.operation) }
}

function prepare(paths, pkg) {
  const { row, custody, modules } = inspect(paths, pkg)
  const { files, digest } = paths.mode === held ? checkedDay(custody) : checkedCapture(custody)
  const shared = readObjects(join(paths.root, "shared"), row)
  const args = paths.mode.command(command, modules.pins, pkg.result)
  const header = { pins: custody.selected, digest }
  if (requiresSpin(paths.mode)) header.expected = pkg.result
  const input = encode(header, modules.code, shared, files)
  return { args, input, wirePin: JSON.parse(custody.receipt).sha256 }
}

const held = { operation: "witness", command: heldCommand, marker: "held.claim", maximum: 1024, verify: verifyWitness }
const notices = { operation: "announcements", command: noticeCommand, marker: "notice.claim", maximum: 8192, verify: checkedNotices }
const spin = { operation: "spin_review", command: spinCommand, marker: "spin.claim", maximum: 128, verify: checkedSpin }
const spinWitness = { operation: "spin_witness", command: spinWitnessCommand, marker: "witness.claim",
  maximum: 1024, verify: verifySpinWitness }
const duplicate = { operation: "duplicate_witness", command: duplicateCommand, marker: "duplicate.claim",
  maximum: 1024, verify: verifyDuplicateWitness }
const inventory = { operation: "identity_inventory", command: inventoryCommand, marker: "inventory.claim",
  maximum: 40, verify: verifyInventory }
const watch = { operation: "watch_witness", command: watchCommand, marker: "watch.claim",
  maximum: 1024, verify: verifyWatchWitness }

export function transferHeld(options) {
  return exchange(options, held)
}

export function transferNotices(options) {
  return exchange(options, notices)
}

export function transferSpin(options) {
  return exchange(options, spin)
}

export function transferSpinWitness(options) {
  return exchange(options, spinWitness)
}

export function transferDuplicate(options) {
  return exchange(options, duplicate)
}

export function transferInventory(options) {
  return exchange(options, inventory)
}

export function transferWatch(options) {
  return exchange(options, watch)
}

function exchange({ root, folder, directory, output, pairedProgram, pairedPrivate, noticeProgram, noticePrivate,
  spinProgram, spinPrivate, pkg: supplied, before, clock, transfer }, mode) {
  let stage = 10
  try {
    const paths = { root, folder, directory, pairedProgram, pairedPrivate, noticeProgram, noticePrivate,
      spinProgram, spinPrivate, mode }
    const pkg = { ...supplied, files: { ...supplied.files } }
    const start = clock()
    check(typeof transfer === "function" && Number.isSafeInteger(start) && Number.isSafeInteger(pkg.latest) &&
      before === String(pkg.latest) && start < pkg.latest)
    stage = 11
    const { args, input, wirePin } = prepare(paths, pkg)
    stage = 12
    const { marker } = mode
    // The diagnostic workers already created an exclusive claim under the writer lock.
    if (mode === held || mode === spinWitness) {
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
    const response = transfer(args, input, mode.maximum, Math.min(remaining, 1000000))
    stage = 14
    const { row, custody } = inspect(paths, pkg)
    check(hash(custody.receipt) === pkg.receipt && hash(custody.wire) === wirePin)
    scrub(join(root, "shared"), row)
    claim()
    stage = 15
    const record = mode.verify(response, custody)
    const end = clock()
    check(Number.isSafeInteger(end) && end >= launch && end - start < 1200000)
    return record
  } catch {
    if (mode === watch) return "C567." + stage
    if (mode === inventory) return "C565." + stage
    if (mode === duplicate) return "C564." + stage
    if (mode === spin) return "C554." + stage
    if (mode === notices) return "C553." + stage
    if (mode === spinWitness) throw Error("C560." + stage)
    throw Error("C552." + stage)
  }
}
