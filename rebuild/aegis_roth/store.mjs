// Only the service identity can write here. The task owns the cross-process writer lock.
import { randomUUID } from "node:crypto"
import { closeSync, existsSync, fsyncSync, lstatSync, openSync, readFileSync, realpathSync,
  renameSync, unlinkSync, writeFileSync } from "node:fs"
import { join, resolve } from "node:path"
import { isDeepStrictEqual } from "node:util"
import { capacity, check, decode, encode, hash, limit, object, sharedFile, transact } from "./pipe.mjs"

// Leave room for day input, program, issuer directory and frame headers.
export const maximumArchive = capacity - (64 << 20)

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
  const { result, objects, source, previous } = row
  check(keys(row, "objects previous result source") && keys(result,
    "books close deadline lineage next recovery_hold shared_sha256 status target trading_enabled voters"))
  pins(seed)
  pins(result)
  check(stamp(result.next) && result.close < result.next && result.status === "verified" &&
    result.recovery_hold === true && result.trading_enabled === false && result.voters === 60 &&
    Number.isSafeInteger(result.books) && result.books >= 60 && result.books <= 1000 &&
    Number.isFinite(result.target) && result.target >= 0 && result.target <= 1 &&
    Number.isSafeInteger(result.deadline) && new Date(result.deadline).toISOString().slice(0, 10) === result.next &&
    (source === "seed" ? previous === null && same(result, seed) && [63, 64].includes(result.books) :
      source === "independent" && previous && keys(previous, "close lineage shared_sha256") &&
      pins(previous).close < result.close && (previous.close > seed.close || same(previous, seed))))
  const receipt = result.shared_sha256 + ".verified.json"
  const files = new Set()
  let total = 0
  check(Array.isArray(objects) && objects.length <= 5000)
  for (const item of objects) {
    const { name, size, sha } = item
    check(keys(item, "name sha size") && object(name) && !files.has(name) && digest(sha) &&
      Number.isSafeInteger(size) && size > 0 && size <= limit && (total += size) <= maximumArchive &&
      (!name.endsWith(".aegis") || name === sha + ".aegis") &&
      (!name.endsWith(".json") || name === receipt))
    files.add(name)
  }
  check(files.has("aegis-archive.role") && files.has(receipt) &&
    files.has(result.shared_sha256 + ".aegis") && files.has(result.close + ".sha256"))
  return row
}

function selection(root, seed, key) {
  check(digest(key))
  const row = validate(json(join(root, key + ".selection.json"), 1 << 20), seed)
  check(row.result.shared_sha256 === key &&
    bytes(join(root, key + ".seal"), 64).toString("utf8") === hash(Buffer.from(JSON.stringify(row))))
  return row
}

// Preserve the original selection format for rollback. A separately sealed
// anchor saves walking an ever-growing metadata chain at each observer tick.
function anchor(seed, row) {
  return hash(Buffer.from(JSON.stringify([pins(seed), row])))
}

function checkOrigin(root, seed, current) {
  let row = current
  while (row.previous) {
    const path = join(root, row.result.shared_sha256 + ".origin")
    if (existsSync(path)) {
      check(bytes(path, 64).toString() === anchor(seed, row))
      row = selection(root, seed, seed.shared_sha256)
      break
    }
    const previous = selection(root, seed, row.previous.shared_sha256)
    check(same(previous.result, row.previous) && previous.result.next === row.result.close)
    row = previous
  }
  check(row.source === "seed" && same(seed, row.result))
  const inventory = new Map(current.objects.map(item => [item.name, item.sha]))
  for (const item of row.objects) {
    if (item.name.endsWith(".sha256")) check(inventory.get(item.name) === item.sha)
  }
}

export function load(root, seed) {
  const current = json(join(root, "current.json"), 1 << 20)
  const row = selection(root, seed, current.result.shared_sha256)
  check(JSON.stringify(row) === JSON.stringify(current))
  checkOrigin(root, seed, row)
  return row
}

// Follow only committed links. A crash can leave unselected metadata beside the live chain.
export function nextPublication(root, seed, current, repeat) {
  const path = join(root, "published.json")
  let receipt
  if (existsSync(path)) {
    receipt = json(path)
    check(receipt?.held === true && receipt.trading === false)
    if (same(receipt, current.result)) return repeat ? current : null
  }
  let row = current
  while (row.previous) {
    const prior = selection(root, seed, row.previous.shared_sha256)
    check(same(prior.result, row.previous) && prior.result.next === row.result.close)
    if (receipt && same(receipt, prior.result)) return row
    row = prior
  }
  check(!receipt)
  return row
}

function objectBytes(folder, item) {
  const data = bytes(sharedFile(folder, item), item.size)
  check(data.length === item.size && hash(data) === item.sha)
  return data
}

export const weight = row => row.objects.reduce((n, item) => n + item.size, 0)

export function readObjects(folder, row) {
  if (weight(row) > 64 << 20) {
    return { size: row.objects.length, archive: { folder, items: row.objects } }
  }
  return new Map(row.objects.map(item => [item.name, objectBytes(folder, item)]))
}

export function scrub(folder, row, boot = null, now = Date.now()) {
  const verify = () => { for (const item of row.objects) objectBytes(folder, item) }
  if (boot === null) return verify()
  const path = join(folder, "..", "verified-observation.json")
  const identity = () => hash(Buffer.from(JSON.stringify([row, row.objects.map(item => {
    const stat = lstatSync(sharedFile(folder, item), { bigint: true })
    return [stat.dev, stat.ino, stat.ctimeNs, stat.mtimeNs].join(":")
  })])))
  const stamp = identity()
  if (existsSync(path)) {
    let previous
    try { previous = json(path) } catch { /* Require full verification. */ }
    if (previous?.stamp === stamp && previous.boot === boot && Number.isSafeInteger(previous.checked) &&
      previous.checked >= boot && now >= previous.checked && now - previous.checked < 600000) return
  }
  verify()
  check(identity() === stamp)
  write(path, JSON.stringify({ stamp, boot, checked: now }))
}

function stage(folder, files) {
  const objects = []
  for (const [name, data] of files) {
    check(object(name) && data.length > 0 && data.length <= limit)
    const sha = hash(data)
    check(!name.endsWith(".aegis") || name === sha + ".aegis")
    const path = join(folder, name)
    if (!existsSync(path)) write(path, data)
    objects.push({ name, size: data.length, sha })
  }
  return objects
}

function publish(root, seed, { result, files, delta, staged }, previous, exchange, beforeSelect) {
  const folder = join(root, "shared")
  const objects = staged ?? Array.from(files, ([name, data]) => ({ name, size: data.length, sha: hash(data) }))
  if (delta) {
    const old = previous.result.shared_sha256
    const pin = result.close + ".sha256"
    const day = files.get(pin)?.toString("utf8")
    check(files.size === 4 && day?.length === 65 && day.endsWith("\n") && digest(day.slice(0, -1)) &&
      files.has(day.slice(0, -1) + ".aegis") && files.has(result.shared_sha256 + ".aegis") &&
      files.has(result.shared_sha256 + ".verified.json"))
    objects.push(...previous.objects.filter(x => x.name !== old + ".aegis" && x.name !== old + ".verified.json"))
    objects.sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0)
  }
  const row = validate({ result, objects, source: previous ? "independent" : "seed",
    previous: previous ? pins(previous.result) : null }, seed)
  if (previous) {
    check(previous.result.next === result.close && same(previous.result, load(root, seed).result))
    const inventory = new Map(objects.map(x => [x.name, x.sha]))
    for (const item of previous.objects) {
      if (item.name.endsWith(".sha256")) check(inventory.get(item.name) === item.sha)
    }
  } else check(!existsSync(join(root, "current.json")))
  if (staged) restore(folder, row, exchange)
  else {
    stage(folder, files)
    scrub(folder, row)
  }
  const body = JSON.stringify(row)
  const path = join(root, result.shared_sha256 + ".selection.json")
  if (!existsSync(path)) write(path, body)
  const seal = join(root, result.shared_sha256 + ".seal")
  const checksum = hash(Buffer.from(body))
  if (!existsSync(seal)) write(seal, checksum)
  check(JSON.stringify(selection(root, seed, result.shared_sha256)) === body)
  if (previous) {
    const origin = join(root, result.shared_sha256 + ".origin")
    if (!existsSync(origin)) write(origin, anchor(seed, row))
    checkOrigin(root, seed, row)
  }
  if (beforeSelect) beforeSelect()
  write(join(root, "current.json"), body)
  return row
}

// One externally witnessed successor of a held seed. Never use a diagnostic
// result as a generation, or leave a pending input for scheduled Market.
export function adopt(root, seed, frame, witness, beforeSelect, exchange = transact) {
  const prior = load(root, seed)
  check(prior.source === "seed" && prior.result.next === witness.close &&
    prior.result.shared_sha256 === witness.prior_shared && prior.result.lineage === witness.previous &&
    typeof beforeSelect === "function")
  const shared = readObjects(join(root, "shared"), prior)
  const batch = exchange("advance", pins(prior.result), shared, frame)
  const { result, files } = batch
  const { next, deadline, ...verified } = result
  check(batch.delta === true && !batch.staged && same(result, witness) &&
    next === witness.next && deadline === witness.deadline &&
    result.books === witness.books && result.voters === witness.voters &&
    files.get(result.close + ".sha256")?.equals(Buffer.from(witness.frame + "\n")) &&
    isDeepStrictEqual(JSON.parse(files.get(result.shared_sha256 + ".verified.json")), verified))
  return publish(root, seed, batch, prior, exchange, beforeSelect)
}

export function restore(folder, row, exchange = transact) {
  const verified = exchange("restore", pins(row.result), readObjects(folder, row)).result
  check(isDeepStrictEqual(verified, row.result))
}

export function seedMarket(root, seed, exchange = transact) {
  if (!existsSync(join(root, "current.json"))) {
    let batch = exchange("seed", pins(seed))
    if (!batch.result.page) return publish(root, seed, batch)
    const staged = []
    const { page: first, ...expected } = batch.result
    const { count, fingerprint } = first
    check(Number.isSafeInteger(count) && count > 0 && count <= 5000 && digest(fingerprint))
    let size = 0
    for (;;) {
      const { page, ...result } = batch.result
      check(page.offset === staged.length && page.count === count && page.fingerprint === fingerprint &&
        JSON.stringify(result) === JSON.stringify(expected) && batch.files.size > 0 &&
        staged.length + batch.files.size <= count && same(seed, result))
      let last = staged.at(-1)?.name ?? ""
      for (const [name, data] of batch.files) {
        check(name > last && (size += data.length) <= maximumArchive)
        last = name
      }
      staged.push(...stage(join(root, "shared"), batch.files))
      if (staged.length === count) break
      batch = exchange("seed", pins(seed), undefined, undefined, null, false, staged.length)
    }
    check(hash(Buffer.from(staged.map(x => x.name).join("\n"))) === fingerprint)
    return publish(root, seed, { result: expected, staged }, null, exchange)
  }
  const row = load(root, seed)
  restore(join(root, "shared"), row, exchange)
  return row
}

const dayHash = pin => hash(Buffer.from(pin + "\n"))

function pendingAt(path, next, selected, link) {
  const saved = bytes(path, limit)
  const frame = decode(saved, "collect", 2)
  const meta = frame.result
  check(meta.next === next && stamp(next) && digest(meta.digest) && frame.files.size === 3 &&
    !frame.files.has("labels.json") && (selected ? same(meta.selected, selected) && !meta.predecessor :
      !meta.selected && digest(meta.predecessor) && dayHash(meta.predecessor) === link))
  if (meta.captured !== undefined || !selected) {
    check(meta.captured === next && stamp(meta.after) && meta.after > next &&
      Number.isSafeInteger(meta.deadline) && new Date(meta.deadline).toISOString().slice(0, 10) === meta.after)
  }
  return { ...frame, path, saved }
}

export function loadPending(root, prior) {
  const { shared_sha256, close, next } = prior.result
  const link = prior.objects.find(item => item.name === close + ".sha256").sha
  const head = join(root, shared_sha256 + ".pending")
  const queued = join(root, link + ".ahead")
  if (existsSync(head)) {
    check(!existsSync(queued))
    return pendingAt(head, next, pins(prior.result))
  }
  return existsSync(queued) ? pendingAt(queued, next, null, link) : null
}

function capture(root, prior, shared, provider, exchange, previous) {
  const selected = pins(prior.result)
  const link = previous ? dayHash(previous.result.digest) : null
  const path = join(root, link ? link + ".ahead" : selected.shared_sha256 + ".pending")
  const next = previous ? previous.result.after : prior.result.next
  check(!existsSync(path))
  const review = { root, session: next, predecessor: previous?.result.digest ?? null }
  const raw = exchange("collect", selected, shared, previous?.files ?? new Map(), provider(), false, 0, review)
  check(digest(raw.result.digest) && (!previous || raw.result.predecessor === previous.result.digest) &&
    (raw.result.captured === undefined ? !previous : raw.result.captured === next))
  const files = new Map(raw.files)
  const names = files.get("labels.json")
  files.delete("labels.json")
  check(files.size === 3 && ["context.json", "day.json", "observation.gz"].every(name => files.has(name)))
  let labels = null
  if (names && names.length <= 2 << 20) {
    try {
      const frame = raw.result.digest
      write(join(root, frame + ".labels.json"), names)
      labels = { frame, sha: hash(names) }
    } catch { /* Optional public name cache. */ }
  }
  const meta = { ...raw.result, selected: previous ? undefined : selected, next, labels }
  write(path, encode(meta, files))
  return pendingAt(path, next, previous ? null : selected, link)
}

function report(root, current, tail, incomplete) {
  const { next: captured, labels, warnings } = tail.result
  const row = { version: 1, ...pins(current.result), captured, incomplete, labels: labels ?? null,
    warnings: warnings ?? { issuer: "unknown", near: null, unresolved: null, conflicts: null } }
  write(join(root, "collection.json"), JSON.stringify(row))
}

function preserve(root, prior, shared, state, provider, now, exchange) {
  let tail = state.tail
  for (let depth = 1; depth < 32; depth++) {
    if (!tail.result.after) return // Version 5.5 pending. Replay once to recover its next deadline.
    const link = dayHash(tail.result.digest)
    const path = join(root, link + ".ahead")
    if (existsSync(path)) {
      state.tail = tail = pendingAt(path, tail.result.after, null, link)
    } else {
      if (now >= tail.result.deadline) state.tail = capture(root, prior, shared, provider, exchange, tail)
      return
    }
  }
  state.incomplete = true
}

export function update(root, seed, provider, now = Date.now(), exchange = transact) {
  const started = performance.now()
  let prior = load(root, seed)
  for (let attempt = 0; attempt < 2 && now >= prior.result.deadline; attempt++) {
    if (attempt && performance.now() - started > 30 * 60_000) break
    const shared = readObjects(join(root, "shared"), prior)
    const head = loadPending(root, prior) ?? capture(root, prior, shared, provider, exchange)
    // A blocked replay must not consume today's only remaining capture window.
    // If today's source fails, still let a complete earlier close commit.
    const progress = { tail: head, incomplete: false }
    try { preserve(root, prior, shared, progress, provider, now, exchange) }
    catch { progress.incomplete = true }
    report(root, prior, progress.tail, progress.incomplete)
    const checked = exchange("advance", pins(prior.result), shared, head.files)
    const pin = checked.files.get(checked.result.close + ".sha256")
    check(pin?.toString("utf8") === head.result.digest + "\n")
    prior = publish(root, seed, checked, prior)
    report(root, prior, progress.tail, progress.incomplete)
    if (bytes(head.path, limit).equals(head.saved)) unlinkSync(head.path)
    if (progress.incomplete) break
  }
  // A verified earlier close still needs receipt-last NAS publication.
  // The worker reports remaining overdue status after that readback.
  return prior
}
