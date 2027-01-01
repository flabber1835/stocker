import assert from "node:assert/strict"
import fs from "node:fs"
import { syncBuiltinESMExports } from "node:module"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { wire } from "./synthetic.mjs"
import { decode, hash } from "../aegis_roth/pipe.mjs"
import { seal } from "./vault.mjs"
import { verifyDuplicateWitness, verifyInventory, verifySpinWitness, verifyWatchWitness, verifyWitness } from "./witness.mjs"

const selected = { close: "2026-12-30", lineage: "e".repeat(64), shared_sha256: "a".repeat(64) }
const claim = "b".repeat(32)
const json = value => Buffer.from(JSON.stringify(value))
const row = "MSFT:cash_dividends:2026-12-21:changed:special,rate"
const conflict = "Q533.CONFLICT.OK|"

function fixture(t) {
  const folder = fs.realpathSync.native(fs.mkdtempSync(join(tmpdir(), "held-day-")))
  t.after(() => {
    for (const name of fs.readdirSync(folder)) fs.unlinkSync(join(folder, name))
    fs.rmdirSync(folder)
  })
  fs.writeFileSync(join(folder, "capture.claim"), claim, { mode: 0o600 })
  return folder
}

test("read-back matches the complete held frame and receipt, including failed price checks", t => {
  for (const report of ["Q533.CLEAR.OK", conflict + row, conflict + "UNKNOWN",
    "Q533.CONFLICT.FAILED|UNK:cash_mergers:2026-12-30:added:none|BRK.B:unit_splits:2026-12-23:removed:none",
    conflict + Array(8).fill("B.-B:stock_and_cash_mergers:2026-12-02:changed:other").join("|") + "|MORE"]) {
    const root = fixture(t)
    const bytes = wire(report)
    const snapshot = Buffer.from(bytes)
    assert.equal(seal(root, selected, bytes, claim, decode), report)
    const verify = () => {
      assert.deepEqual(fs.readdirSync(root).sort(), ["capture.claim", "review.bin", "review.json"])
      assert.equal(fs.readFileSync(join(root, "capture.claim"), "ascii"), claim)
      assert.deepEqual(fs.readFileSync(join(root, "review.bin")), snapshot)
      const raw = fs.readFileSync(join(root, "review.json"))
      assert.ok(raw.length < 4096 && raw.every(byte => byte < 128))
      assert.deepEqual(JSON.parse(raw), { sha256: hash(snapshot), claim, report,
        held: true, trading: false, admitted: false, selected, captured: "2026-12-31",
        digest: decode(snapshot, "collect").result.digest })
    }
    verify()
    assert.throws(() => seal(root, selected, wire(), claim, decode))
    verify()
  }
})

test("report grammar never seals unbounded rows, other fields, arbitrary text or unsupported dates", t => {
  const root = fixture(t)
  const fail = report => {
    const data = wire(report)
    assert.throws(() => seal(root, selected, data, claim, decode))
  }
  for (const report of ["Q533.CLEAR.FAILED", "Q533.CLEAR.OK|UNKNOWN", "Q533.CONFLICT.OK",
    "Q533.CONFLICT.BAD|UNKNOWN", "Q533.CLEAR.OK\n", null, ["Q533.CLEAR.OK"]]) fail(report)
  for (const detail of ["", "MORE", "UNKNOWN|MORE", "UNKNOWN|" + row, row + "|", row + ":other", row + "\n",
    "x" + row, "É" + row, "A".repeat(12) + row, row.replace("cash_dividends", "unknown"),
    row.replace("12-21", "02-29"), row.replace("12-21", "12-31"), row.replace("12-21", "1-02"),
    row.replace("changed", "revised"), row.replace("changed", "removed"), row.replace("special,rate", "none"),
    row + ",rate", row + ",raw", Array(9).fill(row).join("|"), row + "|MORE|" + row,
    Array(8).fill(row + ",foreign,process_date,ex_date,payable_date,record_date,effective_date,currency,symbol," +
      "cusip,old_rate,new_rate,other").join("|")]) fail(conflict + detail)
  assert.deepEqual(fs.readdirSync(root), ["capture.claim"])
})

test("damaged wire and inconsistent dates, pins, header or supplemental terms leave only the claim", t => {
  const root = fixture(t)
  const fail = data => assert.throws(() => seal(root, selected, data, claim, decode))
  const altered = wire()
  altered[altered.length - 4] ^= 1
  fail(altered)
  fail(wire().subarray(0, -1))
  fail(Buffer.concat([wire(), Buffer.from("extra")]))
  for (const change of [
    { result: { digest: "1".repeat(64) } }, { result: { captured: selected.close } }, { result: { labels: [] } },
    { day: { digest: "bad" } }, { day: { receipt_sha256: "bad" } }, { day: { session: selected.close } },
    { day: { unknown: true } }, { context: { schema: "aegis-context/4" } }, { context: { session: selected.close } },
    { context: { receipt: selected.lineage } }, { context: { observation: selected.lineage } },
    { files: { "observation.gz": Buffer.from("broken") } }, { files: { "labels.json": json({}) } }
  ]) fail(wire(undefined, change))
  assert.deepEqual(fs.readdirSync(root), ["capture.claim"])
})

test("require exact predecessor, one private claim, and no partial evidence or hard links", t => {
  const root = fixture(t)
  const bytes = wire()
  const fail = (pins = selected, token = claim) => assert.throws(() => seal(root, pins, bytes, token, decode))
  for (const change of [{ close: "2026-12-31" }, { lineage: "a" }, { shared_sha256: "x".repeat(64) }, { extra: 1 }]) {
    fail({ ...selected, ...change })
  }
  for (const token of [claim + "\n", claim.toUpperCase(), "d".repeat(32)]) fail(selected, token)
  const path = join(root, "capture.claim")
  fs.unlinkSync(path)
  fail()
  fs.writeFileSync(path, claim + "\n")
  fail()
  fs.writeFileSync(path, claim)
  const other = fixture(t)
  fs.linkSync(path, join(other, "linked"))
  fail()
  fs.unlinkSync(join(other, "linked"))
  fs.writeFileSync(join(root, "review.bin"), "partial")
  fail()
  assert.equal(fs.readFileSync(join(root, "review.bin"), "ascii"), "partial")
  assert.ok(!fs.existsSync(join(root, "review.json")))
})

test("corrupted writes cannot report success or seal a damaged payload, and cannot be retried", t => {
  for (const fault of ["body", "receipt"]) {
    const root = fixture(t)
    const original = fs.writeFileSync
    const failure = () => assert.throws(() => seal(root, selected, wire(), claim, decode))
    let calls = 0
    try {
      t.mock.method(fs, "writeFileSync", (fd, data) => {
        const copy = Buffer.from(data)
        if (++calls === (fault === "body" ? 1 : 2)) copy[0] ^= 1
        original(fd, copy)
      })
      syncBuiltinESMExports()
      failure()
    } finally {
      t.mock.restoreAll()
      syncBuiltinESMExports()
    }
    assert.equal(calls, fault === "body" ? 1 : 2)
    assert.equal(fs.existsSync(join(root, "review.json")), fault === "receipt")
    failure()
  }
})

const rate = conflict + "ESLT:cash_dividends:2026-12-21:changed:rate"
const one = "R548.ONE.63.60", two = "R548.TWO.63.60"
const spin = "R554|MATCH|FYWY11DDDDM|FYAY11DDDDM|001000000000"
const spinHeld = "R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000"
const duplicate = "R564|DUPLICATE|63|60"
const watch = "R567|WATCH|63|60"
const completion = "R554|MATCH|FYMY11DDDDM|FYAY11DDDDM|001000000000"
const zero = "0".repeat(64)

function witness(t, result = two, data = wire(rate), prior = selected) {
  const root = fixture(t)
  seal(root, prior, data, claim, decode)
  const receipt = fs.readFileSync(join(root, "review.json"))
  const custody = { wire: data, receipt, receiptSha256: hash(receipt), claim, selected: prior,
    result: result === duplicate || result === watch ? spinHeld : result }
  const frame = decode(data, "collect")
  const day = JSON.parse(frame.files.get("day.json"))
  const record = {
    admitted: false, books: 63, close: day.session, format: "aegis-held-review/1", frame: frame.result.digest,
    held: true, lineage: "1".repeat(64), observation: day.digest, previous: prior.lineage,
    prior_shared: prior.shared_sha256, receipt: day.receipt_sha256, result, reviews: "2".repeat(64),
    shared_sha256: "3".repeat(64), supplement: hash(frame.files.get("context.json")), trading: false, voters: 60
  }
  return { custody, record, response: json(record) }
}

function refuse(response, custody, verifier = verifyWitness) {
  assert.throws(() => verifier(response, custody), { message: "Invalid held witness" })
}

test("verify canonical single and paired held witnesses against the original capture", t => {
  for (const result of [one, two]) {
    const { response, custody, record } = witness(t, result)
    assert.deepEqual(Object.keys(record), Object.keys(record).sort())
    const proof = verifyWitness(response, custody)
    assert.ok(Buffer.isBuffer(proof) && proof.length <= 1024)
    assert.deepEqual(proof, response)
    proof.fill(0)
    assert.deepEqual(response, json(record))
    refuse(response, { ...custody, result: result === one ? two : one })
    refuse(response, custody, verifySpinWitness)
  }
})

test("spin evidence requires the exact independently supplied MATCH and belongs only to its verifier", t => {
  for (const result of [spin, completion]) {
    const { response, custody, record } = witness(t, result)
    const proof = verifySpinWitness(response, custody)
    assert.ok(Buffer.isBuffer(proof) && proof.length <= 1024)
    assert.deepEqual(proof, response)
    proof.fill(0)
    assert.deepEqual(response, json(record))
    refuse(response, custody)
    refuse(response, { ...custody, result: result === spin ? completion : spin }, verifySpinWitness)
  }
})

test("duplicate witness separates the original refusal, new proof and bounded guest failures", t => {
  const { custody, response, record } = witness(t, duplicate)
  const proof = verifyDuplicateWitness(response, custody)
  assert.deepEqual(proof, response)
  assert.notEqual(proof, response)
  refuse(response, custody, verifySpinWitness)
  refuse(response, custody)
  for (const result of [duplicate, spin, spinHeld + "\0", spinHeld.replace("FYFO", "FYFM"), null]) {
    refuse(response, { ...custody, result }, verifyDuplicateWitness)
  }
  for (const status of ["R564|OTHER", "C564.20", "C564.35", "C564.49"]) {
    const data = Buffer.from(status)
    assert.equal(verifyDuplicateWitness(data, custody), status)
    refuse(data, { ...custody, result: spin }, verifyDuplicateWitness)
    refuse(data, { ...custody, receiptSha256: zero }, verifyDuplicateWitness)
  }
  for (const result of ["R564|OTHER\n", "C564.19", "C564.50", "C564.20\0", "C564.2a", duplicate, spinHeld, spin]) {
    refuse(Buffer.from(result), custody, verifyDuplicateWitness)
  }
  for (const result of ["R564|OTHER", "C564.20", spinHeld, spin]) {
    refuse(json({ ...record, result }), custody, verifyDuplicateWitness)
  }
})

test("watch requires its own canonical witness or a bounded private failure", t => {
  const { custody, response, record } = witness(t, watch)
  assert.deepEqual(verifyWatchWitness(response, custody), response)
  for (const verifier of [verifyDuplicateWitness, verifyInventory, verifySpinWitness]) {
    refuse(response, custody, verifier)
  }
  for (const result of [duplicate, spin, spinHeld, "C567.20", "R567|WATCH|63|59"]) {
    refuse(json({ ...record, result }), custody, verifyWatchWitness)
  }
  for (const result of [watch, spin, spinHeld + "\0", spinHeld.replace("FYFO", "FYFM"), null]) {
    refuse(response, { ...custody, result }, verifyWatchWitness)
  }
  for (const status of ["C567.20", "C567.37", "C567.49"]) {
    const data = Buffer.from(status)
    assert.equal(verifyWatchWitness(data, custody), status)
    refuse(data, { ...custody, result: spin }, verifyWatchWitness)
    refuse(data, { ...custody, receiptSha256: zero }, verifyWatchWitness)
    refuse(data, custody, verifyDuplicateWitness)
  }
  for (const status of ["C567.19", "C567.50", "C567.24\n", "C567.32\0", "C565.27", "R564|OTHER", watch]) {
    refuse(Buffer.from(status), custody, verifyWatchWitness)
  }
})

test("inventory requires the exact held capture and original reason in the first nine flags", t => {
  const { custody, response } = witness(t, duplicate)
  const reject = status => refuse(Buffer.from(status), custody, verifyInventory)
  for (let i = 0; i < 9; i++) {
    const flags = "0".repeat(i) + "1" + "0".repeat(31 - i)
    const status = "R565|" + (21 + i) + "|" + flags
    assert.equal(verifyInventory(Buffer.from(status), custody), status)
    reject("R565|" + (21 + (i + 1) % 9) + "|" + flags)
  }
  const report = "R565|27|00000010010001000000000000000000"
  for (const status of [report, "C565.20", "C565.31", "C565.49"]) {
    const data = Buffer.from(status)
    assert.equal(verifyInventory(data, custody), status)
    refuse(data, { ...custody, result: spin }, verifyInventory)
    refuse(data, { ...custody, receiptSha256: zero }, verifyInventory)
    refuse(data, custody, verifyDuplicateWitness)
  }
  for (const status of ["C565.19", "C565.50", "C565.20\n", "C564.32", "R564|OTHER",
    "R565|21|" + "0".repeat(32), "R565|21|" + "0".repeat(9) + "1".repeat(23),
    report.replace("27", "20"), report.replace("27", "30"), report.replace("000", "010"),
    report.slice(0, -1), report + "0", report.slice(0, -1) + "2", report + "\0", spinHeld]) reject(status)
  refuse(response, custody, verifyInventory)
  refuse(report, custody, verifyInventory)
})

test("even matching guest and prior reports cannot turn an invalid or incomplete spin into evidence", t => {
  const { custody, record } = witness(t, spin)
  for (const result of ["C554.24", spin.replace("MATCH", "HELD"), spin.replace("MATCH", "STEP28"),
    spin.replace("001000000000", "000100000000"), spin.replace("FYWY", "FYVY"),
    spin.replace("FYAY", "FYWY"), spin.replace("11DDDDM", "11DDDDN"),
    spin.replace("FYWY", "FYMM").replace("001000000000", "001100000000"),
    spin + "\n", spin + "\0", spin.replace("F", "\u0146"), [spin], null]) {
    refuse(json({ ...record, result }), { ...custody, result }, verifySpinWitness)
  }
})

function rejectChanges(t, success, verifier) {
  const { response, custody, record } = witness(t, success)
  const reject = body => refuse(body, custody, verifier)
  const text = response.toString()
  for (const data of [text, Buffer.from(text + "\n"), Buffer.from(text.replace("63", "63.0")),
    Buffer.from(text.replace(success, "\\u0052" + success.slice(1))),
    Buffer.from('{"admitted":true,' + text.slice(1)), Buffer.from('{"private":"sensitive",'),
    json(Object.fromEntries(Object.entries(record).reverse())), json(null), Buffer.alloc(1025)]) reject(data)
  for (const patch of [{ extra: "secret" }, { held: 1 }, { admitted: true }, { trading: true },
    { close: selected.close }, { format: "aegis-held-review/2" }, { books: 64 }, { voters: 59 },
    { lineage: selected.lineage }, { shared_sha256: selected.shared_sha256 }]) reject(json({ ...record, ...patch }))
  for (const key of ["prior_shared", "previous", "frame", "receipt", "observation", "supplement"]) {
    reject(json({ ...record, [key]: "c".repeat(64) }))
  }
  for (const key of ["lineage", "reviews", "shared_sha256"]) {
    for (const value of [undefined, zero, "f".repeat(63), "A".repeat(64), [record[key]]]) {
      reject(json({ ...record, [key]: value }))
    }
  }
  for (const result of ["R548.TWO.64.60", "C548.24.41.00", [two], two + "\n"]) {
    refuse(json({ ...record, result }), { ...custody, result }, verifier)
  }
}

function rejectCustodyChanges(t, success, verifier) {
  const { response, custody } = witness(t, success)
  const reject = patch => refuse(response, { ...custody, ...patch }, verifier)
  reject({ receiptSha256: hash(response) })
  reject({ claim: "d".repeat(32) })
  reject({ wire: wire(rate, { context: { other: true } }) })
  for (const patch of [{ extra: 1 }, { close: "2026-12-29" }, { lineage: "5".repeat(64) },
    { shared_sha256: "6".repeat(64) }]) reject({ selected: { ...selected, ...patch } })
  const original = JSON.parse(custody.receipt)
  for (const receipt of [json({ ...original, admitted: true }), json({ ...original, extra: false }),
    Buffer.from(custody.receipt + "\n"), Buffer.from('{"held":false,' + custody.receipt.toString().slice(1))]) {
    reject({ receipt, receiptSha256: hash(receipt) })
  }
  // Even recomputing both transport hashes cannot hide a corrupt sealed frame.
  const damaged = Buffer.from(custody.wire)
  damaged[damaged.length - 1] ^= 1
  const receipt = json({ ...original, sha256: hash(damaged) })
  reject({ wire: damaged, receipt, receiptSha256: hash(receipt) })
  for (const example of [
    witness(t, success, wire(conflict + row)), witness(t, success, wire("Q533.CLEAR.OK")),
    witness(t, success, wire(rate), { ...selected, lineage: zero }),
    witness(t, success, wire(rate), { ...selected, shared_sha256: zero }),
    witness(t, success, wire(rate, { day: { digest: zero }, context: { observation: zero } })),
    witness(t, success, wire(rate, { day: { receipt_sha256: zero }, context: { receipt: zero } }))
  ]) refuse(example.response, example.custody, verifier)
}

for (const [name, result, verifier] of [["rate", two, verifyWitness], ["spin", spin, verifySpinWitness],
  ["duplicate", duplicate, verifyDuplicateWitness], ["watch", watch, verifyWatchWitness]]) {
  test(name + " witness refuses alternate encodings, extra fields, authority, mismatched pins and stale results",
    t => rejectChanges(t, result, verifier))
  test(name + " witness verifies wire, receipt bytes, claim and selected generation independently",
    t => rejectCustodyChanges(t, result, verifier))
}
