import assert from "node:assert/strict"
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, unlinkSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"
import { pathToFileURL } from "node:url"
import { command, exitCode, inspect } from "./funding.mjs"

const bytes = value => Buffer.from(JSON.stringify(value))
const open = Date.parse("2027-01-04T14:30:00Z")
const close = Date.parse("2026-12-31T21:00:00Z")
const owner = { cash: "54321.23", settled: true, clear: true, confirmed: open - 1800000,
  close: "2026-12-31", next: "2027-01-04", shared_sha256: "a".repeat(64), lineage: "b".repeat(64) }
const assets = ["AAA", "BIL"].map((symbol, i) => ({ id: "aaaaaaaa-cccc-4eee-8111-00000000000" + i, symbol }))
const mark = a => ({ asset_id: a.id, symbol: a.symbol, session: owner.close, raw_close: "98.123456789" })

// Parse the actual stdin wire. Reject missing, extra or repeated module names and any trailing bytes.
function decode(input, mode) {
  let offset = 0
  function take(length) {
    const start = offset
    offset += length
    assert.ok(length > 0 && offset <= input.length)
    return input.subarray(start, offset)
  }
  const number = n => take(n).readUIntBE(0, n)
  const header = JSON.parse(take(number(2)))
  function names(checkSource = false) {
    const list = []
    for (let n = number(4); n; n--) {
      const name = take(number(1)).toString()
      const data = take(number(4))
      if (checkSource) assert.ok(data.equals(readFileSync(new URL("../aegis_ira/" + name, import.meta.url))), name)
      list.push(name)
    }
    return list
  }
  const modules = names(true)
  const model = mode === "project" ? names() : JSON.parse(take(number(4)))
  assert.equal(offset, input.length)
  return { header, modules, model }
}

function fixture(time = owner.confirmed) {
  const request = { mode: "funding", expected: "000000123Test", boot: time - 7200000,
    provider: { key: "SampleTestKey", secret: "Private-Test-Only" }, support: "f".repeat(40),
    owner: { ...owner, confirmed: time } }
  const market = { close: owner.close, next: owner.next, deadline: Date.parse("2027-01-04T21:45:00Z"),
    shared_sha256: owner.shared_sha256, lineage: owner.lineage, target: .55 }
  const model = { ...market, assets: structuredClone(assets), receipt: "c".repeat(64), blocked: false,
    portfolio: "private-offline-model", target: "0.55", nav: "9000",
    marks: { stock: mark(assets[0]), BIL: mark(assets[1]), other: { ...mark(assets[0]),
      asset_id: "eeeeeeee-cccc-4eee-8111-000000000001", symbol: "OTHER" } } }
  const io = {
    request, model, time, row: { source: "independent", result: market }, stages: [], inputs: [],
    size: { funding: "illustrated", sleeve: true, equities: 1 },
    readout: { matched: true, missing: 6, window: time >= open ? "opening" : "preopen" },
    read: () => io.row, clock: () => io.time,
    objects: () => new Map([["fixture", Buffer.from("synthetic-shared-only")]]),
    transfer(mode, input, limit) {
      io.inputs.push(input)
      const { header, modules, model } = decode(input, mode)
      io.stages.push({ mode, header, modules, model, limit })
      io.after?.(mode)
      return io.override?.(mode) ?? bytes(mode === "project" ? io.model : mode === "size" ? io.size : io.readout)
    }
  }
  return io
}

function run(io, review = inspect) {
  try { return review(io.request, io) }
  finally {
    for (const input of io.inputs) assert.ok(input.every(b => b === 0))
  }
}

async function installedHost(t) {
  const root = realpathSync.native(mkdtempSync(join(tmpdir(), "held-funding-")))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const [reader, observer, held] = ["59", "515", "520"].map(id => join(root, "AegisMaxRoth" + id))
  for (const path of [reader, observer, held]) mkdirSync(path)
  const watch = join(root, "AegisMaxRoth55", "watch568")
  mkdirSync(watch, { recursive: true })
  for (const name of ["pipe.mjs", "guest.py"]) {
    writeFileSync(join(watch, name), readFileSync(new URL("../aegis_roth/" + name, import.meta.url)))
  }
  writeFileSync(join(held, "funding_entry.py"), readFileSync(new URL("./funding_entry.py", import.meta.url)))
  // Relocate ProgramData and expose the final transport call only on this synthetic copy.
  const host = readFileSync(new URL("./funding.mjs", import.meta.url), "utf8")
  const main = join(held, "funding.mjs")
  writeFileSync(main, host.replace(/^const program = .*$/m, () => "const program = " + JSON.stringify(held)) +
    "\nexport { transfer }\n")
  const pipe = new URL("../aegis_roth/pipe.mjs", import.meta.url)
  writeFileSync(join(reader, "pipe.mjs"), `export {check, encode, hash} from ${JSON.stringify(pipe.href)}
    export function execute(args, input, maximum, limit) { return {args, input, maximum, limit} }`)
  for (const [path, source] of [["store", "aegis_roth"], ["runner", "aegis_ira"],
    ["bells", "aegis_corona"]]) {
    const url = new URL("../" + source + "/" + path + ".mjs", import.meta.url)
    writeFileSync(join(reader, path + ".mjs"), "export * from " + JSON.stringify(url.href))
  }
  for (const [directory, names] of [[held, ["funding", "sizing"]], [reader, ["projection"]],
    [observer, ["observer", "session", "evidence"]]]) {
    for (const name of names) {
      writeFileSync(join(directory, name + ".py"), readFileSync(new URL("../aegis_ira/" + name + ".py", import.meta.url)))
    }
  }
  writeFileSync(join(observer, "sizing.py"), "unrelated old sizing")
  return { held, watch, host: await import(pathToFileURL(main).href) }
}

test("installed host sends 520 sizing, never the 515 observer's sizing or a fallback", async t => {
  const { held, host: { inspect: packaged } } = await installedHost(t)
  assert.deepEqual(run(fixture(), packaged), run(fixture()))
  unlinkSync(join(held, "sizing.py"))
  const io = fixture()
  assert.throws(() => run(io, packaged), { code: "ENOENT" })
  assert.deepEqual(io.stages.map(x => x.mode), ["project"])
})

test("installed 59 transport prefixes only Shared projection and stops before sizing on a missing reader", async t => {
  const { watch, host } = await installedHost(t)
  const path = join(watch, "watch568.bin")
  const bundle = Buffer.from("synthetic offline reader")
  writeFileSync(path, bundle)
  const io = fixture()
  const simulate = io.transfer
  io.transfer = (mode, input, limit) => {
    const sent = host.transfer(mode, input, limit)
    assert.equal(sent.limit, limit)
    assert.equal(sent.maximum, mode === "project" ? 524288 : 1024)
    assert.deepEqual(sent.args, command(mode))
    if (mode === "project") {
      const [size, reader, packet] = sent.input.data
      assert.equal(sent.input.data.length, 3)
      assert.deepEqual(size, Buffer.from([0, 0, 0, bundle.length]))
      assert.deepEqual(reader, bundle)
      assert.equal(packet, input)
      assert.ok(!packet.includes(io.request.provider.key) && !packet.includes(owner.cash))
      unlinkSync(path)
    } else assert.equal(sent.input, input)
    return simulate(mode, input, limit)
  }
  assert.deepEqual(run(io, host.inspect), run(fixture()))
  io.stages.length = 0
  assert.throws(() => run(io, host.inspect), { code: "ENOENT" })
  assert.equal(io.stages.length, 0)
  writeFileSync(path, bundle)
  const descriptor = { folder: "synthetic", item: { size: 27 } }
  const streamed = host.transfer("project", { data: [descriptor] }, 30000)
  assert.equal(streamed.input.data[2], descriptor)
  unlinkSync(join(watch, "guest.py"))
  assert.throws(() => host.command("project"), { code: "ENOENT" })
})

test("only the account guest has a network, with the original guest entry protections", () => {
  for (const mode of ["project", "size", "read"]) {
    const args = command(mode)
    assert.equal(args.includes("--net"), mode !== "read")
    assert.equal(args.at(-1), mode === "read" ? "session" : "project")
    const entry = args.at(-2)
    assert.match(entry, /sys\.flags\.isolated/)
    assert.match(entry, /sys\.addaudithook\(portable\._offline\)/)
    assert.equal(entry.includes("def install_reader("), mode === "project")
    assert.equal(entry.includes("    install_reader(sys.stdin.buffer)"), mode === "project")
    assert.equal(args[args.indexOf("/usr/bin/timeout") + 3], mode === "size" ? "18s" : "63s")
    assert.equal(entry.includes("from aegis_ira.funding import compare"), mode !== "project")
    assert.equal(args.join(" ").includes(owner.cash), false)
    assert.ok(args.join(" ").length < 30000)
  }
  for (const mode of ["opening", "session", "collect", "observe"]) assert.throws(() => command(mode))
})

test("a fresh one-use request keeps the three payloads separate and emits only the held summary", () => {
  const io = fixture()
  const { request, model } = io
  const output = run(io)
  assert.equal(JSON.stringify(output), '{"version":1,"held":true,"trading":false,"bound":false,' +
    '"matched":true,"missing":6,"window":"preopen","equities":1,"sleeve":true}')
  const { close, next, lineage, receipt, shared_sha256 } = model
  assert.deepEqual(io.stages, [
    { mode: "project", modules: ["projection.py"], header: { pins: { close, lineage, shared_sha256 } },
      model: ["fixture"], limit: 70000 },
    { mode: "size", modules: ["sizing.py"], header: { cash: owner.cash }, model, limit: 25000 },
    { mode: "read", modules: ["observer.py", "session.py", "evidence.py", "funding.py"],
      header: { expected: request.expected, provider: request.provider, owner: request.owner },
      model: { assets, close, next, lineage, receipt, shared_sha256, basis: "prior-close-v1",
        marks: assets.map(mark), deadline: io.time + 65000 }, limit: 70000 }
  ])
})

test("reject malformed local input, wrong boot or wrong generation before starting a guest", () => {
  for (const change of [{ mode: "opening" }, { expected: "bad" }, { boot: owner.confirmed + 1 },
    { support: "invalid" }, { provider: { key: "A", secret: "B" } }, { extra: true }]) {
    const io = fixture()
    Object.assign(io.request, change)
    assert.throws(() => run(io))
    assert.equal(io.stages.length, 0)
  }
  for (const change of [{ clear: false }, { settled: 1 }, { confirmed: owner.confirmed + 1 },
    { confirmed: owner.confirmed - 300000 }, { next: "2027-01-05" }, { close: "2026-12-30" },
    { shared_sha256: "e".repeat(64) }, { lineage: "0".repeat(64) }, { unrelated: 0 },
    ...[1, "0.00", "00.01", "-1.01", "1.2", "1.001", "1e2", "12345678901234567.00"].map(cash => ({ cash }))]) {
    const io = fixture()
    Object.assign(io.request.owner, change)
    assert.throws(() => run(io))
    assert.equal(io.stages.length, 0)
  }
  const io = fixture()
  io.row.source = "replay"
  assert.throws(() => run(io))
  assert.equal(io.stages.length, 0)
})

test("malformed or blocked sizing and inconsistent asset references cannot cause a broker read", () => {
  for (const fault of [io => { io.model.blocked = true }, io => { io.model.next = "2027-01-05" },
    io => { io.model.marks.stock.raw_close = "0.0" }, io => { io.model.marks.BIL.session = "2026-12-30" },
    io => { io.model.assets[0].id = assets[1].id }, io => { io.model.marks.other.symbol = "AAA" },
    io => { io.model.assets[0].quantity = 100 }, io => { io.model.marks.stock.secret = "junk" },
    io => { io.size.sleeve = false }, io => { io.size.equities = 0 }, io => { io.size.funding = "insufficient" },
    io => { io.size.cash = owner.cash }, io => { io.model.receipt = "0".repeat(64) }]) {
    const io = fixture()
    fault(io)
    assert.throws(() => run(io))
    assert.ok(io.stages.every(s => s.mode !== "read"))
  }
})

test("only accepted prior-close and qualifying opening intervals work, including holiday weekend", () => {
  for (const time of [close + 2700000, Date.parse("2027-01-01T12:00:00Z"), open - 1, open + 120000, open + 899999]) {
    const io = fixture(time)
    const before = time < open
    assert.equal(run(io).window, before ? "preopen" : "opening")
    assert.equal(io.stages.at(-1).model.deadline, Math.min(time + 65000, before ? open : open + 900000))
  }
  for (const time of [close + 2699999, open, open + 119999, open + 900000, open + 3600000]) {
    const io = fixture(time)
    assert.throws(() => run(io))
    assert.equal(io.stages.length, 0)
  }
  for (const [start, end] of [[open - 1, open + 120000], [open + 899999, open + 900000],
    [owner.confirmed, owner.confirmed + 65000]]) {
    const io = fixture(start)
    io.after = mode => { if (mode === "read") io.time = end }
    assert.throws(() => run(io))
  }
})

test("recheck selection and timing after every phase, wipe interrupted input and preserve conflicts", () => {
  for (const [i, phase] of ["project", "size", "read"].entries()) {
    for (const change of [io => { io.row.result.lineage = "9".repeat(64) }, io => { io.time-- },
      io => { io.time += 300000 }, () => { throw Error("closed") }]) {
      const io = fixture()
      io.after = mode => { if (mode === phase) change(io) }
      assert.throws(() => run(io), error => exitCode(error) === 64)
      assert.equal(io.stages.length, i + 1)
    }
  }
  const io = fixture()
  io.readout = { conflict: true }
  io.after = mode => { if (mode === "read") io.time += 300000 }
  assert.throws(() => run(io), error => exitCode(error) === 61)
})

test("only optional transfer bits are eligible, reject surplus, malformed or stale wire output", () => {
  for (const missing of [0, 2, 4, 6]) {
    const io = fixture()
    io.readout.missing = missing
    assert.equal(run(io).missing, missing)
  }
  for (const change of [{ missing: 1 }, { missing: 8 }, { missing: "6" }, { missing: 16 },
    { matched: 1 }, { matched: false }, { window: "opening" }, { cash: owner.cash }]) {
    const io = fixture()
    Object.assign(io.readout, change)
    assert.throws(() => run(io))
  }
  for (const body of [Buffer.alloc(1025), Buffer.from('{"matched":false,"matched":true,"missing":0,"window":"preopen"}'),
    Buffer.from("bad"), Buffer.alloc(0)]) {
    const io = fixture()
    io.override = mode => mode === "read" ? body : null
    assert.throws(() => run(io))
  }
})
