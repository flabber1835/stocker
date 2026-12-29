// Private Aegis Max delivery state. The caller validates subscriptions and reduces verified inputs.
import { isAbsolute } from "node:path"
import { DatabaseSync } from "node:sqlite"
import { eastern } from "./readout.mjs"

export const kinds = Object.freeze([
  "close", "plan", "exposure", "risk", "clear", "fill", "corporate", "problem", "resolved", "test"
])
const current = ["risk", "problem", "corporate"]
const replaces = {
  risk: ["clear"], clear: ["risk"], problem: ["resolved"], corporate: ["resolved"],
  resolved: ["problem", "corporate"]
}
const minute = 60000
const retries = [minute, 5 * minute]
const lifetime = 10 * minute
const application = 0x4d415851 // MAXQ

function beforeOpen(day, now) {
  // Reducers without plan semantics may omit this field. A withdrawn plan explicitly sets null.
  return day === undefined || (typeof day === "string" && /^\d{4}-\d\d-\d\d$/.test(day) &&
    eastern(now) < day + "T09:30")
}

export function openQueue(path) {
  if (!isAbsolute(path)) throw new TypeError("Expected an absolute private queue path")
  const db = new DatabaseSync(path)
  const statements = new Map()
  function sql(query) {
    if (!statements.has(query)) statements.set(query, db.prepare(query))
    return statements.get(query)
  }

  function write(action) {
    db.exec("BEGIN IMMEDIATE")
    try {
      const result = action()
      db.exec("COMMIT")
      return result
    } catch (error) {
      if (db.isTransaction) db.exec("ROLLBACK")
      throw error
    }
  }

  try {
    db.exec("PRAGMA busy_timeout=1500; PRAGMA foreign_keys=ON; PRAGMA synchronous=FULL; PRAGMA trusted_schema=OFF;")
    write(() => {
      const id = sql("PRAGMA application_id").get().application_id
      if (id === application) {
        if (sql("PRAGMA user_version").get().user_version !== 1) throw Error("Unknown queue version")
        return
      }
      if (id || sql("SELECT 1 FROM sqlite_schema LIMIT 1").get()) throw Error("Expected an Aegis Max queue")
      db.exec(`
        CREATE TABLE devices (
          id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint TEXT UNIQUE NOT NULL,
          subscription TEXT NOT NULL, next_test INTEGER NOT NULL);
        CREATE TABLE pending (
          id INTEGER PRIMARY KEY AUTOINCREMENT, device INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
          kind TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, due INTEGER NOT NULL, expires INTEGER NOT NULL,
          UNIQUE(device,kind));
        CREATE TABLE unconfirmed (
          device INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
          kind TEXT NOT NULL, notice INTEGER NOT NULL, PRIMARY KEY(device,kind));
        CREATE TABLE cursor (id INTEGER PRIMARY KEY, data TEXT NOT NULL, active TEXT NOT NULL);
        INSERT INTO cursor VALUES(1,'null','[]');
        PRAGMA application_id=${application};
        PRAGMA user_version=1;`)
    })
  } catch (error) {
    db.close()
    throw error
  }

  function has(endpoint) {
    return !!sql("SELECT 1 FROM devices WHERE endpoint=?").get(endpoint)
  }
  function cursor() {
    return JSON.parse(sql("SELECT data FROM cursor WHERE id=1").get().data)
  }
  function opening() {
    const state = cursor()
    return state?.pausedPlan ?? state?.planUntil
  }
  function discardPlan() {
    sql("DELETE FROM pending WHERE kind='plan'").run()
    sql("DELETE FROM unconfirmed WHERE kind='plan'").run()
  }
  function unconfirmed(endpoint) {
    return sql("SELECT kind FROM unconfirmed u JOIN devices d ON d.id=u.device WHERE d.endpoint=?")
      .all(endpoint).some(row => row.kind !== "plan" || beforeOpen(opening(), Date.now()))
  }
  function enqueue(device, kind) {
    const now = Date.now()
    for (const old of replaces[kind] ?? [])
      sql("DELETE FROM pending WHERE device=? AND kind=?").run(device, old)
    // One current notice per kind. A fresh id fences a delayed response to a superseded notice.
    sql("INSERT OR REPLACE INTO pending(device,kind,due,expires) VALUES(?,?,?,?)")
      .run(device, kind, now, now + lifetime)
  }

  function unsubscribe(endpoint) {
    sql("DELETE FROM devices WHERE endpoint=?").run(endpoint)
  }
  function subscribe(device) {
    const value = JSON.stringify(device)
    const { endpoint } = device
    if (typeof endpoint !== "string" || !endpoint || Buffer.byteLength(value) > 8192)
      throw new RangeError("Invalid subscription")
    write(() => {
      const old = sql("SELECT subscription,next_test FROM devices WHERE endpoint=?").get(endpoint)
      if (old?.subscription === value) return
      if (old) unsubscribe(endpoint)
      if (sql("SELECT count(*) AS n FROM devices").get().n >= 32) throw new RangeError("Device limit reached")
      const row = sql("INSERT INTO devices(endpoint,subscription,next_test) VALUES(?,?,?)")
        .run(endpoint, value, old?.next_test ?? 0)
      for (const kind of JSON.parse(sql("SELECT active FROM cursor WHERE id=1").get().active))
        enqueue(row.lastInsertRowid, kind)
    })
  }

  function test(endpoint) {
    return write(() => {
      const now = Date.now()
      const row = sql("UPDATE devices SET next_test=? WHERE endpoint=? AND next_test<=? RETURNING id")
        .get(now + minute, endpoint, now)
      if (!row) return false
      enqueue(row.id, "test")
      return true
    })
  }

  function observe(snapshot, reduce) {
    return write(() => {
      const previous = sql("SELECT data,active FROM cursor WHERE id=1").get()
      const prior = JSON.parse(previous.data)
      const oldOpening = prior?.pausedPlan ?? prior?.planUntil
      const result = reduce(prior, snapshot)
      const { state, active, events } = result
      const data = JSON.stringify(state)
      if (!state || typeof state !== "object" || Array.isArray(state) || Buffer.byteLength(data) > 65536 ||
          !Array.isArray(active) || active.length > current.length || !active.every(k => current.includes(k)) ||
          !Array.isArray(events) || events.length > 32 || !events.every(k => k !== "test" && kinds.includes(k)))
        throw Error("Invalid notification state")
      const saved = JSON.stringify(active)
      const ready = beforeOpen(state.planUntil, Date.now())
      const retained = state.pausedPlan ?? state.planUntil
      if (!beforeOpen(retained, Date.now()) || retained !== oldOpening) discardPlan()
      if (previous.data === data && previous.active === saved) return result
      sql("UPDATE cursor SET data=?,active=? WHERE id=1").run(data, saved)
      // The initial reading establishes a baseline. Late subscribers only see active conditions.
      const fresh = new Set(previous.data === "null" ? active : events)
      if (!ready) fresh.delete("plan")
      for (const kind of current) {
        // A corporate incident can also be masking an unresolved general problem.
        if (kind === "problem" && active.includes("corporate")) continue
        if (!active.includes(kind)) sql("DELETE FROM pending WHERE kind=?").run(kind)
      }
      if (fresh.size) {
        for (const { id } of sql("SELECT id FROM devices ORDER BY id").all())
          for (const kind of fresh) enqueue(id, kind)
      }
      return result
    })
  }

  // Claim just before sending. A second worker can neither double-claim nor send to a retired device.
  function claim({ id, device, kind, tries }) {
    return write(() => {
      const now = Date.now()
      if (kind === "plan" && cursor()?.pausedPlan) return false
      const planUntil = kind === "plan" ? opening() : undefined
      if (!beforeOpen(planUntil, now)) {
        discardPlan()
        return false
      }
      const row = sql("UPDATE pending SET tries=tries+1,due=? WHERE id=? AND tries=? AND due<=? AND expires>?")
        .run(now + (retries[tries] ?? 0), id, tries, now, now)
      if (!row.changes) return false
      if (tries === retries.length) {
        // A crash during the last network call leaves an explicit unconfirmed warning.
        sql("INSERT OR REPLACE INTO unconfirmed VALUES(?,?,?)").run(device, kind, id)
        sql("DELETE FROM pending WHERE id=?").run(id)
      }
      return { planUntil }
    })
  }

  function accepted({ id, device, kind }) {
    write(() => {
      sql("DELETE FROM pending WHERE id=?").run(id)
      for (const topic of [kind, ...(replaces[kind] ?? [])])
        sql("DELETE FROM unconfirmed WHERE device=? AND kind=? AND notice<=?").run(device, topic, id)
    })
  }

  async function deliver(send, allowPlan = () => true) {
    const result = { sent: 0, failed: 0, expired: 0 }
    const due = write(() => {
      const now = Date.now()
      if (!beforeOpen(opening(), now)) discardPlan()
      sql("INSERT OR REPLACE INTO unconfirmed SELECT device,kind,id FROM pending WHERE expires<=?").run(now)
      result.failed = sql("DELETE FROM pending WHERE expires<=?").run(now).changes
      return sql("SELECT p.*,d.subscription FROM pending p JOIN devices d ON d.id=p.device WHERE p.due<=? ORDER BY p.id")
        .all(now)
    })
    for (const item of due) {
      const { device, kind, subscription } = item
      if (!kinds.includes(kind) || (kind === "plan" && !allowPlan())) continue
      const claimed = claim(item)
      if (!claimed) continue
      let status
      try {
        const target = JSON.parse(subscription)
        const notice = { kind, tag: "aegis-max-" + kind }
        status = kind === "plan" ? await send(target, notice, claimed.planUntil) : await send(target, notice)
      } catch (error) {
        if (error?.statusCode === 404 || error?.statusCode === 410) status = error.statusCode
      }
      if (status === 404 || status === 410) {
        // Re-enrolling the same endpoint allocates a new id and invalidates old claims.
        result.expired += sql("DELETE FROM devices WHERE id=?").run(device).changes
      } else if (Number.isInteger(status) && status >= 200 && status < 300) {
        accepted(item)
        ++result.sent
      } else ++result.failed
    }
    return result
  }
  return { has, unconfirmed, subscribe, unsubscribe, test, observe, deliver, close: () => db.close() }
}
