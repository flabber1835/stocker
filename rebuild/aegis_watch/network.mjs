// The caller owns scheduling and private configuration. Never log request data.
const issues = new Set(["close", "preflight", "open", "recover", "corporate", "hold",
  "schedule", "paper", "plan"])

export function validateOrigin(origin) {
  if (typeof origin === "string" && URL.canParse(origin)) {
    const url = new URL(origin)
    if (url.origin === origin && url.protocol === "https:" && url.port === "8444" &&
        url.hostname.length <= 253 && url.hostname.endsWith(".ts.net") &&
        url.hostname.split(".").every(part => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(part)))
      return origin
  }
  throw Error("Invalid dashboard origin")
}

export function validateId(id) {
  if (typeof id !== "string" || !/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(id))
    throw Error("Invalid check identifier")
  return id
}

async function request(transport, url, method, limit) {
  const response = await transport(url, {
    method, redirect: "error", credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(7000)
  })
  const size = response.headers.get("content-length")
  if (response.status !== 200 || response.redirected ||
      (size !== null && (!/^\d+$/.test(size) || Number(size) > limit)) ||
      (method === "GET" && (response.headers.get("cache-control") !== "no-store" ||
        !/^application\/json(?:;\s*charset=utf-8)?$/i.test(response.headers.get("content-type"))))) {
    await response.body?.cancel()
    return null
  }
  const buffer = new Uint8Array(limit)
  let offset = 0
  for await (const chunk of response.body) {
    if (offset + chunk.byteLength > limit) return null
    buffer.set(chunk, offset)
    offset += chunk.byteLength
  }
  return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(buffer.subarray(0, offset))
}

export async function heartbeat(origin, now, transport = fetch) {
  try {
    if (!Number.isSafeInteger(now)) return false
    const text = await request(transport, validateOrigin(origin) + "/alerts.json", "GET", 4096)
    const row = JSON.parse(text)
    // The display uses JSON.stringify. Enforce its encoding, including unique fields.
    if (JSON.stringify(row) !== text || Object.keys(row).sort().join(" ") !== "healthAt issues key updated")
      return false
    const { healthAt, updated, key, issues: flags } = row
    if (typeof updated !== "string" || typeof key !== "string" || !/^B[A-Za-z0-9_-]{86}$/.test(key))
      return false
    const stamp = Date.parse(updated)
    return updated.length === 20 && new Date(stamp).toISOString().replace(".000Z", "Z") === updated &&
      now - stamp <= 90000 && stamp <= now + 30000 &&
      Number.isSafeInteger(healthAt) && now - healthAt < 240000 && healthAt <= now + 30000 &&
      Array.isArray(flags) && new Set(flags).size === flags.length && flags.every(flag => issues.has(flag))
  } catch {
    return false
  }
}

export async function signal(id, outcome, transport = fetch) {
  try {
    if (!["success", "fail", "log"].includes(outcome)) return false
    const url = "https://hc-ping.com/" + validateId(id) + (outcome === "success" ? "" : "/" + outcome)
    const reply = await request(transport, url, "POST", 64)
    return reply === "OK" || reply === "OK\n" || reply === "OK\r\n"
  } catch {
    return false
  }
}
