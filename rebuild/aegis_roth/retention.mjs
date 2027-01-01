// Market worker only. A checkpoint can be inspected later but never authorizes a close.
import { createHash, randomUUID } from "node:crypto"
import { closeSync, fsyncSync, lstatSync, mkdirSync, openSync, readdirSync, readFileSync,
  realpathSync, writeFileSync } from "node:fs"
import { join, resolve } from "node:path"

const json = value => Buffer.from(JSON.stringify(value))
const hash = bytes => createHash("sha256").update(bytes).digest("hex")
const pin = value => typeof value === "string" && /^[a-f0-9]{64}$/.test(value)
const date = value => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) &&
  Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0, 10) === value

function check(ok) {
  if (!ok) throw Error("Roth checkpoint blocked")
}

// Read only to the current boundary, even when one pipe chunk spans several packets.
function reader(source) {
  const iterator = source[Symbol.asyncIterator]()
  let part = Buffer.alloc(0)
  async function next() {
    const { done, value } = await iterator.next()
    if (done) return false
    check(Buffer.isBuffer(value) && value.length > 0)
    part = value
    return true
  }
  async function take(size) {
    const bytes = Buffer.allocUnsafe(size)
    let offset = 0
    while (offset < size) {
      if (!part.length) check(await next())
      const n = part.copy(bytes, offset)
      offset += n
      part = part.subarray(n)
    }
    return bytes
  }
  async function rest(limit) {
    const blocks = []
    let total = 0
    while (part.length || await next()) {
      total += part.length
      check(total <= limit)
      blocks.push(part)
      part = Buffer.alloc(0)
    }
    check(total > 0)
    return Buffer.concat(blocks, total)
  }
  return { take, rest }
}

async function packet(input, stage, session, limit) {
  const length = (await input.take(4)).readUInt32BE()
  check(length > 0 && length <= 1024)
  const raw = await input.take(length)
  const { receipt_sha256, digest, size, sha256 } = JSON.parse(raw)
  const header = { stage, session, receipt_sha256, digest, size, sha256 }
  check(raw.equals(json(header)) && pin(receipt_sha256) && pin(digest) && pin(sha256) &&
    Number.isSafeInteger(size) && size > 0 && size <= limit)
  const bytes = await input.take(size)
  check(hash(bytes) === sha256)
  return { header, bytes }
}

function directory(path) {
  // On Windows the launcher verifies the service root ACL. Children inherit it.
  const info = lstatSync(path)
  check(info.isDirectory() && realpathSync.native(path) === resolve(path) &&
    (process.platform === "win32" || (info.uid === process.getuid() && !(info.mode & 0o077))))
}

function flushDirectory(path) {
  if (process.platform === "win32") return
  const fd = openSync(path, "r")
  try { fsyncSync(fd) } finally { closeSync(fd) }
}

function custody(root, attempt) {
  directory(root)
  const path = join(root, "review-" + attempt)
  mkdirSync(path, { mode: 0o700 })
  directory(path)
  flushDirectory(root)
  const saved = new Map()

  function read(name) {
    const file = join(path, name)
    const { length, sha256 } = saved.get(name)
    const stat = lstatSync(file)
    check(stat.isFile() && stat.nlink === 1 && stat.size === length && realpathSync.native(file) === resolve(file))
    const bytes = readFileSync(file)
    check(bytes.length === length && hash(bytes) === sha256)
    return bytes
  }
  function save(name, bytes, sha256 = hash(bytes)) {
    directory(path)
    const fd = openSync(join(path, name), "wx", 0o600)
    try {
      writeFileSync(fd, bytes)
      fsyncSync(fd)
    } finally { closeSync(fd) }
    flushDirectory(path)
    saved.set(name, { length: bytes.length, sha256 })
    check(read(name).equals(bytes))
  }
  function verify(files) {
    directory(path)
    check(json(readdirSync(path).sort()).equals(json([...saved.keys()].sort())))
    for (const name of saved.keys()) {
      const bytes = read(name)
      if (files && name !== "native.json" && name !== "supplement.json") check(bytes.equals(files.get(name)))
    }
  }
  return { save, verify }
}

// Reproduce aegis_backup.envelope._write_frame over the three sorted evidence files.
function frameDigest(context, day, native) {
  const index = json([["context.json", context.bytes.length, context.header.sha256],
    ["day.json", day.length, hash(day)], ["observation.gz", native.bytes.length, native.header.sha256]])
  const size = Buffer.alloc(8)
  size.writeBigUInt64BE(BigInt(index.length))
  return createHash("sha256").update("AEGIS-BACKUP/1\n").update(context.bytes).update(day)
    .update(native.bytes).update(index).update(size).digest("hex")
}

async function checkpoints(input, store, binding) {
  const native = await packet(input, "native", binding.session, 256 << 20)
  // The guest already decoded the bounded observation and checked its identity.
  check(native.bytes.readUInt32BE() === 0x1f8b0800)
  const { digest, receipt_sha256, session } = native.header
  const day = json({ digest, receipt_sha256, session })
  const seal = json({ ...binding, ...native.header, day_sha256: hash(day) })
  store.save("observation.gz", native.bytes, native.header.sha256)
  store.save("day.json", day)
  store.save("native.json", seal)

  const context = await packet(input, "context", session, 16 << 20)
  check(context.header.digest === digest && context.header.receipt_sha256 === receipt_sha256)
  const body = JSON.parse(context.bytes)
  check(body.schema === "aegis-context/5" && body.session === session &&
    body.receipt === receipt_sha256 && body.observation === digest)
  const frame = frameDigest(context, day, native)
  store.verify()
  store.save("context.json", context.bytes, context.header.sha256)
  store.save("supplement.json", json({ ...binding, ...context.header, native_sha256: hash(seal), frame }))
  return frame
}

export async function retain(source, { root, selected, session, predecessor }, decode, maxBuffer) {
  const { close, shared_sha256, lineage } = selected
  check(Object.keys(selected).sort().join(" ") === "close lineage shared_sha256" &&
    date(close) && pin(shared_sha256) && pin(lineage) && date(session) && session > close &&
    (predecessor === null || pin(predecessor)) &&
    Number.isSafeInteger(maxBuffer) && maxBuffer > 0 && maxBuffer <= 384 << 20)
  const input = reader(source)
  const attempt = randomUUID()
  const store = custody(root, attempt)
  const frame = await checkpoints(input, store, { version: 1, attempt, selected: { close, shared_sha256, lineage },
    predecessor, held: true, admitted: false, trading: false, session })

  const bytes = await input.rest(maxBuffer)
  const { result, files } = decode(bytes, "collect")
  check(bytes.subarray(4, 4 + bytes.readUInt32BE()).equals(json(result)) &&
    result.captured === session && result.digest === frame &&
    (predecessor === null ? !Object.hasOwn(result, "predecessor") : result.predecessor === predecessor))
  store.verify(files)
  return bytes
}
