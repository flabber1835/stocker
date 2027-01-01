// Quarantine the exact response. These files are never in the scheduled writer's input tree.
import { createHash } from "node:crypto"
import { closeSync, fsyncSync, lstatSync, openSync, readFileSync, readdirSync, realpathSync, writeFileSync } from "node:fs"
import { join, resolve } from "node:path"

const families = new Set([
  "capital_gains_distributions", "cash_dividends", "forward_splits", "stock_dividends", "reverse_splits",
  "spin_offs", "rights_distributions", "unit_splits", "cash_mergers", "stock_mergers", "stock_and_cash_mergers",
  "reorganizations", "redemptions", "partial_calls", "worthless_removals", "name_changes"
])
const fields = new Set([
  "rate", "special", "foreign", "process_date", "ex_date", "payable_date", "record_date", "effective_date",
  "currency", "symbol", "cusip", "old_rate", "new_rate", "other"
])
const hash = data => createHash("sha256").update(data).digest("hex")
const pin = value => typeof value === "string" && /^[a-f0-9]{64}$/.test(value)
const json = data => Buffer.from(JSON.stringify(data))

function check(ok) {
  if (!ok) throw Error("Invalid held evidence")
}

function checkReport(report) {
  check(typeof report === "string" && report.length <= 1280)
  if (report === "Q533.CLEAR.OK") return
  const [status, ...rows] = report.split("|")
  check(status === "Q533.CONFLICT.OK" || status === "Q533.CONFLICT.FAILED")
  if (rows.length === 1 && rows[0] === "UNKNOWN") return
  if (rows.at(-1) === "MORE") rows.pop()
  check(rows.length > 0 && rows.length <= 8)
  for (const row of rows) {
    const parts = row.split(":")
    const [symbol, family, date, action, changes] = parts
    check(parts.length === 5 && /^[A-Z][A-Z0-9.-]{0,14}$/.test(symbol) && families.has(family))
    check(/^\d{4}-\d{2}-\d{2}$/.test(date) && date >= "0001-01-01" && date <= "2026-12-30" &&
      Number.isFinite(Date.parse(date)) && new Date(date).toISOString().slice(0, 10) === date)
    if (action === "changed") {
      const names = changes.split(",")
      check(names.every(name => fields.has(name)) && new Set(names).size === names.length)
    } else check((action === "added" || action === "removed") && changes === "none")
  }
}

// Reproduce aegis_backup.envelope._write_frame for the three flat native files.
function frameDigest(files) {
  check([...files.keys()].join(" ") === "context.json day.json observation.gz")
  const stream = createHash("sha256").update("AEGIS-BACKUP/1\n")
  const rows = []
  for (const [name, data] of files) {
    stream.update(data)
    rows.push([name, data.length, hash(data)])
  }
  const index = json(rows)
  const size = Buffer.alloc(8)
  size.writeBigUInt64BE(BigInt(index.length))
  return stream.update(index).update(size).digest("hex")
}

export function verify(bytes, decode) {
  check(Buffer.isBuffer(bytes) && bytes.length <= 384 << 20)
  const { result, files } = decode(bytes, "collect")
  const { digest, captured, report } = result
  check(Object.keys(result).sort().join(" ") === "captured digest report" &&
    captured === "2026-12-31" && pin(digest) && bytes.subarray(4, 4 + bytes.readUInt32BE()).equals(json(result)))
  checkReport(report)
  check(frameDigest(files) === digest)
  const day = files.get("day.json")
  const context = files.get("context.json")
  const observation = files.get("observation.gz")
  check(day.length <= 1024 && context.length <= 16 << 20 && observation.length <= 256 << 20 &&
    observation.readUInt32BE() === 0x1f8b0800)
  // The guest already decoded the bounded native gzip member and matched its observation.
  const { digest: identity, receipt_sha256: receipt } = JSON.parse(day)
  check(pin(identity) && pin(receipt) && day.equals(json({ digest: identity, receipt_sha256: receipt, session: captured })))
  const supplement = JSON.parse(context)
  check(supplement.schema === "aegis-context/5" && supplement.session === captured &&
    supplement.observation === identity && supplement.receipt === receipt)
  return { digest, captured, report }
}

function verifyFile(path, expected) {
  const info = lstatSync(path)
  check(info.isFile() && info.nlink === 1 && info.size === expected.length &&
    realpathSync.native(path) === resolve(path) && readFileSync(path).equals(expected))
}

function save(path, data) {
  const fd = openSync(path, "wx", 0o600)
  try {
    writeFileSync(fd, data)
    fsyncSync(fd)
  } finally { closeSync(fd) }
  verifyFile(path, data)
}

export function seal(directory, selected, bytes, claim, decode) {
  check(typeof claim === "string" && /^[a-f0-9]{32}$/.test(claim))
  const { close, lineage, shared_sha256 } = selected
  check(Object.keys(selected).sort().join(" ") === "close lineage shared_sha256" &&
    close === "2026-12-30" && pin(lineage) && pin(shared_sha256))
  const { digest, captured, report } = verify(bytes, decode)
  const receipt = json({ sha256: hash(bytes), claim, report, held: true, trading: false, admitted: false,
    selected: { close, lineage, shared_sha256 }, captured, digest })
  check(receipt.length < 4096)
  // The worker checks the private Windows ACL and holds the exclusive writer lock.
  function state(...saved) {
    const info = lstatSync(directory)
    check(info.isDirectory() && realpathSync.native(directory) === resolve(directory) &&
      (process.platform === "win32" || (info.uid === process.getuid() && !(info.mode & 0o077))))
    check(JSON.stringify(readdirSync(directory).sort()) === JSON.stringify(["capture.claim", ...saved]))
    verifyFile(join(directory, "capture.claim"), Buffer.from(claim))
  }
  state()
  save(join(directory, "review.bin"), bytes)
  state("review.bin")
  save(join(directory, "review.json"), receipt)
  state("review.bin", "review.json")
  return report
}
