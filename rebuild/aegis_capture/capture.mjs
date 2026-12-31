// One held collection, with the installed writer's protocol but no write or publication path.
import { lstatSync, readdirSync, readFileSync, readSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const installed = fileURLToPath(import.meta.url) === "C:\\ProgramData\\AegisMaxRoth532\\capture.mjs"
const base = new URL(installed ? "../AegisMaxRoth55/" : "../aegis_roth/", import.meta.url)
const support = fileURLToPath(base)
const storage = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth55"
const begin = Date.parse("2026-12-31T22:20:00Z")
const cutoff = Date.parse("2027-01-01T04:35:00Z")
const maximum = 2047

function stdin() {
  const raw = Buffer.alloc(maximum + 1)
  try {
    let used = 0
    while (used < raw.length) {
      const n = readSync(0, raw, used, raw.length - used)
      if (!n) break
      used += n
    }
    return raw.subarray(0, used)
  } catch (e) { raw.fill(0); throw e }
}

function providerInput(raw, check) {
  try {
    check(raw.length > 0 && raw.length <= maximum)
    const data = JSON.parse(raw)
    const { provider } = data
    check(raw.toString() === JSON.stringify(data) && Object.keys(data).join() === "provider" &&
      Object.keys(provider).sort().join() === "key,secret" &&
      [provider.key, provider.secret].every(v => typeof v === "string" && /^[!-~]{1,4096}$/.test(v)))
    return provider
  } finally { raw.fill(0) }
}

export async function inspect({ root, folder, input, clock, transfer, before }) {
  let stage = 90
  try {
    const { command, check, encode, hash } = await import(new URL("pipe.mjs", base))
    const { json, load, pins, readObjects } = await import(new URL("store.mjs", base))
    stage = 91
    const provider = providerInput(input(), check)
    stage = 92
    check(typeof before === "string" && /^[1-9][0-9]{12}$/.test(before))
    const latest = Number(before)
    check(latest > begin && latest <= cutoff)
    const start = clock()
    check(Number.isSafeInteger(start) && start >= begin && start < latest)
    stage = 93
    const selection = () => {
      const { seed } = json(join(folder, "settings.json"))
      const row = load(root, seed)
      const receipt = json(join(root, "published.json"))
      check(row.source === "seed" && row.result.close === "2026-12-30" && row.result.next === "2026-12-31" &&
        row.result.deadline === Date.parse("2026-12-31T21:45:00Z") &&
        receipt.source === "seed" && receipt.held === true && receipt.trading === false &&
        JSON.stringify(pins(receipt)) === JSON.stringify(pins(seed)))
      return { row, seal: hash(Buffer.from(JSON.stringify([row, receipt]))) }
    }
    const { row, seal } = selection()
    stage = 94
    const selected = pins(row.result)
    const unqueued = () => {
      check(!readdirSync(root).some(name => /\.(pending|ahead)$/i.test(name)))
      check(!lstatSync(join(root, "shared", row.result.next + ".sha256"), { throwIfNoEntry: false }))
    }
    unqueued()
    stage = 95
    const modules = new Map(["collect.py", "provider.py"].map(name => [name, readFileSync(join(folder, name))]))
    const issuer = "issuer-reference.json"
    const file = join(folder, issuer)
    const stat = lstatSync(file, { throwIfNoEntry: false })
    if (stat) {
      check(stat.isFile() && stat.nlink === 1 && stat.size > 0 && stat.size <= 10 << 20)
      const bytes = readFileSync(file)
      check(bytes.length === stat.size)
      modules.set(issuer, bytes)
    }
    const args = command("collect")
    const wrapper = readFileSync(new URL("./diagnose.py", import.meta.url), "utf8").replaceAll("\r\n", "\n")
    check(args.at(-3) === "-c" && args.at(-1) === "collect")
    args[args.length - 2] = "__name__='aegis_diagnostic'\n" + args.at(-2) + "\n" + wrapper
    stage = 96
    const shared = readObjects(join(root, "shared"), row)
    const frame = encode({ pins: selected, provider, probe: false }, modules, shared, new Map())
    try {
      stage = 99
      const unchanged = () => { unqueued(); check(selection().seal === seal) }
      unchanged()
      const launch = clock()
      check(Number.isSafeInteger(launch) && launch >= start && launch < latest)
      stage = 97
      const response = transfer(args, frame, 39, 1250000)
      stage = 98
      check(Buffer.isBuffer(response) && response.length <= 39)
      const code = response.toString("latin1")
      check(code === "C532.00" || /^C532\.(?:0[1-9]|[1-8][0-9])(?:\.[0-9]{2}-[1-9][0-9]{0,3}){0,4}$/.test(code))
      stage = 99
      unchanged()
      const finished = clock()
      check(Number.isSafeInteger(finished) && finished >= launch && finished < latest + 25 * 60000)
      return code
    } finally { frame.fill(0) }
  } catch { return "C532." + stage }
}

if (import.meta.main) {
  let result = "C532.90"
  if (installed && process.argv.length === 2) {
    try {
      const { budget, execute } = await import(new URL("pipe.mjs", base))
      budget(1260000)
      result = await inspect({ root: storage, folder: support, input: stdin, clock: Date.now,
        transfer: execute, before: process.env.AEGIS_CAPTURE_BEFORE })
    } catch {}
  }
  process.stdout.write(result)
}
