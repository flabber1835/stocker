// Linux protocol test only. No WSL, host job, provider or broker.
import assert from "node:assert/strict"
import { spawnSync } from "node:child_process"
import fs from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { fileURLToPath } from "node:url"
import { command, decode, encode, hash } from "../aegis_roth/pipe.mjs"
import { heldCommand, noticeCommand, spinCommand } from "./review.mjs"
import { wire } from "./synthetic.mjs"
import { seal } from "./vault.mjs"
import { checkedNotices, checkedSpin, verifyWitness } from "./witness.mjs"

const here = fileURLToPath(new URL(".", import.meta.url))
const one = "R548.ONE.63.60", two = "R548.TWO.63.60"

test("held wire crosses the staged Python loader and returns exact verifiable evidence", t => {
  const cwd = fs.realpathSync.native(fs.mkdtempSync(join(tmpdir(), "held-wire-")))
  t.after(() => fs.rmSync(cwd, { recursive: true }))
  const env = { PATH: process.env.PATH, LD_LIBRARY_PATH: process.env.LD_LIBRARY_PATH,
    LANG: "C.UTF-8", HOME: cwd, OPENBLAS_NUM_THREADS: "1", OMP_NUM_THREADS: "1" }
  function python(args, input, status = 0) {
    const child = spawnSync("python3", ["-IB", ...args], { cwd, env, input, timeout: 60000 })
    assert.ifError(child.error)
    assert.equal(child.status, status, child.stderr.toString())
    return child.stdout
  }
  python([join(here, "handoff_case.py")])
  const inputs = join(cwd, "guest", "inputs")
  const pins = JSON.parse(fs.readFileSync(join(inputs, "pins.json")))
  const shared = new Map(fs.readdirSync(join(inputs, "shared")).map(name =>
    [name, fs.readFileSync(join(inputs, "shared", name))]))
  const bytes = wire("Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate")
  const { files, result: { digest } } = decode(bytes, "collect")
  const claim = "7".repeat(32), folder = join(cwd, "capture")
  fs.mkdirSync(folder, { mode: 0o700 })
  fs.writeFileSync(join(folder, "capture.claim"), claim, { mode: 0o600 })
  seal(folder, pins, bytes, claim, decode)
  const receipt = fs.readFileSync(join(folder, "review.json"))
  const custody = { receipt, receiptSha256: hash(receipt), wire: bytes, selected: pins, claim }
  const code = new Map(), hashes = {}
  for (const name of ["difference.py", "rate.py", "rate_rule.py", "replay.py", "advance.py"]) {
    const data = fs.readFileSync(join(here, name === "advance.py" ? "../aegis_roth" : ".", name))
    code.set(name, data)
    hashes[name] = hash(data)
  }

  function exchange(result, actual = result, status = 0) {
    const build = result === "spin" ? spinCommand : result === "notices" ? noticeCommand : heldCommand
    const args = build(command, hashes, result)
    assert.ok(args.includes("--net"))
    const source = args.at(-2)
    // Replace only the WSL entry point. Exercise the generated run and loader verbatim.
    const tail = "\ntry:\n    main()\nexcept (Exception, KeyboardInterrupt):\n    sys.exit(1)\n"
    assert.ok(source.endsWith(tail))
    const program = source.slice(0, -tail.length) +
      "\nsys.path.insert(0, sys.argv[1])\nfrom handoff_case import exercise\nexercise(run, sys.argv[2])\n"
    return python(["-c", program, here, actual], encode({ pins, digest }, code, shared, files), status)
  }
  for (const result of [one, two]) {
    const response = exchange(result)
    assert.deepEqual(verifyWitness(response, { ...custody, result }), response)
  }
  assert.equal(exchange(one, two).toString(), "C552.20")
  // Still valid Python. Only the loader's hash check should reject this substitution.
  const replay = code.get("replay.py")
  code.set("replay.py", Buffer.concat([replay, Buffer.from("\n")]))
  assert.equal(exchange(two, two, 3).length, 0)
  code.set("replay.py", replay)
  const notices = fs.readFileSync(join(here, "notices.py"))
  code.set("notices.py", notices)
  hashes["notices.py"] = hash(notices)
  assert.equal(checkedNotices(exchange("notices")), "R553|T1:cash_dividends:2027-01-05:P:CHANGED:0001:rate=0.50>0.25")
  code.set("notices.py", Buffer.concat([notices, Buffer.from("\n")]))
  assert.equal(exchange("notices", "notices", 3).length, 0)
  code.set("notices.py", notices)
  const spin = fs.readFileSync(join(here, "spin.py"))
  code.set("spin.py", spin)
  hashes["spin.py"] = hash(spin)
  assert.equal(checkedSpin(exchange("spin")), "R554|MATCH|FYWY11DDDDM|FYAY11DDDDM|001000000000")
  code.set("spin.py", Buffer.concat([spin, Buffer.from("\n")]))
  assert.equal(exchange("spin", "spin", 3).length, 0)
})
