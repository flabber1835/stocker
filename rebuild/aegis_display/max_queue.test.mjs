import assert from "node:assert/strict"
import { mkdtempSync, rmdirSync, unlinkSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { DatabaseSync } from "node:sqlite"
import test from "node:test"
import { kinds, openQueue } from "./max_queue.mjs"

const phone = { endpoint: "phone", keys: { auth: "first" } }
const tablet = { endpoint: "tablet", keys: { auth: "second" } }
const minute = 60000

function fixture(t) {
  let time = Date.UTC(2026, 11, 29, 14)
  t.mock.method(Date, "now", () => time)
  const folder = mkdtempSync(join(tmpdir(), "max-queue-"))
  const path = join(folder, "queue.db")
  let queue = openQueue(path)
  t.after(() => {
    queue.close()
    unlinkSync(path)
    rmdirSync(folder)
  })
  return {
    path,
    queue,
    advance: ms => { time += ms },
    restart() {
      queue.close()
      return queue = openQueue(path)
    },
    exec(statement) {
      const db = new DatabaseSync(path)
      try { db.exec(statement) } finally { db.close() }
    }
  }
}

function observe(queue, tick = 0, events = [], active = []) {
  return queue.observe({ tick }, (_, snapshot) => ({ state: snapshot, events, active }))
}

function plans(queue, tick, planUntil, events = []) {
  queue.observe({ tick, planUntil }, (_, state) => ({ state, events, active: [] }))
}

async function drain(queue) {
  const sent = []
  const result = await queue.deliver(async ({ endpoint }, message) => {
    sent.push({ endpoint, message })
    return 201
  })
  assert.deepEqual(result, { sent: sent.length, failed: 0, expired: 0 })
  return sent.map(({ endpoint, message }) => {
    assert.deepEqual(message, { kind: message.kind, tag: "aegis-max-" + message.kind })
    return endpoint + "/" + message.kind
  })
}

test("first reading and each new enrollment send current incidents only, without replaying prior fills", async t => {
  const saved = fixture(t)
  const q = saved.queue
  const active = ["risk", "problem", "corporate"]
  q.subscribe(phone)
  observe(q, 1, ["fill"], active)
  assert.deepEqual(await drain(q), ["phone/risk", "phone/problem", "phone/corporate"])
  observe(q, 2, ["fill", "fill"], active)
  q.subscribe(phone)
  q.subscribe(tablet)
  const after = saved.restart()
  assert.deepEqual(await drain(after), ["phone/fill", "tablet/risk", "tablet/problem", "tablet/corporate"])
  const report = after.observe({}, (state, input) => {
    assert.deepEqual(state, { tick: 2 })
    assert.deepEqual(input, {})
    return { state, events: ["fill"], active }
  })
  assert.deepEqual(report.state, { tick: 2 })
  assert.deepEqual(await drain(after), [])
})

test("all generic notifications, pending coalescing, opposite cancellation and FIFO for distinct notices", async t => {
  const { queue: q } = fixture(t)
  q.subscribe(phone)
  observe(q)
  observe(q, 1, ["close", "plan", "exposure", "fill", "risk", "problem", "corporate"], ["risk", "problem", "corporate"])
  observe(q, 2, ["fill", "clear", "resolved"])
  assert.deepEqual(await drain(q), [
    "phone/close", "phone/plan", "phone/exposure", "phone/fill", "phone/clear", "phone/resolved"
  ])
  observe(q, 3, ["clear", "resolved"])
  observe(q, 4, ["corporate", "risk"], ["corporate", "risk"])
  assert.deepEqual(await drain(q), ["phone/corporate", "phone/risk"])
  observe(q, 5, ["problem", "corporate"], ["problem", "corporate"])
  observe(q, 6, [], ["problem"])
  assert.deepEqual(await drain(q), ["phone/problem"])
  assert.deepEqual([...kinds].sort(),
    ["clear", "close", "corporate", "exposure", "fill", "plan", "problem", "resolved", "risk", "test"])
})

test("test button enforces per-device cooldown across restarts, key rotation and opt out", async t => {
  const saved = fixture(t)
  const q = saved.queue
  assert.equal(q.test(phone.endpoint), false)
  q.subscribe(phone)
  q.subscribe(tablet)
  assert.equal(q.test(phone.endpoint), true)
  assert.equal(q.test(phone.endpoint), false)
  assert.equal(q.test(tablet.endpoint), true)
  q.unsubscribe(tablet.endpoint)
  assert.equal(q.has(tablet.endpoint), false)
  assert.deepEqual(await drain(q), ["phone/test"])
  const restarted = saved.restart()
  restarted.subscribe({ ...phone, keys: { auth: "rotated" } })
  saved.advance(minute - 1)
  assert.equal(restarted.test(phone.endpoint), false)
  saved.advance(1)
  assert.equal(restarted.test(phone.endpoint), true)
  assert.deepEqual(await drain(restarted), ["phone/test"])
})

test("retry backoff, final unconfirmed state and later acceptance remain scoped to device and topic", async t => {
  const saved = fixture(t)
  const q = saved.queue
  q.subscribe(phone)
  q.subscribe(tablet)
  observe(q)
  observe(q, 1, ["problem"], ["problem"])
  async function reject() { throw { statusCode: 200 } }
  assert.deepEqual(await q.deliver(async device => device.endpoint === "phone" ? reject() : 201),
    { sent: 1, failed: 1, expired: 0 })
  const again = saved.restart()
  saved.advance(minute - 1)
  assert.deepEqual(await drain(again), [])
  saved.advance(1)
  assert.equal((await again.deliver(async () => 503)).failed, 1)
  saved.advance(5 * minute - 1)
  assert.deepEqual(await drain(again), [])
  saved.advance(1)
  assert.equal(again.unconfirmed("phone"), false)
  assert.equal((await again.deliver(async () => "201")).failed, 1)
  assert.equal(again.unconfirmed("phone"), true)
  assert.equal(again.unconfirmed("tablet"), false)
  saved.advance(minute)
  const final = saved.restart()
  assert.deepEqual(await drain(final), [])
  observe(final, 2, ["fill"], ["problem"])
  assert.deepEqual(await drain(final), ["phone/fill", "tablet/fill"])
  assert.equal(final.unconfirmed("phone"), true)
  observe(final, 3, ["resolved"])
  assert.deepEqual(await drain(final), ["phone/resolved", "tablet/resolved"])
  assert.equal(final.unconfirmed("phone"), false)
})

test("expired work and a notice expiring mid-batch cannot reach the provider", async t => {
  const saved = fixture(t)
  const q = saved.queue
  q.subscribe(phone)
  observe(q)
  observe(q, 1, ["close", "fill"])
  saved.advance(10 * minute - 1)
  const calls = []
  await q.deliver(async (_, { kind }) => {
    calls.push(kind)
    saved.advance(1)
    return 201
  })
  assert.deepEqual(calls, ["close"])
  const after = saved.restart()
  assert.equal((await after.deliver(async () => 201)).failed, 1)
  assert.deepEqual(await drain(after), [])
  assert.equal(after.unconfirmed("phone"), true)
  after.unsubscribe("phone")
  after.subscribe(phone)
  assert.equal(after.unconfirmed("phone"), false)
})

test("a withdrawn or replaced plan cancels retries, including stale unconfirmed delivery", async t => {
  const saved = fixture(t)
  const q = saved.queue
  q.subscribe(phone)
  const day = "2026-12-29"
  plans(q, 0, null)
  plans(q, 1, day, ["plan"])
  const attempts = []
  const reject = async (_, notice, opening) => {
    attempts.push([notice.kind, opening])
    return 500
  }
  await q.deliver(reject)
  assert.deepEqual(attempts, [["plan", day]])
  plans(q, 2, null, ["problem"])
  saved.advance(minute)
  assert.deepEqual(await drain(q), ["phone/problem"])
  plans(q, 3, day, ["plan"])
  plans(q, 4, "2026-12-30")
  assert.deepEqual(await drain(q), [])
  plans(q, 5, day, ["plan"])
  await q.deliver(reject)
  saved.advance(minute)
  await q.deliver(reject)
  saved.advance(5 * minute)
  await q.deliver(reject)
  assert.equal(q.unconfirmed("phone"), true)
  plans(q, 6, null)
  plans(q, 7, day)
  assert.equal(q.unconfirmed("phone"), false)
})

test("no stale plan push or delivery warning when the exact opening passes during delivery", async t => {
  const saved = fixture(t)
  const q = saved.queue
  q.subscribe(phone)
  saved.advance(30 * minute - 1)
  plans(q, 0, null)
  plans(q, 1, "2026-12-29", ["close", "plan", "exposure"])
  const sent = []
  await q.deliver(async (_, notice, ...args) => {
    sent.push([notice.kind, ...args])
    saved.advance(1)
    return 201
  })
  assert.deepEqual(sent, [["close"], ["exposure"]])
  const restarted = saved.restart()
  assert.deepEqual(await drain(restarted), [])
  assert.equal(restarted.unconfirmed("phone"), false)
})

test("stale plans expire before counting failures even on restart, with daylight saving time", async t => {
  const saved = fixture(t)
  const q = saved.queue
  q.subscribe(phone)
  saved.advance(Date.parse("2027-06-21T13:20:00Z") - Date.now())
  plans(q, 0, null)
  plans(q, 1, "2027-06-21", ["plan"])
  saved.advance(10 * minute)
  const after = saved.restart()
  assert.deepEqual(await drain(after), [])
  assert.equal(after.unconfirmed("phone"), false)
  plans(after, 2, "2027-06-22", ["plan"])
  await after.deliver(async () => 0)
  saved.advance(minute)
  await after.deliver(async () => 0)
  saved.advance(5 * minute)
  await after.deliver(async () => 0)
  assert.equal(after.unconfirmed("phone"), true)
  saved.advance(Date.parse("2027-06-22T13:30:00Z") - Date.now())
  assert.equal(after.unconfirmed("phone"), false)
})

test("an actionable corporate event keeps an unresolved problem retry and a new device gets only active issues", async t => {
  const saved = fixture(t)
  const q = saved.queue
  q.subscribe(phone)
  observe(q)
  observe(q, 1, ["problem"], ["problem"])
  await q.deliver(async () => 503)
  observe(q, 2, ["corporate"], ["corporate"])
  q.subscribe(tablet)
  assert.deepEqual(await drain(q), ["phone/corporate", "tablet/corporate"])
  saved.advance(minute)
  assert.deepEqual(await drain(q), ["phone/problem"])
  observe(q, 3, ["resolved"])
  assert.deepEqual(await drain(q), ["phone/resolved", "tablet/resolved"])
})

test("a pending success cannot erase a newer exhausted alert, and a second worker cannot repeat a claim", async t => {
  const saved = fixture(t)
  const q = saved.queue
  const other = openQueue(saved.path)
  try {
    q.subscribe(phone)
    observe(q)
    observe(q, 1, ["fill"])
    const token = Promise.withResolvers()
    const first = q.deliver(() => token.promise)
    assert.deepEqual(await drain(other), [])
    observe(other, 2, ["fill"])
    await other.deliver(async () => 0)
    saved.advance(minute)
    await other.deliver(async () => 0)
    saved.advance(5 * minute)
    await other.deliver(async () => 0)
    token.resolve(201)
    await first
    assert.equal(q.unconfirmed("phone"), true)
    observe(q, 3, ["fill"])
    assert.deepEqual(await drain(q), ["phone/fill"])
    assert.equal(other.unconfirmed("phone"), false)
  } finally { other.close() }
})

test("failed or malformed reductions cannot commit the new cursor or a partial batch", async t => {
  const saved = fixture(t)
  const q = saved.queue
  q.subscribe(phone)
  observe(q)
  const state = { tick: 3 }
  for (const bad of [{ active: ["test"] }, { events: ["test"] }, { events: ["outside"] },
                     { events: Array(33).fill("fill") }, { active: Array(4).fill("risk") },
                     { state: null }, { state: [] }, { state: { x: "x".repeat(65536) } }]) {
    assert.throws(() => q.observe({}, () => ({ state, active: [], events: [], ...bad })))
  }
  saved.exec("CREATE TRIGGER fail BEFORE INSERT ON pending WHEN NEW.kind='plan' BEGIN SELECT RAISE(ABORT,'stop'); END")
  assert.throws(() => observe(q, 1, ["close", "plan"]))
  saved.exec("DROP TRIGGER fail")
  assert.deepEqual(await drain(q), [])
  q.observe({}, previous => {
    assert.deepEqual(previous, { tick: 0 })
    return { state, events: ["fill"], active: [] }
  })
  assert.deepEqual(await drain(q), ["phone/fill"])
})

test("storage isolation, version refusal and enrollment limits", t => {
  const saved = fixture(t)
  const q = saved.queue
  assert.throws(() => openQueue("relative.db"))
  assert.throws(() => q.subscribe({ endpoint: "" }))
  assert.throws(() => q.subscribe({ ...phone, extra: "x".repeat(8192) }))
  for (let n = 0; n < 32; ++n) q.subscribe({ endpoint: "device-" + n })
  assert.throws(() => q.subscribe(phone))
  q.subscribe({ endpoint: "device-0", keys: { auth: "new" } })
  assert.equal(q.has("device-31"), true)
  assert.equal(q.has("device-0"), true)
  saved.exec("PRAGMA user_version=2")
  assert.throws(() => openQueue(saved.path), /version/)
  for (const id of [0, 12]) {
    saved.exec("PRAGMA application_id=" + id)
    assert.throws(() => openQueue(saved.path), /Aegis Max/)
  }
})

test("permanent provider errors retire the matching generation only, including overlapping workers", async t => {
  const saved = fixture(t)
  const q = saved.queue
  const other = openQueue(saved.path)
  try {
    q.subscribe(phone)
    q.subscribe(tablet)
    observe(q)
    observe(q, 1, ["fill"])
    const calls = []
    async function send({ endpoint }) {
      calls.push(endpoint)
      if (endpoint === "phone") {
        other.subscribe({ ...phone, keys: { auth: "rotated" } })
        return 410
      }
      throw { statusCode: 404 }
    }
    await Promise.all([q.deliver(send), other.deliver(send)])
    assert.deepEqual(calls.sort(), ["phone", "tablet"])
    assert.equal(q.has("phone"), true)
    assert.equal(q.has("tablet"), false)
    observe(q, 2, ["fill", "close"])
    assert.equal((await q.deliver(async () => 410)).expired, 1)
    assert.equal(q.has("phone"), false)
  } finally { other.close() }
})

test("claims survive restart, final interruption remains unconfirmed and no older reply clears a newer fill", async t => {
  const saved = fixture(t)
  const first = saved.queue
  first.subscribe(phone)
  observe(first)
  observe(first, 1, ["fill"])
  const hold = Promise.withResolvers()
  const old = first.deliver(() => hold.promise)
  const q = saved.restart()
  hold.resolve(200)
  await assert.rejects(old)
  assert.deepEqual(await drain(q), [])
  saved.advance(minute)
  await q.deliver(async () => 500)
  saved.advance(5 * minute)
  const pending = Promise.withResolvers()
  const last = q.deliver(() => pending.promise)
  const restart = saved.restart()
  pending.resolve(201)
  await assert.rejects(last)
  assert.equal(restart.unconfirmed("phone"), true)
  assert.deepEqual(await drain(restart), [])
  observe(restart, 2, ["fill"])
  const late = Promise.withResolvers()
  const sending = restart.deliver(() => late.promise)
  observe(restart, 3, ["fill"])
  late.resolve(201)
  await sending
  assert.deepEqual(await drain(restart), ["phone/fill"])
  assert.equal(restart.unconfirmed("phone"), false)
})
