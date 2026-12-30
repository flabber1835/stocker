import test from "node:test"
import assert from "node:assert/strict"
import { mkdir, mkdtemp, readFile, realpath, unlink, writeFile, rmdir } from "node:fs/promises"
import { join } from "node:path"
import { tmpdir } from "node:os"
import { run } from "./watch.mjs"

const minute = 60_000
const start = Date.parse("2026-12-30T16:20:00Z")
const config = {
  origin: "https://host.test.ts.net:8444", installedAt: start - minute,
  heartbeat: "00000000-0000-4000-8000-000000000001",
  morning: "00000000-0000-4000-8000-000000000002",
  evening: "00000000-0000-4000-8000-000000000003"
}
const endpoint = kind => "https://hc-ping.com/" + config[kind]

async function setup(t) {
  const dir = await mkdtemp(join(await realpath(tmpdir()), "aegis-run-"))
  const root = join(dir, "watch")
  const backup = join(dir, "AegisMaxBackup")
  const file = join(root, "settings.json")
  const state = join(root, "state", "report.json")
  const receipts = join(backup, "receipts")
  const rows = new Set()
  for (const path of [root, join(root, "state"), backup, receipts]) await mkdir(path)
  t.after(async () => {
    for (const path of [...rows, state]) {
      try { await unlink(path) } catch (e) { if (e.code !== "ENOENT") throw e }
    }
    for (const path of [receipts, backup, join(root, "state"), root, dir]) await rmdir(path)
  })
  async function store(path, obj) {
    rows.add(path)
    await writeFile(path, JSON.stringify(obj))
  }
  await store(file, config)
  const calls = []
  const controls = { up: true, accepted: true }
  function tick(minutes, args = []) {
    const now = start + minutes * minute
    return run(root, args, now, async (url, opts) => {
      calls.push(url)
      if (opts.method === "POST") return new Response(controls.accepted ? "OK" : "no")
      if (!controls.up) throw Error("unreachable")
      const data = { updated: new Date(now).toISOString().slice(0, 19) + "Z",
        healthAt: now - minute, issues: ["hold"], key: "B" + "a".repeat(86) }
      return new Response(JSON.stringify(data), {
        headers: { "cache-control": "no-store", "content-type": "application/json" }
      })
    })
  }
  async function complete() {
    const common = { name: "aegis-20261230T162002Z-0123456789abcdef.aegis", sha256: "a".repeat(64),
      bytes: 1000, utc: "2026-12-30T16:20:01.5000000Z", close: "2026-12-29", held: false, lineage: "b".repeat(64) }
    const result = { ...common, status: "verified", phase: "complete", mode: "Backup", stale: false,
      newer_evidence: false, opening: "2026-12-30", shadow: "2026-12-28", comparison: "offline",
      trading_enabled: false, verified_utc: "2026-12-30T16:21:01.0000000Z" }
    const split = { status: "verified", name: common.name, source_sha256: common.sha256,
      shared_sha256: "c".repeat(64), account_sha256: "d".repeat(64), close: common.close,
      lineage: common.lineage, recovery_hold: true, trading_enabled: false, completed_utc: result.verified_utc }
    await store(join(backup, "status.json"), { ...result, split })
    await store(join(receipts, common.name + ".split.json"), split)
    await store(join(receipts, common.name + ".json"), { ...common, status: "sealed" })
    await store(join(receipts, common.name + ".verified.json"), { ...result, phase: "drill" })
  }
  return { file, state, tick, controls, calls, complete }
}

test("commissioning does not arm backup checks or send a success for any channel", async t => {
  const { tick, calls, state } = await setup(t)
  assert.deepEqual(await tick(0, ["--check"]), { ready: true })
  assert.deepEqual(await tick(0, ["--probe-backups"]), { ready: true, morning: true, evening: true })
  assert.deepEqual(calls, [config.origin + "/alerts.json", endpoint("morning") + "/log", endpoint("evening") + "/log"])
  await assert.rejects(readFile(state), { code: "ENOENT" })
})

test("a hold is compatible with liveness, missed observations and lost acknowledgements never renew it", async t => {
  const { tick, calls, state, controls } = await setup(t)
  assert.equal((await tick(0)).heartbeat, "sent")
  assert.equal((await tick(4)).heartbeat, "current")
  assert.equal(calls.length, 2)
  controls.up = false
  assert.equal((await tick(5)).heartbeat, "unavailable")
  assert.equal(calls.length, 3)
  controls.up = true
  controls.accepted = false
  const missed = await tick(6)
  assert.equal(missed.lastHeartbeat, start)
  assert.equal(missed.ready, false)
  controls.accepted = true
  assert.equal((await tick(7)).lastHeartbeat, start + 7 * minute)
  assert.equal(calls.filter(c => c === endpoint("heartbeat")).length, 3)
  const saved = await readFile(state, "utf8")
  for (const value of Object.values(config).filter(v => typeof v === "string")) assert(!saved.includes(value))
  await assert.rejects(tick(3))
})

test("a matching morning restore works during a dashboard outage and cannot satisfy evening", async t => {
  const { tick, controls, complete, calls } = await setup(t)
  controls.up = false
  assert.equal((await tick(0)).backup, "waiting")
  await complete()
  controls.accepted = false
  assert.equal((await tick(2)).backup, "undelivered")
  controls.accepted = true
  const ack = await tick(3)
  assert.equal(ack.backup, "success")
  assert.equal(ack.ready, false)
  assert.equal((await tick(4)).backup, "success")
  assert.equal((await tick(530)).backup, "waiting")
  assert.equal((await tick(560)).backup, "fail")
  assert.equal((await tick(561)).backup, "fail")
  assert.deepEqual(calls.filter(c => c.startsWith("https://hc-ping.com/")),
    [endpoint("morning"), endpoint("morning"), endpoint("evening") + "/fail"])
})

test("a missing first run triggers failure at the deadline and retries only until acknowledged", async t => {
  const { tick, controls, calls } = await setup(t)
  assert.equal((await tick(29)).backup, "waiting")
  controls.accepted = false
  assert.equal((await tick(30)).backup, "undelivered")
  controls.accepted = true
  assert.equal((await tick(31)).backup, "fail")
  assert.equal((await tick(32)).ready, false)
  assert.deepEqual(calls.filter(s => s.startsWith(endpoint("morning"))), Array(2).fill(endpoint("morning") + "/fail"))
})

test("invalid invocations, corrupt state and overlapping channels fail before any request", async t => {
  const { tick, calls, file, state } = await setup(t)
  for (const args of [["--send"], ["--check", "extra"]]) await assert.rejects(tick(0, args))
  for (const bad of [{ morning: config.heartbeat }, { extra: "unknown" }, { installedAt: start + 1 }]) {
    await writeFile(file, JSON.stringify({ ...config, ...bad }))
    await assert.rejects(tick(0))
  }
  await writeFile(file, JSON.stringify(config))
  await writeFile(state, "{}")
  await assert.rejects(tick(0))
  assert.deepEqual(calls, [])
})
