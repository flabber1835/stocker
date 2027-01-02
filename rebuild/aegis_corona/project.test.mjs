import assert from "node:assert/strict"
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmdirSync,
  unlinkSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { pathToFileURL } from "node:url"
import test from "node:test"
import { command, hash, readerCommand } from "../aegis_roth/pipe.mjs"
import { pins, seedMarket } from "../aegis_roth/store.mjs"
import { observation } from "../aegis_roth/service.mjs"
import { launch, run } from "./project.mjs"

const close = "2026-12-30"
const now = Date.parse(close + "T22:00:00Z")
const boot = now - 900000
const deadline = Date.parse("2026-12-31T21:45:00Z")
const bytes = value => Buffer.from(JSON.stringify(value))
const denied = () => assert.fail("unexpected replay")

function fixture(t) {
  const root = realpathSync.native(mkdtempSync(join(tmpdir(), "synthetic-corona-")))
  const shared = join(root, "shared")
  mkdirSync(shared)
  t.after(() => {
    for (const dir of [shared, root]) {
      for (const name of readdirSync(dir)) unlinkSync(join(dir, name))
      rmdirSync(dir)
    }
  })
  const marker = Buffer.from("synthetic-shared-data")
  const digest = hash(marker)
  const result = { close, lineage: "a".repeat(64), shared_sha256: digest, books: 63, voters: 60,
    target: 1, status: "verified", recovery_hold: true, trading_enabled: false, deadline, next: "2026-12-31" }
  const files = new Map([
    ["aegis-archive.role", Buffer.from("aegis-archive/1 shared\n")],
    [digest + ".aegis", marker],
    [digest + ".verified.json", bytes(result)],
    [close + ".sha256", Buffer.from("b".repeat(64) + "\n")]
  ])
  const seed = pins(result)
  const row = seedMarket(root, seed, () => ({ result, files }))
  const status = observation(row, boot, now)
  const published = { ...seed, held: true, trading: false, source: row.source }
  const save = (name, value) => writeFileSync(join(root, name + ".json"), bytes(value))
  save("status", status)
  save("published", published)
  const days = [8, 9, 10, 11, 14, 15, 16, 17, 18, 21, 22, 23, 24, 28, 29, 30].map(d => ({
    date: "2026-12-" + String(d).padStart(2, "0"), affected: 1, first: 2, scores: [-2500, ...Array(59).fill(100)]
  }))
  const slots = Array.from({ length: 20 }, () => ({ symbol: null, action: "-", cooldown: 0 }))
  slots[0] = { symbol: "AAA", action: "HOLD", cooldown: 0 }
  const model = { ...seed, target: 1, days, slots, deadline }
  return { root, seed, row, status, published, model, save, path: join(root, "portrait.json"),
    project: (transfer, clock = () => now) => run(root, seed, boot, transfer, clock) }
}

test("the fixed offline project receives only the reviewed projection and sealed Shared files", t => {
  const args = launch()
  assert.deepEqual(args.slice(0, -2), command("restore").slice(0, -2))
  assert.equal(args[1], "AegisRoth54")
  assert.equal(args.at(-1), "project")
  for (const value of ["--net", "--reuid=1002", "--regid=1003", "--clear-groups", "--no-new-privs",
    "--bounding-set=-all", "960s", "-IB"])
    assert.ok(args.includes(value))
  assert.ok(JSON.stringify(args).length < 30000)
  const script = args.at(-2)
  assert.equal(script.split("    install_reader(sys.stdin.buffer)").length, 2)
  assert.match(script, /install_reader\(sys\.stdin\.buffer\)\n    from aegis_backup import portable, recovery/)
  assert.match(script, /def install_reader\(/)
  assert.throws(() => readerCommand(args))
  const { seed, model, project, status, published, path, save } = fixture(t)
  let sent
  project(input => {
    sent = input
    const end = input.readUInt16BE() + 2
    assert.deepEqual(JSON.parse(input.subarray(2, end)), { pins: seed })
    assert.equal(input.readUInt32BE(end), 1)
    for (const value of ["projection.py", "def boundary(", "def project(", "synthetic-shared-data"])
      assert.ok(input.includes(value))
    for (const value of ["observer.py", "sizing.py", status.nonce, "market.bin"]) assert.ok(!input.includes(value))
    return Buffer.from(JSON.stringify(model).replace('"target":1,', '"target":1.0,'))
  })
  assert.ok(sent.every(b => !b))
  const portrait = { version: 1, boot, ...model }
  assert.deepEqual(JSON.parse(readFileSync(path)), portrait)
  save("status", { ...status, nonce: "1".repeat(32) })
  project(denied)
  save("published", { ...published, held: false })
  assert.throws(() => project(denied), /qualification blocked/)
})

test("projector requires one Watch prefix before either a buffered or a streamed archive", async t => {
  const base = mkdtempSync(join(tmpdir(), "synthetic-projector-"))
  const modules = {
    aegis_corona: ["project.mjs", "portrait.mjs"],
    aegis_ira: ["entry.py"],
    aegis_roth: ["pipe.mjs", "store.mjs", "guest.py"]
  }
  t.after(() => {
    for (const dir of readdirSync(base)) {
      const folder = join(base, dir)
      for (const leaf of readdirSync(folder)) unlinkSync(join(folder, leaf))
      rmdirSync(folder)
    }
    rmdirSync(base)
  })
  for (const [dir, files] of Object.entries(modules)) {
    mkdirSync(join(base, dir))
    for (const name of files) copyFileSync(new URL("../" + dir + "/" + name, import.meta.url), join(base, dir, name))
  }
  const { replay } = await import(pathToFileURL(join(base, "aegis_corona", "project.mjs")))
  const bundle = join(base, "aegis_roth", "watch568.bin")
  const payload = Buffer.from("sealed projection")
  const descriptor = { folder: base, item: { size: 18 } }
  const sent = []
  const send = (...args) => sent.push(args)
  assert.throws(() => replay(payload, send))
  for (const length of [0, 1048577]) {
    writeFileSync(bundle, Buffer.alloc(length))
    assert.throws(() => replay(payload, send))
  }
  assert.equal(sent.length, 0)
  const reader = Buffer.from("synthetic Watch")
  writeFileSync(bundle, reader)
  for (const input of [payload, { data: [payload, descriptor] }]) {
    replay(input, send)
    assert.equal(sent.length, 1)
    const [args, frame, maximum, timeout] = sent.pop()
    assert.deepEqual(args, launch())
    assert.equal(maximum, 65536)
    assert.equal(timeout, 1_000_000)
    assert.deepEqual(frame.data, [Buffer.from([0, 0, 0, reader.length]), reader, ...(input.data ?? [input])])
    assert.equal(frame.data[2], payload)
    if (input.data) assert.equal(frame.data[3], descriptor)
  }
})

test("bind public names to the verified day, asset and ticker without publishing IDs", t => {
  const id = "10c78a26-902c-4040-9843-714784ae8ad4"
  for (const fault of ["ok", "date", "hash", "ticker", "unsafe", "wrong-frame"]) {
    const { model, project, path, seed, save } = fixture(t)
    const frame = (fault === "wrong-frame" ? "c" : "b").repeat(64)
    const names = { [id]: [fault === "ticker" ? "OTHER" : "AAA", fault === "unsafe" ? "<script>" : "Public & Co."] }
    save(frame + ".labels", names)
    save("collection", { ...seed, version: 1, captured: fault === "date" ? "2025-12-30" : close,
      labels: { frame, sha: fault === "hash" ? "a".repeat(64) : hash(bytes(names)) } })
    const slot = model.slots.find(item => item.symbol)
    slot.label_id = id
    project(() => bytes(model))
    const raw = readFileSync(path, "utf8")
    assert.ok(!raw.includes(id) && !raw.includes("label_id"))
    assert.equal(JSON.parse(raw).slots.find(x => x.symbol).company, fault === "ok" ? "Public & Co." : undefined)
  }
})

test("changed boot or invalid cache requires fresh evidence before atomic replacement", t => {
  const { project, model, path, save } = fixture(t)
  for (const fault of [{ boot: boot - 1 }, { days: [] }, { deadline: deadline + 1 }]) {
    const old = { version: 1, boot, ...model, ...fault }
    save("portrait", old)
    assert.throws(() => project(() => { throw Error("interrupted") }), /interrupted/)
    assert.deepEqual(JSON.parse(readFileSync(path)), old)
    project(() => bytes(model))
    assert.deepEqual(JSON.parse(readFileSync(path)), { version: 1, boot, ...model })
  }
})

test("recheck the exact publication, hold and observation clock across a slow replay", t => {
  const { status, published, project, save, path, model } = fixture(t)
  const evidence = { status, published }
  for (const [name, change] of [
    ["status", { bound: true }], ["status", { trading: true }], ["status", { books: 61 }],
    ["status", { boot: boot + 1 }], ["status", { due: "2026-12-31" }], ["status", { observed: now + 1 }],
    ["published", { source: "independent" }], ["published", { lineage: "b".repeat(64) }],
    ["published", { shared_sha256: "3".repeat(64) }]
  ]) {
    assert.throws(() => project(() => {
      save(name, { ...evidence[name], ...change })
      return bytes(model)
    }), /qualification blocked/)
    assert.throws(() => project(denied), /qualification blocked/)
    save(name, evidence[name])
  }
  let time = now
  assert.throws(() => project(() => {
    time += 150000
    return bytes(model)
  }, () => time))
  assert.equal(existsSync(path), false)
})

test("a changed sealed selection invalidates the result even with identical high-level metadata", t => {
  const { row, root, path, project, save, model } = fixture(t)
  assert.throws(() => project(() => {
    row.objects.reverse()
    save("current", row)
    save(model.shared_sha256 + ".selection", row)
    writeFileSync(join(root, model.shared_sha256 + ".seal"), hash(bytes(row)))
    return bytes(model)
  }), /qualification blocked/)
  assert.equal(existsSync(path), false)
})

test("never persist incomplete, private, malformed or mismatched output", t => {
  const { model, project, path } = fixture(t)
  for (const change of [{ boot }, { account: {} }, { deadline: deadline + 1 }, { target: .5 },
    { lineage: "4".repeat(64) }, { days: model.days.slice(1) }, { slots: [] }])
    assert.throws(() => project(() => bytes({ ...model, ...change })))
  for (const raw of [Buffer.alloc(65537), Buffer.from('{"target":0,' + JSON.stringify(model).slice(1))])
    assert.throws(() => project(() => raw))
  assert.equal(existsSync(path), false)
})
