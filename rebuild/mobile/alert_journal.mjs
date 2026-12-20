// Server-side delivery state only. The caller validates subscriptions and current views.
import {isAbsolute} from "node:path"
import {DatabaseSync} from "node:sqlite"
import {openingUntil} from "./view.mjs"

const devices = 32
const capacity = 2048
const delays = [60000, 300000, 300000]

export function openAlerts(absolutePath) {
  if (!isAbsolute(absolutePath)) throw new TypeError("Private absolute path required")
  const db = new DatabaseSync(absolutePath)
  const statements = new Map()
  function sql(query) {
    if (!statements.has(query)) statements.set(query,db.prepare(query))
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
    db.exec(`PRAGMA busy_timeout=1500;
      PRAGMA foreign_keys=ON;
      PRAGMA synchronous=FULL;
      CREATE TABLE IF NOT EXISTS devices (
        id INTEGER PRIMARY KEY AUTOINCREMENT, endpoint TEXT UNIQUE NOT NULL,
        subscription TEXT NOT NULL, problem INTEGER NOT NULL DEFAULT 0, ready INTEGER NOT NULL DEFAULT 0);
      CREATE TABLE IF NOT EXISTS pending (
        id INTEGER PRIMARY KEY AUTOINCREMENT, device INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
        topic TEXT NOT NULL, kind TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0,
        due INTEGER NOT NULL DEFAULT 0, UNIQUE(device,topic));
      CREATE TABLE IF NOT EXISTS unconfirmed (
        device INTEGER NOT NULL REFERENCES devices(id) ON DELETE CASCADE, topic TEXT NOT NULL,
        notice INTEGER NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(device,topic));
      INSERT OR IGNORE INTO unconfirmed SELECT device,topic,id,kind FROM pending WHERE tries>=${delays.length};
      CREATE TABLE IF NOT EXISTS fills (id TEXT PRIMARY KEY, day TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS cursor (
        id INTEGER PRIMARY KEY, stamp INTEGER NOT NULL, lost INTEGER NOT NULL, retired TEXT NOT NULL);
      INSERT OR IGNORE INTO cursor VALUES(1,-1,0,'');`)
  } catch (error) {
    db.close()
    throw error
  }

  function has(endpoint) {
    return !!sql("SELECT 1 FROM devices WHERE endpoint=?").get(endpoint)
  }
  function unconfirmed(endpoint) {
    return !!sql("SELECT 1 FROM unconfirmed u JOIN devices d ON d.id=u.device WHERE d.endpoint=?").get(endpoint)
  }
  function subscribe(subscription) {
    const data = JSON.stringify(subscription)
    const {endpoint} = subscription
    if (Buffer.byteLength(data) > 8192) throw new RangeError("Subscription too large")
    write(() => {
      if (!has(endpoint) && sql("SELECT count(*) AS n FROM devices").get().n >= devices)
        throw new RangeError("Device limit reached")
      sql(`INSERT INTO devices(endpoint,subscription) VALUES(?,?)
           ON CONFLICT(endpoint) DO UPDATE SET subscription=excluded.subscription`).run(endpoint,data)
    })
  }
  function unsubscribe(endpoint) {
    sql("DELETE FROM devices WHERE endpoint=?").run(endpoint)
  }

  function remember(fills,retired) {
    if (fills.length > capacity) throw new RangeError("Fill batch too large")
    let fresh = false
    for (const {id,day} of fills) {
      if (day > retired && sql("INSERT OR IGNORE INTO fills VALUES(?,?)").run(id,day).changes) fresh = true
    }
    const days = sql("SELECT day,count(*) AS n FROM fills GROUP BY day ORDER BY day DESC").all()
    let total = 0
    for (const [i,{day,n}] of days.entries()) {
      total += n
      if (n > capacity) throw new RangeError("Fill day too large")
      if (i >= 10 || total > capacity) {
        sql("DELETE FROM fills WHERE day<=?").run(day)
        sql("UPDATE cursor SET retired=? WHERE id=1").run(day)
        break
      }
    }
    return fresh
  }

  function observe(view) {
    write(() => {
      const state = sql("SELECT * FROM cursor WHERE id=1").get()
      const stamp = view ? Date.parse(view.observed) : state.stamp
      if (view && (stamp < state.stamp || (stamp === state.stamp && state.lost))) return
      if (view && openingUntil(view) && view.health.every(c => c.ok)) {
        // Neither a resolved incident nor a new fill baseline until final verification.
        sql("UPDATE cursor SET stamp=?,lost=0 WHERE id=1").run(stamp)
        return
      }
      const problem = Number(!view?.plan || !view.fills || view.health.some(c => !c.ok))
      const enqueue = sql("INSERT OR REPLACE INTO pending(device,topic,kind) VALUES(?,?,?)")
      const fresh = view?.fills && remember(view.fills,state.retired)
      for (const device of sql("SELECT id,problem,ready FROM devices").all()) {
        if (device.problem !== problem) enqueue.run(device.id,"health",problem ? "problem" : "resolved")
        if (device.ready && fresh) enqueue.run(device.id,"fill","fill")
      }
      sql("UPDATE devices SET problem=?, ready=max(ready,?)").run(problem,Number(!!view?.fills))
      sql("UPDATE cursor SET stamp=?,lost=? WHERE id=1").run(stamp,Number(!view))
    })
  }

  async function deliver(send) {
    const result = {sent:0,failed:0,expired:0}
    const due = sql(`SELECT p.*,d.subscription FROM pending p JOIN devices d ON d.id=p.device
                     WHERE p.due<=? AND p.tries<? ORDER BY p.id`).all(Date.now(),delays.length)
    for (const {id,device,kind,topic,tries,subscription} of due) {
      // A second worker or a replaced notification may have taken this job.
      const claim = sql(`UPDATE pending SET tries=tries+1,due=? WHERE id=? AND tries=?
                         AND EXISTS(SELECT 1 FROM devices WHERE id=? AND subscription=?)`)
      const final = tries+1 === delays.length
      const claimed = write(() => {
        if (!claim.run(Date.now()+delays[tries],id,tries,device,subscription).changes) return false
        if (final) sql("INSERT OR REPLACE INTO unconfirmed VALUES(?,?,?,?)").run(device,topic,id,kind)
        return true
      })
      if (!claimed) continue
      let status
      try {
        status = await send(JSON.parse(subscription),{kind,tag:"stocker-"+topic})
      } catch (error) {
        if (error?.statusCode === 404 || error?.statusCode === 410) status = error.statusCode
      }
      if (status === 404 || status === 410) {
        sql("DELETE FROM devices WHERE id=? AND subscription=?").run(device,subscription)
        ++result.expired
      } else {
        const sent = Number.isInteger(status) && status >= 200 && status < 300
        if (sent || final) write(() => {
          sql("DELETE FROM pending WHERE id=?").run(id)
          if (sent) sql(`DELETE FROM unconfirmed WHERE device=? AND topic=? AND notice<=?
                         AND EXISTS(SELECT 1 FROM devices WHERE id=? AND subscription=?)`)
            .run(device,topic,id,device,subscription)
        })
        if (sent) ++result.sent
        else ++result.failed
      }
    }
    return result
  }
  return {subscribe,unsubscribe,has,unconfirmed,observe,deliver,close:() => db.close()}
}
