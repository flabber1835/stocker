import {subscription,transport} from "./push.mjs"

export async function configure(env) {
  const path = env.STOCKER_PUSH_DATABASE
  if (!path) return null
  const {openAlerts} = await import("./alert_journal.mjs")
  const webPush = (await import("web-push")).default
  return {...transport(env,webPush), journal:openAlerts(path)}
}

export async function enrollment(req,reply,origin,push) {
  const {url,method,headers} = req
  const json = data => reply(200,JSON.stringify(data),"application/json")
  if (!push) return reply(404)
  if (url === "/alerts.json" && method === "GET") return json({key:push.key})
  if (!["/alerts/status","/alerts/subscribe","/alerts/unsubscribe"].includes(url))
    return reply(404)
  if (method !== "POST") return reply(405)
  if (headers.origin !== origin || headers["content-type"] !== "application/json") return reply(403)
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > 8192) return reply(413)
    chunks.push(chunk)
  }
  let device
  try { device = subscription(JSON.parse(Buffer.concat(chunks).toString("utf8"))) }
  catch { return reply(400) }
  if (url === "/alerts/subscribe") push.journal.subscribe(device)
  if (url === "/alerts/unsubscribe") push.journal.unsubscribe(device.endpoint)
  return json({subscribed:push.journal.has(device.endpoint),
               deliveryUnconfirmed:push.journal.unconfirmed(device.endpoint)})
}

export function monitor(push,read,report) {
  let reading = false, sending = false
  return async () => {
    if (reading) return
    reading = true
    try {
      let view
      try { view = await read() } catch { view = null }
      push.journal.observe(view)
    } catch { report("Check local notification journal"); return }
    finally { reading = false }
    if (sending) return
    sending = true
    try {
      const counts = await push.journal.deliver(push.send)
      if (counts.failed || counts.expired) report("Check browser push delivery")
    } catch { report("Check local notification journal") }
    finally { sending = false }
  }
}
