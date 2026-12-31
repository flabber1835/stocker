// One operator-requested observation. No writer access to the selected generation.
import { spawnSync } from "node:child_process"
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const installed = "C:\\ProgramData\\AegisMaxRoth56"
const support = "C:\\ProgramData\\AegisMaxRoth55"
const root = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth55"
const here = fileURLToPath(new URL(".", import.meta.url))
const library = [installed, "C:\\ProgramData\\AegisMaxRoth59"].includes(here.slice(0, -1)) ? "./" : "../aegis_roth/"
const { check, command, encode, hash } = await import(library + "pipe.mjs")
const { json, load, pins, readObjects } = await import(library + "store.mjs")

const moduleBytes = name => readFileSync(new URL(name, import.meta.url))
const fields = (value, names) => Object.keys(value).sort().join(" ") === names
const ids = value => JSON.stringify(pins(value))

export function launch(mode) {
  check(["project", "observe", "session", "opening"].includes(mode))
  // Keep the verified 5.5 isolation options. Only the observer has a network.
  const offline = mode === "project"
  const role = offline ? "restore" : "collect"
  const args = command(role)
  const limit = args.indexOf("/usr/bin/timeout")
  check(limit > 0 && args[limit + 3] === (offline ? "960s" : "1200s") &&
    args.at(-3) === "-c" && args.at(-1) === role && args.includes("--net") === offline)
  if (!offline) args[limit + 3] = "90s"
  args.splice(-2, 2, moduleBytes("entry.py").toString("utf8").replaceAll("\r\n", "\n"), mode)
  return args
}

export function exchange(mode, input) {
  try {
    const child = spawnSync("C:\\Windows\\System32\\wsl.exe", launch(mode), {
      stdio: ["pipe", "pipe", "ignore"], windowsHide: true, input,
      timeout: mode === "project" ? 1_000_000 : 115_000,
      maxBuffer: mode === "project" ? 524288 : mode === "opening" ? 8192 : 1024,
      env: { SystemRoot: "C:\\Windows", WSL_UTF8: "1" }
    })
    check(!child.error && child.status === 0 && child.stdout.length > 0)
    return child.stdout
  } finally { input.fill(0) }
}

export function guard(row, published, status, boot, now) {
  const market = row.result
  check(fields(status, "books boot bound close due held nonce observed source target trading version voters") &&
    typeof status.nonce === "string" && /^[a-f0-9]{32}$/.test(status.nonce) &&
    Number.isSafeInteger(boot) && boot > 0 && status.boot === boot &&
    status.version === 1 && Number.isSafeInteger(status.observed) &&
    boot <= status.observed && status.observed <= now && now - status.observed < 150000 &&
    status.held === true && status.bound === false && status.trading === false &&
    status.close === market.close && status.due === market.close && status.target === market.target &&
    status.voters === market.voters && status.books === market.books && status.source === row.source &&
    published.held === true && published.trading === false && published.source === row.source &&
    ids(published) === ids(market) && now < market.deadline)
}

export function snapshot(seed, boot) {
  const row = load(root, seed)
  guard(row, json(join(root, "published.json")), json(join(root, "status.json")), boot, Date.now())
  return row
}

export function checkModel(raw, market) {
  check(Buffer.isBuffer(raw) && raw.length > 0 && raw.length <= 524288)
  const model = JSON.parse(raw)
  check(ids(model) === ids(market) && model.next === market.next && model.deadline === market.deadline &&
    typeof model.target === "string" && Number(model.target) === market.target &&
    Array.isArray(model.assets) && model.assets.length >= 1 && model.assets.length <= 21 &&
    model.assets.filter(asset => asset.symbol === "BIL").length === 1)
  return model.assets.length
}

function code(names) {
  return new Map(names.map(name => [name, moduleBytes(name)]))
}

export function run(read, objects, request, transfer = exchange) {
  const row = read()
  const initial = hash(Buffer.from(JSON.stringify(row)))
  const unchanged = () => check(hash(Buffer.from(JSON.stringify(read()))) === initial)
  const model = transfer("project", encode({ pins: pins(row.result) }, code(["projection.py"]), objects(row)))
  const intended = checkModel(model, row.result)
  unchanged()
  const { expected, provider } = request
  check(typeof expected === "string" && /^[A-Za-z0-9]{6,32}$/.test(expected) &&
    fields(provider, "key secret") && [provider.key, provider.secret].every(v => typeof v === "string"))
  const size = Buffer.alloc(4)
  size.writeUInt32BE(model.length)
  const header = encode({ expected, provider }, code(["observer.py", "sizing.py"]))
  let result
  try {
    result = JSON.parse(transfer("observe", Buffer.concat([header, size, model])))
  } finally { header.fill(0) }
  unchanged()
  check(fields(result, "assets equities funding identity obligations orders positions reason result roth sleeve") &&
    Number.isInteger(result.assets) && result.assets >= 0 && result.assets <= intended &&
    (result.result === "blocked" || (result.result === "observed" && result.assets === intended)))
  if (result.funding === "illustrated") {
    check(result.equities === intended - 1 && result.sleeve === (row.result.target < 1))
  }
  return { ...result, close: row.result.close, intended, held: true, trading: false, bound: false,
    settlement: "unknown", marginAgreement: "unknown", liveLimit: "unset" }
}

function main() {
  check(here === installed + "\\" && process.argv.length === 2)
  const raw = readFileSync(0)
  try {
    check(raw.length > 0 && raw.length < 8192)
    const input = JSON.parse(raw)
    const { seed, build } = json(join(support, "settings.json"))
    check(fields(input, "boot expected provider support") && input.support === build)
    const report = run(() => snapshot(seed, input.boot), row => readObjects(join(root, "shared"), row), input)
    process.stdout.write(JSON.stringify(report))
  } finally { raw.fill(0) }
}

if (import.meta.main) {
  try { main() } catch { process.exitCode = 56 }
}
