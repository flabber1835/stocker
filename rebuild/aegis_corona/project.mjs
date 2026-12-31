// One offline model projection. No listener, provider, account request or writer lock.
import { spawnSync } from "node:child_process"
import { lstatSync, readFileSync, realpathSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"
import { validPortrait } from "./portrait.mjs"

const support = "C:\\ProgramData\\AegisMaxRoth55"
const root = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth55"
const installed = fileURLToPath(import.meta.url) === join(support, "corona", "project.mjs")
const library = installed ? "../" : "../aegis_roth/"
const { check, command, encode, hash } = await import(library + "pipe.mjs")
const { json, load, pins, readObjects, write } = await import(library + "store.mjs")
const maximum = 64 * 1024
const read = name => readFileSync(new URL(name, import.meta.url))

export function launch() {
  const args = command("restore")
  check(args.at(-3) === "-c" && args.at(-1) === "restore" && args.includes("--net") &&
    args.includes("--no-new-privs") && args.includes("--reuid=1002") && args.includes("--bounding-set=-all"))
  const entry = read(installed ? "entry.py" : "../aegis_ira/entry.py")
  args.splice(-2, 2, entry.toString("utf8").replaceAll("\r\n", "\n"), "project")
  return args
}

function replay(input) {
  const child = spawnSync("C:\\Windows\\System32\\wsl.exe", launch(), {
    stdio: ["pipe", "pipe", "ignore"], windowsHide: true, input,
    timeout: 1_000_000, maxBuffer: maximum, env: { SystemRoot: "C:\\Windows", WSL_UTF8: "1" }
  })
  check(!child.error && child.status === 0)
  return child.stdout
}

function snapshot(folder, seed, boot, clock) {
  const row = load(folder, seed)
  const published = json(join(folder, "published.json"))
  const status = json(join(folder, "status.json"), 1024)
  const market = row.result
  const now = clock()
  check(Object.keys(status).sort().join(" ") === "books boot bound close due held nonce observed source target trading version voters" &&
    Number.isSafeInteger(boot) && boot > 0 && status.boot === boot &&
    status.version === 1 && status.held === true && status.trading === false && status.bound === false &&
    Number.isSafeInteger(status.observed) && boot <= status.observed && status.observed <= now &&
    now - status.observed < 150000 && now < market.deadline &&
    typeof status.nonce === "string" && /^[0-9a-f]{32}$/.test(status.nonce) &&
    status.close === market.close && status.due === market.close && status.source === row.source &&
    status.target === market.target && status.books === market.books && status.voters === market.voters &&
    published.held === true && published.trading === false && published.source === row.source &&
    JSON.stringify(pins(published)) === JSON.stringify(pins(market)))
  return { row, status, published, now }
}

function current(path, { row, status, published, now }) {
  const info = lstatSync(path, { throwIfNoEntry: false })
  if (!info) return false
  check(info.isFile() && info.nlink === 1 && realpathSync.native(path) === path)
  try {
    const prior = json(path, maximum)
    return validPortrait(prior, status, published, now) && prior.deadline === row.result.deadline
  } catch {
    return false
  }
}

function decode(bytes, boot) {
  check(Buffer.isBuffer(bytes) && bytes.length > 0 && bytes.length <= maximum)
  const text = bytes.toString("utf8")
  const model = JSON.parse(text)
  // The Python serializer retains the fraction of 0.0 and 1.0.
  const normalized = text.replace(/"target":(\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?)(?=[,}])/,
    (_, number) => '"target":' + Number(number))
  check(JSON.stringify(model) === normalized &&
    Object.keys(model).sort().join(" ") === "close days deadline lineage shared_sha256 slots target")
  return { version: 1, boot, ...model }
}

export function run(folder, seed, boot, transfer = replay, clock = Date.now) {
  const path = join(folder, "portrait.json")
  const before = snapshot(folder, seed, boot, clock)
  if (current(path, before)) return
  const selected = hash(Buffer.from(JSON.stringify(before.row)))
  // Reuse the reviewed display math without changing the fixed one-module pipe.
  const field = read(installed ? "field.py" : "../aegis_display/project.py")
  const source = Buffer.concat([field, Buffer.from("\n"), read("projection.py")])
  const input = encode({ pins: pins(before.row.result) }, new Map([["projection.py", source]]),
    readObjects(join(folder, "shared"), before.row))
  try {
    const portrait = decode(transfer(input), boot)
    const { row, status, published, now } = snapshot(folder, seed, boot, clock)
    check(hash(Buffer.from(JSON.stringify(row))) === selected &&
      portrait.deadline === row.result.deadline && validPortrait(portrait, status, published, now))
    const body = JSON.stringify(portrait)
    check(Buffer.byteLength(body) <= maximum)
    write(path, body)
  } finally {
    input.fill(0)
  }
}

if (import.meta.main) {
  try {
    check(installed && process.argv.length === 3 && /^[1-9]\d{0,15}$/.test(process.argv[2]))
    run(root, json(join(support, "settings.json")).seed, Number(process.argv[2]))
  } catch {
    process.exitCode = 58
  }
}
