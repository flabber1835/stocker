import assert from "node:assert/strict"
import fs from "node:fs"
import { syncBuiltinESMExports } from "node:module"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { wire } from "./synthetic.mjs"
import { decode, hash } from "../aegis_roth/pipe.mjs"
import { seal } from "./vault.mjs"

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
