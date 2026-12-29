// Private Aegis Max delivery. No trading credentials or order API.
import { createECDH, ECDH } from "node:crypto"
import { open } from "node:fs/promises"
import { basename, dirname, join } from "node:path"
import { subscription } from "../mobile/push.mjs"
import { reduce } from "./max_events.mjs"
import { openQueue, kinds } from "./max_queue.mjs"
import { eastern } from "./readout.mjs"

function device(raw) {
  const entry = subscription(raw)
  ECDH.convertKey(Buffer.from(entry.keys.p256dh, "base64url"), "prime256v1")
  return entry
}

export function sender(env, contact, webPush) {
  const key = env.AEGIS_MAX_PUSH_PUBLIC
  const secret = env.AEGIS_MAX_PUSH_PRIVATE
  if (typeof contact !== "string" || !/^[^\s@]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63}$/.test(contact) ||
      typeof secret !== "string" || !/^[\w-]{43}$/.test(secret)) throw Error("Invalid Aegis Max sender")
  const pair = createECDH("prime256v1")
  pair.setPrivateKey(Buffer.from(secret, "base64url"))
  if (pair.getPublicKey().toString("base64url") !== key) throw Error("Invalid Aegis Max key pair")
  const vapidDetails = { subject: "mailto:" + contact, publicKey: key, privateKey: secret }
  async function send(target, { kind, tag }, opening) {
    if (!kinds.includes(kind) || tag !== "aegis-max-" + kind) throw Error("Unknown alert")
    const recipient = device(target)
    let TTL = 600
    if (kind === "plan" && opening !== undefined) {
      const now = Date.now()
      const et = eastern(now)
      if (!opening || et >= opening + "T09:30") return 204
      if (et.startsWith(opening + "T")) {
        const [hour, minute] = et.slice(11).split(":").map(Number)
        TTL = Math.max(0, Math.min(TTL, (570 - hour * 60 - minute) * 60 - new Date(now).getUTCSeconds() - 5))
      }
    }
    try {
      const urgent = kind === "problem" || kind === "corporate" || kind === "risk"
      const response = await webPush.sendNotification(recipient, JSON.stringify({ kind, tag }),
        { TTL, timeout: 10000, urgency: urgent ? "high" : "normal", vapidDetails })
      return response.statusCode
    } catch (error) {
      return [404, 410].includes(error?.statusCode) ? error.statusCode : 0
    }
  }
  return { key, send }
}

export async function configure(env, config) {
  if (env.AEGIS_MAX_PUSH !== "1") return null
  const state = dirname(config.path)
  const root = dirname(state)
  if (basename(state) !== "state" || basename(config.path) !== "view.json" || basename(root) !== "AegisMax")
    throw Error("Invalid Aegis Max installation")
  const library = (await import("web-push")).default
  const transport = sender(env, config.secContact, library)
  return { ...transport, health: join(state, "health.json"),
    queue: openQueue(join(root, "push", "queue", "aegis.sqlite")) }
}

export async function readHealth(path) {
  const file = await open(path, "r")
  try {
    const info = await file.stat()
    if (!info.isFile() || info.size > 4096) return null
    return JSON.parse(await file.readFile("utf8"))
  } finally {
    await file.close()
  }
}

export function monitor(push, readView, readStatus = () => readHealth(push.health)) {
  let reading, sending = false, latest, missedHold = false
  const unavailable = { issues: ["monitor"], updated: null, healthAt: null }
  let status = unavailable
  async function observe() {
    latest = null
    try {
      const [view, health] = await Promise.all([readView, readStatus].map(async read => {
        try { return await read() } catch { return null }
      }))
      const now = Date.now()
      if (health?.issues?.includes?.("hold")) missedHold = true
      const result = push.queue.observe({ view, health, now, missedHold }, reduce)
      latest = result.state
      missedHold = false
      // A failed read leaves the previous worker issues in the reducer. Do
      // not present its cached timestamp as fresh evidence of a hold.
      status = {
        issues: latest.issues,
        updated: new Date(now).toISOString().slice(0, 19) + "Z",
        healthAt: latest.issues.includes("monitor") ? null : latest.healthAt
      }
    } catch {
      status = unavailable
    }
  }
  function baseline() {
    reading ??= observe().finally(() => { reading = null })
    return reading
  }
  async function tick() {
    await baseline()
    if (sending) return
    sending = true
    try {
      await push.queue.deliver(push.send, () => Boolean(latest?.planUntil))
    } catch {
      status = unavailable
    } finally { sending = false }
  }
  async function applyStatus(view) {
    if (view.paper?.plan.status !== "ready") return
    await baseline()
    if (!latest?.planUntil || latest.planUntil !== view.nextOpen || latest.paperAt !== Date.parse(view.paper.observed)
        || latest.viewAt !== Date.parse(view.observed)) {
      view.paper.plan = { status: "blocked", opening: view.nextOpen, orders: [] }
    }
  }
  return { tick, baseline, applyStatus, status: () => status }
}

const actions = new Set(["/alerts/subscribe", "/alerts/unsubscribe", "/alerts/status", "/alerts/test"])
export async function route(req, reply, origin, push, cycle) {
  const json = result => reply(200, JSON.stringify(result), "application/json")
  if (req.url === "/alerts.json") {
    if (req.method !== "GET") return reply(405)
    return json({ key: push.key, ...cycle.status() })
  }
  if (!actions.has(req.url)) return reply(404)
  if (req.method !== "POST") return reply(405)
  if (req.headers.origin !== origin || req.headers["content-type"] !== "application/json") return reply(403)
  if (Number(req.headers["content-length"]) > 8192) return reply(413)
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > 8192) return reply(413)
    chunks.push(chunk)
  }
  let subscription
  try { subscription = device(JSON.parse(Buffer.concat(chunks).toString("utf8"))) }
  catch { return reply(400) }
  const { endpoint } = subscription
  const queue = push.queue
  if (req.url === "/alerts/subscribe") {
    await cycle.baseline()
    if (!cycle.status().updated) return reply(503)
    queue.subscribe(subscription)
  }
  if (req.url === "/alerts/unsubscribe") queue.unsubscribe(endpoint)
  const subscribed = queue.has(endpoint)
  const queued = req.url === "/alerts/test" && subscribed && queue.test(endpoint)
  if (queued || req.url === "/alerts/subscribe") void cycle.tick()
  return json({ subscribed, deliveryUnconfirmed: subscribed && queue.unconfirmed(endpoint), queued })
}
