import assert from "node:assert/strict"
import childProcess from "node:child_process"
import { existsSync, linkSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync,
  rmdirSync, unlinkSync, writeFileSync } from "node:fs"
import { syncBuiltinESMExports } from "node:module"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { fileURLToPath } from "node:url"
import { command, decode, encode, hash, object, transact } from "./pipe.mjs"
import { observation } from "./service.mjs"
import { load, loadPending, nextPublication, pins, readObjects, restore, scrub, seedMarket, update, validate } from "./store.mjs"

const forbidden = () => assert.fail("unexpected provider or guest request")
const original = "2026-12-28"
const due = "2026-12-29"
const deadline = Date.parse(due + "T21:45:00Z")

function sample() {
  const files = new Map([["context.json", Buffer.from("market")], ["day.json", Buffer.from("native")],
    ["observation.gz", Buffer.from([0, 255, 1, 10])]])
  const frame = { files, result: { digest: hash(Buffer.concat([...files.values()])) } }
  const role = ["aegis-archive.role", Buffer.from("aegis-archive/1 shared\n")]
  const priorPin = [original + ".sha256", Buffer.from("a".repeat(64) + "\n")]
  function generation(close, next, lineage, extra = []) {
    const manifest = Buffer.from("synthetic manifest " + close)
    const result = { status: "verified", close, next, lineage: lineage.repeat(64), shared_sha256: hash(manifest),
      recovery_hold: true, trading_enabled: false, books: 63, voters: 60, target: 0.25,
      deadline: Date.parse(next + "T21:45:00Z") }
    return { result, files: new Map([role, priorPin, [result.shared_sha256 + ".aegis", manifest],
      [result.shared_sha256 + ".verified.json", Buffer.from(JSON.stringify(result))], ...extra]) }
  }
  const first = generation(original, due, "b")
  const pin = [due + ".sha256", Buffer.from(frame.result.digest + "\n")]
  const second = generation(due, "2026-12-30", "c", [pin])
  const nextFiles = new Map(files).set("day.json", Buffer.from("next native"))
  const nextFrame = { files: nextFiles, result: { digest: hash(Buffer.concat([...nextFiles.values()])) } }
  const third = generation("2026-12-30", "2026-12-31", "d", [pin,
    ["2026-12-30.sha256", Buffer.from(nextFrame.result.digest + "\n")]])
  return { first, second, third, frame, nextFrame, seed: pins(first.result) }
}

function fixture(t) {
  const root = realpathSync.native(mkdtempSync(join(tmpdir(), "roth-store-")))
  const shared = join(root, "shared")
  mkdirSync(shared)
  t.after(() => {
    for (const dir of [shared, root]) {
      for (const name of readdirSync(dir)) unlinkSync(join(dir, name))
      rmdirSync(dir)
    }
  })
  const data = sample()
  const row = seedMarket(root, data.seed, (action, selected) => {
    assert.equal(action, "seed")
    assert.deepEqual(selected, data.seed)
    return data.first
  })
  return { ...data, row, root, shared, pending: join(root, data.seed.shared_sha256 + ".pending") }
}

test("advance reconstructs exactly one new market day from a four-object reply", t => {
  const { root, shared, seed, frame, row, second } = fixture(t)
  const files = new Map([...second.files].filter(([name]) => name.startsWith(second.result.shared_sha256) ||
    name === due + ".sha256"))
  files.set(frame.result.digest + ".aegis", Buffer.concat([...frame.files.values()]))
  const invoke = subset => update(root, seed, () => ({}), deadline, action =>
    action === "collect" ? frame : { result: second.result, files: subset, delta: true })
  const incomplete = new Map(files)
  incomplete.delete(frame.result.digest + ".aegis")
  assert.throws(() => invoke(incomplete))
  assert.throws(() => invoke(new Map(files).set("aegis-archive.role", Buffer.from("wrong"))))
  assert.deepEqual(load(root, seed), row)
  const after = invoke(files)
  const committed = readObjects(shared, after)
  assert.equal(after.objects.length, row.objects.length + 2)
  assert.ok(!committed.has(seed.shared_sha256 + ".aegis"))
  for (const [name, bytes] of files) assert.deepEqual(committed.get(name), bytes)
  assert.deepEqual(readObjects(shared, row).get(original + ".sha256"), committed.get(original + ".sha256"))
})

test("a paged seed requires stable inventory and complete staged replay", t => {
  const root = realpathSync.native(mkdtempSync(join(tmpdir(), "roth-sliced-")))
  const folder = join(root, "shared")
  mkdirSync(folder)
  t.after(() => {
    for (const dir of [folder, root]) {
      for (const name of readdirSync(dir)) unlinkSync(join(dir, name))
      rmdirSync(dir)
    }
  })
  const { seed, first } = sample()
  const names = [...first.files.keys()].sort()
  const fingerprint = hash(Buffer.from(names.join("\n")))
  const receipt = Object.fromEntries(Object.keys(first.result).sort().map(k => [k, first.result[k]]))
  assert.notEqual(JSON.stringify(receipt), JSON.stringify(first.result))
  const run = (different, replay) => seedMarket(root, seed, (action, selected, files, frame, key, probe, offset = 0) => {
    assert.deepEqual(selected, seed)
    if (action === "restore") {
      assert.deepEqual(files, first.files)
      if (!replay) throw Error("replay mismatch")
      return { result: replay }
    }
    assert.equal(action, "seed")
    const page = { count: names.length, offset, fingerprint: different && offset ? "0".repeat(64) : fingerprint }
    return { result: { ...receipt, page },
      files: new Map(names.slice(offset, offset + 2).map(name => [name, first.files.get(name)])) }
  })
  assert.throws(() => run(true, first.result))
  assert.throws(() => run(false, false), /replay mismatch/)
  const { voters, ...missing } = first.result
  for (const result of [missing, { ...first.result, other: true }, { ...first.result, voters: String(voters) },
    { ...first.result, trading_enabled: true }, { ...first.result, target: 0.5 }]) {
    assert.throws(() => run(false, result), /Roth qualification blocked/)
  }
  assert.ok(!existsSync(join(root, "current.json")))
  const row = run(false, first.result)
  assert.deepEqual(row, load(root, seed))
  assert.deepEqual(run(false, first.result), row)
  assert.throws(() => run(false, missing), /Roth qualification blocked/)
})

test("heartbeat metadata, reboot and periodic scrubs fail closed on a same-size mutation", t => {
  const { root, shared, row } = fixture(t)
  const evidence = join(root, "verified-observation.json")
  scrub(shared, row, 101, 200)
  const original = readFileSync(evidence)
  scrub(shared, row, 101, 300)
  assert.deepEqual(readFileSync(evidence), original)
  scrub(shared, row, 101, 600200)
  assert.equal(JSON.parse(readFileSync(evidence)).checked, 600200)
  scrub(shared, row, 600201, 600202)
  assert.equal(JSON.parse(readFileSync(evidence)).boot, 600201)
  const file = join(shared, row.objects[0].name)
  const data = readFileSync(file)
  data[0] ^= 1
  writeFileSync(file, data)
  assert.throws(() => scrub(shared, row, 600201, 600204))
  assert.throws(() => scrub(shared, row))
})

test("seed verification, same-day idempotence, and detached restore require the exact result", t => {
  const { root, shared, row, seed, first } = fixture(t)
  const verify = (action, selected, objects) => {
    assert.equal(action, "restore")
    assert.deepEqual(selected, seed)
    assert.deepEqual(objects, first.files)
    return { result: first.result }
  }
  assert.deepEqual(seedMarket(root, seed, verify), row)
  assert.deepEqual(update(root, seed, forbidden, deadline - 1, forbidden), row)
  restore(shared, row, verify)
  assert.throws(() => restore(shared, row, () => ({ result: { ...first.result, target: 0.5 } })))
  assert.throws(() => load(root, { ...seed, lineage: "e".repeat(64) }))
})

test("a replay failure preserves the exact capture and retries without provider access", t => {
  const { root, shared, seed, pending, first, second, frame, row } = fixture(t)
  const calls = []
  const provider = { key: "synthetic-key", secret: "synthetic-secret" }
  function exchange(action, selected, objects, day, access, probe, offset, review) {
    calls.push(action)
    assert.deepEqual(selected, seed)
    assert.deepEqual(objects, first.files)
    if (action === "collect") {
      assert.equal(day.size, 0)
      assert.equal(access, provider)
      assert.deepEqual([probe, offset, review], [false, 0, { root, session: due, predecessor: null }])
      return frame
    }
    assert.equal(action, "advance")
    assert.equal(review, undefined)
    assert.equal(access, undefined)
    assert.deepEqual(day, frame.files)
    if (calls.length === 2) throw Error("replay interrupted")
    return second
  }
  assert.throws(() => update(root, seed, () => provider, deadline, exchange), /replay interrupted/)
  assert.deepEqual(load(root, seed), row)
  assert.equal(readFileSync(pending).includes(provider.secret), false)
  // An interrupted publication may also have left a matching date pin behind.
  writeFileSync(join(shared, due + ".sha256"), second.files.get(due + ".sha256"))
  const current = update(root, seed, forbidden, deadline + 5000, exchange)
  assert.deepEqual(calls, ["collect", "advance", "advance"])
  assert.equal(current.source, "independent")
  assert.deepEqual(load(root, seed).result, second.result)
  assert.deepEqual(readObjects(shared, current), second.files)
  assert.deepEqual(readObjects(shared, row), first.files)
  assert.equal(existsSync(pending), false)
  assert.deepEqual(update(root, seed, forbidden, deadline + 6000, forbidden), current)
})

test("a damaged pending record cannot trigger recapture or advance", t => {
  const { root, seed, frame, pending, row } = fixture(t)
  const saved = encode({ ...frame.result, selected: seed, next: due }, frame.files)
  for (const bad of [saved.subarray(0, -1), Buffer.concat([saved, Buffer.from([0])]),
    encode({ ...frame.result, selected: { ...seed, lineage: "0".repeat(64) }, next: due }, frame.files),
    encode({ ...frame.result, selected: seed, next: original }, frame.files)]) {
    writeFileSync(pending, bad)
    assert.throws(() => update(root, seed, forbidden, deadline, forbidden), /Roth qualification blocked/)
    assert.deepEqual(readFileSync(pending), bad)
    assert.deepEqual(load(root, seed), row)
  }
})

function dated(frame, generation, predecessor) {
  const { close, next, deadline } = generation.result
  return { files: frame.files, result: { ...frame.result, captured: close, after: next, deadline,
    warnings: {issuer: "current", near: 2, unresolved: 3, conflicts: 0},
    ...(predecessor ? {predecessor: predecessor.result.digest} : {}) } }
}

test("the last slot preserves today before retrying a blocked prior replay, then catches up offline", t => {
  const { root, seed, row, frame, nextFrame, second, third, pending } = fixture(t)
  const reported = () => JSON.parse(readFileSync(join(root, "collection.json")))
  const late = Date.parse("2026-12-31T04:20:00Z")
  const calls = []
  const blocked = (action, selected, files, previous, _access, _probe, _offset, review) => {
    calls.push(action)
    assert.deepEqual(selected, seed)
    if (action === "collect" && !previous.size) return dated(frame, second)
    assert.deepEqual(previous, frame.files)
    if (action === "collect") {
      assert.deepEqual(review, { root, session: third.result.close, predecessor: frame.result.digest })
      return dated(nextFrame, third, frame)
    }
    throw Error("blocked replay")
  }
  assert.throws(() => update(root, seed, () => ({}), deadline, blocked), /blocked replay/)
  assert.equal(reported().captured, due)
  const saved = readFileSync(pending)
  assert.throws(() => update(root, seed, () => ({}), late, blocked), /blocked replay/)
  assert.deepEqual(calls, ["collect", "advance", "collect", "advance"])
  assert.deepEqual(load(root, seed), row)
  assert.deepEqual(readFileSync(pending), saved)
  assert.equal(reported().captured, third.result.close)
  assert.equal(reported().close, original)
  const offline = action => { throw Error(action) }
  assert.throws(() => update(root, seed, () => ({}), third.result.deadline, offline), /advance/)
  assert.equal(reported().captured, third.result.close)
  assert.equal(reported().incomplete, true)
  const advanced = []
  const ready = (action, selected, files, day) => {
    assert.equal(action, "advance")
    advanced.push(selected.close)
    assert.deepEqual(day, selected.close === original ? frame.files : nextFrame.files)
    return selected.close === original ? second : third
  }
  const current = update(root, seed, forbidden, late, ready)
  assert.deepEqual(advanced, [original, due])
  assert.deepEqual(current.result, third.result)
  assert.deepEqual(pins(reported()), pins(third.result))
  assert.equal(loadPending(root, current), null)
  assert.ok(!readdirSync(root).some(name => /\.(pending|ahead)$/.test(name)))
})

test("a pre-upgrade pending capture also continues to today's due close in the same invocation", t => {
  const { root, seed, pending, frame, nextFrame, second, third } = fixture(t)
  writeFileSync(pending, encode({ ...frame.result, selected: seed, next: due }, frame.files))
  const calls = []
  const current = update(root, seed, () => ({}), second.result.deadline, (action, selected) => {
    calls.push(action)
    if (action === "collect") return dated(nextFrame, third)
    return selected.close === original ? second : third
  })
  assert.deepEqual(calls, ["advance", "collect", "advance"])
  assert.deepEqual(current.result, third.result)
})

test("a failed same-day source still allows the earlier verified day to reach NAS publication", t => {
  const { root, seed, frame, second, pending } = fixture(t)
  const first = dated(frame, second)
  writeFileSync(pending, encode({ ...first.result, selected: seed, next: due }, first.files))
  const current = update(root, seed, () => ({}), second.result.deadline, (action) => {
    if (action === "collect") throw Error("temporary outage")
    return second
  })
  assert.deepEqual(current.result, second.result)
  assert.equal(existsSync(pending), false)
  assert.equal(loadPending(root, current), null)
})

test("queued capture is bound to the actual prior native digest", t => {
  const { root, seed, frame, nextFrame, second, third, pending } = fixture(t)
  const first = dated(frame, second)
  writeFileSync(pending, encode({ ...first.result, selected: seed, next: due }, first.files))
  const name = hash(Buffer.from(frame.result.digest + "\n")) + ".ahead"
  const different = dated(nextFrame, third, nextFrame)
  writeFileSync(join(root, name), encode({ ...different.result, next: third.result.close }, nextFrame.files))
  const current = update(root, seed, forbidden, second.result.deadline, action => {
    assert.equal(action, "advance")
    return second
  })
  assert.throws(() => loadPending(root, current))
  assert.throws(() => update(root, seed, forbidden, second.result.deadline, forbidden))
})

test("display labels stay outside pending and immutable archives and follow the committed day", t => {
  const { root, seed, frame, second } = fixture(t)
  const names = Buffer.from(JSON.stringify({ sample: ["ABC", "Example"] }))
  const day = dated(frame, second)
  day.files = new Map(day.files).set("labels.json", names)
  const current = update(root, seed, () => ({}), deadline, (action, selected, shared, files) => {
    if (action === "collect") return day
    assert.deepEqual(files, frame.files)
    return second
  })
  const report = JSON.parse(readFileSync(join(root, "collection.json")))
  assert.deepEqual(pins(report), pins(current.result))
  assert.deepEqual(report.labels, {frame: frame.result.digest, sha: hash(names)})
  assert.deepEqual(report.warnings, day.result.warnings)
  assert.deepEqual(readFileSync(join(root, frame.result.digest + ".labels.json")), names)
  assert.ok(current.objects.every(x => !x.name.includes("label")))
})

test("seed identity survives later generations and a matching NAS receipt, including legacy metadata", t => {
  const { root, seed, frame, nextFrame, first, second, third } = fixture(t)
  for (const [prior, day, next] of [[first, frame, second], [second, nextFrame, third]]) {
    update(root, seed, () => ({}), prior.result.deadline, action => action === "collect" ? day : next)
  }
  writeFileSync(join(root, "published.json"), JSON.stringify({ ...pins(third.result), held: true, trading: false }))
  const bad = { ...seed, lineage: "d".repeat(64) }
  assert.throws(() => load(root, bad))
  assert.throws(() => load(root, {...seed, shared_sha256: "f".repeat(64)}))
  const origin = join(root, third.result.shared_sha256 + ".origin")
  writeFileSync(origin, "a".repeat(64))
  assert.throws(() => load(root, seed))
  unlinkSync(origin)
  unlinkSync(join(root, second.result.shared_sha256 + ".origin"))
  assert.throws(() => load(root, bad))
  assert.deepEqual(load(root, seed).result, third.result)
  assert.equal(nextPublication(root, seed, load(root, seed), false), null)
})

test("a NAS outage across two closes retains both selections and resumes from the last restore", t => {
  const { root, shared, seed, first, second, third, frame, nextFrame } = fixture(t)
  const next = (repeat = false) => nextPublication(root, seed, load(root, seed), repeat)
  const acknowledge = result => writeFileSync(join(root, "published.json"),
    JSON.stringify({ ...pins(result), held: true, trading: false }))
  assert.deepEqual(next(true).result, first.result)
  acknowledge(seed)
  for (const [prior, day, candidate] of [[first, frame, second], [second, nextFrame, third]]) {
    update(root, seed, () => ({}), prior.result.deadline, action => action === "collect" ? day : candidate)
    assert.deepEqual(load(root, seed).result, candidate.result)
    assert.deepEqual(next().result, second.result)
  }
  const recover = expected => restore(shared, next(), (action, selected, files) => {
    assert.equal(action, "restore")
    assert.deepEqual(selected, pins(expected.result))
    assert.deepEqual(files, expected.files)
    return { result: expected.result }
  })
  assert.throws(() => recover(third))
  recover(second)
  acknowledge(second.result)
  assert.throws(() => restore(shared, next(), () => { throw Error("interrupted") }), /interrupted/)
  recover(third)
  acknowledge(third.result)
  assert.equal(next(), null)
  assert.deepEqual(next(true).result, third.result)
})

test("orphan metadata cannot authorize a publication, missing links and unrelated receipts block it", t => {
  const { root, seed, first, second, third, frame, nextFrame } = fixture(t)
  const next = () => nextPublication(root, seed, load(root, seed), false)
  const select = result => join(root, result.shared_sha256 + ".selection.json")
  const advance = (prior, day, candidate) =>
    update(root, seed, () => ({}), prior.result.deadline, action => action === "collect" ? day : candidate)
  advance(first, frame, second)
  advance(second, nextFrame, third)
  const receipt = join(root, "published.json")
  const current = join(root, "current.json")
  const mark = result => writeFileSync(receipt, JSON.stringify({ ...pins(result), held: true, trading: false }))
  mark(seed)
  writeFileSync(current, readFileSync(select(first.result)))
  assert.equal(next(), null)
  writeFileSync(current, readFileSync(select(third.result)))
  mark({ ...second.result, lineage: "9".repeat(64) })
  assert.throws(next)
  mark(seed)
  const path = select(second.result)
  const body = readFileSync(path)
  writeFileSync(path, JSON.stringify({ ...JSON.parse(body), previous: null }))
  assert.throws(next)
  writeFileSync(path, body)
  unlinkSync(path)
  assert.throws(next, /ENOENT/)
})

test("neither altered history nor a mismatched capture can replace the prior generation", t => {
  const { root, seed, frame, row, second } = fixture(t)
  const changed = name => ({ result: second.result, files: new Map(second.files).set(name, Buffer.from("changed")) })
  for (const bad of [changed(original + ".sha256"), changed(due + ".sha256"),
    { ...second, result: { ...second.result, close: original } }]) {
    assert.throws(() => update(root, seed, () => ({}), deadline, action => action === "collect" ? frame : bad))
    assert.deepEqual(load(root, seed), row)
  }
})

test("a missing, altered or multiply linked archive object blocks recovery and acquisition", t => {
  const { root, shared, row, seed } = fixture(t)
  const path = join(shared, seed.shared_sha256 + ".aegis")
  const data = readFileSync(path)
  const blocked = () => {
    assert.throws(() => restore(shared, row, forbidden), /Roth qualification blocked|ENOENT/)
    assert.throws(() => update(root, seed, forbidden, deadline, forbidden), /Roth qualification blocked|ENOENT/)
  }
  writeFileSync(path, Buffer.alloc(data.length))
  blocked()
  unlinkSync(path)
  blocked()
  writeFileSync(path, data)
  linkSync(path, join(root, "duplicate"))
  blocked()
})

test("metadata seal binds otherwise plausible timing and exposure changes", t => {
  const { root, row, seed } = fixture(t)
  for (const change of [{ target: 0.5 }, { deadline: deadline + 1000 }]) {
    const altered = { ...row, result: { ...row.result, ...change } }
    validate(altered, seed)
    writeFileSync(join(root, "current.json"), JSON.stringify(altered))
    assert.throws(() => load(root, seed))
  }
  writeFileSync(join(root, "current.json"), JSON.stringify(row))
  writeFileSync(join(root, seed.shared_sha256 + ".seal"), "0".repeat(64))
  assert.throws(() => load(root, seed))
})

test("receipt shape, hold, calendar, object identity and source remain mandatory", t => {
  const { row, seed } = fixture(t)
  validate({ ...row, result: { ...row.result, books: 64 } }, seed)
  for (const field of [{ recovery_hold: false }, { trading_enabled: true }, { voters: 59 }, { target: 1.1 },
    { books: 100 }, { close: "2026-02-30" }, { next: original }, { deadline: deadline + 86400000 },
    { account: "unexpected" }]) {
    assert.throws(() => validate({ ...row, result: { ...row.result, ...field } }, seed))
  }
  assert.throws(() => validate({ ...row, source: "independent" }, seed))
  for (const objects of [row.objects.slice(1), [...row.objects, row.objects[0]],
    row.objects.map(x => x.name.endsWith(".aegis") ? { ...x, sha: "3".repeat(64) } : x)]) {
    assert.throws(() => validate({ ...row, objects }, seed))
  }
})

test("the exact deadline marks a held observation overdue independent of boot time", () => {
  const { first } = sample()
  const row = { result: first.result, source: "seed" }
  const current = observation(row, deadline - 1000, deadline - 1)
  const overdue = observation(row, deadline, deadline)
  assert.equal(current.due, original)
  assert.equal(overdue.close, original)
  assert.equal(overdue.due, due)
  assert.notEqual(overdue.nonce, current.nonce)
  assert.deepEqual([overdue.held, overdue.bound, overdue.trading], [true, false, false])
  for (const boot of [0, NaN, deadline + 1]) assert.throws(() => observation(row, boot, deadline))
})

// Independent encoder of the guest reply, which uses four bytes for the JSON length.
function reply(result, entries) {
  const length = n => {
    const bytes = Buffer.alloc(4)
    bytes.writeUInt32BE(n)
    return bytes
  }
  const text = Buffer.from(JSON.stringify(result))
  const pieces = [length(text.length), text, length(entries.length)]
  for (const [name, bytes] of entries) pieces.push(Buffer.from([name.length]), Buffer.from(name), length(bytes.length), bytes)
  return Buffer.concat(pieces)
}

test("the pipe enforces request and reply boundaries, unique filenames and separate file roles", () => {
  const { seed, frame, first } = sample()
  const encoded = encode({ pins: seed }, new Map(), first.files, new Map())
  assert.equal(encoded.readUInt16BE(), Buffer.byteLength(JSON.stringify({ pins: seed })))
  const good = reply(frame.result, [...frame.files])
  assert.deepEqual(decode(good, "collect"), frame)
  assert.deepEqual(decode(reply(first.result, [...first.files]), "seed"), first)
  assert.throws(() => decode(reply(first.result, [...first.files]), "restore"))
  assert.throws(() => decode(good.subarray(0, -1), "collect"))
  assert.throws(() => decode(Buffer.concat([good, Buffer.from([1])]), "collect"))
  assert.throws(() => decode(reply(frame.result, [...frame.files, ...frame.files]), "collect"))
  assert.throws(() => decode(reply(frame.result, [...frame.files].slice(1)), "collect"))
  for (const name of ["../day.json", "..\\day.json", "/day.json", "C:day.json", "a\0b"]) {
    assert.equal(object(name), false)
    assert.throws(() => encode({}, new Map([[name, Buffer.from("x")]])))
    assert.throws(() => decode(reply({}, [[name, Buffer.from("x")]]), "advance"))
  }
})

test("only collection accepts private input, and the command keeps it out of arguments and environment", () => {
  const { seed } = sample()
  const probe = { result: { status: "observed", close: seed.close }, files: new Map() }
  const secret = "synthetic-credential"
  const access = { key: "synthetic-id", secret }
  const originalSpawn = childProcess.spawnSync
  const buffers = []
  try {
    childProcess.spawnSync = (program, args, options) => {
      assert.equal(program, "C:\\Windows\\System32\\wsl.exe")
      assert.deepEqual(args, command("collect"))
      assert.equal(JSON.stringify([args, options.env]).includes(secret), false)
      assert.equal(options.input.includes(secret), true)
      buffers.push(options.input)
      return { status: buffers.length === 1 ? 0 : 1, stdout: reply(probe.result, []) }
    }
    syncBuiltinESMExports()
    const collect = () => transact("collect", seed, new Map(), new Map(), access, true)
    assert.deepEqual(collect(), probe)
    assert.throws(collect)
    assert.throws(() => transact("collect", seed, new Map(), new Map(), access))
    assert.throws(() => transact("collect", seed, new Map(), new Map(), access, true, 0, {}))
    assert.throws(() => transact("collect", seed))
    assert.throws(() => transact("restore", seed, new Map(), new Map(), access))
    assert.equal(buffers.length, 2)
    for (const input of buffers) assert.equal(input.every(x => x === 0), true)
  } finally {
    childProcess.spawnSync = originalSpawn
    syncBuiltinESMExports()
  }
})

test("guest selection is explicit and only the capture transaction has a network", () => {
  for (const action of ["seed", "restore", "advance", "collect"]) {
    const args = command(action)
    assert.deepEqual(args.slice(0, 4), ["-d", "AegisRoth54", "--cd", "/"])
    assert.equal(args.at(-1), action)
    assert.equal(args.includes("--net"), action !== "collect")
    for (const arg of ["--reuid=1002", "--regid=1003", "--no-new-privs", "--bounding-set=-all", "-IB"])
      assert.ok(args.includes(arg))
  }
  assert.throws(() => command("shell"))
})

test("an invalid service invocation exits quietly before any installed operation", () => {
  const service = fileURLToPath(new URL("./service.mjs", import.meta.url))
  const result = childProcess.spawnSync(process.execPath, [service, "Invalid", "--bad", "--extra"], {
    windowsHide: true, timeout: 5000, input: "synthetic-private-input"
  })
  assert.ifError(result.error)
  assert.equal(result.status, 1)
  assert.equal(result.stdout.length + result.stderr.length, 0)
})
