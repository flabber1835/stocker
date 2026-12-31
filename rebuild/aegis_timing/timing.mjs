// One held, after-hours directory comparison against the verified 5.15 cache.
import { lstatSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const program = "C:\\ProgramData\\AegisMaxRoth529"
const local = "C:\\Users\\AegisSvc\\AppData\\Local"
const installed = fileURLToPath(import.meta.url) === join(program, "timing.mjs")
const location = (folder, name, release = "59") =>
  new URL((installed ? "../AegisMaxRoth" + release : "../" + folder) + "/" + name, import.meta.url)
const { budget, check, encode, execute, hash } = await import(location("aegis_roth", "pipe.mjs"))
const { json, pins } = await import(location("aegis_roth", "store.mjs"))
const { snapshot, launch } = await import(location("aegis_ira", "runner.mjs"))
const bytes = x => Buffer.from(JSON.stringify(x))
const count = (n, lo, hi) => Number.isSafeInteger(n) && n >= lo && n <= hi
const fields = (v, names) => v && typeof v === "object" && !Array.isArray(v) &&
  Object.keys(v).length === names.split(" ").length && names.split(" ").every(k => Object.hasOwn(v, k))
const held = { version: 1, held: true, trading: false, bound: false }
const basis = "prior-close-v1"
const open = Date.parse("2026-12-31T21:47:00Z")
const close = Date.parse("2027-01-01T08:00:00Z")
const parts = ["setup_ms", "account_ms", "headers1_ms", "body1_ms", "validate1_ms",
  "headers2_ms", "body2_ms", "validate2_ms"]
const sizes = ["bytes1", "bytes2", "decoded2"]
const order = ["calls", "assets", "rows1", "rows2", "gzip", ...parts, ...sizes, "total_ms"]

class IdentityConflict extends Error {}
export const exitCode = error => error instanceof IdentityConflict ? 61 : 64

export function command() {
  const args = launch("session")
  const pos = args.indexOf("/usr/bin/timeout")
  check(pos > 0 && args[pos + 1] === "-k" && !args.includes("--net") && args.at(-1) === "session")
  args[pos + 2] = "2s"
  args[pos + 3] = "63s"
  const guest = readFileSync(new URL("./timing_entry.py", import.meta.url), "utf8").replaceAll("\r\n", "\n")
  const entry = args.at(-2)
  const marker = 'if __name__ == "__main__":'
  const start = entry.indexOf(marker)
  check(start > entry.indexOf("def main():") && start === entry.lastIndexOf(marker))
  args[args.length - 2] = entry.slice(0, start) + guest + "\n\n" + entry.slice(start)
  return args
}

// Keep the installed operations cache key, seal and prior-close reference contract.
function references(row, cache, boot, now, seed) {
  const { result: market } = row
  check(row.source === "independent" && seed.close === "2026-12-30" &&
    bytes(pins(row.previous)).equals(bytes(pins(seed))) &&
    market.status === "verified" && market.recovery_hold === true && market.trading_enabled === false &&
    market.close === "2026-12-31" && market.next === "2027-01-04" &&
    market.deadline === Date.parse("2027-01-04T21:45:00Z"))
  const key = hash(bytes([basis, boot, row]))
  check(fields(cache, "key model drill seal") && cache.key === key)
  const { model, drill } = cache
  check(cache.seal === hash(bytes([key, model, drill])) &&
    fields(drill, "bound checked held issue scenarios trading version") &&
    bytes(drill).equals(bytes({ ...held, checked: drill.checked, issue: "none", scenarios: drill.scenarios })) &&
    count(drill.checked, boot, now) && count(drill.scenarios, 1, 1000))
  check(fields(model, "assets basis close deadline lineage marks next receipt shared_sha256") &&
    model.basis === basis && model.close === market.close && model.next === market.next &&
    model.deadline === market.deadline && model.lineage === market.lineage &&
    model.shared_sha256 === market.shared_sha256 && [model.receipt, model.lineage, model.shared_sha256]
      .every(id => typeof id === "string" && /^[0-9a-f]{64}$/.test(id) && id !== "0".repeat(64)) &&
    Array.isArray(model.assets) && count(model.assets.length, 1, 21) &&
    Array.isArray(model.marks) && model.marks.length === model.assets.length &&
    new Set(model.assets.map(a => a.id)).size === model.assets.length &&
    new Set(model.assets.map(a => a.symbol)).size === model.assets.length &&
    model.assets.some(a => a.symbol === "BIL") && bytes(model).length <= 8192)
  for (const [i, mark] of model.marks.entries()) {
    const asset = model.assets[i]
    check(fields(asset, "id symbol") && fields(mark, "asset_id raw_close session symbol") &&
      typeof asset.id === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(asset.id) &&
      /[1-9a-f]/.test(asset.id) && typeof asset.symbol === "string" && /^[A-Z][A-Z0-9.]{0,14}$/.test(asset.symbol) &&
      mark.asset_id === asset.id && mark.symbol === asset.symbol && mark.session === model.close &&
      typeof mark.raw_close === "string" && /^[0-9]{1,11}(?:\.[0-9]{1,9})?$/.test(mark.raw_close) &&
      /[1-9]/.test(mark.raw_close))
  }
  return model
}

function report(raw, size) {
  check(Buffer.isBuffer(raw) && raw.length > 0 && raw.length <= 1024)
  const result = JSON.parse(raw)
  check(raw.equals(bytes(result)))
  if (result?.conflict === true) throw new IdentityConflict()
  const { calls, assets, rows1, rows2, gzip, bytes2, decoded2, total_ms } = result
  check(bytes(Object.keys(result)).equals(bytes(order)) &&
    calls === 3 && assets === size && count(rows1, size, 100000) && rows1 === rows2 &&
    typeof gzip === "boolean" && (gzip || bytes2 === decoded2) &&
    sizes.every(key => count(result[key], 1, 9999999)) &&
    [...parts, "total_ms"].every(key => count(result[key], 1, 60000)) &&
    count(parts.reduce((sum, key) => sum + result[key], 0) - total_ms, 0, 7))
  return { ...held, ...result }
}

export function inspect(request, io) {
  const { expected, provider, boot, support } = request
  check(fields(request, "mode expected provider boot support") && request.mode === "timing" &&
    typeof expected === "string" && /^[A-Za-z0-9]{6,32}$/.test(expected) &&
    fields(provider, "key secret") && typeof provider.key === "string" && /^[A-Za-z0-9]{8,128}$/.test(provider.key) &&
    typeof provider.secret === "string" && /^[!-~]{8,256}$/.test(provider.secret) &&
    typeof support === "string" && /^[a-f0-9]{40}$/.test(support) && Number.isSafeInteger(boot) && boot > 0)
  const row = io.read(), cache = io.cached()
  const selection = hash(bytes([row, cache]))
  const first = io.clock()
  check(count(first, Math.max(boot, open), close - 1))
  const model = references(row, cache, boot, first, io.seed)
  const unchanged = () => check(hash(bytes([io.read(), io.cached()])) === selection)
  const modules = new Map(["observer", "session", "evidence", "timing"].map(name => [
    name + ".py", readFileSync(location("aegis_ira", name + ".py", name === "timing" ? "529" : "515"))
  ]))
  unchanged()
  const start = io.clock()
  check(count(start, first, close - 1))
  const deadline = Math.min(start + 65000, close)
  const body = bytes({ ...model, deadline })
  const size = Buffer.alloc(4)
  size.writeUInt32BE(body.length)
  const header = encode({ expected, provider }, modules)
  const input = Buffer.concat([header, size, body])
  header.fill(0)
  try {
    const output = report(io.transfer(input), model.assets.length)
    unchanged()
    check(count(io.clock(), start, deadline - 1))
    return output
  } finally { input.fill(0) }
}

function absent(path) {
  check(lstatSync(path, { throwIfNoEntry: false }) === undefined)
}

function main() {
  check(installed && process.argv.length === 2)
  budget(70000)
  const raw = readFileSync(0)
  try {
    check(raw.length > 0 && raw.length <= 8192)
    const request = JSON.parse(raw)
    check(raw.equals(bytes(request)))
    const { seed, build } = json("C:\\ProgramData\\AegisMaxRoth55\\settings.json")
    check(request.support === build)
    const output = inspect(request, {
      seed, clock: Date.now,
      transfer: input => execute(command(), input, 1024, 70000),
      cached: () => json(join(local, "AegisMaxRoth515", "projection.json"), 16384),
      read() {
        for (const release of ["59", "511", "515", "529"]) {
          const base = "C:\\ProgramData\\AegisMaxRoth" + release
          check(readFileSync(join(base, "HOLD")).equals(Buffer.from("HELD")))
          absent(join(base, "STOP"))
        }
        absent(join(local, "AegisMaxRoth59", "identity.hold"))
        return snapshot(seed, request.boot)
      }
    })
    process.stdout.write(JSON.stringify(output))
  } finally { raw.fill(0) }
}

if (import.meta.main) {
  try { main() } catch (error) { process.exitCode = exitCode(error) }
}
