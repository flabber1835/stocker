// The public web origin cannot choose a destination outside a push provider.
const providers = new Set([
  "fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"
])

function key(value, size) {
  if (typeof value !== "string" || !/^[A-Za-z0-9_-]{1,90}$/.test(value)) throw Error()
  const bytes = Buffer.from(value,"base64url")
  if (bytes.length !== size || bytes.toString("base64url") !== value ||
      (size === 65 && bytes[0] !== 4)) throw Error()
  return value
}

export function subscription(input) {
  const {endpoint,keys} = input
  if (typeof endpoint !== "string" || endpoint.length > 2048) throw Error()
  const url = new URL(endpoint)
  if (url.protocol !== "https:" || url.port || url.username || url.password || url.hash ||
      url.href !== endpoint || url.pathname === "/" ||
      !(providers.has(url.hostname) || /^[a-z0-9-]+\.notify\.windows\.com$/.test(url.hostname))) throw Error()
  return {endpoint,keys:{p256dh:key(keys.p256dh,65),auth:key(keys.auth,16)}}
}

export function transport(env,webPush) {
  const publicKey = key(env.STOCKER_PUSH_PUBLIC,65)
  const privateKey = key(env.STOCKER_PUSH_PRIVATE,32)
  const subject = env.STOCKER_PUSH_CONTACT
  if (typeof subject !== "string" || !/^mailto:[^@\s]+@[^@\s]+$/.test(subject)) throw Error()
  webPush.setVapidDetails(subject,publicKey,privateKey)
  async function send(device,{kind,tag}) {
    if (!["fill","problem","resolved"].includes(kind) ||
        tag !== (kind === "fill" ? "stocker-fill" : "stocker-health")) throw Error()
    const target = subscription(device)
    try {
      const result = await webPush.sendNotification(target,JSON.stringify({kind,tag}),
        {TTL:600,timeout:10000,urgency:"normal"})
      return result.statusCode
    } catch (error) {
      return Number.isInteger(error?.statusCode) ? error.statusCode : 0
    }
  }
  return {key:publicKey,send}
}
