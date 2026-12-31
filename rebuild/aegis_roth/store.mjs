// Only the service identity can write here. The task owns the cross-process writer lock.
import { randomUUID } from "node:crypto"
import { closeSync, existsSync, fsyncSync, lstatSync, openSync, readFileSync, realpathSync,
  renameSync, unlinkSync, writeFileSync } from "node:fs"
import { join, resolve } from "node:path"
import { check, decode, encode, hash, limit, object, transact } from "./pipe.mjs"

function stamp(x) {
  return typeof x === "string" && /^\d{4}-\d{2}-\d{2}$/.test(x) &&
    new Date(x).toISOString().slice(0, 10) === x
}
const digest = x => typeof x === "string" && /^[a-f0-9]{64}$/.test(x)
const keys = (x, names) => Object.keys(x).sort().join(" ") === names

function bytes(file, maximum) {
  const info = lstatSync(file)
  check(info.isFile() && info.nlink === 1 && info.size > 0 && info.size <= maximum &&
    realpathSync.native(file) === resolve(file))
  const data = readFileSync(file)
  check(data.length === info.size)
  return data
}

export function json(path, max = 8192) {
  const text = bytes(path, max).toString("utf8")
  const row = JSON.parse(text)
  check(JSON.stringify(row) === text)
  return row
}

export function write(path, data) {
  const temp = path + "." + randomUUID() + ".tmp"
  const file = openSync(temp, "wx", 0o600)
  try {
    writeFileSync(file, data)
    fsyncSync(file)
  } finally { closeSync(file) }
  renameSync(temp, path)
}

export function pins({ close, shared_sha256, lineage }) {
  check(stamp(close) && digest(shared_sha256) && digest(lineage))
  return { close, shared_sha256, lineage }
}

function same(a, b) {
  return JSON.stringify(pins(a)) === JSON.stringify(pins(b))
}

export function validate(row, seed) {
  const { result, objects, source } = row
  check(keys(row, "objects result source") && keys(result,
    "books close deadline lineage next recovery_hold shared_sha256 status target trading_enabled voters"))
  pins(seed)
  pins(result)
  check(stamp(result.next) && result.close < result.next && result.status === "verified" &&
    result.recovery_hold === true && result.trading_enabled === false && result.voters === 60 &&
    Number.isSafeInteger(result.books) && result.books >= 60 && result.books <= 1000 &&
    Number.isFinite(result.target) && result.target >= 0 && result.target <= 1 &&
    Number.isSafeInteger(result.deadline) && new Date(result.deadline).toISOString().slice(0, 10) === result.next &&
    (source === "seed" ? same(result, seed) && result.books === 63 :
      source === "independent" && result.close > seed.close))
  const receipt = result.shared_sha256 + ".verified.json"
  const files = new Set()
  let total = 0
  check(Array.isArray(objects) && objects.length <= 5000)
  for (const item of objects) {
    const { name, size, sha } = item
    check(keys(item, "name sha size") && object(name) && !files.has(name) && digest(sha) &&
      Number.isSafeInteger(size) && size > 0 && (total += size) <= limit &&
      (!name.endsWith(".aegis") || name === sha + ".aegis") &&
      (!name.endsWith(".json") || name === receipt))
    files.add(name)
  }
  check(files.has("aegis-archive.role") && files.has(receipt) &&
    files.has(result.shared_sha256 + ".aegis") && files.has(result.close + ".sha256"))
  return row
}

export function load(root, seed) {
  const row = validate(json(join(root, "current.json"), 1 << 20), seed)
  const digest = hash(Buffer.from(JSON.stringify(row)))
  check(bytes(join(root, row.result.shared_sha256 + ".seal"), 64).toString("utf8") === digest)
  return row
}

export function readObjects(folder, row) {
  const files = new Map()
  for (const { name, size, sha } of row.objects) {
    const data = bytes(join(folder, name), size)
    check(data.length === size && hash(data) === sha)
    files.set(name, data)
  }
  return files
}

function publish(root, seed, { result, files }, previous) {
  const objects = Array.from(files, ([name, data]) => ({ name, size: data.length, sha: hash(data) }))
  const row = validate({ result, objects, source: previous ? "independent" : "seed" }, seed)
  if (previous) {
    check(previous.result.next === result.close && same(previous.result, load(root, seed).result))
    for (const item of previous.objects) {
      if (item.name.endsWith(".sha256")) check(hash(files.get(item.name)) === item.sha)
    }
  } else check(!existsSync(join(root, "current.json")))
  for (const { name, size, sha } of objects) {
    const path = join(root, "shared", name)
    if (!existsSync(path)) write(path, files.get(name))
    check(hash(bytes(path, size)) === sha)
  }
  const body = JSON.stringify(row)
  const seal = join(root, result.shared_sha256 + ".seal")
  const checksum = hash(Buffer.from(body))
  if (!existsSync(seal)) write(seal, checksum)
  check(bytes(seal, 64).toString("utf8") === checksum)
  write(join(root, "current.json"), body)
  return row
}

export function restore(folder, row, exchange = transact) {
  const verified = exchange("restore", pins(row.result), readObjects(folder, row)).result
  check(JSON.stringify(verified) === JSON.stringify(row.result))
}

export function seedMarket(root, seed, exchange = transact) {
  if (!existsSync(join(root, "current.json")))
    return publish(root, seed, exchange("seed", pins(seed)))
  const row = load(root, seed)
  restore(join(root, "shared"), row, exchange)
  return row
}

export function update(root, seed, provider, now = Date.now(), exchange = transact) {
  const prior = load(root, seed)
  if (now < prior.result.deadline) return prior
  const selected = pins(prior.result)
  const shared = readObjects(join(root, "shared"), prior)
  const path = join(root, selected.shared_sha256 + ".pending")
  if (!existsSync(path)) {
    const raw = exchange("collect", selected, shared, new Map(), provider())
    write(path, encode({ ...raw.result, selected, next: prior.result.next }, raw.files))
  }
  const saved = bytes(path, limit)
  const frame = decode(saved, "collect", 2)
  check(same(frame.result.selected, selected) && frame.result.next === prior.result.next)
  const checked = exchange("advance", selected, shared, frame.files)
  const pin = checked.files.get(checked.result.close + ".sha256")
  check(digest(frame.result.digest) && pin?.toString("utf8") === frame.result.digest + "\n")
  const current = publish(root, seed, checked, prior)
  if (bytes(path, limit).equals(saved)) unlinkSync(path)
  return current
}
