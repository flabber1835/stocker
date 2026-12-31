import { test } from "node:test"
import assert from "node:assert/strict"
import { guard, checkModel, launch, run } from "./runner.mjs"

const result = { close: "2026-12-30", next: "2026-12-31", deadline: 999999, target: 0.55,
  books: 63, voters: 60, shared_sha256: "1".repeat(64), lineage: "2".repeat(64) }
const row = { source: "seed", result }
const receipt = { ...result, held: true, trading: false, source: row.source }
const status = { close: result.close, target: result.target, books: result.books, voters: result.voters,
  held: true, trading: false, source: row.source, nonce: "a".repeat(32),
  due: result.close, version: 1, bound: false, observed: 600000, boot: 10000 }
const credentials = { expected: "00000007", provider: { key: "fake-key", secret: "fake-secret" } }
const model = { ...result, target: "0.55", assets: [{ symbol: "AAA" }, {symbol: "BIL"}] }
const report = { result: "observed", reason: "none", identity: true, roth: "owner", obligations: "unknown",
  positions: 0, orders: 0, assets: 2, funding: "illustrated", equities: 1, sleeve: true }
const bytes = value => Buffer.from(JSON.stringify(value))

test("only the observation process can reach a network", () => {
  assert.throws(() => launch("orders"))
  for (const mode of ["project", "observe"]) {
    const args = launch(mode)
    assert.equal(args.includes("--net"), mode === "project")
    assert.ok(args.includes(mode === "observe" ? "90s" : "960s"))
    assert.ok(args.includes("--no-new-privs"))
    assert.equal(args.at(-1), mode)
    assert.equal(args[1], "AegisRoth54")
  }
})

test("current boot, matching publication and live hold required", () => {
  guard(row, receipt, status, 10000, 600002)
  for (const change of [{held:1}, {bound:true}, {trading:true}, {due:result.next}, {version:2},
    {unexpected:0}, {nonce:undefined}, {nonce:"0"}, {nonce:"z".repeat(32)},
    {source:"independent"}, {target:0}, {observed:600003}, {observed:450002}, {boot:1}, {books:0}, {voters:0}])
    assert.throws(() => guard(row, receipt, {...status,...change}, 10000, 600002))
  for (const change of [{held:false}, {trading:true}, {close:result.next}, {source:"independent"}, {lineage:"9".repeat(64)}])
    assert.throws(() => guard(row, {...receipt,...change}, status, 10000, 600002))
  assert.throws(() => guard(row, receipt, {...status, observed:999999}, 10000, 999999))
})

test("model dates, lineage, exposure and BIL all checked before observation", () => {
  assert.equal(checkModel(bytes(model), result), 2)
  for (const change of [{close:"2026-12-29"}, {next:result.close}, {target:"0.5"}, {lineage:"a".repeat(64)},
    {shared_sha256:"b".repeat(64)}, {deadline:0}, {assets:[]}, {assets:[{symbol:"AAA"}]}])
    assert.throws(() => checkModel(bytes({...model,...change}), result))
})

test("only the second process gets the fictitious identity, only the first gets the archive", () => {
  const objects = () => new Map([["archive",Buffer.from("shared-marker")]])
  const read = () => row
  const calls = []
  function transfer(mode, input) {
    calls.push(mode)
    assert.equal(input.includes("shared-marker"), mode === "project")
    assert.equal(input.includes(credentials.provider.secret), mode === "observe")
    assert.equal(input.includes(credentials.expected), mode === "observe")
    return bytes(mode === "project" ? model : report)
  }
  const output = run(read, objects, credentials, transfer)
  assert.deepEqual(calls, ["project","observe"])
  assert.deepEqual(output, { ...report, close: result.close, held:true, bound:false, trading:false,
    intended:2, settlement:"unknown", marginAgreement:"unknown", liveLimit:"unset" })
  for (const at of [2, 3]) {
    calls.length = 0
    let i=0
    assert.throws(() => run(() => ++i === at ? {...row, source:"independent"} : row, objects, credentials, transfer))
    assert.equal(calls.length, at - 1)
  }
  for (const change of [{assets:1}, {equities:0}, {sleeve:false}, {amount:5}, {trading:true}, {secret:"x"}, {result:"ready"}]) {
    assert.throws(() => run(read, objects, credentials, mode => bytes(mode === "project" ? model : {...report,...change})))
  }
})
