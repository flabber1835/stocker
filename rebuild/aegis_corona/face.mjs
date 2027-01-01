// Inline the display assets. Home Screen icons are served separately on the same private origin.
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"

export const appName = "Caesar's Palace"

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
const enroll = classic(source("enroll.mjs"))
if (/<\/script/i.test(art + reels + enroll) || /<\/style/i.test(styles)) throw Error("Invalid display asset")

const dateFormat = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", month: "short", day: "numeric",
  hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short"
})

function head(key) {
  return `<!doctype html>
<html lang="en" data-corona="58" data-reels="539"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#020309">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="${appName}">
<title>${appName}</title>
<link rel="icon" href="/palace-32.png" sizes="32x32" type="image/png">
<link rel="apple-touch-icon" href="/palace-180.png" sizes="180x180">
<link rel="manifest" href="/palace.webmanifest" crossorigin="use-credentials">
<style nonce="${key}">${styles}</style></head><body>
<div id="unavailable" role="status"><div class="rx-signal" aria-hidden="true"></div>
Roth status unavailable. Refresh to check again.</div>`
}

export function renderMissing(key) {
  return head(key) + `<script nonce="${key}">setTimeout(()=>location.reload(),30000)</script></body></html>`
}

function summary(status, overdue, sessionDate, health, model) {
  const names = {seed:"Initial snapshot", replay:"Archive replay", independent:"Independent capture"}
  const rows = [
    ["Engine", "Running"], ["Checked", dateFormat.format(status.observed)],
    ["Market data", overdue ? "Overdue" : "Current"]
  ]
  if (sessionDate) rows.push(["Roth session", sessionDate])
  rows.push(["Verified close", status.close], ["Required close", status.due], ["Source", names[status.source]])
  if (health) {
    const when = value => Number.isSafeInteger(value) && value > 0 && value <= status.observed
      ? dateFormat.format(value) : "Unavailable"
    const percent = Number.isSafeInteger(health.capacity) && health.capacity >= 0 && health.capacity <= 100
      ? health.capacity + "%" : "Unknown"
    const issuer = ["current", "missing", "expired", "unknown"].find(x => x === health.issuer) ?? "unknown"
    const reader = new Map([["hold", "Identity hold"], ["absent", "Missing"], ["inactive", "Inactive"],
      ["waiting", "Waiting"], ["available", "Observed"], ["unavailable", "No result"]])
    const count = n => Number.isSafeInteger(n) && n >= 0 ? n : "Unknown"
    rows.push(["Model", model ? "Ready" : "Unavailable"], ["NAS verified", when(health.verified)],
      ["Reader", reader.get(health.reader) ?? "Unknown"], ["Last account check", when(health.lastRead)],
      ["Issuer file", issuer], ["Near ranking cutoff", count(health.near)],
      ["Unresolved issuers", count(health.unresolved)], ["Issuer conflicts", count(health.conflicts)],
      ["Archive capacity used", percent])
    if (health.blocked === true) rows.push(["Monitor", "Review required"])
  }
  rows.push(["Strategy books", status.books], ["Voters", status.voters])
  return rows
}

function details({lines, pending, result}) {
  return `<details class="rx-details">
<summary><strong>Roth IRA</strong> · Held · Trading disabled</summary>
<p>Account unbound · Read only</p>
<p>Core holdings reflect the model at the verified close. <span class="rx-session">${result ? "The reels show the Roth session result in USD." : "Account performance is unavailable."}</span></p>
<dl>${lines.map(([name, value]) => '<div><dt>' + name + '</dt><dd>' + value + '</dd></div>').join("")}</dl>
<p class="rx-warn"${pending ? "" : " hidden"}>${pending ? "Independent collection pending" : ""}</p>
</details>`
}

const door = `<button type="button" class="rx-door" aria-label="Click to enter the slot machine" data-view="door">
  <span class="rx-entry"><span class="cp-logo">${logo}</span><span class="rx-hint">Click to enter</span></span>
  <span class="rx-machine" hidden>
    <span class="rx-case" aria-hidden="true"><span class="rx-strips"></span></span>
    <span class="rx-start rx-hint" hidden>Click to start</span>
    <span class="rx-result-info"><span class="rx-timing"></span>
      <span class="rx-return" hidden>Click to return</span></span>
  </span>
  <span class="rx-unavailable" hidden>
    <span class="rx-muted">Roth session result</span><strong>Unavailable</strong>
    <span class="rx-return">Click to return</span>
  </span>
</button>
<span class="rx-read" aria-live="polite"></span>`

// Every response has an independent remaining lifetime. Include transit and
// background time in its age, even on platforms where performance.now pauses.
function mount(data, artTools, wire) {
  const { createHoldings, createCorona, lightSampler } = artTools
  const within = selector => document.querySelector(selector)
  const screen = within(".cp-screen")
  const main = within("main")
  const missing = within("#unavailable")
  const clock = within(".rx-remaining")
  const motion = matchMedia("(prefers-reduced-motion: reduce)")
  const stamp = () => ({ tick: performance.now(), wall: Date.now() })
  const age = start => Math.max(performance.now() - start.tick, Date.now() - start.wall)
  const initial = stamp()
  initial.wall -= initial.tick
  initial.tick = 0
  let since = initial, valid = false, active = null, away = false, pageHidden = false
  let poll, expiry, timer, frame, holdings, paint, previous = -100, portrait = ""
  const fresh = () => valid && !document.hidden && age(since) < data.ttl
  const reels = wire(within, motion, () => fresh() && data.result && { ...data.result, date: data.sessionDate }, fresh)

  function hide() {
    valid = false
    main.hidden = true
    missing.hidden = false
    clearTimeout(expiry)
    clearTimeout(timer)
    cancelAnimationFrame(frame)
    reels.suspend()
  }
  function leave() {
    if (away) return
    away = true
    clearTimeout(poll)
    active?.abort()
    active = null
    // Clear the view before a cached page or app switcher can retain a result.
    reels()
    holdings?.update([])
    portrait = ""
    within(".rx-details").open = false
    hide()
  }
  function tick() {
    if (!fresh()) return hide()
    if (data.bell === null) { clock.textContent = ""; return }
    const left = Math.ceil((data.bell - age(since)) / 1000)
    if (left <= 0) { hide(); refresh(); return }
    const parts = [Math.floor(left / 3600), Math.floor(left % 3600 / 60), left % 60]
    const label = parts.map(x => String(x).padStart(2, "0")).join(":")
    if (clock.textContent !== label) {
      clock.textContent = label
      clock.dateTime = "PT" + left + "S"
    }
    timer = setTimeout(tick, 250)
  }
  function draw(now) {
    if (!fresh()) return hide()
    if (!paint) return
    if (now - previous >= 32) {
      previous = now
      try {
        paint(now / 1000)
      } catch {
        // A lost canvas must not stop the countdown, status or next poll.
        paint = null
        within(".cp-sky").hidden = true
        return
      }
      if (data.model) holdings.paint(now / 1000)
    }
    if (!motion.matches) frame = requestAnimationFrame(draw)
  }
  function updateSummary() {
    const dl = within(".rx-details dl")
    const rows = data.lines.map(([name, value]) => {
      const row = document.createElement("div")
      const dt = document.createElement("dt"), dd = document.createElement("dd")
      dt.textContent = name
      dd.textContent = value
      row.append(dt, dd)
      return row
    })
    dl.replaceChildren(...rows)
    within(".rx-warn").textContent = data.pending ? "Independent collection pending" : ""
    within(".rx-warn").hidden = !data.pending
    within(".rx-session").textContent = data.result ? "The reels show the Roth session result in USD." :
      "Account performance is unavailable."
    // A fresh response confirming an overdue close is a known suspension.
    // Only the separate unavailable screen is gray.
    screen.dataset.state = "suspended"
    screen.dataset.model = data.model ? "ready" : "missing"
    within(".rx-phase").textContent = data.bell === null ? "Market clock unavailable" :
      data.open ? "Casino closes in" : "Casino opens in"
    within(".rx-note").textContent = data.overdue ? "Market data overdue" : "Model holdings unavailable"
  }
  function apply(next, start) {
    if (document.hidden || next?.version !== 515 || !Number.isSafeInteger(next.ttl) ||
        next.ttl > 150000 || age(start) >= next.ttl ||
        (next.bell !== null && (!Number.isSafeInteger(next.bell) || age(start) >= next.bell))) {
      hide()
      return false
    }
    data = next.overdue || !next.model ? { ...next, model: null, result: null, sessionDate: null } : next
    since = start
    if (start !== initial) updateSummary()
    const key = JSON.stringify(data.model)
    if (key !== portrait) {
      const canvas = within(".cp-sky")
      if (data.model) {
        holdings ??= createHoldings(screen)
        holdings.update(data.model.slots)
      } else {
        holdings?.update([])
        within(".cp-title").textContent = "Trading suspended"
      }
      // On iOS a canvas may be unavailable after memory pressure.
      try {
        paint = data.model ? createCorona(canvas, data.model.days, lightSampler(data.model.days)) :
          createCorona(canvas, null)
      } catch { paint = null }
      canvas.hidden = !paint
      within(".cp-grid").hidden = !data.model
      within(".rx-note").hidden = Boolean(data.model)
      portrait = key
      previous = -100
    }
    clearTimeout(expiry)
    clearTimeout(timer)
    cancelAnimationFrame(frame)
    valid = true
    missing.hidden = true
    main.hidden = false
    expiry = setTimeout(hide, Math.max(0, data.ttl - age(since)))
    reels.sync()
    tick()
    if (paint) draw(performance.now())
    return valid
  }
  function schedule() {
    clearTimeout(poll)
    if (!document.hidden) {
      const remaining = data.ttl - age(since)
      poll = setTimeout(refresh, valid ? Math.min(20000, Math.max(1000, remaining / 2)) : 3000)
    }
  }
  async function refresh() {
    if (active || document.hidden || away) return
    const request = new AbortController()
    active = request
    const start = stamp()
    const deadline = setTimeout(() => request.abort(), 8000)
    try {
      const response = await fetch("/", { headers: { Accept: "application/json" }, cache: "no-store",
        credentials: "same-origin", mode: "same-origin", redirect: "error", signal: request.signal })
      if (active !== request) return
      if (!response.ok || response.headers.get("content-type") !== "application/json") return hide()
      const next = await response.json()
      if (active === request && !request.signal.aborted) apply(next, start)
    } catch {
      if (active === request) hide()
    } finally {
      clearTimeout(deadline)
      if (active === request) {
        active = null
        schedule()
      }
    }
  }
  function wake() {
    if (document.hidden || (!away && valid)) return
    if (away) globalThis.scrollTo?.(0, 0)
    away = false
    return refresh()
  }
  addEventListener("pagehide", () => { pageHidden = true; leave() })
  addEventListener("pageshow", event => {
    // Visibility can return before pageshow. Also handle a standalone cache restoration.
    if (event.persisted && !pageHidden) leave()
    pageHidden = false
    if (event.persisted) return wake()
  })
  document.addEventListener("visibilitychange", () => document.hidden ? leave() : wake())
  motion.addEventListener?.("change", () => {
    cancelAnimationFrame(frame)
    if (paint && fresh()) draw(performance.now())
  })
  apply(data, initial)
  schedule()
}

export function presentation({status, portrait, now, bell, overdue, expires, session, health}) {
  const model = overdue ? null : portrait
  const ttl = Math.min(status.observed + 150000, expires) - now
  if (!Number.isSafeInteger(ttl) || ttl <= 0) return null
  const result = model && bell && Number.isSafeInteger(session?.cents) && Math.abs(session.cents) < 999950 &&
    session.kind === (bell.open ? "intraday" : "close") ? { kind: session.kind, cents: session.cents } : null
  const sessionDate = result && /^\d{4}-\d{2}-\d{2}$/.test(session.date) ? session.date : null
  const lines = summary(status, overdue, sessionDate, health, model)
  return { version: 515, model, result, sessionDate, ttl, bell: bell ? bell.at - now : null,
    open: Boolean(bell?.open), overdue, lines, pending: status.source !== "independent" }
}

export function renderFace(input) {
  const { key, bell, overdue } = input
  const state = presentation(input)
  if (!state) return renderMissing(key)
  const { model } = state
  const data = JSON.stringify(state).replaceAll("<", "\\u003c")
  const note = overdue ? "Market data overdue" : "Model holdings unavailable"
  return head(key) + `<main hidden>
<section class="cp-screen" data-state="suspended" data-model="${model ? "ready" : "missing"}">
<div class="rx-signal" role="img" aria-label="Automatic trading suspended"></div>
<div class="rx-clock"><span class="rx-phase">${bell ? (bell.open ? "Casino closes in" : "Casino opens in") : "Market clock unavailable"}</span>
<time role="timer" aria-live="off" class="rx-remaining"></time></div>
<canvas class="cp-sky" width="540" height="1170" aria-hidden="true"></canvas>
${door}
<section class="cp-core" aria-label="Model holdings">
<h2 class="cp-title" aria-live="polite">${model ? "Core holdings" : "Trading suspended"}</h2>
<div class="cp-grid"${model ? "" : " hidden"}></div>
<p class="rx-note"${model ? " hidden" : ""}>${model ? "" : note}</p>
</section></section>
${details(state)}</main>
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
 ;(() => {
${enroll}
 enrollWelcome(document.querySelector(".rx-door"))
 })()
})()
</script></body></html>`
}
