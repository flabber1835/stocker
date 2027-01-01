import assert from "node:assert/strict"
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, realpathSync, rmdirSync,
  unlinkSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { command, decode, encode, hash } from "../aegis_roth/pipe.mjs"
import { pins, seedMarket } from "../aegis_roth/store.mjs"
import { inspect } from "./capture.mjs"
import { wire } from "./synthetic.mjs"
import { compare, duplicateCommand, heldCommand, inventoryCommand, noticeCommand, offline, spinCommand,
  spinWitnessCommand, watchCommand } from "./review.mjs"
import { spinManifest, transferDuplicate, transferHeld, transferInventory, transferNotices, transferSpin,
  transferSpinWitness, transferWatch } from "./transfer.mjs"
import { checkedNotices, checkedSpin } from "./witness.mjs"
import { seal } from "./vault.mjs"

const provider = { key: "synthetic", secret: "never-disclose" }
const bytes = data => Buffer.from(JSON.stringify(data))
const start = Date.parse("2026-12-31T22:20:00Z")
const cutoff = Date.parse("2027-01-01T04:35:00Z")
const diagnostic = Buffer.from("C533.01")

function fixture(t) {
  const root = realpathSync.native(mkdtempSync(join(tmpdir(), "capture-test-")))
  const directory = realpathSync.native(mkdtempSync(join(tmpdir(), "review-test-")))
  writeFileSync(join(directory, "capture.claim"), "1".repeat(32))
  const shared = join(root, "shared")
  mkdirSync(shared)
  t.after(() => {
    for (const dir of [shared, root, directory]) {
      for (const name of readdirSync(dir)) unlinkSync(join(dir, name))
      rmdirSync(dir)
    }
  })
  const manifest = Buffer.from("synthetic seed")
  const id = hash(manifest)
  const result = { close: "2026-12-30", next: "2026-12-31", deadline: Date.parse("2026-12-31T21:45:00Z"),
    shared_sha256: id, lineage: "b".repeat(64), status: "verified", recovery_hold: true, trading_enabled: false,
    books: 63, voters: 60, target: 0.5 }
  const seed = pins(result)
  const day = Buffer.from("a".repeat(64) + "\n")
  const files = new Map([["aegis-archive.role", Buffer.from("shared")], ["2026-12-30.sha256", day],
    [id + ".aegis", manifest], [id + ".verified.json", bytes(result)]])
  const row = seedMarket(root, seed, () => ({ result, files }))
  const receipt = { ...seed, source: "seed", held: true, trading: false }
  const modules = new Map(["collect.py", "provider.py"].map(name => [name, Buffer.from("fixture " + name)]))
  for (const [name, data] of modules) writeFileSync(join(root, name), data)
  const save = (name, value) => writeFileSync(join(root, name), bytes(value))
  save("settings.json", { seed })
  save("published.json", receipt)
  const io = { root, directory, folder: root, input: () => bytes({ provider }), clock: () => start, before: String(cutoff) }
  return { io, save, row, receipt, seed, modules, files, pending: id + ".pending", ahead: hash(day) + ".ahead" }
}

for (const issuer of [true, false]) test("one exact installed collect frame, issuer " + issuer, async t => {
  const { io, modules, files, seed } = fixture(t)
  if (issuer) {
    const data = Buffer.from("{}")
    modules.set("issuer-reference.json", data)
    writeFileSync(join(io.root, "issuer-reference.json"), data)
  }
  const state = () => [io.root, join(io.root, "shared")].map(dir => readdirSync(dir, { withFileTypes: true })
    .filter(entry => entry.isFile()).map(entry => [entry.name, hash(readFileSync(join(dir, entry.name)))]))
  const before = state()
  const raw = bytes({ provider })
  const calls = []
  const code = await inspect({ ...io, input: () => raw, transfer(args, frame, max, timeout) {
    calls.push({ args, frame, copy: Buffer.from(frame), max, timeout })
    return diagnostic
  } })
  assert.equal(code, "C533.01")
  assert.equal(calls.length, 1)
  const [{ args, frame, copy, max, timeout }] = calls
  const original = command("collect")
  const entry = ["diagnose.py", "difference.py", "preserve.py"].map(name =>
    readFileSync(new URL(name, import.meta.url), "utf8").replaceAll("\r\n", "\n")).join("\n")
  original[original.length - 2] = "__name__='aegis_quarantine'\n" + original.at(-2) + "\n" + entry
  assert.deepEqual(args, original)
  assert.equal(max, 384 << 20)
  assert.equal(timeout, 1250000)
  assert.deepEqual(copy, encode({ pins: seed, provider, probe: false }, modules, files, new Map()))
  assert.ok(raw.every(n => !n) && frame.every(n => !n))
  assert.deepEqual(state(), before)
})

test("one collection seals only the dedicated review directory and cannot be repeated", async t => {
  const { io, seed } = fixture(t)
  const report = "Q533.CONFLICT.OK|ABC:cash_dividends:2026-12-30:added:none"
  let requests = 0
  const frame = wire(report)
  const run = () => inspect({ ...io, transfer() { requests++; return frame } })
  assert.equal(await run(), report)
  assert.deepEqual(JSON.parse(readFileSync(join(io.directory, "review.json"))).selected, seed)
  assert.deepEqual(readFileSync(join(io.directory, "review.bin")), frame)
  assert.equal(await run(), "C533.95")
  assert.equal(requests, 1)
  assert.deepEqual(readdirSync(io.root).filter(name => /review|pending|ahead|collection/.test(name)), [])
})

test("invalid, duplicate, oversized and account fields fail before any transfer", async t => {
  const { io } = fixture(t)
  for (const raw of [bytes({ provider, expected: "account" }), bytes({ provider: { ...provider, id: 1 } }),
    bytes({ provider: { ...provider, key: "bad key" } }), bytes({ provider: { ...provider, secret: 42 } }),
    Buffer.from('{"provider":null,"provider":' + JSON.stringify(provider) + '}'),
    bytes({ provider: { ...provider, secret: "a".repeat(2048) } })]) {
    assert.equal(await inspect({ ...io, input: () => raw }), "C533.91")
    assert.ok(raw.every(n => !n))
  }
})

test("mandatory writer cutoff is checked at startup and again after preparing the frame", async t => {
  const { io } = fixture(t)
  let calls = 0
  const transfer = () => { calls++; return diagnostic }
  for (const before of [undefined, "", cutoff, String(start), String(cutoff + 1),
    "0" + cutoff, cutoff + " ", cutoff + ".0", "1.7987781e12"]) {
    assert.equal(await inspect({ ...io, before, transfer }), "C533.92")
  }
  const before = String(start + 1)
  const run = (...times) => inspect({ ...io, before, clock: () => times.shift(), transfer })
  assert.equal(await run(start + 1), "C533.92")
  assert.equal(await run(start, start + 1), "C533.99")
  assert.equal(calls, 0)
  assert.equal(await run(start, start, start + 1500001), "C533.99")
  assert.equal(await run(start, start, start + 1), "C533.01")
  assert.equal(calls, 2)
})

test("exclusive launch boundary, backwards time, late completion", async t => {
  const { io } = fixture(t)
  for (const [times, expected, count] of [
    [[start - 1], "92", 0], [[cutoff], "92", 0], [[start, cutoff], "99", 0],
    [[start, start - 1], "99", 0], [[start, start, start - 1], "99", 1],
    [[start, cutoff - 1, cutoff + 1], "01", 1], [[start, cutoff - 1, cutoff + 1500000], "99", 1]
  ]) {
    let calls = 0
    const code = await inspect({ ...io, clock: () => times.shift(), transfer() { calls++; return diagnostic } })
    assert.equal(code, "C533." + expected)
    assert.equal(calls, count)
  }
})

test("mismatch, pending, queued, bad issuer, archive corruption and resealed wrong due date block", async t => {
  const { io, row, save, receipt, seed, pending, ahead } = fixture(t)
  let calls = 0
  const run = () => inspect({ ...io, transfer() { calls++; return diagnostic } })
  for (const change of [{ held: false }, { trading: true }, { source: "independent" }, { lineage: "c".repeat(64) }]) {
    save("published.json", { ...receipt, ...change })
    assert.equal(await run(), "C533.93")
  }
  save("published.json", receipt)
  for (const [name, stage] of [[pending, 94], [ahead, 94], ["other.AHEAD", 94],
    ["shared/2026-12-31.sha256", 94], ["issuer-reference.json", 95]]) {
    const path = join(io.root, name)
    writeFileSync(path, "")
    assert.equal(await run(), "C533." + stage)
    unlinkSync(path)
  }
  save("shared/aegis-archive.role", "corrupt")
  assert.equal(await run(), "C533.96")
  for (const change of [{ deadline: row.result.deadline + 1 }, { recovery_hold: false }, { trading_enabled: true }]) {
    const altered = { ...row, result: { ...row.result, ...change } }
    save("current.json", altered)
    save(seed.shared_sha256 + ".selection.json", altered)
    writeFileSync(join(io.root, seed.shared_sha256 + ".seal"), hash(bytes(altered)))
    assert.equal(await run(), "C533.93")
  }
  assert.equal(calls, 0)
})

test("only allowlisted guest reports survive, with no retry or private errors", async t => {
  const { io, save, receipt } = fixture(t)
  for (const code of ["C533.01", "C533.89.37-9999.12-9999.11-9999.01-9999"]) {
    assert.equal(await inspect({ ...io, transfer: () => Buffer.from(code) }), code)
  }
  for (const value of ["C533.00", "C532.01", "C533.00\n", "C533.00.02-1", "C533.90", "C533.01.02-12345", "C533.01.02-0",
    "C533.01" + ".10-8".repeat(5), "C533.01" + provider.secret, "\xc3532.00", ""]) {
    assert.equal(await inspect({ ...io, transfer: () => Buffer.from(value, "latin1") }), "C533.98")
  }
  let calls = 0, scratch
  assert.equal(await inspect({ ...io, transfer(args, frame) {
    calls++
    scratch = frame
    throw Error(provider.secret)
  } }), "C533.97")
  assert.equal(calls, 1)
  assert.ok(scratch.every(n => !n))
  assert.equal(await inspect({ ...io, transfer() {
    save("published.json", { ...receipt, changed: true })
    return diagnostic
  } }), "C533.99")
})

const conflict = "Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate"
const finding = "R540|0.50|0.500|USD|2027-01-05|EQUAL|NO|NO"

function retained(t, report = conflict) {
  const { io, seed, files, save, receipt } = fixture(t)
  const output = realpathSync.native(mkdtempSync(join(tmpdir(), "terms-test-")))
  t.after(() => {
    for (const name of readdirSync(output)) unlinkSync(join(output, name))
    rmdirSync(output)
  })
  const claim = "1".repeat(32), run = "2".repeat(32)
  const content = wire(report)
  seal(io.directory, seed, content, claim, decode)
  const path = name => join(io.directory, name)
  writeFileSync(path("capture.code"), report)
  writeFileSync(join(output, "rate.claim"), run)
  const pkg = { claim, run, receipt: hash(readFileSync(path("review.json"))), latest: cutoff + 86400000 }
  const options = { ...io, output, pkg, clock: () => cutoff + 6 * 3600000, before: String(pkg.latest) }
  const { digest } = JSON.parse(readFileSync(path("review.json")))
  // No provider, packaged credentials, order data or untrusted script in the frame.
  const expected = encode({ pins: seed, digest }, files, decode(content, "collect").files)
  return { options, expected, path, save, receipt }
}

test("a sealed conflict can be inspected after the deadline through the offline guest only", async t => {
  const { options, expected, path } = retained(t)
  const initial = hash(readFileSync(path("review.bin")))
  let calls = 0
  const result = await compare({ ...options, transfer(args, input, limit, timeout) {
    calls++
    assert.deepEqual(args, offline(command))
    assert.ok(args.includes("--net"))
    assert.equal(args.at(-1), "restore")
    assert.ok(args.at(-2).includes("sys.addaudithook(portable._offline)"))
    assert.ok(args.at(-2).includes("terms = review("))
    assert.equal(limit, 160)
    assert.ok(timeout <= 1050000)
    assert.deepEqual(input, expected)
    return Buffer.from(finding)
  } })
  assert.equal(calls, 1)
  assert.equal(result, finding)
  assert.equal(hash(readFileSync(path("review.bin"))), initial)
  assert.deepEqual(readdirSync(options.output), ["rate.claim"])
  assert.throws(() => offline(() => command("collect")))
  assert.throws(() => offline(() => command("restore").filter(arg => arg !== "--net")))
})

function replayFixture(t, diagnostic = false) {
  const { options, expected, path } = retained(t)
  const code = new Map()
  const files = {}
  const names = ["difference.py", "rate.py", "rate_rule.py", "replay.py", "advance.py"]
  if (diagnostic) names.push("notices.py")
  if (diagnostic === "spin") names.push("spin.py")
  for (const name of names) {
    const dir = name === "advance.py" ? "../aegis_roth/" : "./"
    const data = readFileSync(new URL(dir + name, import.meta.url))
    files[name] = hash(data)
    code.set(name, data)
  }
  options.replay = true
  options.pkg.files = files
  // Code is separate from the existing observation and object frames.
  const boundary = expected.readUInt16BE() + 2
  const packet = Buffer.concat([expected.subarray(0, boundary), encode({}, code).subarray(4),
    expected.subarray(boundary)])
  return { options, packet, path, code, payload: expected.subarray(boundary) }
}

test("replay uses only authenticated modules and the sealed offline transfer", async t => {
  const { options, packet, path } = replayFixture(t)
  const before = hash(readFileSync(path("review.bin")))
  const helpers = options.pkg.files
  options.pkg.files = { ...helpers, "rate_worker.ps1": "a".repeat(64) }
  options.pkg.prior = "C546.24.41"
  let calls = 0
  const result = await compare({ ...options, transfer(args, input) {
    calls++
    assert.deepEqual(input, packet)
    assert.deepEqual(args, offline(command, helpers))
    assert.ok(args.includes("--net"))
    assert.ok(args.at(-2).includes("sys.addaudithook(portable._offline)"))
    assert.ok(args.at(-2).includes("sha256(path.read_bytes()).hexdigest() == digest"))
    assert.ok(args.at(-2).includes("terms = rehearse("))
    assert.ok(!args.at(-2).includes("terms = review("))
    assert.ok(args.at(-2).includes('terms = "C548.20"'))
    assert.ok(!args.at(-2).includes("C546.24.41"))
    for (const pin of Object.values(helpers)) assert.ok(args.at(-2).includes(pin))
    return Buffer.from("R548.ONE.63.60")
  } })
  assert.equal(result, "R548.ONE.63.60")
  assert.equal(calls, 1)
  assert.equal(hash(readFileSync(path("review.bin"))), before)
  assert.deepEqual(readdirSync(options.output), ["rate.claim"])
})

test("a substituted module, invalid pin or changed capture cannot attest a replay", async t => {
  const { options, path } = replayFixture(t)
  const good = options.pkg.files
  let calls = 0
  for (const name of Object.keys(good)) {
    options.pkg.files = { ...good, [name]: "0".repeat(64) }
    const result = await compare({ ...options, transfer() { calls++ } })
    assert.equal(result, "C548.13")
  }
  assert.equal(calls, 0)
  assert.throws(() => offline(command, { ...good, "advance.py": "invalid" }))
  assert.throws(() => offline(command, { ...good, "extra.py": good["advance.py"] }))
  options.pkg.files = good
  assert.equal(await compare({ ...options, transfer() {
    writeFileSync(path("review.bin"), "changed")
    return Buffer.from("R548.TWO.63.60")
  } }), "C548.15")
})

test("allow one or two verified corrections and paired diagnostics only at reconstruction stages", async t => {
  const { options } = replayFixture(t)
  for (const code of ["R548.ONE.63.60", "R548.TWO.63.60", "C548.20", "C548.25", "C548.27", "C548.29",
    "C548.24.00.00", "C548.24.41.07", "C548.24.99.99", "C548.26.00.00", "C548.26.81.12", "C548.26.99.99"]) {
    assert.equal(await compare({ ...options, transfer: () => Buffer.from(code) }), code)
  }
})

test("reject mixed releases, host stages, invalid diagnostics and private suffixes", async t => {
  const { options } = replayFixture(t)
  const verdict = value => compare({ ...options, transfer: () => Buffer.from(value) })
  for (const row of [finding, "C540.21", "C544.24", "C544.26.01", "R544.OK.63.60",
    "C546.20", "C546.24.41", "C548.24", "C548.26", "R546.OK.63.60", "R548.OK.63.60", "R548.THREE.63.60",
    "C548.10", "C548.16", "C548.30", "C548.21\n", "R548.ONE.62.60", "R548.TWO.63.61",
    "C548.20.00.00", "C548.25.10.11", "C548.27.01.00", "C548.24.41", "C548.26.00",
    "C548.24.1.00", "C548.26.100.01", "C548.24.00.1", "C548.26.00.100", "C548.24.00.\u06610",
    "C548.24.03.00\r\n", "C548.26.04.01\0", "C548.24.03.02|x", Buffer.from("\xc3548.24", "latin1"),
    "R548.ONE.63.60\n", "R548.TWO.63.60 ", "R548.TWO.63.60|" + provider.secret]) {
    assert.equal(await verdict(row), "C548.16")
  }
  assert.equal(await compare({ ...options, transfer() { throw Error(provider.secret) } }), "C548.14")
})

test("require the approved conflict and exact predecessor before starting", async t => {
  for (const change of ["deadline", "receipt", "claim", "run", "code", "binary", "companion", "pending",
    "selection", "unrelated", "rehashed"]) {
    const { options: o, path, save, receipt } = retained(t, change === "unrelated" ? "Q533.CLEAR.OK" : conflict)
    if (change === "deadline") o.clock = () => o.pkg.latest
    if (change === "receipt") o.pkg.receipt = "7".repeat(64)
    if (change === "claim") writeFileSync(path("capture.claim"), "7".repeat(32))
    if (change === "run") writeFileSync(join(o.output, "rate.claim"), "7".repeat(32))
    if (change === "code") writeFileSync(path("capture.code"), "Q533.CLEAR.OK")
    if (change === "binary") writeFileSync(path("review.bin"), wire(conflict, { context: { altered: true } }))
    if (change === "companion") writeFileSync(path("other"), "x")
    if (change === "pending") save("other.ahead", {})
    if (change === "selection") save("published.json", { ...receipt, held: false })
    if (change === "rehashed") {
      const rewritten = bytes({ ...JSON.parse(readFileSync(path("review.json"))), admitted: true })
      writeFileSync(path("review.json"), rewritten)
      o.pkg.receipt = hash(rewritten)
    }
    let calls = 0
    assert.match(await compare({ ...o, transfer() { calls++; return Buffer.from(finding) } }), /^C540\.1[012]$/, change)
    assert.equal(calls, 0, change)
  }
})

test("do not report an unpinned result or a private worker exception", async t => {
  for (const change of ["receipt", "selection", "clock", "binary", "error"]) {
    const { options: o, path, save, receipt } = retained(t)
    const times = [start, start, start + 1200000]
    const result = await compare({ ...o, transfer() {
      if (change === "receipt") writeFileSync(path("review.json"), "{}")
      if (change === "selection") save("published.json", { ...receipt, altered: true })
      if (change === "binary") writeFileSync(path("review.bin"), "other")
      if (change === "error") throw Error(provider.secret)
      return Buffer.from(finding)
    }, clock: change === "clock" ? () => times.shift() : o.clock })
    assert.equal(result, change === "error" ? "C540.14" : "C540.15", change)
  }
})

test("comparison preserves scale, rejects unbounded terms, and never compares prices as floats", async t => {
  const { options } = retained(t)
  const call = value => compare({ ...options, transfer: () => Buffer.from(value) })
  const changed = "R540|0.500000000000000001|0.5|XXX|2027-01-05|CHANGED|UNKNOWN|YES"
  assert.equal(await call(changed), changed)
  assert.equal(await call("C540.23"), "C540.23")
  for (const value of [changed.replace("CHANGED", "EQUAL"), finding.replace("EQUAL", "CHANGED"),
    finding.replace("0.50", "0"), finding.replace("0.50", "1e2"), finding.replace("USD", "EUR"),
    finding.replace("2027-01-05", "2027-02-29"), finding.replace("NO", "maybe"), finding + "\n",
    "C540.25", "C540.22\n", "C546.24.00", "R546.OK.63.60", "C548.24.41.07", "R548.TWO.63.60",
    finding + "|" + provider.secret, "x".repeat(161)]) {
    assert.equal(await call(value), "C540.16")
  }
})

function transferFixture(t, result = "R548.TWO.63.60", diagnostic = false) {
  const { options, path, packet, code, payload } = replayFixture(t, diagnostic)
  const { root, pkg, output: pairedPrivate } = options
  const extra = () => {
    const dir = realpathSync.native(mkdtempSync(join(tmpdir(), "witness-test-")))
    t.after(() => {
      for (const name of readdirSync(dir)) unlinkSync(join(dir, name))
      rmdirSync(dir)
    })
    return dir
  }
  const pairedProgram = extra(), output = extra()
  const current = readFileSync(join(root, "current.json"))
  const published = readFileSync(join(root, "published.json"))
  const selection = hash(Buffer.concat([current, Buffer.from("|"), published]))
  const old = { version: 1, build: "2b99cf621e3b5470918117c94202f169de60c571", run: pkg.run, claim: pkg.claim,
    prior: "3".repeat(32), reviewRun: "4".repeat(32), replayRun: "5".repeat(32), diagnosticRun: "6".repeat(32),
    receipt: pkg.receipt, selection }
  writeFileSync(join(pairedProgram, "release.json"), bytes(old))
  writeFileSync(join(pairedPrivate, "rate.code"), result)
  Object.assign(pkg, { paired: hash(bytes(old)), pairedRun: old.run, run: "7".repeat(32), result, selection })
  const { selected, digest } = JSON.parse(readFileSync(path("review.json")))
  const { files } = decode(readFileSync(path("review.bin")), "collect")
  const day = JSON.parse(files.get("day.json"))
  const response = bytes({
    admitted: false, books: 63, close: "2026-12-31", format: "aegis-held-review/1", frame: digest,
    held: true, lineage: "c".repeat(64), observation: day.digest, previous: selected.lineage,
    prior_shared: selected.shared_sha256, receipt: day.receipt_sha256, result, reviews: "d".repeat(64),
    shared_sha256: "e".repeat(64), supplement: hash(files.get("context.json")), trading: false, voters: 60
  })
  const run = { ...options, pairedPrivate, pairedProgram, output, transfer: () => response }
  return { run, path, packet, response, old, current, published, extra, code, payload }
}

test("held transport checks both result counts, original bytes, module pins and exactly one claim", t => {
  for (const code of ["R548.ONE.63.60", "R548.TWO.63.60"]) {
    const { run, packet, response, current, published } = transferFixture(t, code)
    let calls = 0
    run.transfer = (args, input, maximum, timeout) => {
      calls++
      assert.deepEqual(args, heldCommand(command, run.pkg.files, code))
      assert.ok(args.includes("--net") && args.at(-1) === "restore")
      assert.ok(args.at(-2).includes('from aegis_capture.replay import witness'))
      assert.ok(args.at(-2).includes(`expected="${code}"`))
      assert.ok(!args.at(-2).includes("terms = rehearse("))
      assert.equal(maximum, 1024)
      assert.equal(timeout, 1000000)
      assert.deepEqual(packet, input)
      assert.equal(readFileSync(join(run.output, "held.claim"), "utf8"), run.pkg.run)
      return response
    }
    const record = transferHeld(run)
    assert.deepEqual(record, response)
    assert.notEqual(record, response)
    assert.throws(() => transferHeld(run), { message: "C552.12" })
    assert.equal(calls, 1)
    assert.deepEqual(readdirSync(run.output), ["held.claim"])
    assert.deepEqual(readFileSync(join(run.root, "current.json")), current)
    assert.deepEqual(readFileSync(join(run.root, "published.json")), published)
    assert.throws(() => heldCommand(command, run.pkg.files, code + '\n'))
    assert.throws(() => heldCommand(command, null, code))
    assert.throws(() => heldCommand(() => command("collect"), run.pkg.files, code))
  }
  const { run } = transferFixture(t)
  writeFileSync(join(run.output, "prior-attempt"), "retained")
  assert.throws(() => transferHeld(run), { message: "C552.12" })
  assert.deepEqual(readdirSync(run.output), ["prior-attempt"])
})

test("held transport rejects unrelated custody and refuses changed files before or after exchange", t => {
  const changes = [
    ({ run }) => writeFileSync(join(run.pairedPrivate, "rate.claim"), "0".repeat(32)),
    ({ run }) => writeFileSync(join(run.pairedPrivate, "rate.code"), "R548.ONE.63.60"),
    ({ run }) => writeFileSync(join(run.pairedPrivate, "extra"), "x"),
    ({ run }) => writeFileSync(join(run.pairedProgram, "release.json"), "{}"),
    ({ run }) => writeFileSync(join(run.root, "queue.ahead"), "x"),
    ({ run }) => writeFileSync(join(run.root, "queue.pending"), "x"),
    ({ run }) => writeFileSync(join(run.root, "shared", "2026-12-31.sha256"), "x"),
    ({ run }) => writeFileSync(join(run.root, "shared", "aegis-archive.role"), "change"),
    ({ run, published }) => writeFileSync(join(run.root, "published.json"), bytes({ ...JSON.parse(published), held: false })),
    ({ run, published }) => writeFileSync(join(run.root, "published.json"), bytes({ ...JSON.parse(published), extra: true })),
    ({ path }) => writeFileSync(path("review.json"), "{}"),
    ({ path }) => writeFileSync(path("capture.code"), "Q533.CLEAR.OK"),
    ({ path }) => writeFileSync(path("capture.claim"), "8".repeat(32)),
    ({ path }) => writeFileSync(path("review.bin"), wire(conflict, { context: { extra: 1 } }))
  ]
  for (const change of changes) for (const late of [false, true]) {
    const f = transferFixture(t)
    let calls = 0
    if (!late) change(f)
    f.run.transfer = () => { calls++; change(f); return f.response }
    assert.throws(() => transferHeld(f.run), { message: late ? "C552.14" : "C552.11" })
    assert.equal(calls, late ? 1 : 0)
    assert.deepEqual(readdirSync(f.run.output), late ? ["held.claim"] : [])
  }
})

test("held exchange cannot replace external pins with a self-consistent claim or failure code", t => {
  for (const field of ["build", "run", "claim", "receipt", "selection", "version", "reviewRun"]) {
    const { run, old } = transferFixture(t)
    old[field] = field === "reviewRun" ? old.replayRun : "a".repeat(String(old[field]).length)
    run.pkg.paired = hash(bytes(old))
    writeFileSync(join(run.pairedProgram, "release.json"), bytes(old))
    assert.throws(() => transferHeld(run), { message: "C552.11" })
  }
  for (const change of [
    run => { run.pkg.pairedRun = run.pkg.run },
    run => { run.pkg.files["replay.py"] = "a".repeat(64) },
    run => { run.pkg.selection = hash(bytes([jsonFile(run, "current.json"), jsonFile(run, "published.json")])) },
    run => { run.pkg.run = run.pkg.pairedRun },
    run => { run.pkg.result = "C548.24.41.07"; writeFileSync(join(run.pairedPrivate, "rate.code"), run.pkg.result) }
  ]) {
    const { run } = transferFixture(t)
    change(run)
    assert.throws(() => transferHeld(run), { message: "C552.11" })
  }
  function jsonFile(run, leaf) { return JSON.parse(readFileSync(join(run.root, leaf))) }
})

test("lost replies, private errors, changed claims, overruns and malformed witnesses remain consumed", t => {
  for (const [stage, reply] of [
    [13, () => { throw Error(provider.secret) }],
    [14, f => { writeFileSync(join(f.run.output, "held.claim"), "0".repeat(32)); return f.response }],
    [15, () => Buffer.from("C552.20")],
    [15, () => Buffer.alloc(1025)],
    [15, f => bytes({ ...JSON.parse(f.response), result: "R548.ONE.63.60" })],
    [15, f => bytes({ ...JSON.parse(f.response), held: false })]
  ]) {
    const f = transferFixture(t)
    let count = 0
    f.run.transfer = () => { count++; return reply(f) }
    assert.throws(() => transferHeld(f.run), { message: "C552." + stage })
    assert.throws(() => transferHeld(f.run), { message: "C552.12" })
    assert.equal(count, 1)
  }
  for (const [times, stage] of [[[3, 2], 12], [[3, 1200003], 12], [[3, 4, 2], 15], [[3, 4, 1200003], 15],
    [[86400000], 10], [[4, 86400000], 12]]) {
    const { run, response } = transferFixture(t)
    let calls = 0
    run.transfer = () => { calls++; return response }
    run.clock = () => cutoff + times.shift()
    assert.throws(() => transferHeld(run), { message: "C552." + stage })
    assert.equal(calls, stage === 15 ? 1 : 0)
    assert.deepEqual(readdirSync(run.output), stage === 10 ? [] : ["held.claim"])
  }
  const { run, response } = transferFixture(t)
  const ticks = [0, 1100000, 1100001]
  run.clock = () => cutoff + ticks.shift()
  let timeout
  run.transfer = (...args) => { timeout = args[3]; return response }
  assert.deepEqual(transferHeld(run), response)
  assert.equal(timeout, 100000)
})

const refusal = "C548.24.69.07"
const row = "MSFT:cash_dividends:2027-01-05:P:CHANGED:1001:payable_date=N>2027-01-04,rate=1>0.832"
const notice = "R553|" + row + "|UNKNOWN:unknown:2026-12-31:B:MISSING:????:none|MORE"

function noticeFixture(t, refresh = false, diagnostic = true) {
  const f = transferFixture(t, refusal, diagnostic)
  const { run, old, current, published } = f
  const chain = { sid: "S-1-5-21-1", ops: "a".repeat(64), capture: "b".repeat(64), review: "c".repeat(64),
    replay: "d".repeat(64), diagnostic: "e".repeat(64), engine: "b".repeat(32), boot: JSON.rawJSON("639343801000000001") }
  Object.assign(old, chain)
  old.latest = run.pkg.latest - 5000
  writeFileSync(join(run.pairedProgram, "release.json"), bytes(old))
  Object.assign(run.pkg, chain, { paired: hash(bytes(old)), historicalSelection: old.selection,
    prior: old.prior, reviewRun: old.reviewRun, replayRun: old.replayRun, diagnosticRun: old.diagnosticRun })
  delete run.pkg.result
  if (refresh) {
    // Windows separately authenticates each slot. Only the active pointer changed.
    f.published = bytes({ ...JSON.parse(published), slot: "morning" })
    writeFileSync(join(run.root, "published.json"), f.published)
    run.pkg.selection = hash(Buffer.concat([current, Buffer.from("|"), f.published]))
  }
  writeFileSync(join(run.output, "notice.claim"), run.pkg.run)
  run.transfer = () => Buffer.from(notice)
  return f
}

test("announcement diagnosis needs the failed pair, six helpers and the worker's exclusive claim", t => {
  for (const refresh of [false, true]) {
    const { run, packet, current, published } = noticeFixture(t, refresh)
    const { pkg } = run
    const five = { ...pkg.files }
    delete five["notices.py"]
    assert.throws(() => noticeCommand(command, five))
    assert.throws(() => offline(command, pkg.files))
    assert.throws(() => heldCommand(command, pkg.files, "R548.ONE.63.60"))
    assert.throws(() => transferHeld({ ...run, pkg: { ...pkg, result: refusal } }), { message: "C552.11" })
    let calls = 0
    run.transfer = (args, input, maximum, timeout) => {
      calls++
      assert.deepEqual(input, packet)
      assert.deepEqual(args, noticeCommand(command, pkg.files))
      assert.ok(args.includes("--net") && args.at(-1) === "restore")
      assert.ok(args.at(-2).includes("from aegis_capture.replay import announcements"))
      assert.ok(!args.at(-2).includes("data = witness("))
      assert.equal(maximum, 8192)
      assert.equal(timeout, 1000000)
      return Buffer.from(notice)
    }
    assert.equal(transferNotices(run), notice)
    assert.deepEqual(readdirSync(run.output), ["notice.claim"])
    assert.deepEqual(readFileSync(join(run.root, "current.json")), current)
    assert.deepEqual(readFileSync(join(run.root, "published.json")), published)
    writeFileSync(join(run.output, "notice.code"), notice)
    assert.equal(transferNotices(run), "C553.12")
    assert.equal(calls, 1)
  }
})

test("neither a successful comparison nor self-selected historical pins can authorize diagnosis", t => {
  const { run } = noticeFixture(t, true)
  run.transfer = () => assert.fail("unexpected guest transfer")
  for (const name of ["paired", "pairedRun", "claim", "sid", "review", "replay", "diagnostic", "receipt",
    "prior", "reviewRun", "replayRun", "diagnosticRun", "ops", "capture", "selection", "historicalSelection"]) {
    const pkg = { ...run.pkg, [name]: "9".repeat(run.pkg[name].length) }
    assert.equal(transferNotices({ ...run, pkg }), "C553.11", name)
  }
  for (const result of ["R548.ONE.63.60", "R548.TWO.63.60", "C548.24.69.08", refusal + "\n"]) {
    writeFileSync(join(run.pairedPrivate, "rate.code"), result)
    assert.equal(transferNotices(run), "C553.11")
  }
  writeFileSync(join(run.pairedPrivate, "rate.code"), refusal)
  assert.equal(transferNotices({ ...run, pkg: { ...run.pkg, result: "R548.TWO.63.60" } }), "C553.11")
  run.pkg.files["notices.py"] = "0".repeat(64)
  assert.equal(transferNotices(run), "C553.11")
})

test("late custody failures discard the diagnostic and transport errors disclose no private detail", t => {
  for (const change of [
    f => writeFileSync(join(f.run.pairedPrivate, "rate.code"), "R548.ONE.63.60"),
    f => writeFileSync(join(f.run.pairedProgram, "release.json"), "{}"),
    f => writeFileSync(join(f.run.output, "notice.claim"), "0".repeat(32)),
    f => writeFileSync(join(f.run.root, "published.json"), f.published.toString() + " "),
    f => writeFileSync(f.path("review.json"), "{}"),
    f => writeFileSync(join(f.run.root, "shared", "aegis-archive.role"), "other")
  ]) {
    const f = noticeFixture(t, true)
    f.run.transfer = () => { change(f); return Buffer.from(notice) }
    assert.equal(transferNotices(f.run), "C553.14")
  }
  const { run } = noticeFixture(t)
  run.transfer = () => { throw Error(provider.secret) }
  assert.equal(transferNotices(run), "C553.13")
  run.transfer = () => Buffer.from(notice + provider.secret)
  assert.equal(transferNotices(run), "C553.15")
})

test("announcement output is a closed ASCII grammar with bounded, typed public values", () => {
  const base = "ABC-D:stock_mergers:2027-02-28:C:FILTERED:0000:"
  const terms = "currency=X>USD,cusip,effective_date=N>2027-01-04,foreign=T>F,new_rate=0>99999999.123456789012345678," +
    "old_rate=0.0>N,other,special,symbol"
  const full = base + terms.replace("special", "payable_date=N>2027-01-05,process_date=N>2027-01-04,rate=0.12345678901>1,special")
  const limit = "R553|" + full.replace("ABC-D", "D") + ("|" + full).repeat(31)
  assert.equal(limit.length, 8192)
  for (const report of [notice, limit, "C553.20", "C553.29", "R553|" + base + terms,
    "R553|" + base.replace("FILTERED", "CARRIED") + "none", "R553|" + Array(32).fill(row).join("|")]) {
    assert.equal(checkedNotices(Buffer.from(report)), report)
  }
  for (const report of ["C553.10", "C553.30", "C553.20\n", "R548.TWO.63.60", "R553", "R553|MORE", notice + "|MORE",
    "R553|" + Array(33).fill(row).join("|"), limit.replace("|D:", "|AD:"),
    ...[["MSFT", "M SFT"], ["MSFT", "Å"], ["cash_dividends", "private"], ["P:", "X:"], ["CHANGED", "OTHER"],
      ["1001", "1002"], ["2027-01-05", "2026-12-30"], ["2027-01-05", "2027-02-29"]].map(([a, b]) => notice.replace(a, b)),
    ...["", "none,rate", "other,other", "symbol,rate", "other=X>N", "cusip=ABC>ABC", "symbol=X>Y", "private",
      "currency=X>usd", "foreign=T>Y", "special=F>", "rate=00>0", "rate=0>.5", "rate=1>-1", "rate=1>2>3",
      "rate==1>2", "rate=1>123456789", "rate=1>1.1234567890123456789", "record_date=X>2026-02-29",
      "payable_date=2100-01-01>X", "none\n"].map(value => "R553|" + base + value)]) {
    assert.throws(() => checkedNotices(Buffer.from(report)), /^Error: Invalid held witness$/)
  }
})

const flexNotice = "R553|FLEX:spin_offs:2027-01-04:B:CHANGED:0001:other"
const spinMatch = "R554|MATCH|FYWY11DDDDM|FYAY11DDDDM|001000000000"

function spinFixture(t, refresh = true) {
  const f = noticeFixture(t, refresh, "spin")
  const { run, current, extra } = f
  run.noticeProgram = extra()
  run.noticePrivate = run.output
  run.output = extra()
  const old = { ...run.pkg, version: 1, build: "3a0d3b9ba35434953f4d0341bb9ae612ea261ae0",
    files: { ...run.pkg.files }, latest: run.pkg.latest - 1000 }
  delete old.files["spin.py"]
  writeFileSync(join(run.noticeProgram, "release.json"), bytes(old))
  writeFileSync(join(run.noticePrivate, "notice.code"), flexNotice)
  Object.assign(run.pkg, { notice: hash(bytes(old)), noticeSelection: old.selection, noticeRun: old.run,
    run: "8".repeat(32) })
  if (refresh) {
    f.published = bytes({ ...JSON.parse(f.published), slot: "evening" })
    writeFileSync(join(run.root, "published.json"), f.published)
    run.pkg.selection = hash(Buffer.concat([current, Buffer.from("|"), f.published]))
  }
  writeFileSync(join(run.output, "spin.claim"), run.pkg.run)
  run.pkg = spinManifest(bytes(run.pkg))
  run.transfer = () => Buffer.from(spinMatch)
  return { ...f, priorNotice: old }
}

test("spin review requires seven pinned helpers and its own worker claim on the same held selection", t => {
  for (const refresh of [false, true]) {
    const { run, packet, priorNotice, current, published } = spinFixture(t, refresh)
    const { files } = run.pkg
    assert.throws(() => spinCommand(command, priorNotice.files))
    assert.throws(() => noticeCommand(command, files))
    assert.throws(() => heldCommand(command, files, "R548.TWO.63.60"))
    const selections = new Set([run.pkg.historicalSelection, run.pkg.noticeSelection, run.pkg.selection])
    assert.equal(selections.size, refresh ? 3 : 1)
    let calls = 0
    run.transfer = (args, input, maximum, timeout) => {
      calls++
      assert.deepEqual(input, packet)
      assert.deepEqual(args, spinCommand(command, files))
      assert.ok(args.includes("--net") && args.at(-1) === "restore")
      assert.ok(args.at(-2).includes("from aegis_capture.replay import spin_review"))
      assert.ok(args.at(-2).includes("data = spin_review(") && args.at(-2).includes("len(data) <= 128"))
      assert.equal(maximum, 128)
      assert.equal(timeout, 1000000)
      return Buffer.from(spinMatch)
    }
    assert.equal(transferSpin(run), spinMatch)
    assert.deepEqual(readdirSync(run.output), ["spin.claim"])
    assert.deepEqual(readFileSync(join(run.root, "current.json")), current)
    assert.deepEqual(readFileSync(join(run.root, "published.json")), published)
    assert.equal(readFileSync(join(run.noticePrivate, "notice.code"), "ascii"), flexNotice)
    writeFileSync(join(run.output, "spin.code"), spinMatch)
    assert.equal(transferSpin(run), "C554.12")
    assert.equal(calls, 1)
  }
})

test("a substitute announcement or unrelated release cannot authorize spin review", t => {
  const { run, priorNotice } = spinFixture(t)
  let calls = 0
  run.transfer = () => { calls++; return Buffer.from(spinMatch) }
  for (const name of ["notice", "noticeRun", "noticeSelection", "historicalSelection", "paired", "selection",
    "sid", "engine", "receipt", "prior", "claim", "review", "ops"]) {
    const pkg = { ...run.pkg, [name]: "9".repeat(run.pkg[name].length) }
    assert.equal(transferSpin({ ...run, pkg }), "C554.11", name)
  }
  const attempt = changes => transferSpin({ ...run, pkg: { ...run.pkg, ...changes } })
  assert.equal(attempt({ run: priorNotice.run }), "C554.11")
  assert.equal(attempt({ files: priorNotice.files }), "C554.11")
  assert.equal(attempt({ files: { ...run.pkg.files, "spin.py": "0".repeat(64) } }), "C554.11")
  assert.equal(run.pkg.boot, "639343801000000001")
  assert.equal(Number(run.pkg.boot), Number("639343801000000002"))
  for (const changes of [{ build: "a".repeat(40) }, { latest: run.pkg.latest + 1 }, { boot: start },
    { boot: JSON.rawJSON("639343801000000002") }, { boot: run.pkg.boot },
    { version: 2 }, { selection: run.pkg.selection }, { ops: "0".repeat(64) }, { paired: "0".repeat(64) }]) {
    const altered = bytes({ ...priorNotice, ...changes })
    writeFileSync(join(run.noticeProgram, "release.json"), altered)
    assert.equal(attempt({ notice: hash(altered) }), "C554.11")
  }
  writeFileSync(join(run.noticeProgram, "release.json"), bytes(priorNotice))
  for (const code of [notice, flexNotice + "\n", "C553.24", flexNotice.replace("0001", "0000")]) {
    writeFileSync(join(run.noticePrivate, "notice.code"), code)
    assert.equal(transferSpin(run), "C554.11")
  }
  assert.equal(calls, 0)
})

test("spin response is withheld after custody changes or timeout, with no automatic second dispatch", t => {
  for (const change of [
    run => writeFileSync(join(run.noticeProgram, "release.json"), "{}"),
    run => writeFileSync(join(run.noticePrivate, "notice.claim"), run.pkg.run),
    run => writeFileSync(join(run.noticePrivate, "notice.code"), notice),
    run => writeFileSync(join(run.pairedPrivate, "rate.code"), "R548.ONE.63.60"),
    run => writeFileSync(join(run.output, "spin.claim"), run.pkg.noticeRun),
    run => writeFileSync(join(run.root, "published.json"), "{}")
  ]) {
    const { run } = spinFixture(t)
    let calls = 0
    run.transfer = () => { calls++; change(run); return Buffer.from(spinMatch) }
    assert.equal(transferSpin(run), "C554.14")
    assert.equal(calls, 1)
  }
  const { run } = spinFixture(t)
  const startAt = run.pkg.latest - 1200000
  let calls = 0
  run.transfer = () => { calls++; return Buffer.from(spinMatch) }
  assert.equal(transferSpin({ ...run, before: "0" }), "C554.10")
  for (const [ticks, stage] of [[[0, 1200000], 12], [[0, 10, 1200000], 15]]) {
    assert.equal(transferSpin({ ...run, clock: () => startAt + ticks.shift() }), "C554." + stage)
  }
  assert.equal(calls, 1)
  run.transfer = () => { throw Error(provider.secret) }
  assert.equal(transferSpin(run), "C554.13")
  run.transfer = () => Buffer.from(spinMatch + provider.secret)
  assert.equal(transferSpin(run), "C554.15")
})

test("spin reports permit only scoped category codes, a nonempty change mask and fixed guest failures", () => {
  for (const report of [spinMatch, "C554.20", "C554.39", "R554|HELD|VYFY11DDDDD|MNEOMNEOMNE|000000000001",
    spinMatch.replace("MATCH", "STEP20"), spinMatch.replace("MATCH", "STEP29")]) {
    assert.equal(checkedSpin(Buffer.from(report)), report)
  }
  for (const report of [spinMatch + "\n", spinMatch + "|MORE", "C554.10", "C554.40", "C553.20", flexNotice,
    spinMatch.replace("FYWY", "FYMM"), spinMatch.replace("FYAY", "FYFY"),
    spinMatch.replace("001", "101"), spinMatch.replace("11DD", "1ODD"),
    spinMatch.replace("MATCH", "STEP22").replace("FYWY", "FYVY"),
    "x".repeat(129), ...["STEP19", "STEP30", "MATCHED", "CANDIDATE"].map(code => spinMatch.replace("MATCH", code)),
    ...["000000000000", "10000000000", "1000000000000", "11111111111O"].map(bits =>
      spinMatch.replace("001000000000", bits)),
    ...["DYAY11DDDDM", "FFAY11DDDDM", "FYAY1DDDDDM", "FYAY111DDDM", "FYAY11DDDM", "FYAY11DDDD\xff"].map(
      codes => spinMatch.replace("FYAY11DDDDM", codes))]) {
    assert.throws(() => checkedSpin(Buffer.from(report, "latin1")), /^Error: Invalid held witness$/)
  }
})

const completion = code => hash(bytes({ held: true, trading: false, bound: false, code }))

function spinWitnessFixture(t, refresh = true, priorCode = spinMatch) {
  // Let 5.53 and 5.54 share the first slot, then advance only the active
  // pointer. The PowerShell test also exercises three distinct slots.
  const f = spinFixture(t, false)
  const { run, extra, current } = f
  const p = run.pkg
  // Preserve the PowerShell release shape, including the original numeric boot token.
  // The administrator result is an independent record, not part of that release.
  const prior = { version: 1, build: "3e45c824bd2cf8fec199d6b5c992ef16a6b965bc", sid: p.sid, run: p.run,
    boot: JSON.rawJSON(p.boot), engine: p.engine, latest: p.latest - 500, prior: p.prior, ops: p.ops,
    files: { ...p.files }, modules: { "pipe.mjs": "F".repeat(64) }, capture: p.capture, claim: p.claim,
    receipt: p.receipt, selection: p.selection, review: p.review, reviewRun: p.reviewRun,
    replay: p.replay, replayRun: p.replayRun, diagnostic: p.diagnostic, diagnosticRun: p.diagnosticRun,
    paired: p.paired, pairedRun: p.pairedRun, historicalSelection: p.historicalSelection,
    notice: p.notice, noticeRun: p.noticeRun, noticeSelection: p.noticeSelection }
  run.spinProgram = extra()
  run.spinPrivate = run.output
  run.output = extra()
  writeFileSync(join(run.spinProgram, "release.json"), bytes(prior))
  writeFileSync(join(run.spinPrivate, "spin.code"), priorCode)
  Object.assign(p, { spin: hash(bytes(prior)), spinRun: prior.run, spinSelection: prior.selection,
    spinCompletion: completion(priorCode), result: priorCode, run: "9".repeat(32) })
  if (refresh) {
    f.published = bytes({ ...JSON.parse(f.published), slot: "morning" })
    writeFileSync(join(run.root, "published.json"), f.published)
    p.selection = hash(Buffer.concat([current, Buffer.from("|"), f.published]))
  }
  const response = bytes({ ...JSON.parse(f.response), result: priorCode })
  run.transfer = () => response
  return { ...f, prior, response }
}

test("spin witness sends only a private expected header and seven pinned helpers once", t => {
  for (const refresh of [false, true]) {
    const { run, packet, response, current, published, priorNotice } = spinWitnessFixture(t, refresh)
    const { files, spinSelection, selection } = run.pkg
    assert.equal(spinSelection !== selection, refresh)
    assert.throws(() => transferHeld(run), { message: "C552.11" })
    assert.throws(() => spinWitnessCommand(command, priorNotice.files))
    assert.throws(() => spinWitnessCommand(() => command("collect"), files))
    const boundary = packet.readUInt16BE() + 2
    const { pins, digest } = JSON.parse(packet.subarray(2, boundary))
    const expected = Buffer.concat([encode({ pins, digest, expected: spinMatch }), packet.subarray(boundary)])
    const calls = []
    run.transfer = (args, input, maximum, timeout) => {
      calls.push({ args, packetMatches: input.equals(expected), maximum, timeout,
        claim: readFileSync(join(run.output, "witness.claim"), "ascii") })
      return response
    }
    const verified = transferSpinWitness(run)
    assert.deepEqual(verified, response)
    assert.notEqual(verified, response)
    assert.throws(() => transferSpinWitness(run), { message: "C560.12" })
    const args = spinWitnessCommand(command, files)
    assert.ok(args.includes("--net") && args.at(-1) === "restore")
    assert.ok(args.at(-2).includes("from aegis_capture.replay import spin_witness"))
    assert.ok(args.at(-2).includes('header.keys() == {"pins", "digest", "expected"}'))
    assert.ok(!spinCommand(command, files).at(-2).includes('header["expected"]'))
    assert.ok(args.at(-2).includes('expected=header["expected"]') && args.at(-2).includes("len(data) <= 1024"))
    assert.ok(!args.join(" ").includes(spinMatch))
    assert.deepEqual(calls, [{ args, packetMatches: true, maximum: 1024, timeout: 1000000, claim: run.pkg.run }])
    assert.deepEqual(readdirSync(run.output), ["witness.claim"])
    assert.deepEqual(readFileSync(join(run.root, "current.json")), current)
    assert.deepEqual(readFileSync(join(run.root, "published.json")), published)
  }
})

test("spin witness requires distinct runs, exact ticks and a separately completed MATCH", t => {
  const { run, prior, priorNotice } = spinWitnessFixture(t)
  let calls = 0
  run.transfer = () => { calls++ }
  const reject = changes => assert.throws(() => transferSpinWitness({ ...run, pkg: { ...run.pkg, ...changes } }),
    { message: "C560.11" }, JSON.stringify(changes))
  for (const name of ["spin", "spinSelection", "spinCompletion", "notice", "noticeSelection", "historicalSelection",
    "selection", "receipt", "paired", "review", "diagnostic", "ops"]) reject({ [name]: "f".repeat(64) })
  for (const key of ["spinRun", "noticeRun", "pairedRun", "diagnosticRun", "replayRun", "reviewRun", "prior",
    "claim"]) reject({ run: run.pkg[key] })
  reject({ spinRun: "a".repeat(32) })
  reject({ files: { ...run.pkg.files, "spin.py": "0".repeat(64) } })
  reject({ spinCompletion: hash(bytes({ held: true, trading: false, bound: true, code: spinMatch })) })
  reject({ spinCompletion: completion(spinMatch.replaceAll("DDDDM", "DDDDN")) })
  const nextTick = "639343801000000002"
  assert.equal(Number(run.pkg.boot), Number(nextTick))
  reject({ boot: nextTick })
  for (const changes of [{ build: priorNotice.build }, { version: 2 }, { boot: JSON.rawJSON(nextTick) },
    { boot: run.pkg.boot }, { result: spinMatch }, { latest: priorNotice.latest - 1 }, { latest: run.pkg.latest + 1 },
    { selection: run.pkg.selection }, { run: prior.noticeRun }, { engine: "a".repeat(32) }, { sid: "other" },
    { notice: "c".repeat(64) }, { historicalSelection: run.pkg.selection }, { pairedRun: prior.run }]) {
    const changed = bytes({ ...prior, ...changes })
    writeFileSync(join(run.spinProgram, "release.json"), changed)
    reject({ spin: hash(changed) })
  }
  const zero = "0".repeat(64)
  const altered = bytes({ ...prior, selection: zero })
  writeFileSync(join(run.spinProgram, "release.json"), altered)
  reject({ spin: hash(altered), spinSelection: zero })
  writeFileSync(join(run.spinProgram, "release.json"), bytes(prior))
  for (const result of ["C554.24", "R548.TWO.63.60", spinMatch.replace("MATCH", "HELD"),
    spinMatch.replace("MATCH", "STEP22"), spinMatch.replace("001", "101")]) {
    writeFileSync(join(run.spinPrivate, "spin.code"), result)
    reject({ result, spinCompletion: completion(result) })
  }
  assert.equal(calls, 0)
  assert.deepEqual(readdirSync(run.output), [])
})

test("spin witness checks the full private chain and active selection on both sides of transfer", t => {
  for (const change of [
    run => writeFileSync(join(run.spinProgram, "release.json"), "{}"),
    run => writeFileSync(join(run.spinPrivate, "spin.claim"), run.pkg.run),
    run => writeFileSync(join(run.spinPrivate, "spin.code"), spinMatch.replaceAll("DDDDM", "DDDDN")),
    run => writeFileSync(join(run.spinPrivate, "extra"), "x"),
    run => writeFileSync(join(run.noticePrivate, "notice.code"), notice),
    run => writeFileSync(join(run.pairedPrivate, "rate.code"), "R548.ONE.63.60"),
    run => writeFileSync(join(run.directory, "capture.code"), "Q533.CLEAR.OK"),
    run => writeFileSync(join(run.root, "queue.pending"), "x"),
    run => writeFileSync(join(run.root, "published.json"), bytes({ ...JSON.parse(
      readFileSync(join(run.root, "published.json"))), slot: "evening" }))
  ]) for (const late of [false, true]) {
    const { run, response } = spinWitnessFixture(t)
    let calls = 0
    if (!late) change(run)
    run.transfer = () => { calls++; change(run); return response }
    assert.throws(() => transferSpinWitness(run), { message: late ? "C560.14" : "C560.11" })
    assert.equal(calls, late ? 1 : 0)
    assert.deepEqual(readdirSync(run.output), late ? ["witness.claim"] : [])
  }
})

test("spin witness masks sender failures and consumes the claim on invalid or late replies", t => {
  for (const [stage, reply] of [
    [13, () => { throw Error(provider.secret) }],
    [14, f => { writeFileSync(join(f.run.output, "witness.claim"), f.prior.run); return f.response }],
    [15, () => Buffer.alloc(1025)],
    [15, () => Buffer.from("C560.20")],
    [15, f => bytes({ ...JSON.parse(f.response), result: spinMatch.replaceAll("DDDDM", "DDDDN") })],
    [15, f => bytes({ ...JSON.parse(f.response), trading: true })]
  ]) {
    const f = spinWitnessFixture(t)
    let calls = 0
    f.run.transfer = () => { calls++; return reply(f) }
    assert.throws(() => transferSpinWitness(f.run), { message: "C560." + stage })
    assert.throws(() => transferSpinWitness(f.run), { message: "C560.12" })
    assert.equal(calls, 1)
  }
  for (const [times, stage] of [[[86400000], 10], [[86399999, 86400000], 12], [[1, 1200001], 12],
    [[2, 1], 12], [[1, 3, 2], 15], [[1, 3, 1200001], 15]]) {
    const { run, response } = spinWitnessFixture(t)
    let calls = 0
    run.clock = () => cutoff + times.shift()
    run.transfer = () => { calls++; return response }
    assert.throws(() => transferSpinWitness(run), { message: "C560." + stage })
    assert.equal(calls, stage === 15 ? 1 : 0)
    assert.deepEqual(readdirSync(run.output), stage === 10 ? [] : ["witness.claim"])
  }
})

const spinHeld = "R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000"

function duplicateFixture(t, refresh = true) {
  const f = spinWitnessFixture(t, refresh, spinHeld)
  writeFileSync(join(f.run.output, "duplicate.claim"), f.run.pkg.run, { flag: "wx" })
  const response = bytes({ ...JSON.parse(f.response), result: "R564|DUPLICATE|63|60" })
  f.run.transfer = () => response
  return { ...f, response }
}

test("the separate duplicate comparison receives only the held prior and uses the Windows claim", t => {
  for (const refresh of [false, true]) {
    const { run, packet, response, current, published, priorNotice } = duplicateFixture(t, refresh)
    assert.throws(() => transferSpinWitness(run), { message: "C560.11" })
    assert.throws(() => duplicateCommand(command, priorNotice.files))
    assert.throws(() => duplicateCommand(() => command("collect"), run.pkg.files))
    const offset = packet.readUInt16BE() + 2
    const { pins, digest } = JSON.parse(packet.subarray(2, offset))
    const expected = Buffer.concat([encode({ pins, digest, expected: spinHeld }), packet.subarray(offset)])
    const calls = []
    run.transfer = (args, input, maximum, timeout) => {
      calls.push({ args, equal: input.equals(expected), maximum, timeout })
      return response
    }
    assert.deepEqual(transferDuplicate(run), response)
    const args = duplicateCommand(command, run.pkg.files)
    assert.ok(args.includes("--net") && args.at(-1) === "restore" && !args.join(" ").includes(spinHeld))
    assert.ok(args.at(-2).includes("from aegis_capture.replay import duplicate_witness"))
    assert.deepEqual(readdirSync(run.output), ["duplicate.claim"])
    assert.deepEqual(readFileSync(join(run.root, "current.json")), current)
    assert.deepEqual(readFileSync(join(run.root, "published.json")), published)
    assert.equal(readFileSync(join(run.spinPrivate, "spin.code"), "ascii"), spinHeld)
    writeFileSync(join(run.output, "duplicate.code"), response)
    assert.equal(transferDuplicate(run), "C564.12")
    assert.deepEqual(calls, [{ args, equal: true, maximum: 1024, timeout: 1000000 }])
  }
})

test("duplicate transfer rejects substituted releases, self-consistent wrong outcomes and missing claims", t => {
  const { run } = duplicateFixture(t)
  let calls = 0
  run.transfer = () => { calls++ }
  const attempt = changes => transferDuplicate({ ...run, pkg: { ...run.pkg, ...changes } })
  for (const key of ["spin", "spinSelection", "spinCompletion", "notice", "paired", "selection", "receipt"]) {
    assert.equal(attempt({ [key]: "0".repeat(64) }), "C564.11", key)
  }
  assert.equal(attempt({ spinRun: run.pkg.run }), "C564.11")
  for (const result of [spinMatch, spinHeld.replace("FYFO", "FYFM"), spinHeld + "\0"]) {
    writeFileSync(join(run.spinPrivate, "spin.code"), result)
    assert.equal(attempt({ result, spinCompletion: completion(result) }), "C564.11")
  }
  writeFileSync(join(run.spinPrivate, "spin.code"), spinHeld)
  const claim = join(run.output, "duplicate.claim")
  writeFileSync(claim, run.pkg.spinRun)
  assert.equal(attempt({}), "C564.12")
  unlinkSync(claim)
  assert.equal(attempt({}), "C564.12")
  assert.equal(calls, 0)
})

test("duplicate transfer rechecks custody before returning even a negative result and redacts faults", t => {
  for (const change of [
    run => writeFileSync(join(run.spinProgram, "release.json"), "{}"),
    run => writeFileSync(join(run.spinPrivate, "spin.code"), spinMatch),
    run => writeFileSync(join(run.output, "duplicate.claim"), run.pkg.spinRun),
    run => writeFileSync(join(run.root, "published.json"), "{}")
  ]) {
    const { run } = duplicateFixture(t)
    run.transfer = () => { change(run); return Buffer.from("R564|OTHER") }
    assert.equal(transferDuplicate(run), "C564.14")
  }
  const { run } = duplicateFixture(t)
  assert.equal(transferDuplicate({ ...run, before: "0" }), "C564.10")
  assert.equal(transferDuplicate({ ...run, transfer() { throw Error(provider.secret) } }), "C564.13")
  const times = [0, 1, 1200000]
  assert.equal(transferDuplicate({ ...run, clock: () => cutoff + times.shift() }), "C564.15")
  for (const data of [Buffer.alloc(1025), Buffer.from("C564.12"), Buffer.from("C564.20" + provider.secret)]) {
    assert.equal(transferDuplicate({ ...run, transfer: () => data }), "C564.15")
  }
})

const inventoryReport = "R565|27|00000010010001000000000000000000"

function inventoryFixture(t, refresh = true) {
  const f = spinWitnessFixture(t, refresh, spinHeld)
  writeFileSync(join(f.run.output, "inventory.claim"), f.run.pkg.run, { flag: "wx" })
  f.run.transfer = () => Buffer.from(inventoryReport)
  return f
}

test("inventory sends the held frame only to the isolated identity operation under a distinct worker claim", t => {
  for (const refresh of [false, true]) {
    const { run, packet, priorNotice, current, published } = inventoryFixture(t, refresh)
    assert.throws(() => inventoryCommand(command, priorNotice.files))
    assert.throws(() => inventoryCommand(() => command("collect"), run.pkg.files))
    const offset = packet.readUInt16BE() + 2
    const { pins, digest } = JSON.parse(packet.subarray(2, offset))
    const expected = Buffer.concat([encode({ pins, digest, expected: spinHeld }), packet.subarray(offset)])
    const calls = []
    run.transfer = (args, input, maximum, timeout) => {
      calls.push({ args, equal: input.equals(expected), maximum, timeout })
      return Buffer.from(inventoryReport)
    }
    assert.equal(transferDuplicate(run), "C564.12")
    assert.equal(transferInventory(run), inventoryReport)
    const args = inventoryCommand(command, run.pkg.files)
    assert.ok(args.includes("--net") && args.at(-1) === "restore" && !args.join(" ").includes(spinHeld))
    assert.ok(args.at(-2).includes("from aegis_capture.replay import identity_inventory"))
    assert.ok(args.at(-2).includes("len(data) <= 40") && !args.at(-2).includes("duplicate_witness"))
    assert.deepEqual(readdirSync(run.output), ["inventory.claim"])
    assert.deepEqual(readFileSync(join(run.root, "current.json")), current)
    assert.deepEqual(readFileSync(join(run.root, "published.json")), published)
    writeFileSync(join(run.output, "inventory.code"), inventoryReport)
    assert.equal(transferInventory(run), "C565.12")
    assert.deepEqual(calls, [{ args, equal: true, maximum: 40, timeout: 1000000 }])
  }
})

test("inventory refuses stale custody, wrong prior, changed claims, late results and private output", t => {
  const { run } = inventoryFixture(t)
  let calls = 0
  run.transfer = () => { calls++; return Buffer.from(inventoryReport) }
  assert.equal(transferInventory({ ...run, clock: () => run.pkg.latest }), "C565.10")
  for (const key of ["spin", "spinCompletion", "spinSelection", "notice", "paired", "selection", "receipt"]) {
    assert.equal(transferInventory({ ...run, pkg: { ...run.pkg, [key]: "0".repeat(64) } }), "C565.11")
  }
  const prior = join(run.spinPrivate, "spin.code")
  writeFileSync(prior, spinMatch)
  const pkg = { ...run.pkg, result: spinMatch, spinCompletion: completion(spinMatch) }
  assert.equal(transferInventory({ ...run, pkg }), "C565.11")
  writeFileSync(prior, spinHeld)
  unlinkSync(join(run.output, "inventory.claim"))
  assert.equal(transferInventory(run), "C565.12")
  assert.equal(calls, 0)
  for (const [stage, respond] of [
    [13, () => { throw Error(provider.secret) }],
    [14, job => { writeFileSync(join(job.output, "inventory.claim"), job.pkg.spinRun); return inventoryReport }],
    [14, job => { writeFileSync(join(job.spinPrivate, "spin.code"), spinMatch); return "C565.20" }],
    [15, () => inventoryReport + provider.secret], [15, () => "C565.10"], [15, () => "C564.32"]
  ]) {
    const { run: job } = inventoryFixture(t)
    job.transfer = () => Buffer.from(respond(job))
    assert.equal(transferInventory(job), "C565." + stage)
  }
  const { run: late } = inventoryFixture(t)
  const times = [0, 1, 1200000]
  assert.equal(transferInventory({ ...late, clock: () => cutoff + times.shift() }), "C565.15")
})

function watchFixture(t, refresh = true) {
  const f = spinWitnessFixture(t, refresh, spinHeld)
  const data = readFileSync(new URL("./watch.py", import.meta.url))
  f.code.set("watch.py", data)
  f.run.pkg.files["watch.py"] = hash(data)
  writeFileSync(join(f.run.output, "watch.claim"), f.run.pkg.run, { flag: "wx" })
  const response = bytes({ ...JSON.parse(f.response), result: "R567|WATCH|63|60" })
  f.run.transfer = () => response
  return { ...f, response }
}

test("watch sends exactly eight pinned helpers and the original held prior under a separate claim", t => {
  for (const refresh of [false, true]) {
    const { run, prior, packet, code, payload, response, current, published } = watchFixture(t, refresh)
    assert.throws(() => watchCommand(command, prior.files))
    assert.throws(() => inventoryCommand(command, run.pkg.files))
    assert.throws(() => duplicateCommand(command, run.pkg.files))
    assert.throws(() => watchCommand(() => command("collect"), run.pkg.files))
    const { pins, digest } = JSON.parse(packet.subarray(2, packet.readUInt16BE() + 2))
    const expected = Buffer.concat([encode({ pins, digest, expected: spinHeld }, code), payload])
    const calls = []
    run.transfer = (args, input, maximum, timeout) => {
      calls.push({ args, equal: input.equals(expected), maximum, timeout })
      return response
    }
    assert.deepEqual(transferWatch(run), response)
    const args = watchCommand(command, run.pkg.files)
    assert.ok(args.includes("--net") && args.at(-1) === "restore" && !args.join(" ").includes(spinHeld))
    assert.ok(args.at(-2).includes("from aegis_capture.replay import watch_witness"))
    assert.deepEqual(readdirSync(run.output), ["watch.claim"])
    assert.deepEqual(readFileSync(join(run.root, "current.json")), current)
    assert.deepEqual(readFileSync(join(run.root, "published.json")), published)
    writeFileSync(join(run.output, "watch.code"), response)
    assert.equal(transferWatch(run), "C567.12")
    assert.deepEqual(calls, [{ args, equal: true, maximum: 1024, timeout: 1000000 }])
  }
})

test("watch rechecks the sealed frame and Windows claim, and masks faults and late results", t => {
  const { run } = watchFixture(t)
  let calls = 0
  run.transfer = () => { calls++ }
  const attempt = patch => transferWatch({ ...run, pkg: { ...run.pkg, ...patch } })
  assert.equal(transferWatch({ ...run, clock: () => run.pkg.latest }), "C567.10")
  assert.equal(attempt({ files: { ...run.pkg.files, "watch.py": hash(bytes("substitute")) } }), "C567.11")
  assert.equal(attempt({ spinCompletion: completion(spinMatch) }), "C567.11")
  writeFileSync(join(run.spinPrivate, "spin.code"), spinMatch)
  assert.equal(attempt({ result: spinMatch, spinCompletion: completion(spinMatch) }), "C567.11")
  writeFileSync(join(run.spinPrivate, "spin.code"), spinHeld)
  unlinkSync(join(run.output, "watch.claim"))
  assert.equal(attempt({}), "C567.12")
  assert.equal(calls, 0)
  const { run: job, response } = watchFixture(t)
  const send = transfer => transferWatch({ ...job, transfer })
  assert.equal(send(() => Buffer.from("C567.31")), "C567.31")
  assert.equal(send(() => { throw Error(provider.secret) }), "C567.13")
  assert.equal(send(() => Buffer.from(provider.secret)), "C567.15")
  const times = [0, 1, 1200000]
  assert.equal(transferWatch({ ...job, clock: () => cutoff + times.shift() }), "C567.15")
  assert.equal(send(() => {
    writeFileSync(join(job.directory, "review.bin"), bytes("tampered"))
    return response
  }), "C567.14")
  const { run: changed } = watchFixture(t)
  changed.transfer = () => {
    writeFileSync(join(changed.output, "watch.claim"), changed.pkg.spinRun)
    return Buffer.from("C567.20")
  }
  assert.equal(transferWatch(changed), "C567.14")
})
