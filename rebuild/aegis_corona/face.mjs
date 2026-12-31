// Static reviewed assets are inlined so that only / and the existing health probe are public.
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"

const installed = fileURLToPath(new URL(".", import.meta.url)) === "C:\\ProgramData\\AegisMaxRoth55\\corona\\"
const source = (name, development = name) =>
  readFileSync(new URL(installed ? name : development, import.meta.url), "utf8").replaceAll("\r\n", "\n")
const logo = source("forum.svg", "../mobile/forum.svg")
const core = source("core.css", "../aegis_display/app.css").split("\n.notices {")[0]
const styles = [core, source("face.css"), source("reels.css")].join("\n")
const classic = text => text.replace(/^import .*$/gm, "").replace(/^export /gm, "")
const art = ["calendar.mjs", "motion.mjs", "corona.mjs", "holdings.mjs"]
  .map(name => classic(source(name, "../aegis_display/" + name))).join("\n")
const reels = classic(source("reels.mjs"))
if (/<\/script/i.test(art + reels) || /<\/style/i.test(styles)) throw Error("Invalid display asset")

const dateFormat = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", month: "short", day: "numeric",
  hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short"
})

function head(key) {
  return `<!doctype html>
<html lang="en" data-corona="58" data-reels="59"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#020309">
<meta name="apple-mobile-web-app-capable" content="yes">
<title>Roth IRA · Aegis Max</title>
<style nonce="${key}">${styles}</style></head><body>
<div id="unavailable" role="status"><div class="rx-signal" aria-hidden="true"></div>
Roth status unavailable. Refresh to check again.</div>`
}

export function renderMissing(key) {
  return head(key) + `<script nonce="${key}">setTimeout(()=>location.reload(),30000)</script></body></html>`
}

function healthDetails(observed, health, model) {
  if (!health) return ""
  const when = value => Number.isSafeInteger(value) && value > 0 && value <= observed
    ? dateFormat.format(value) : "Unavailable"
  const line = (name, value) => '<div><dt>' + name + '</dt><dd>' + value + '</dd></div>'
  const percent = Number.isSafeInteger(health.capacity) && health.capacity >= 0 && health.capacity <= 100
    ? health.capacity + "%" : "Unknown"
  const issuer = ["current", "missing", "expired", "unknown"].find(x => x === health.issuer) ?? "unknown"
  const reader = new Map([["hold", "Identity hold"], ["absent", "Missing"], ["inactive", "Inactive"],
    ["waiting", "Waiting"], ["available", "Observed"], ["unavailable", "No result"]])
  const count = n => Number.isSafeInteger(n) && n >= 0 ? n : "Unknown"
  return line("Model", model ? "Ready" : "Unavailable") +
    line("NAS verified", when(health.verified)) + line("Reader", reader.get(health.reader) ?? "Unknown") +
    line("Last account check", when(health.lastRead)) + line("Issuer file", issuer) +
    line("Near ranking cutoff", count(health.near)) + line("Unresolved issuers", count(health.unresolved)) + line("Issuer conflicts", count(health.conflicts)) +
    line("Archive capacity used", percent) + (health.blocked === true ? line("Monitor", "Review required") : "")
}

function details(status, overdue, available, date, health, model) {
  const sourceLabel = {seed:"Initial snapshot", replay:"Archive replay", independent:"Independent capture"}
  return `<details class="rx-details">
<summary><strong>Roth IRA</strong> · Held · Trading disabled</summary>
<p>Account unbound · Read only</p>
<p>Core holdings reflect the model at the verified close. ${available ? "The reels show the Roth session result in USD." : "Account performance is unavailable."}</p>
<dl>
<div><dt>Engine</dt><dd>Running</dd></div>
<div><dt>Checked</dt><dd>${dateFormat.format(status.observed)}</dd></div>
<div><dt>Market data</dt><dd>${overdue ? "Overdue" : "Current"}</dd></div>
${available && date ? '<div><dt>Roth session</dt><dd>' + date + '</dd></div>' : ''}
<div><dt>Verified close</dt><dd>${status.close}</dd></div>
<div><dt>Required close</dt><dd>${status.due}</dd></div>
<div><dt>Source</dt><dd>${sourceLabel[status.source]}</dd></div>
${healthDetails(status.observed, health, model)}
<div><dt>Strategy books</dt><dd>${status.books}</dd></div>
<div><dt>Voters</dt><dd>${status.voters}</dd></div>
</dl>${status.source === "independent" ? "" : '<p class="rx-warn">Independent collection pending</p>'}
</details>`
}

const door = `<button type="button" class="rx-door" aria-label="Click to enter, reveal the session result" data-view="door">
  <span class="rx-entry"><span class="cp-logo">${logo}</span><span class="rx-hint">Click to enter</span></span>
  <span class="rx-machine" hidden>
    <span class="rx-case" aria-hidden="true"><span class="rx-strips"></span></span>
    <span class="rx-result-info"><span class="rx-timing"></span>
      <span class="rx-return" hidden>Click to return</span></span>
  </span>
  <span class="rx-unavailable" hidden>
    <span class="rx-muted">Roth session result</span><strong>Unavailable</strong>
    <span class="rx-return">Click to return</span>
  </span>
</button>
<span class="rx-read" aria-live="polite"></span>`

// Inlined inside the page. Expiry and visibility always take precedence over animation.
function mount(data, artTools, wire) {
  const { createHoldings, createCorona, lightSampler } = artTools
  const within = selector => document.querySelector(selector)
  const screen = within(".cp-screen")
  const main = within("main")
  const missing = within("#unavailable")
  const clock = within(".rx-remaining")
  const motion = matchMedia("(prefers-reduced-motion: reduce)")
  const startWall = Date.now()
  const startTick = performance.now()
  const elapsed = () => Math.max(performance.now(), startTick + Date.now() - startWall)
  const fresh = () => !document.hidden && elapsed() < data.ttl
  let refreshing = false, disposed = false, frame = 0, previous = -100, reset = () => {}

  function hide() {
    disposed = true
    main.hidden = true
    missing.hidden = false
    cancelAnimationFrame(frame)
    reset()
  }
  function refresh() {
    hide()
    if (!document.hidden && !refreshing) {
      refreshing = true
      location.reload()
    }
  }
  function tick() {
    if (disposed) return
    if (!fresh()) return hide()
    if (data.bell === null) return
    const left = Math.ceil((data.bell - elapsed()) / 1000)
    if (left <= 0) return refresh()
    const parts = [Math.floor(left / 3600), Math.floor(left % 3600 / 60), left % 60]
    clock.textContent = parts.map(x => String(x).padStart(2, "0")).join(":")
    clock.dateTime = "PT" + left + "S"
    setTimeout(tick, 250)
  }
  setTimeout(hide, Math.max(0, data.ttl - elapsed()))
  const reload = () => {
    if (document.hidden) return
    // Allow an active reveal to finish, bounded by the hard evidence expiry.
    const state = within(".rx-door").dataset.view
    if (fresh() && state === "rolling") {
      setTimeout(reload, 1000)
    } else refresh()
  }
  setTimeout(reload, Math.min(30000, Math.max(1000, data.ttl - elapsed())))
  addEventListener("pagehide", hide)
  addEventListener("pageshow", event => { if (event.persisted) refresh() })
  document.addEventListener("visibilitychange", () => document.hidden ? hide() : refresh())
  if (!fresh()) return

  reset = wire(within, motion, () => {
    if (elapsed() >= 30000) {
      refresh()
      return null
    }
    return data.result && { ...data.result, date: data.sessionDate }
  }, fresh)
  tick()
  if (disposed) return
  missing.hidden = true
  main.hidden = false
  if (!data.model) return
  const holdings = createHoldings(screen)
  holdings.update(data.model.slots)
  const canvas = within(".cp-sky")
  const paint = createCorona(canvas, data.model.days, lightSampler(data.model.days))
  function draw(now) {
    if (disposed || !fresh()) return hide()
    if (now - previous >= 32) {
      previous = now
      paint(now / 1000)
      holdings.paint(now / 1000)
    }
    if (!motion.matches) frame = requestAnimationFrame(draw)
  }
  motion.addEventListener("change", () => {
    cancelAnimationFrame(frame)
    draw(performance.now())
  })
  draw(0)
}

export function renderFace({status, portrait, now, bell, key, overdue, expires, session, health}) {
  const model = overdue ? null : portrait
  const ttl = Math.min(status.observed + 150000, expires) - now
  if (!Number.isSafeInteger(ttl) || ttl <= 0) return renderMissing(key)
  const result = model && bell && Number.isSafeInteger(session?.cents) && Math.abs(session.cents) < 999950 &&
    session.kind === (bell.open ? "intraday" : "close") ? { kind: session.kind, cents: session.cents } : null
  const sessionDate = result && /^\d{4}-\d{2}-\d{2}$/.test(session.date) ? session.date : null
  const data = JSON.stringify({model, result, sessionDate, ttl, bell:bell ? bell.at - now : null}).replaceAll("<", "\\u003c")
  const note = overdue ? "Market data overdue" : "Model holdings unavailable"
  return head(key) + `<main hidden>
<section class="cp-screen" data-state="${overdue ? "stale" : "suspended"}" data-model="${model ? "ready" : "missing"}">
<div class="rx-signal" role="img" aria-label="${overdue ? "Status stale" : "Automatic trading suspended"}"></div>
<div class="rx-clock"><span class="rx-phase">${bell ? (bell.open ? "Market closes in" : "Market opens in") : "Market clock unavailable"}</span>
<time role="timer" aria-live="off" class="rx-remaining"></time></div>
<canvas class="cp-sky" width="540" height="1170" aria-hidden="true"></canvas>
${door}
<section class="cp-core" aria-label="Model holdings">
<h2 class="cp-title" aria-live="polite">Core holdings</h2>
${model ? '<div class="cp-grid"></div>' : '<p class="rx-note">' + note + '</p>'}
</section></section>
${details(status, overdue, Boolean(result), sessionDate, health, model)}</main>
<script nonce="${key}">
;(() => {
 const art = (() => {
${art}
 return {createHoldings, createCorona, lightSampler}
 })()
 const wire = (() => {
${reels}
 return wireReels
 })()
 ;(${mount.toString()})(${data}, art, wire)
})()
</script></body></html>`
}
