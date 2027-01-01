import assert from "node:assert/strict"
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync,
  realpathSync, rmdirSync, unlinkSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { wire } from "../aegis_capture/synthetic.mjs"
import { seal } from "../aegis_capture/vault.mjs"
import { decode, hash } from "./pipe.mjs"
import { load, nextPublication, pins, seedMarket } from "./store.mjs"
import { promote } from "./promotion.mjs"

const bytes = value => Buffer.from(JSON.stringify(value))
const original = "2026-12-30", close = "2026-12-31"

function fixture(t) {
  const home = realpathSync.native(mkdtempSync(join(tmpdir(), "held-promotion-")))
  const folder = name => {
    const path = join(home, name)
    mkdirSync(path, { mode: 0o700 })
    return path
  }
  const root = folder("store"), capture = folder("capture"), review = folder("review")
  const proof = folder("proof"), output = folder("output"), shared = folder("store/shared")
  t.after(() => {
    for (const dir of [shared, root, review, capture, proof, output]) {
      for (const file of readdirSync(dir)) unlinkSync(join(dir, file))
      rmdirSync(dir)
    }
    rmdirSync(home)
  })
  const report = "Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate"
  const held = wire(report), { files, result } = decode(held, "collect")
  const day = JSON.parse(files.get("day.json"))
  const rows = [...files].map(([name, data]) => [name, data.length, hash(data)])
  const length = Buffer.alloc(8)
  length.writeBigUInt64BE(BigInt(bytes(rows).length))
  const native = Buffer.concat([Buffer.from("AEGIS-BACKUP/1\n"), ...files.values(), bytes(rows), length])
  assert.equal(hash(native), result.digest)
  function generation(session, next, lineage) {
    const manifest = bytes({ session }), key = hash(manifest)
    const verified = { status: "verified", close: session, lineage, shared_sha256: key,
      recovery_hold: true, trading_enabled: false, books: 63, voters: 60, target: .55 }
    return { result: { ...verified, next, deadline: Date.parse(next + "T21:45:00Z") },
      files: new Map([[key + ".aegis", manifest], [key + ".verified.json", bytes(verified)]]) }
  }
  const first = generation(original, close, "1".repeat(64)), seed = pins(first.result)
  first.files.set("aegis-archive.role", Buffer.from("aegis-archive/1 shared\n"))
  first.files.set(original + ".sha256", Buffer.from("9".repeat(64) + "\n"))
  const before = seedMarket(root, seed, () => first)
  const next = generation(close, "2027-01-04", "2".repeat(64))
  next.files.set(close + ".sha256", Buffer.from(result.digest + "\n"))
  next.files.set(result.digest + ".aegis", native)
  next.delta = true
  const published = bytes({ ...seed, source: "seed", held: true, trading: false })
  writeFileSync(join(root, "published.json"), published)
  const claim = "a".repeat(32)
  writeFileSync(join(capture, "capture.claim"), claim)
  seal(capture, seed, held, claim, decode)
  writeFileSync(join(capture, "capture.code"), report)
  const release = { sid: "test", engine: "3".repeat(32), run: "4".repeat(32),
    selection: hash(Buffer.from(hash(bytes(before)) + "|" + hash(published))) }
  const old = { ...release, run: "5".repeat(32), claim, receipt: hash(readFileSync(join(capture, "review.json"))) }
  const witness = { ...pins(next.result), result: "R567|WATCH|63|60", held: true, admitted: false,
    trading: false, books: 63, voters: 60, previous: seed.lineage, prior_shared: seed.shared_sha256,
    frame: result.digest, observation: day.digest, receipt: day.receipt_sha256, supplement: hash(files.get("context.json")) }
  writeFileSync(join(output, "promotion.claim"), release.run)
  writeFileSync(join(review, "watch.claim"), old.run)
  writeFileSync(join(review, "watch.code"), bytes(witness))
  writeFileSync(join(proof, "release.json"), bytes(old))
  return { root, capture, review, proof, output, seed, first, files, before, next, published, release,
    anchor: { release: hash(bytes(old)), witness: hash(bytes(witness)) } }
}

test("one retained day uses the routine offline advance and leaves NAS acknowledgment pending", t => {
  const f = fixture(t)
  const actions = []
  const invoke = (...args) => { actions.push(args); return f.next }
  const row = promote(f, f.release, f.anchor, invoke)
  assert.deepEqual(actions, [["advance", f.seed, f.first.files, f.files]])
  assert.deepEqual(row.previous, f.seed)
  assert.deepEqual(row.result, f.next.result)
  assert.deepEqual(nextPublication(f.root, f.seed, row, false), row)
  assert.deepEqual(readFileSync(join(f.root, "published.json")), f.published)
  assert.throws(() => promote(f, f.release, f.anchor, invoke))
  assert.equal(actions.length, 1)
  assert.ok(!readdirSync(f.root).some(name => /\.(pending|ahead)$/.test(name)))
})

test("custody must hold before advance and again before committing current.json", t => {
  for (const [folder, name] of [["capture", "review.bin"], ["capture", "review.json"],
    ["capture", "capture.claim"], ["review", "watch.code"], ["proof", "release.json"],
    ["output", "promotion.claim"], ["root", "published.json"], ["root", "other.ahead"]]) {
    for (const during of [false, true]) {
      const f = fixture(t)
      const change = () => appendFileSync(join(f[folder], name), "x")
      if (!during) change()
      let calls = 0
      assert.throws(() => promote(f, f.release, f.anchor, () => { calls++; change(); return f.next }))
      assert.equal(calls, Number(during))
      assert.deepEqual(load(f.root, f.seed), f.before)
    }
  }
})

test("a divergent rebuilt result, native body or preexisting object cannot replace the seed", t => {
  for (const mutation of [
    f => { f.next.result.lineage = "4".repeat(64) },
    f => { f.next.result.next = "2027-01-05" },
    f => { f.next.result.deadline++ },
    f => { f.next.result.books = 64 },
    f => { f.next.result.trading_enabled = true },
    f => { f.next.delta = false },
    f => f.next.files.set(close + ".sha256", Buffer.from("a".repeat(64) + "\n")),
    f => f.next.files.set(f.next.result.shared_sha256 + ".verified.json", bytes({})),
    f => f.next.files.set(f.next.result.shared_sha256 + ".aegis", Buffer.from("bad")),
    f => f.next.files.set([...f.next.files.keys()].at(-1), Buffer.from("bad")),
    f => writeFileSync(join(f.root, "shared", close + ".sha256"), "wrong")
  ]) {
    const f = fixture(t)
    mutation(f)
    assert.throws(() => promote(f, f.release, f.anchor, () => f.next))
    assert.deepEqual(load(f.root, f.seed), f.before)
    assert.ok(!existsSync(join(f.root, f.seed.shared_sha256 + ".pending")))
  }
})
