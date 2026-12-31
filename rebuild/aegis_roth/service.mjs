import { randomBytes } from "node:crypto"
import { readFileSync } from "node:fs"
import { join, dirname } from "node:path"
import { fileURLToPath } from "node:url"
import { check, transact } from "./pipe.mjs"
import { json, load, nextPublication, pins, readObjects, restore, seedMarket, update, write } from "./store.mjs"
import { createDisplay, probe } from "./display.mjs"

const folder = dirname(fileURLToPath(import.meta.url))
const root = "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth55"

export function observation(row, boot, observed) {
  check(Number.isSafeInteger(boot) && boot > 0 && boot <= observed)
  const { books, voters, close, next, deadline, target } = row.result
  return { version: 1, observed, boot, nonce: randomBytes(16).toString("hex"), held: true, bound: false,
    trading: false, books, voters, close, due: observed >= deadline ? next : close, target, source: row.source }
}

function privateInput() {
  const raw = readFileSync(0)
  try {
    check(raw.length > 0 && raw.length <= 16384)
    return JSON.parse(raw.toString("utf8"))
  } finally { raw.fill(0) }
}

async function notify(slot) {
  const { signal, validateId } = await import("./network.mjs")
  const ids = privateInput()
  check(Object.keys(ids).sort().join(" ") === "evening heartbeat morning" &&
    new Set(Object.values(ids).map(validateId)).size === 3)
  check(await signal(ids[slot], "success"))
}

async function run([action, option, ...extra]) {
  check(folder === "C:\\ProgramData\\AegisMaxRoth55" && !extra.length)
  const { origin, login, seed } = json(join(folder, "settings.json"))
  const config = { root, origin, login }
  if (action === "Display") {
    createDisplay(config).listen(8186, "127.0.0.1")
    return
  }
  if (action === "Seed") return seedMarket(root, seed)
  if (action === "Market") {
    const provider = privateInput()
    return update(root, seed, () => provider)
  }
  const row = load(root, seed)
  if (action === "Probe") {
    const { result } = transact("collect", pins(row.result), new Map(), new Map(), privateInput(), true)
    check(result.status === "observed" && result.close === row.result.close)
    return
  }
  if (action === "Inspect") {
    check(["manual", "close", "morning", "evening"].includes(option))
    const selected = nextPublication(root, seed, row, option !== "close")
    readObjects(join(root, "shared"), selected ?? row)
    if (selected) console.log(selected.result.shared_sha256)
    return
  }
  if (action === "Restore") {
    check(/^[a-f0-9]{32}$/.test(option))
    restore(join(root, option), nextPublication(root, seed, row, true))
    return
  }
  if (action === "Observe") {
    readObjects(join(root, "shared"), row)
    const receipt = json(join(root, "published.json"))
    check(receipt.shared_sha256 === row.result.shared_sha256 && receipt.lineage === row.result.lineage &&
      receipt.close === row.result.close && receipt.held === true && receipt.trading === false)
    const sample = observation(row, Number(option), Date.now())
    write(join(root, "status.json"), JSON.stringify(sample))
    check(await probe(config))
    await notify("heartbeat")
    return
  }
  check(action === "Backup" && ["morning", "evening"].includes(option) && Date.now() < row.result.deadline)
  await notify(option)
}

if (import.meta.main) {
  try {
    await run(process.argv.slice(2))
  } catch {
    process.exitCode = 1
  }
}
