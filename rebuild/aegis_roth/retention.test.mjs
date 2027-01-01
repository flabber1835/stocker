import assert from "node:assert/strict"
import fs from "node:fs"
import { syncBuiltinESMExports } from "node:module"
import { tmpdir } from "node:os"
import { basename, join } from "node:path"
import { pathToFileURL } from "node:url"
import test from "node:test"
import { gzipSync } from "node:zlib"
import { decode, hash, limit } from "./pipe.mjs"
import { load, loadPending, seedMarket, update } from "./store.mjs"
import { retain as attempt } from "./retention.mjs"

const json = value => Buffer.from(JSON.stringify(value))
const claim = "4".repeat(64)
const manifest = Buffer.from("synthetic manifest")
const selected = { close: "2026-12-30", shared_sha256: hash(manifest), lineage: "3".repeat(64) }

function number(n, width = 4) {
  const bytes = Buffer.alloc(width)
  if (width === 8) bytes.writeBigUInt64BE(BigInt(n))
  else bytes.writeUIntBE(n, 0, width)
  return bytes
}

function packet(header, body) {
  const bytes = json(header)
  return Buffer.concat([number(bytes.length), bytes, body])
}

function wire(result, files) {
  const rows = Object.entries(files)
  return packet(result, Buffer.concat([number(rows.length),
    ...rows.flatMap(([name, bytes]) => [number(name.length, 1), Buffer.from(name), number(bytes.length), bytes])]))
}

function fixture({ session = "2026-12-31", predecessor = null, marker = 1, labels = false } = {}) {
  const receipt = JSON.stringify({ session, marker, version: "rc1-daily-1" })
  const observation = json({ actions: {}, catalog: {}, prices: {}, receipt })
  const digest = hash(Buffer.concat([Buffer.from("testudo-evidence/1\0"), observation]))
  const receipt_sha256 = hash(Buffer.from(receipt))
  const day = json({ digest, receipt_sha256, session })
  const packed = gzipSync(observation)
  const payload = json({ captured_at: session + "T22:31:00+00:00", equity: {}, observation: digest,
    receipt: receipt_sha256, schema: "aegis-context/5", session, sources: {} })
  const frame = { "context.json": payload, "day.json": day, "observation.gz": packed }
  const index = json(Object.entries(frame).map(([name, data]) => [name, data.length, hash(data)]))
  const archive = Buffer.concat([Buffer.from("AEGIS-BACKUP/1\n"), ...Object.values(frame), index, number(index.length, 8)])
  const after = session === "2026-12-31" ? "2027-01-04" : "2027-01-05"
  const result = { digest: hash(archive), captured: session, after, deadline: Date.parse(after + "T21:45:00Z"),
    warnings: { issuer: "missing", near: null, unresolved: null, conflicts: null } }
  if (predecessor) result.predecessor = predecessor
  const files = labels ? { ...frame, "labels.json": json({ ticker: "synthetic" }) } : frame
  const final = wire(result, files)
  const header = (stage, data) => ({ stage, session, receipt_sha256, digest, size: data.length, sha256: hash(data) })
  const head = header("native", packed)
  const second = header("context", payload)
  const native = packet(head, packed)
  const context = packet(second, payload)
  return { selected, session, predecessor, native, context, final, stream: Buffer.concat([native, context, final]),
    head, second, packed, payload, result, files }
}

function scratch(t) {
  const root = fs.realpathSync.native(fs.mkdtempSync(join(tmpdir(), "roth-retain-")))
  t.after(() => {
    for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
      const path = join(root, entry.name)
      if (entry.isDirectory()) {
        for (const leaf of fs.readdirSync(path)) fs.unlinkSync(join(path, leaf))
        fs.rmdirSync(path)
      } else fs.unlinkSync(path)
    }
    fs.rmdirSync(root)
  })
  return root
}

function spec(root, { session, predecessor }) {
  return { root, selected, session, predecessor }
}

async function* send(...parts) {
  yield* parts
}

function retain(source, review, decode, maxBuffer) {
  return attempt(receive => receive(source), review, decode, maxBuffer)
}

function attempts(root) {
  return fs.readdirSync(root).filter(name => /^review-[a-f0-9-]{36}$/.test(name)).map(name => join(root, name))
}

function verifyStart(path, f) {
  const bytes = fs.readFileSync(join(path, "attempt.json"))
  const { created, attempt } = JSON.parse(bytes)
  assert.equal(created, new Date(created).toISOString())
  assert.equal(basename(path), "review-" + attempt)
  assert.deepEqual(bytes, json({ version: 1, attempt, selected, predecessor: f.predecessor, held: true,
    admitted: false, trading: false, session: f.session, created, state: "acquisition_unconfirmed" }))
  return hash(bytes)
}

function verifyFailure(path, f, reason, unsealed = []) {
  const attempt_sha256 = verifyStart(path, f)
  const attempt = basename(path).slice("review-".length)
  assert.deepEqual(fs.readFileSync(join(path, "failure.json")), json({
    version: 1, attempt, attempt_sha256, reason, held: true, admitted: false, trading: false }))
  const names = ["attempt.json", "failure.json", ...unsealed]
  if (reason !== "before_native") names.push("day.json", "native.json", "observation.gz")
  if (reason === "after_supplement") names.push("context.json", "supplement.json")
  assert.deepEqual(fs.readdirSync(path).sort(), names.sort())
}

function verifyNative(path, f) {
  assert.deepEqual(fs.readFileSync(join(path, "observation.gz")), f.packed)
  assert.deepEqual(fs.readFileSync(join(path, "day.json")), f.files["day.json"])
  const seal = fs.readFileSync(join(path, "native.json"))
  const body = JSON.parse(seal)
  assert.equal(body.attempt_sha256, verifyStart(path, f))
  assert.equal(basename(path), "review-" + body.attempt)
  assert.deepEqual(body.selected, selected)
  assert.equal(body.predecessor, f.predecessor)
  assert.equal(body.session, f.session)
  assert.equal(body.receipt_sha256, f.head.receipt_sha256)
  assert.equal(body.digest, f.head.digest)
  assert.equal(body.size, f.packed.length)
  assert.equal(body.sha256, hash(f.packed))
  assert.equal(body.day_sha256, hash(f.files["day.json"]))
  assert.equal(body.held, true)
  assert.equal(body.trading, false)
  assert.equal(body.admitted, false)
  return seal
}

function verifyBoth(path, f, failed = false) {
  const seal = verifyNative(path, f)
  assert.deepEqual(fs.readFileSync(join(path, "context.json")), f.payload)
  const body = JSON.parse(fs.readFileSync(join(path, "supplement.json")))
  assert.equal(body.native_sha256, hash(seal))
  assert.equal(body.sha256, hash(f.payload))
  assert.equal(body.size, f.payload.length)
  assert.equal(body.frame, f.result.digest)
  assert.equal(body.held, true)
  assert.equal(body.trading, false)
  assert.equal(body.admitted, false)
  if (failed) verifyFailure(path, f, "after_supplement")
  else assert.deepEqual(fs.readdirSync(path).sort(),
    ["attempt.json", "context.json", "day.json", "native.json", "observation.gz", "supplement.json"])
}

test("record precedes launch, and an empty or interrupted first read leaves only safe evidence", async t => {
  const f = fixture()
  const fault = Error("synthetic-private-diagnostic")
  for (const mode of ["launch", "empty", "stream"]) {
    const root = scratch(t)
    let digest
    async function* broken() {
      yield f.native.subarray(0, -1)
      throw fault
    }
    const run = receive => {
      const [path] = attempts(root)
      assert.deepEqual(fs.readdirSync(path), ["attempt.json"])
      digest = verifyStart(path, f)
      if (mode === "launch") throw fault
      return receive(mode === "empty" ? send() : broken())
    }
    await assert.rejects(attempt(run, spec(root, f), decode, limit),
      e => mode === "empty" ? e.message === "Roth checkpoint blocked" : e === fault)
    const [path] = attempts(root)
    assert.equal(verifyStart(path, f), digest)
    verifyFailure(path, f, "before_native")
  }
})

test("never replace an existing marker or hide the original failure", async t => {
  const root = scratch(t)
  const f = fixture()
  const fault = Error("original failure")
  await assert.rejects(attempt(() => {
    fs.writeFileSync(join(attempts(root)[0], "failure.json"), "partial")
    throw fault
  }, spec(root, f), decode, limit), e => e === fault)
  assert.equal(fs.readFileSync(join(attempts(root)[0], "failure.json"), "utf8"), "partial")
})

test("failed input freezes the prefix even if stdout is still draining", async t => {
  const root = scratch(t)
  const f = fixture()
  const fault = Error("input failed")
  let release, reading
  const pending = new Promise(resolve => { release = resolve })
  async function* delayed() {
    await pending
    yield f.stream
  }
  await assert.rejects(attempt(receive => {
    reading = receive(delayed())
    throw fault
  }, spec(root, f), decode, limit), e => e === fault)
  release()
  await assert.rejects(reading, /Roth checkpoint blocked/)
  verifyFailure(attempts(root)[0], f, "before_native")
})

test("a checkpoint interrupted before sealing is never counted as sealed", async t => {
  const f = fixture()
  const root = scratch(t)
  const fault = Error("synthetic write failure")
  const open = fs.openSync
  try {
    t.mock.method(fs, "openSync", (file, flags, mode) => {
      if (flags === "wx" && basename(file) === "native.json") throw fault
      return open(file, flags, mode)
    })
    syncBuiltinESMExports()
    await assert.rejects(retain(send(f.stream), spec(root, f), decode, limit), e => e === fault)
  } finally {
    t.mock.restoreAll()
    syncBuiltinESMExports()
  }
  verifyFailure(attempts(root)[0], f, "before_native", ["observation.gz", "day.json"])
})

test("durable separate checkpoints precede the next read, including when a pending day is the predecessor", async t => {
  for (const f of [fixture({ labels: true }), fixture({ session: "2027-01-04", predecessor: claim })]) {
    const root = scratch(t)
    async function* workflow() {
      yield f.native
      const [path] = attempts(root)
      verifyNative(path, f)
      assert.ok(!fs.existsSync(join(path, "supplement.json")))
      yield f.context
      verifyBoth(path, f)
      yield f.final
    }
    const result = await retain(workflow(), spec(root, f), decode, f.final.length)
    assert.deepEqual(result, f.final)
    assert.equal(attempts(root).length, 1)
    verifyBoth(attempts(root)[0], f)
  }
})

test("accept one byte at a time and coalesced frames, preserve independent retries", async t => {
  const root = scratch(t)
  const a = fixture()
  const b = fixture({ marker: 2 })
  async function* fragmented() {
    for (const byte of a.stream) yield Buffer.from([byte])
  }
  assert.deepEqual(await retain(fragmented(), spec(root, a), decode, limit), a.final)
  const [first] = attempts(root)
  const initial = verifyNative(first, a)
  for (const f of [a, b]) assert.deepEqual(await retain(send(f.stream), spec(root, f), decode, limit), f.final)
  assert.equal(attempts(root).length, 3)
  verifyBoth(first, a)
  assert.deepEqual(verifyNative(first, a), initial)
})

test("a failed worker leaves the exact received prefix, never a terminal success", async t => {
  const f = fixture()
  for (const stage of ["native", "context"]) {
    for (const crash of [false, true]) {
      const root = scratch(t)
      async function* broken() {
        yield f.native
        if (stage === "context") yield f.context
        if (crash) throw Error("synthetic worker failure")
        yield (stage === "native" ? f.context : f.final).subarray(0, -1)
      }
      await assert.rejects(retain(broken(), spec(root, f), decode, limit))
      const [path] = attempts(root)
      if (stage === "context") verifyBoth(path, f, true)
      else {
        verifyNative(path, f)
        verifyFailure(path, f, "before_supplement")
      }
    }
  }
})

test("invalid checkpoint framing, metadata, sequence and payloads cannot produce a seal", async t => {
  const f = fixture()
  const wrongBody = Buffer.from("not a gzip stream")
  for (const invalid of [number(0), number(1025), number(0xffffffff), f.native.subarray(0, 3),
    f.context, f.final, Buffer.from("C533.30"), packet({ ...f.head, private: "not evidence" }, f.packed),
    packet({ ...f.head, digest: "X".repeat(64) }, f.packed), packet({ ...f.head, receipt_sha256: null }, f.packed),
    packet({ ...f.head, size: 0 }, f.packed), packet({ ...f.head, size: 256 * 2 ** 20 + 1 }, Buffer.alloc(0)),
    packet({ ...f.head, size: String(f.packed.length) }, f.packed), packet({ ...f.head, sha256: claim }, f.packed),
    packet({ ...f.head, session: "2027-01-04" }, f.packed),
    packet({ ...f.head, size: wrongBody.length, sha256: hash(wrongBody) }, wrongBody)]) {
    const root = scratch(t)
    await assert.rejects(retain(send(invalid), spec(root, f), decode, limit))
    verifyFailure(attempts(root)[0], f, "before_native")
  }
})

test("wrong context or substituted native identity leaves only the native seal", async t => {
  const f = fixture()
  const other = fixture({ marker: 2 })
  function changed(fields) {
    const bytes = json({ ...JSON.parse(f.payload), ...fields })
    return packet({ ...f.second, sha256: hash(bytes), size: bytes.length }, bytes)
  }
  for (const bad of [f.native, other.context, packet({ ...f.second, receipt_sha256: claim }, f.payload),
    packet({ ...f.second, digest: claim }, f.payload), packet({ ...f.second, session: "2027-01-04" }, f.payload),
    changed({ observation: claim }), changed({ receipt: claim }), changed({ session: "2027-01-04" }),
    changed({ schema: "aegis-context/4" }),
    packet({ ...f.second, stage: "later" }, f.payload), packet({ ...f.second, sha256: claim }, f.payload),
    packet({ ...f.second, size: (16 << 20) + 1 }, Buffer.alloc(0)),
    packet({ ...f.second, sha256: hash(other.payload), size: other.payload.length }, other.payload)]) {
    const root = scratch(t)
    await assert.rejects(retain(send(f.native, bad, f.final), spec(root, f), decode, limit))
    const [path] = attempts(root)
    verifyNative(path, f)
    verifyFailure(path, f, "before_supplement")
  }
})

test("refuse any mismatched terminal or bounds without removing the completed checkpoints", async t => {
  const f = fixture()
  const b = fixture({ marker: 2 })
  const replies = [b.final, Buffer.from("invalid"), Buffer.concat([f.final, Buffer.from("extra")]),
    ...[ { captured: "2027-01-04" }, { digest: claim }, { predecessor: claim } ].map(change =>
      wire({ ...f.result, ...change }, f.files)),
    ...Object.keys(f.files).map(name => wire(f.result, { ...f.files, [name]: b.files[name] }))]
  for (const raw of replies) {
    const root = scratch(t)
    await assert.rejects(retain(send(f.native, f.context, raw), spec(root, f), decode, limit))
    verifyBoth(attempts(root)[0], f, true)
  }
  const root = scratch(t)
  await assert.rejects(retain(send(f.stream), spec(root, f), decode, f.final.length - 1))
  verifyBoth(attempts(root)[0], f, true)
})

test("reject invalid selection and wrong ahead predecessor", async t => {
  const f = fixture({ session: "2027-01-04", predecessor: claim })
  const root = scratch(t)
  for (const change of [{ selected: { ...selected, extra: "not recorded" } }, { selected: { ...selected, lineage: "a" } },
    { selected: { ...selected, close: "2027-01-04" } }, { session: "2026-02-29" }, { predecessor: "invalid" }]) {
    await assert.rejects(retain(send(f.stream), { ...spec(root, f), ...change }, decode, limit))
  }
  assert.equal(attempts(root).length, 0)
  await assert.rejects(retain(send(f.stream), { ...spec(root, f), predecessor: selected.lineage }, decode, limit))
})

test("changes during an attempt and readback corruption fail closed", async t => {
  const f = fixture()
  for (const leaf of ["attempt.json", "observation.gz", "native.json", "context.json", "supplement.json", "day.json", "extra"]) {
    const root = scratch(t)
    async function* changed() {
      yield f.native
      yield f.context
      const [path] = attempts(root)
      fs.writeFileSync(join(path, leaf), "substituted")
      yield f.final
    }
    await assert.rejects(retain(changed(), spec(root, f), decode, limit))
  }
  const root = scratch(t)
  const original = fs.writeFileSync
  let launched = false
  try {
    t.mock.method(fs, "writeFileSync", (fd, bytes) => {
      const altered = Buffer.from(bytes)
      altered[0] ^= 1
      original(fd, altered)
    })
    syncBuiltinESMExports()
    await assert.rejects(attempt(receive => {
      launched = true
      return receive(send(f.stream))
    }, spec(root, f), decode, limit))
  } finally {
    t.mock.restoreAll()
    syncBuiltinESMExports()
  }
  assert.equal(launched, false)
  assert.deepEqual(fs.readdirSync(attempts(root)[0]), ["attempt.json"])
})

// Substitute the child executable in a temporary copy only. Exercise the real
// Market update, input framing, worker, file seals and pending boundary.
async function syntheticWorker(t) {
  const pkg = scratch(t)
  const child = join(pkg, "synthetic.cjs")
  const response = join(pkg, "response")
  const trace = join(pkg, "spawn")
  fs.writeFileSync(child, `
    const input = [], fs = require("node:fs")
    process.stdin.on("data", part => input.push(part))
    process.stdin.on("end", () => {
      const data = Buffer.concat(input)
      const header = JSON.parse(data.subarray(2, 2 + data.readUInt16BE()))
      if (header.retention !== 1 || header.probe !== false || header.provider.secret !== "synthetic-secret" ||
          JSON.stringify([process.argv, process.env]).includes("synthetic-secret")) process.exit(2)
      const bytes = fs.readFileSync(process.argv[2])
      process.exitCode = bytes[0]
      process.stdout.write(bytes.subarray(1))
    })
  `)
  const source = fs.readFileSync(new URL("./pipe.mjs", import.meta.url), "utf8")
  const copy = source.replace(/^const wsl = .*$/m, "const wsl = process.execPath")
    .replace("const child = spawn(", "trace(" + JSON.stringify(trace) + ", 'spawn'); const child = spawn(")
    .replace('export function command(action) {', 'export function command(action) { return ' +
      JSON.stringify([child, response]) + ';')
  assert.ok(copy.includes("const wsl = process.execPath") && copy.includes(JSON.stringify(child))
    && copy.includes(JSON.stringify(trace)))
  const file = join(pkg, "fixture.mjs")
  fs.writeFileSync(file, 'import { writeFileSync as trace } from "node:fs"\n' + copy)
  fs.copyFileSync(new URL("./retention.mjs", import.meta.url), join(pkg, "retention.mjs"))
  for (const name of ["collect.py", "provider.py"]) fs.writeFileSync(join(pkg, name), "synthetic")
  const { transact } = await import(pathToFileURL(file))
  return { transact, launched: () => fs.existsSync(trace),
    set: (status, bytes) => fs.writeFileSync(response, Buffer.concat([Buffer.from([status]), bytes])) }
}

test("a refused close retains the exact download while a valid retry alone can reach replay", async t => {
  const worker = await syntheticWorker(t)
  const root = scratch(t)
  const shared = join(root, "shared")
  fs.mkdirSync(shared)
  const f = fixture()
  const deadline = Date.parse(f.session + "T21:45:00Z")
  const result = { ...selected, next: f.session, deadline, books: 63, voters: 60, target: 0.5,
    status: "verified", recovery_hold: true, trading_enabled: false }
  const files = new Map([["aegis-archive.role", Buffer.from("aegis-archive/1 shared\n")],
    [selected.close + ".sha256", Buffer.from(claim + "\n")],
    [selected.shared_sha256 + ".aegis", manifest], [selected.shared_sha256 + ".verified.json", json(result)]])
  const row = seedMarket(root, selected, () => ({ result, files }))
  const call = () => ({ key: "synthetic", secret: "synthetic-secret" })
  worker.set(0, f.stream)
  for (const review of [{ root, session: selected.close }, { root: join(root, "missing"), session: f.session }]) {
    assert.throws(() => worker.transact("collect", selected, files, new Map(), call(), false, 0,
      { ...review, predecessor: null }), /Roth qualification blocked/)
    assert.equal(worker.launched(), false)
    assert.equal(attempts(root).length, 0)
  }
  const run = () => update(root, selected, call, deadline, (action, ...args) => {
    if (action === "advance") throw Error("ready for ordinary replay")
    return worker.transact(action, ...args)
  })
  for (const [exit, bytes] of [[1, Buffer.alloc(0)], [1, f.native], [1, Buffer.concat([f.native, f.context])],
    [1, f.stream], [0, f.final]]) {
    const previous = attempts(root)
    worker.set(exit, bytes)
    assert.throws(run, /Roth qualification blocked/)
    assert.equal(worker.launched(), true)
    const added = attempts(root).filter(path => !previous.includes(path))
    assert.equal(added.length, 1)
    verifyFailure(added[0], f, bytes === f.native ? "before_supplement" :
      !bytes.length || bytes === f.final ? "before_native" : "after_supplement")
    assert.deepEqual(load(root, selected), row)
    assert.equal(loadPending(root, row), null)
    assert.equal(fs.existsSync(join(root, "collection.json")), false)
    assert.equal(fs.existsSync(join(root, "published.json")), false)
    assert.deepEqual(fs.readdirSync(shared).sort(), [...files.keys()].sort())
  }
  const saved = attempts(root)
  const complete = saved.filter(path => fs.existsSync(join(path, "supplement.json")))
  assert.equal(complete.length, 2)
  assert.equal(saved.filter(path => fs.existsSync(join(path, "native.json"))).length, 3)
  const retry = fixture({ marker: 2 })
  worker.set(0, retry.stream)
  assert.throws(run, /ready for ordinary replay/)
  verifyBoth(attempts(root).find(path => !saved.includes(path)), retry)
  assert.equal(loadPending(root, row).result.digest, retry.result.digest)
  assert.deepEqual(load(root, selected), row)
  for (const path of complete) verifyBoth(path, f, true)

  // Force the large-archive protocol using the same synthetic archive.
  const streamed = { archive: { folder: shared, items: row.objects }, size: row.objects.length }
  const reply = worker.transact("collect", selected, streamed, new Map(), call(), false, 0,
    { root, session: f.session, predecessor: null })
  assert.equal(reply.result.digest, retry.result.digest)
})

test("attempt and failure records require flushing before they count as saved", async t => {
  const f = fixture()
  for (const stage of ["attempt", "failure"]) {
    const root = scratch(t)
    const error = Error("cannot flush file")
    const existing = Error("read failed")
    const sync = fs.fsyncSync
    let count = 0, launched = false
    try {
      t.mock.method(fs, "fsyncSync", fd => {
        if (fs.fstatSync(fd).isFile() && ++count === (stage === "attempt" ? 1 : 2)) throw error
        sync(fd)
      })
      syncBuiltinESMExports()
      await assert.rejects(attempt(() => { launched = true; throw existing }, spec(root, f), decode, limit),
        e => e === (stage === "attempt" ? error : existing))
      assert.equal(count, stage === "attempt" ? 1 : 2)
      assert.equal(launched, stage === "failure")
    } finally {
      t.mock.restoreAll()
      syncBuiltinESMExports()
    }
  }
})
