// Independent of portfolio rendering. Only a local button may request permission or enroll.
const problems = new Map([
  ["monitor", "Alert monitor delayed"],
  ["display", "Dashboard data delayed"],
  ["close", "Close needs review"],
  ["plan", "Check the next trading plan"],
  ["preflight", "Check the PAPER preflight"],
  ["open", "Check the PAPER opening run"],
  ["recover", "Check the PAPER recovery run"],
  ["corporate", "Corporate action needs review"],
  ["hold", "PAPER trading on hold"],
  ["schedule", "Check scheduled runs"],
  ["paper", "Check the PAPER account update"]
])

function decode(key) {
  if (typeof key !== "string" || !/^[A-Za-z0-9_-]{87}$/.test(key)) throw Error()
  const bytes = atob(key.replace(/-/g, "+").replace(/_/g, "/"))
  if (bytes.length !== 65 || bytes.charCodeAt(0) !== 4) throw Error()
  return Uint8Array.from(bytes, c => c.charCodeAt(0))
}

async function request(fetcher, action, device) {
  const controller = new AbortController()
  const timeout = setTimeout(() => controller.abort(), 10000)
  try {
    const options = {cache: "no-store", signal: controller.signal, mode: "same-origin", redirect: "error"}
    // Override the document's no-referrer policy for the authenticated same-origin POST.
    if (action) Object.assign(options, {
      method: "POST", referrer: "/", referrerPolicy: "same-origin",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify(device)
    })
    const response = await fetcher(action ? "/alerts/" + action : "/alerts.json", options)
    if (!response.ok) throw Error()
    const data = await response.json()
    if (action && !["subscribed", "deliveryUnconfirmed", "queued"].every(k => typeof data[k] === "boolean"))
      throw Error()
    return data
  } finally { clearTimeout(timeout) }
}

async function ready(worker) {
  let timer
  try {
    await worker.register("/push_worker.js", {scope: "/", updateViaCache: "none"})
    return await Promise.race([
      worker.ready, new Promise((_, reject) => { timer = setTimeout(reject, 10000) })
    ])
  } finally { clearTimeout(timer) }
}

function ours(registration) {
  return registration && new URL(registration.scope).pathname === "/" &&
    registration.active?.scriptURL === registration.scope + "push_worker.js"
}

// Independent of the model and device enrollment. The only controls change
// what is visible locally. No incident data or trading commands are exchanged.
export function suspension(id, storage) {
  const dialog = id("suspension"), banner = id("stop-banner"), panel = id("plan-panel")
  const note = id("stop-note"), back = id("stop-return")
  const key = "aegis-max.holdAt"
  let active = false
  function inspect() {
    dialog.close()
    banner.focus()
  }
  id("stop-details").onclick = inspect
  dialog.oncancel = event => { event.preventDefault(); inspect() }
  banner.onclick = () => { if (active) dialog.showModal() }
  return {
    remembered() {
      try {
        const stamp = Number(storage().getItem(key))
        if (Number.isSafeInteger(stamp) && stamp > 0 && stamp <= Date.now() + 30000) return stamp
      } catch { /* The current tab still works without storage. */ }
    },
    show(stamp, stale) {
      try { storage().setItem(key, String(stamp)) } catch { /* Storage is optional. */ }
      const message = stale
        ? "Last known status. The monitor cannot confirm whether the hold is still in place."
        : "New PAPER orders are blocked. Previously submitted orders may still fill."
      if (note.textContent !== message) note.textContent = message
      back.textContent = stale ? "Last known · View alert" : "View alert"
      banner.hidden = false
      panel.hidden = true
      if (!active) dialog.showModal()
      active = true
    },
    clear(stamp) {
      try { storage().removeItem(key) } catch { /* Storage is optional. */ }
      panel.dataset.after = String(stamp)
      banner.hidden = true
      if (dialog.open) dialog.close()
      active = false
    }
  }
}

export function controls(ui, worker, notifications, fetcher, homeScreenRequired) {
  let key, registration, device, enabled = false, busy = false
  let checking = false, generation = 0, mismatch = false
  const available = worker && notifications && !homeScreenRequired
  const api = (action, body) => request(fetcher, action, body)

  // The Linux observation expires independently of later Windows polls.
  // Check synchronously on resume in case the browser suspended timers.
  let pendingMonitor, expiry, observed
  let heldAt = ui.suspension?.remembered(), newest = heldAt ?? 0
  const lifetime = 240000
  function current(stamp, now) {
    return Number.isSafeInteger(stamp) && stamp <= now + 30000 && now - stamp < lifetime
  }
  function automation(state) {
    ui.automation.dataset.state = state
    ui.automation.textContent = "Autonomous trading " + state
  }
  function updateAutomation({issues = [], healthAt} = {}) {
    clearTimeout(expiry)
    const now = Date.now()
    observed = undefined
    const held = issues.includes("hold")
    if (!current(healthAt, now) || issues.includes("monitor") || healthAt < newest ||
        (!held && heldAt !== undefined && healthAt <= heldAt)) {
      if (heldAt !== undefined) ui.suspension?.show(heldAt, true)
      return automation("unavailable")
    }
    newest = healthAt
    if (held) {
      heldAt = healthAt
      ui.suspension?.show(heldAt, false)
    } else if (heldAt !== undefined) {
      heldAt = undefined
      ui.suspension?.clear(healthAt)
    }
    automation(held ? "disabled" : issues.length ? "unavailable" : "enabled")
    observed = healthAt
    expiry = setTimeout(() => updateAutomation(), healthAt + lifetime - now)
  }

  async function readMonitor() {
    try {
      const settings = await api()
      if (!Array.isArray(settings.issues) || !settings.issues.every(code => problems.has(code))) throw Error()
      ui.health.textContent = settings.issues.map(code => problems.get(code)).join(" · ")
      ui.health.hidden = !settings.issues.length
      updateAutomation(settings)
      return settings
    } catch {
      ui.health.textContent = "Alert monitor unavailable. Check again later."
      ui.health.hidden = false
      updateAutomation()
      return null
    }
  }

  function render(message) {
    ui.status.textContent = message
    ui.on.hidden = !available || !key || mismatch || enabled || notifications.permission === "denied"
    ui.test.hidden = !enabled
    ui.off.hidden = !device
    ui.guide.hidden = !!available
    for (const button of [ui.on, ui.test, ui.off]) button.disabled = busy
  }

  function enrolled(result) {
    enabled = result.subscribed && notifications.permission === "granted"
    if (!enabled) return "Alerts off. Enable to reconnect."
    return result.deliveryUnconfirmed ? "Alerts on. Delivery unconfirmed." : "Alerts on."
  }

  async function inspectDevice() {
    if (!available) return {}
    const previous = registration ?? await worker.getRegistration("/")
    if (previous && !ours(previous)) throw Error()
    return {previous, local: await previous?.pushManager.getSubscription()}
  }

  async function refresh() {
    if (!current(observed, Date.now())) updateAutomation()
    // A stalled push registration or permissions prompt cannot block a
    // fresh heartbeat. Concurrent refreshes share the same GET.
    pendingMonitor ??= readMonitor().finally(() => { pendingMonitor = null })
    if (busy || checking) return pendingMonitor
    checking = true
    const before = generation
    let message = "Alert status unavailable."
    try {
      // A previously enrolled device can always opt out locally, even if the server is down.
      const [lookup, snapshot] = await Promise.allSettled([inspectDevice(), pendingMonitor])
      if (before !== generation) return
      if (lookup.status === "fulfilled") {
        registration = lookup.value.previous
        device = lookup.value.local
      }
      const settings = snapshot.value
      if (!settings || lookup.status !== "fulfilled") throw Error()
      key = settings.key === null ? null : decode(settings.key)
      mismatch = false
      if (!key) message = "Push service unavailable."
      else if (homeScreenRequired) message = "Open the Home Screen app for alerts."
      else if (!available) message = "Push unavailable in this browser."
      else if (notifications.permission === "denied") message = "Allow notifications in device settings."
      else if (!device) {
        // Prepare the worker before the tap. Never prompt or subscribe during a poll.
        registration ??= await ready(worker)
        if (!ours(registration)) throw Error()
        message = "Alerts off."
      } else {
        const current = device.options?.applicationServerKey
        if (current) {
          const bytes = new Uint8Array(current)
          mismatch = bytes.length !== key.length || !key.every((v, i) => bytes[i] === v)
        }
        if (mismatch) message = "Alert key changed. Disable and enable again."
        else {
          const result = await api("status", device.toJSON())
          if (before === generation) message = enrolled(result)
          return
        }
      }
      enabled = false
    } catch {
      if (before !== generation) return
      key = null
      enabled = false
    } finally {
      checking = false
      if (before === generation) render(message)
    }
  }

  async function enable() {
    if (notifications.permission !== "granted" && await notifications.requestPermission() !== "granted")
      return "Allow notifications in device settings."
    device ??= await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key})
    return enrolled(await api("subscribe", device.toJSON()))
  }

  async function disable() {
    const body = device.toJSON()
    if (!await device.unsubscribe() && await registration.pushManager.getSubscription()) throw Error()
    device = null
    enabled = false
    mismatch = false
    try {
      if (!(await api("unsubscribe", body)).subscribed) return "Alerts off."
    } catch {}
    return "Off on this device. Server removal unconfirmed."
  }

  async function test() {
    const response = await api("test", device.toJSON())
    const state = enrolled(response)
    return response.queued && enabled ? "Test queued. Check your notifications." : state + " No test queued."
  }

  async function change(button, action) {
    if (busy || button.hidden) return
    generation++
    busy = true
    render("Updating…")
    let message = "Could not update alerts. Try again."
    try { message = await action() }
    catch {
      if (action === disable) message = "Check device settings to turn off alerts."
      if (action === test) message = "Test unconfirmed. Check your notifications."
    } finally {
      busy = false
      render(message)
    }
  }

  ui.on.onclick = () => change(ui.on, enable)
  ui.off.onclick = () => change(ui.off, disable)
  ui.test.onclick = () => change(ui.test, test)
  return refresh
}

if (typeof document !== "undefined") {
  const id = name => document.getElementById(name)
  const refresh = controls({
    suspension: suspension(id, () => window.sessionStorage),
    on: id("alerts-on"), off: id("alerts-off"), test: id("alerts-test"),
    status: id("alerts-status"), health: id("operations"), guide: id("alerts-guide"), automation: id("automation")
  }, window.PushManager && navigator.serviceWorker, window.Notification,
  window.fetch.bind(window), navigator.standalone === false)
  const check = () => { if (!document.hidden) refresh() }
  document.addEventListener("visibilitychange", check)
  window.addEventListener("pageshow", check)
  window.addEventListener("online", check)
  window.addEventListener("offline", check)
  setInterval(check, 60000)
  check()
}
