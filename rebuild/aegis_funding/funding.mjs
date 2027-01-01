// One held observation. No Session publication, opening claim, cache or order path.
import { lstatSync, readFileSync } from "node:fs"
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const program = "C:\\ProgramData\\AegisMaxRoth520"
const local = "C:\\Users\\AegisSvc\\AppData\\Local"
const installed = fileURLToPath(import.meta.url) === join(program, "funding.mjs")
const location = (source, name, release = "59") => new URL(
  (installed ? "../AegisMaxRoth" + release : "../" + source) + "/" + name, import.meta.url)
const { check, encode, execute, hash } = await import(location("aegis_roth", "pipe.mjs"))
const { json, pins, readObjects } = await import(location("aegis_roth", "store.mjs"))
const { snapshot, launch, checkModel } = await import(location("aegis_ira", "runner.mjs"))
const { bells } = await import(location("aegis_corona", "bells.mjs"))
const projectionReader = await import(installed ? "../AegisMaxRoth55/watch568/pipe.mjs" : "../aegis_roth/pipe.mjs")
const bytes = x => Buffer.from(JSON.stringify(x))
const digest = v => typeof v === "string" && /^[0-9a-f]{64}$/.test(v) && v !== "0".repeat(64)
function fields(value, names) {
  const keys = names.split(" ")
  return value && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key))
}

class IdentityConflict extends Error {}
export const exitCode = error => error instanceof IdentityConflict ? 61 : 64

export function command(mode) {
  check(["project", "size", "read"].includes(mode))
  const args = launch(mode === "read" ? "session" : "project")
  const pos = args.indexOf("/usr/bin/timeout")
  check(pos > 0 && args.includes("--net") === (mode !== "read"))
  args[pos + 3] = mode === "size" ? "18s" : "63s"
  if (mode === "project") return projectionReader.readerCommand(args)
  const guest = readFileSync(new URL("./funding_entry.py", import.meta.url), "utf8").replaceAll("\r\n", "\n")
  const entry = args.at(-2)
  const marker = 'if __name__ == "__main__":'
  const start = entry.indexOf(marker)
  check(start > entry.indexOf("def main():") && start === entry.lastIndexOf(marker))
  args[args.length - 2] = entry.slice(0, start) + guest + "\n\n" + entry.slice(start)
  return args
}

function transfer(mode, input, limit) {
  return execute(command(mode), mode === "project" ? projectionReader.readerInput(input) : input,
    mode === "project" ? 524288 : 1024, limit)
}

function modules(...names) {
  return new Map(names.map(name => {
    const release = name === "projection" ? "59" : ["funding", "sizing"].includes(name) ? "520" : "515"
    return [name + ".py", readFileSync(location("aegis_ira", name + ".py", release))]
  }))
}

function guest(call, mode, header, code, body) {
  const prefix = encode(header, code)
  try {
    const size = Buffer.alloc(4)
    size.writeUInt32BE(body.length)
    const raw = call(mode, Buffer.concat([prefix, size, body]))
    check(Buffer.isBuffer(raw) && raw.length > 0 && raw.length <= 1024)
    const result = JSON.parse(raw)
    check(raw.equals(bytes(result)))
    return result
  } finally { prefix.fill(0) }
}

function references(model, deadline) {
  const { assets, close, next, shared_sha256, lineage, receipt } = model
  check(model.blocked === false && digest(receipt) && model.marks && typeof model.marks === "object" &&
    !Array.isArray(model.marks) && new Set(assets.map(a => a.id)).size === assets.length &&
    new Set(assets.map(a => a.symbol)).size === assets.length)
  const all = Object.values(model.marks)
  const marks = assets.map(({ id, symbol }, i) => {
    check(fields(assets[i], "id symbol") && typeof id === "string" &&
      /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id) && /[1-9a-f]/.test(id) &&
      typeof symbol === "string" && /^[A-Z][A-Z0-9.]{0,14}$/.test(symbol))
    const matches = all.filter(m => m.asset_id === id || m.symbol === symbol)
    const mark = matches[0]
    check(matches.length === 1 && fields(mark, "asset_id symbol raw_close session") &&
      mark.asset_id === id && mark.symbol === symbol && mark.session === close &&
      typeof mark.raw_close === "string" && /^[0-9]{1,11}(?:\.[0-9]{1,9})?$/.test(mark.raw_close) &&
      /[1-9]/.test(mark.raw_close))
    return mark
  })
  const body = bytes({ assets, basis: "prior-close-v1", close, next, deadline, shared_sha256, lineage, receipt, marks })
  check(body.length <= 8192)
  return body
}

function interval({ close, next, confirmed }, market) {
  const day = stamp => new Date(stamp).toISOString().slice(0, 10)
  const prior = bells(Date.parse(close + "T00:00:00Z"))
  check(prior?.open === false && day(prior.at) === close)
  const closing = bells(prior.at)
  check(closing?.open && confirmed >= closing.at + 2700000)
  const opening = bells(closing.at)
  check(opening?.open === false && day(opening.at) === next &&
    market.deadline === bells(opening.at)?.at + 2700000)
  const before = confirmed < opening.at
  check(before || confirmed >= opening.at + 120000)
  return { window: before ? "preopen" : "opening",
    expires: Math.min(confirmed + 300000, before ? opening.at : opening.at + 900000) }
}

export function inspect(request, io) {
  const { expected, provider, owner, boot, support } = request
  check(fields(request, "mode expected provider owner boot support") && request.mode === "funding" &&
    typeof expected === "string" && /^[A-Za-z0-9]{6,32}$/.test(expected) &&
    fields(provider, "key secret") && typeof provider.key === "string" && /^[A-Za-z0-9]{8,128}$/.test(provider.key) &&
    typeof provider.secret === "string" && /^[!-~]{8,256}$/.test(provider.secret) &&
    typeof support === "string" && /^[a-f0-9]{40}$/.test(support) &&
    fields(owner, "cash settled clear confirmed close next shared_sha256 lineage") &&
    owner.clear === true && owner.settled === true && typeof owner.cash === "string" &&
    /^(?:0|[1-9][0-9]{0,15})\.[0-9]{2}$/.test(owner.cash) && owner.cash !== "0.00" &&
    Number.isSafeInteger(boot) && boot > 0 && Number.isSafeInteger(owner.confirmed) && boot <= owner.confirmed &&
    digest(owner.lineage) && digest(owner.shared_sha256))
  const row = io.read()
  const market = row.result
  check(row.source === "independent" && bytes(pins(owner)).equals(bytes(pins(market))) && owner.next === market.next)
  const selected = hash(bytes(row))
  const { expires, window } = interval(owner, market)
  let last = owner.confirmed
  function current() {
    check(hash(bytes(io.read())) === selected)
    const now = io.clock()
    check(Number.isSafeInteger(now) && now >= last && now < expires)
    return last = now
  }
  function call(mode, input) {
    try {
      const limit = Math.min(mode === "size" ? 25000 : 70000, expires - current())
      return io.transfer(mode, input, limit)
    } finally { input.fill(0) }
  }
  current()
  const raw = call("project", encode({ pins: pins(market) }, modules("projection"), io.objects(row)))
  const count = checkModel(raw, market)
  const model = JSON.parse(raw)
  check(model.blocked === false)
  const sizing = guest(call, "size", { cash: owner.cash }, modules("sizing"), raw)
  check(fields(sizing, "funding equities sleeve") && sizing.funding === "illustrated" &&
    sizing.equities === count - 1 && sizing.sleeve === (market.target < 1) && (sizing.equities || sizing.sleeve))
  const deadline = Math.min(expires, current() + 65000)
  const result = guest(call, "read", { expected, provider, owner },
    modules("observer", "session", "evidence", "funding"), references(model, deadline))
  if (result?.conflict === true) throw new IdentityConflict()
  check(current() < deadline && fields(result, "matched missing window") && result.matched === true &&
    [0, 2, 4, 6].includes(result.missing) && result.window === window)
  return { version: 1, held: true, trading: false, bound: false, matched: true,
    missing: result.missing, window, equities: sizing.equities, sleeve: sizing.sleeve }
}

function absent(path) {
  check(lstatSync(path, { throwIfNoEntry: false }) === undefined)
}

function main() {
  check(installed && process.argv.length === 2)
  const raw = readFileSync(0)
  try {
    check(raw.length > 0 && raw.length <= 8192)
    const request = JSON.parse(raw)
    check(bytes(request).equals(raw))
    const { seed, build } = json("C:\\ProgramData\\AegisMaxRoth55\\settings.json")
    check(request.support === build)
    const output = inspect(request, {
      clock: Date.now, transfer,
      objects: row => readObjects(join(local, "AegisMaxRoth55", "shared"), row),
      read() {
        for (const release of ["59", "511", "515", "520"]) {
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
