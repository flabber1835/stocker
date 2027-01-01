// Caller authenticates the release, the earlier launcher's successful
// postflight, private folders, exclusive writer lock and time window.
// No CLI or default sender. Never write to the source or select a close.
import { lstatSync, readdirSync, realpathSync, writeFileSync } from "node:fs"
import { join, resolve } from "node:path"
import { check, command, encode, hash, limit } from "../aegis_roth/pipe.mjs"
import { json, load, pins, readObjects, scrub } from "../aegis_roth/store.mjs"
import { heldCommand, raw, sources } from "./review.mjs"
import { checkedDay, verifyWitness } from "./witness.mjs"

const build = "2b99cf621e3b5470918117c94202f169de60c571"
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

function previous({ pairedProgram, pairedPrivate }, pkg) {
  const body = raw(pairedProgram, "release.json", 8192)
  check(hash(body) === pkg.paired)
  const old = JSON.parse(body)
  check(old.version === 1 && old.build === build && old.run === pkg.pairedRun &&
    old.claim === pkg.claim && old.receipt === pkg.receipt && old.selection === pkg.selection)
  const runs = [pkg.run, old.run, old.claim, old.prior, old.reviewRun, old.replayRun, old.diagnosticRun]
  check(runs.every(token) && new Set(runs).size === runs.length &&
    ["R548.ONE.63.60", "R548.TWO.63.60"].includes(pkg.result))
  members(pairedPrivate, ["rate.claim", "rate.code"])
  equal(pairedPrivate, "rate.claim", old.run)
  equal(pairedPrivate, "rate.code", pkg.result)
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
  return { row, custody, modules: sources(pkg, hash) }
}

function prepare(paths, pkg) {
  const { row, custody, modules } = inspect(paths, pkg)
  const { files, digest } = checkedDay(custody)
  const shared = readObjects(join(paths.root, "shared"), row)
  const args = heldCommand(command, modules.pins, pkg.result)
  const input = encode({ pins: custody.selected, digest }, modules.code, shared, files)
  return { args, input, wirePin: JSON.parse(custody.receipt).sha256 }
}

export function transferHeld({ root, folder, directory, output, pairedProgram, pairedPrivate,
  pkg: supplied, before, clock, transfer }) {
  let stage = "C552.10"
  try {
    const paths = { root, folder, directory, pairedProgram, pairedPrivate }
    const pkg = { ...supplied, files: { ...supplied.files } }
    const start = clock()
    check(typeof transfer === "function" && Number.isSafeInteger(start) && Number.isSafeInteger(pkg.latest) &&
      before === String(pkg.latest) && start < pkg.latest)
    stage = "C552.11"
    const { args, input, wirePin } = prepare(paths, pkg)
    stage = "C552.12"
    members(output, [])
    const marker = "held.claim"
    writeFileSync(join(output, marker), pkg.run, { flag: "wx", mode: 0o600, flush: true })
    function claim() {
      members(output, [marker])
      equal(output, marker, pkg.run)
    }
    claim()
    const launch = clock()
    const remaining = 1200000 - (launch - start)
    check(Number.isSafeInteger(launch) && launch >= start && launch < pkg.latest && remaining > 0)
    stage = "C552.13"
    const response = transfer(args, input, 1024, Math.min(remaining, 1000000))
    stage = "C552.14"
    const { row, custody } = inspect(paths, pkg)
    check(hash(custody.receipt) === pkg.receipt && hash(custody.wire) === wirePin)
    scrub(join(root, "shared"), row)
    claim()
    stage = "C552.15"
    const record = verifyWitness(response, custody)
    const end = clock()
    check(Number.isSafeInteger(end) && end >= launch && end - start < 1200000)
    return record
  } catch {
    throw Error(stage)
  }
}
