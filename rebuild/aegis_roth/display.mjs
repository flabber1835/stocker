import { randomBytes } from "node:crypto"
import { lstat, open, realpath } from "node:fs/promises"
import { createServer } from "node:http"
import { isAbsolute, join } from "node:path"

const lifetime = 150_000
const fields = "books boot bound close due held nonce observed source target trading version voters"

function requireValid(ok) {
  if (!ok) throw Error("Roth status unavailable")
}

function settings({ origin, login, root }) {
  const url = new URL(origin)
  requireValid(url.protocol === "https:" && url.origin === origin && url.port === "8444" &&
    url.hostname.endsWith(".ts.net") && url.hostname.length <= 253 &&
    url.hostname.split(".").every(part => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(part)) &&
    typeof login === "string" && /^[!-~]+$/.test(login) &&
    isAbsolute(root) && !/^[\\/]{2}/.test(root))
  return { host: url.host, path: join(root, "status.json") }
}

function session(day, observed) {
  return typeof day === "string" && /^(?!0000)\d{4}-\d\d-\d\d$/.test(day) &&
    new Date(day).toISOString().slice(0, 10) === day && day <= new Date(observed).toISOString().slice(0, 10)
}

export async function readDisplayText(path, limit) {
  const info = await lstat(path)
  requireValid(info.isFile() && info.nlink === 1 && info.size <= limit && await realpath(path) === path)
  const file = await open(path, "r")
  try {
    const bytes = Buffer.alloc(limit + 1)
    const { bytesRead } = await file.read(bytes)
    const after = await file.stat()
    requireValid(after.ino === info.ino && after.dev === info.dev && after.ctimeMs === info.ctimeMs &&
      after.size === bytesRead && bytesRead === info.size && after.nlink === 1)
    return bytes.toString("utf8", 0, bytesRead)
  } finally {
    await file.close()
  }
}

async function readStatus(path) {
  const text = await readDisplayText(path, 1024)
  const row = JSON.parse(text)
  const { version, observed, boot, nonce, held, bound, trading, books, voters, close, due, target, source } = row
  const now = Date.now()
  requireValid(Object.keys(row).sort().join(" ") === fields && version === 1 &&
    Number.isSafeInteger(observed) && observed <= now && now - observed <= lifetime &&
    Number.isSafeInteger(boot) && boot > 0 && boot <= observed &&
    typeof nonce === "string" && /^[a-f0-9]{32}$/.test(nonce) &&
    held === true && bound === false && trading === false && voters === 60 &&
    Number.isSafeInteger(books) && books >= 60 && books <= 1000 && (source !== "seed" || [63, 64].includes(books)) &&
    session(close, observed) && session(due, observed) &&
    Number.isFinite(target) && target >= 0 && target <= 1 &&
    ["seed", "independent", "replay"].includes(source))
  // Preserve PowerShell's floating point spelling while refusing duplicate JSON keys.
  const compact = text.replace(/"target":(\d+(?:\.\d+)?(?:[Ee][+-]?\d+)?)(?=[,}])/,
    (_, value) => '"target":' + Number(value))
  requireValid(JSON.stringify(row) === compact)
  return row
}

function health({ version, observed, nonce }) {
  return JSON.stringify({ version, observed, nonce })
}

export async function probe(config, transport = fetch) {
  try {
    const { path } = settings(config)
    const initial = await readStatus(path)
    if (initial.close < initial.due) return false
    const expected = health(initial)
    const response = await transport(config.origin + "/health.json", {
      method: "GET", redirect: "error", credentials: "omit", cache: "no-store", signal: AbortSignal.timeout(7000)
    })
    const length = response.headers.get("content-length")
    if (response.status !== 200 || response.redirected ||
        response.headers.get("cache-control") !== "no-store" ||
        response.headers.get("content-type") !== "application/json" ||
        (length !== null && length !== String(expected.length))) {
      await response.body?.cancel()
      return false
    }
    let offset = 0
    const bytes = Buffer.from(expected)
    for await (const chunk of response.body) {
      if (!bytes.subarray(offset, offset + chunk.length).equals(chunk)) return false
      offset += chunk.length
    }
    return offset === bytes.length && JSON.stringify(await readStatus(path)) === JSON.stringify(initial)
  } catch {
    return false
  }
}

export function createDisplay({ origin, login, root }, view) {
  const { host, path } = settings({ origin, login, root })
  return createServer({ requestTimeout: 15000, headersTimeout: 10000 }, async (req, res) => {
    const key = randomBytes(18).toString("base64")
    const reply = (code, body = "", type = "text/plain") => res.writeHead(code, {
      "Content-Type": type, "Cache-Control": "no-store", "Vary": "Accept", "Referrer-Policy": "no-referrer",
      "X-Content-Type-Options": "nosniff",
      "Content-Security-Policy": "default-src 'none'; base-uri 'none'; form-action 'none'; " +
        "frame-ancestors 'none'; connect-src 'self'; img-src 'self'; manifest-src 'self'; worker-src 'self'; script-src 'nonce-" + key + "'; style-src 'nonce-" + key + "'"
    }).end(body)
    const headers = req.headersDistinct
    if (req.socket.remoteAddress !== "127.0.0.1" ||
        headers.host?.length !== 1 || headers.host[0] !== host ||
        headers["tailscale-user-login"]?.length !== 1 || headers["tailscale-user-login"][0] !== login ||
        (headers.origin && (headers.origin.length !== 1 || headers.origin[0] !== origin))) return reply(403)
    if (view?.sender && req.method === "POST" && req.url === "/welcome") {
      if (headers.origin?.[0] !== origin ||
          (headers["sec-fetch-site"] && headers["sec-fetch-site"][0] !== "same-origin")) return reply(403)
      try { return reply(await view.sender.welcome(req)) } catch { return reply(503) }
    }
    if (req.method !== "GET") return reply(405)
    if (view?.sender && req.url === "/welcome-key")
      return reply(200, JSON.stringify({ key: view.sender.key }), "application/json")
    const asset = view?.assets?.get(req.url)
    if (asset) return reply(200, asset.body, asset.type)
    if (req.url !== "/" && req.url !== "/health.json") return reply(404)
    const snapshot = view && req.url === "/" && headers.accept?.length === 1 && headers.accept[0] === "application/json"
    try {
      const status = await readStatus(path)
      if (view) requireValid(status.boot === view.boot)
      if (req.url === "/health.json") return reply(200, health(status), "application/json")
      if (view) {
        const { body, expires } = await view.render(status, key, snapshot)
        requireValid(JSON.stringify(await readStatus(path)) === JSON.stringify(status) && Date.now() < expires)
        return reply(200, body, snapshot ? "application/json" : "text/html; charset=utf-8")
      }
      return reply(200, page(status, key), "text/html; charset=utf-8")
    } catch {
      if (snapshot) return reply(503)
      if (view && req.url === "/") {
        try {
          return reply(503, await view.missing(key), "text/html; charset=utf-8")
        } catch { /* Preserve the plain unavailable response if the renderer fails. */ }
      }
      return reply(503, "Roth status unavailable. Refresh to check again.")
    }
  })
}

const clock = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", month: "short", day: "numeric",
  hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short"
})

function page({ observed, close, due, target, source, books, voters }, key) {
  const overdue = close < due
  const label = { seed: "Initial snapshot", replay: "Archive replay", independent: "Independent capture" }[source]
  const exposure = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 2 }).format(target)
  const remaining = Math.max(0, observed + lifetime - Date.now())
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Roth IRA · Aegis</title>
<style nonce="${key}">
:root{color-scheme:dark;--ink:#f5f4ee;--muted:#a7b6c0;--warm:#ffcb7e;--ok:#79e1c0;--rule:#30434b}
*{box-sizing:border-box}
body{margin:0;background:#0c171e;color:var(--ink);font:16px/1.45 system-ui,sans-serif}
article{max-width:34rem;margin:auto;padding:clamp(1rem,6vw,2rem);font-variant-numeric:tabular-nums}
header,dl div,section>div{display:flex;align-items:baseline;justify-content:space-between;gap:.75rem}
header,h2{font-size:.75rem;font-weight:650;text-transform:uppercase;letter-spacing:.13em;color:var(--muted)}
header strong{color:var(--ink)}
h1{margin:1.5rem 0 0;font-size:clamp(2rem,10vw,3rem);line-height:1.1;letter-spacing:-.04em}
h2,dl,p,dd{margin:0}
main>p{margin:.5rem 0 1.75rem}
section{padding:1rem 0;border-top:1px solid var(--rule)}
section p,footer{color:var(--muted);font-size:.875rem;margin-top:.25rem}
dl{margin-top:.75rem}
dl div{padding:.2rem 0;flex-wrap:wrap}
dt{color:var(--muted)}
dd{font-weight:550}
.ok{color:var(--ok)}
.wait{color:var(--warm)}
b{font-weight:600}
footer{border-top:1px solid var(--rule);padding-top:1rem}
</style></head>
<body><article><header><strong>Aegis</strong>Read only</header>
<p id="missing">Roth status unavailable. Refresh to check again.</p>
<main hidden><h1>Roth IRA <span class="wait">Held</span></h1>
<p>Account unbound · Trading disabled</p>
<section><div><h2>Engine</h2><b class="ok">Running</b></div>
<p>Checked ${clock.format(observed)}</p></section>
<section><div><h2>Market data</h2><b class="${overdue ? "wait" : "ok"}">${overdue ? "Overdue" : "Current"}</b></div>
<dl><div><dt>Verified close</dt><dd>${close}</dd></div>
<div><dt>Required close</dt><dd>${due}</dd></div>
<div><dt>Source</dt><dd>${label}</dd></div></dl>
${source === "independent" ? "" : '<p class="wait">Independent collection pending</p>'}</section>
<section><h2>Model at verified close</h2>
<dl><div><dt>Target exposure</dt><dd>${exposure}</dd></div>
<div><dt>Strategy books</dt><dd>${books}</dd></div>
<div><dt>Voters</dt><dd>${voters}</dd></div></dl></section>
<footer>Model values only. No broker account is connected.</footer></main></article>
<script nonce="${key}">
const main = document.querySelector("main")
const missing = document.querySelector("#missing")
function show(available) {
  main.hidden = !available
  missing.hidden = available
}
const ttl = ${remaining} - performance.now()
show(ttl > 0)
setTimeout(() => show(false), ttl)
setTimeout(() => location.reload(), Math.min(30000, Math.max(1000, ttl)))
addEventListener("pagehide", () => show(false))
addEventListener("pageshow", event => { if (event.persisted) location.reload() })
document.addEventListener("visibilitychange", () => {
  if (document.hidden) show(false)
  else location.reload()
})
</script></body></html>`
}
