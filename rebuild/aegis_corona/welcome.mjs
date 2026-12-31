// Empty Web Push only. The installed worker supplies the fixed welcome text.
// No subscriptions, account details or client-specified content are persisted.
import { createECDH, createHash, createPrivateKey, sign } from "node:crypto"

const encode = value => Buffer.from(JSON.stringify(value)).toString("base64url")
const endpoints = [
  /^https:\/\/web\.push\.apple\.com\/[A-Za-z0-9_~.:%=-]+$/,
  /^https:\/\/fcm\.googleapis\.com\/(?:fcm\/send|wp)\/[A-Za-z0-9_:.=-]+$/,
  /^https:\/\/updates\.push\.services\.mozilla\.com\/wpush\/v\d+\/[A-Za-z0-9_~.=-]+$/
]

function signer(scalar, subject) {
  const raw = Buffer.from(scalar, "base64")
  if (raw.length !== 32 || raw.toString("base64") !== scalar) throw Error("Welcome unavailable")
  const pair = createECDH("prime256v1")
  pair.setPrivateKey(raw)
  const point = pair.getPublicKey()
  const key = point.toString("base64url")
  const privateKey = createPrivateKey({ format: "jwk", key: {
    kty: "EC", crv: "P-256", d: raw.toString("base64url"),
    x: point.subarray(1, 33).toString("base64url"), y: point.subarray(33).toString("base64url")
  } })
  const tokens = new Map()
  function authorization(aud) {
    const now = Math.floor(Date.now() / 1000)
    const saved = tokens.get(aud)
    if (saved && saved.exp > now + 60) return saved.value
    const exp = now + 7200
    const message = encode({ typ: "JWT", alg: "ES256" }) + "." + encode({ aud, exp, sub: subject })
    const signature = sign("sha256", Buffer.from(message), { key: privateKey, dsaEncoding: "ieee-p1363" })
    const value = "vapid t=" + message + "." + signature.toString("base64url") + ", k=" + key
    tokens.set(aud, { value, exp })
    return value
  }
  return { key, authorization }
}

async function readEndpoint(req, key) {
  const h = req.headersDistinct
  if (h["content-type"]?.length !== 1 || h["content-type"][0] !== "application/json" ||
      h["content-encoding"] || h["transfer-encoding"] || h["content-length"]?.length !== 1 ||
      !(Number(h["content-length"][0]) <= 2304)) return null
  const chunks = []
  let size = 0
  for await (const chunk of req) {
    size += chunk.length
    if (size > 2304) return null
    chunks.push(chunk)
  }
  const raw = Buffer.concat(chunks).toString("utf8")
  const data = JSON.parse(raw)
  const url = data?.endpoint
  if (size !== Number(h["content-length"][0]) || JSON.stringify(data) !== raw || data?.key !== key ||
      Object.keys(data).length !== 2 || typeof url !== "string" || url.length > 2048 ||
      !endpoints.some(re => re.test(url)) || new URL(url).href !== url) return null
  return url
}

export function createWelcome(origin, scalar, send = fetch) {
  let sender
  try { sender = signer(scalar, origin + "/") } catch { return null }
  const { key, authorization } = sender
  const claimed = new Set()
  async function welcome(req) {
    let endpoint
    try { endpoint = await readEndpoint(req, key) } catch { return 400 }
    if (!endpoint) return 400
    const id = createHash("sha256").update(endpoint).digest("hex")
    if (claimed.has(id)) return 204
    if (claimed.size >= 32) return 429
    // Reserve before delivery. A timeout is ambiguous and must not create a second welcome.
    claimed.add(id)
    try {
      const response = await send(endpoint, {
        method: "POST", redirect: "error", credentials: "omit", signal: AbortSignal.timeout(8000),
        headers: { Authorization: authorization(new URL(endpoint).origin), TTL: "300",
          Urgency: "normal", Topic: "aegis-palace-welcome" },
        body: new Uint8Array(0)
      })
      await response.body?.cancel()
      return [200, 201, 202, 204].includes(response.status) ? 201 : 502
    } catch { return 502 }
  }
  return { key, welcome }
}
