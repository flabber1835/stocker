// Separate one-use program. The installed support worker never imports it.
import { lstatSync, readFileSync, readdirSync, realpathSync } from "node:fs"
import { join, resolve } from "node:path"
import { fileURLToPath } from "node:url"

const program = "C:\\ProgramData\\AegisMaxRoth568"
const installed = fileURLToPath(import.meta.url) === join(program, "promotion.mjs")
const base = new URL(installed ? "../AegisMaxRoth55/watch568/" : "./", import.meta.url)
const { budget, check, decode, hash, limit, remaining } = await import(new URL("pipe.mjs", base))
const { adopt, json, load, pins } = await import(new URL("store.mjs", base))
const approval = Object.freeze({
  release: "b83252c7bb460d87e0a5d5cc08eed7495213f1e2882ac5b218b750081dbbe326",
  witness: "1c648c093db3ba0d121f1d70020e527216f473e86d08b37b09cd3fcf32c0e305"
})

function read(folder, name, max) {
  const path = join(folder, name)
  const stat = lstatSync(path)
  check(stat.isFile() && stat.nlink === 1 && stat.size > 0 && stat.size <= max &&
    realpathSync.native(path) === resolve(path))
  const data = readFileSync(path)
  check(data.length === stat.size)
  return data
}

function custody({ root, capture, proof, review, output, seed }, release, anchor) {
  const sum = name => hash(read(root, name, 1 << 20))
  check(hash(Buffer.from(sum("current.json") + "|" + sum("published.json"))) === release.selection &&
    !readdirSync(root).some(name => /\.(pending|ahead)$/i.test(name)))
  check(readdirSync(output).join("|") === "promotion.claim" &&
    read(output, "promotion.claim", 32).equals(Buffer.from(release.run)))
  const manifest = read(proof, "release.json", 8192)
  const record = read(review, "watch.code", 1024)
  check(hash(manifest) === anchor.release && hash(record) === anchor.witness)
  const old = JSON.parse(manifest), witness = JSON.parse(record)
  check(old.sid === release.sid && old.engine === release.engine && old.run !== release.run &&
    readdirSync(review).sort().join("|") === "watch.claim|watch.code" &&
    read(review, "watch.claim", 32).equals(Buffer.from(old.run)))
  check(witness.result === "R567|WATCH|63|60" && witness.close === "2026-12-31" &&
    witness.held === true && witness.admitted === false && witness.trading === false &&
    witness.books === 63 && witness.voters === 60 && seed.close === "2026-12-30" &&
    seed.lineage === witness.previous && seed.shared_sha256 === witness.prior_shared)
  const receipt = read(capture, "review.json", 4096)
  check(hash(receipt) === old.receipt && readdirSync(capture).sort().join("|") ===
    "capture.claim|capture.code|review.bin|review.json")
  const saved = JSON.parse(receipt)
  check(saved.claim === old.claim && read(capture, "capture.claim", 32).equals(Buffer.from(old.claim)) &&
    read(capture, "capture.code", 1280).equals(Buffer.from(saved.report)) &&
    saved.held === true && saved.admitted === false && saved.trading === false &&
    saved.digest === witness.frame && saved.captured === witness.close &&
    JSON.stringify(pins(saved.selected)) === JSON.stringify(pins(seed)))
  const wire = read(capture, "review.bin", limit)
  check(hash(wire) === saved.sha256)
  return { wire, saved, witness }
}

// The frozen original receipt authenticates the entire wire. The detached
// build independently produces the same native digest and journal lineage.
export function promote(paths, release, anchor = approval, exchange) {
  check(!installed || (anchor === approval && !exchange))
  const { root, seed } = paths
  const current = load(root, seed)
  const prior = json(join(root, "published.json"))
  check(current.source === "seed" && prior.source === "seed" && prior.held === true &&
    prior.trading === false && JSON.stringify(pins(prior)) === JSON.stringify(pins(seed)))
  const { wire, saved, witness } = custody(paths, release, anchor)
  const { files, result } = decode(wire, "collect")
  check([...files.keys()].join(" ") === "context.json day.json observation.gz" &&
    result.digest === witness.frame && result.captured === witness.close && result.report === saved.report)
  const day = JSON.parse(files.get("day.json"))
  check(day.session === witness.close && day.digest === witness.observation &&
    day.receipt_sha256 === witness.receipt && hash(files.get("context.json")) === witness.supplement)
  const expected = { ...witness, next: "2027-01-04", deadline: Date.parse("2027-01-04T21:45:00Z") }
  const confirm = () => {
    custody(paths, release, anchor)
    check(JSON.stringify(load(root, seed)) === JSON.stringify(current))
    remaining()
  }
  return adopt(root, seed, files, expected, confirm, exchange)
}

if (import.meta.main) {
  try {
    const [, , pin, ms] = process.argv
    check(installed && process.argv.length === 4 && /^[a-f0-9]{64}$/.test(pin) && /^[1-9]\d{0,6}$/.test(ms))
    budget(Number(ms))
    const data = read(program, "release.json", 8192)
    check(hash(data) === pin)
    const privateDir = id => "C:\\Users\\AegisSvc\\AppData\\Local\\AegisMaxRoth" + id
    const { seed } = json(fileURLToPath(new URL("../settings.json", base)))
    promote({ root: privateDir(55), output: privateDir(568), seed, capture: privateDir(533),
      proof: "C:\\ProgramData\\AegisMaxRoth567", review: privateDir(567) }, JSON.parse(data))
  } catch { process.exitCode = 1 }
}
