// This is inlined in the owner-only page. It has no dashboard or account inputs.
export function enrollWelcome(door) {
  if (!door || typeof window === "undefined" || typeof navigator === "undefined") return
  const offered = "aegis.welcome.offered.v1"
  const sent = "aegis.welcome.delivered.v1"
  const request = { mode: "same-origin", credentials: "same-origin", cache: "no-store",
    redirect: "error", referrerPolicy: "same-origin" }

  function installed() {
    return navigator.standalone === true || window.matchMedia?.("(display-mode: standalone)").matches === true
  }
  function once(name) {
    if (window.localStorage.getItem(name) !== null) return false
    window.localStorage.setItem(name, "1")
    return window.localStorage.getItem(name) === "1"
  }
  function matches(sub, bytes) {
    const bound = new Uint8Array(sub.options?.applicationServerKey)
    return bound.length === bytes.length && bytes.every((v, i) => v === bound[i])
  }
  function activate(registration) {
    const worker = registration.active || registration.installing || registration.waiting
    if (!worker || worker.state === "redundant") return false
    if (worker.state === "activated") return true
    return new Promise(resolve => {
      const timer = setTimeout(() => finish(false), 12000)
      function finish(ok) {
        clearTimeout(timer)
        worker.removeEventListener("statechange", changed)
        resolve(ok)
      }
      function changed() {
        if (worker.state === "activated" || worker.state === "redundant") finish(worker.state === "activated")
      }
      worker.addEventListener("statechange", changed)
      changed()
    })
  }
  async function prepare() {
    const response = await window.fetch("/welcome-key", request)
    if (response.status !== 200 || response.redirected ||
        response.headers.get("content-type")?.split(";")[0] !== "application/json") return null
    const value = await response.json()
    const key = value?.key
    if (typeof key !== "string" || Object.keys(value).length !== 1 || !/^[a-zA-Z0-9_-]{87}$/.test(key)) return null
    const raw = key.replaceAll("-", "+").replaceAll("_", "/") + "="
    const binary = window.atob(raw)
    if (window.btoa(binary) !== raw || binary.length !== 65 || binary.charCodeAt(0) !== 4) return null
    const bytes = Uint8Array.from(binary, ch => ch.charCodeAt(0))

    // The worker never controls the dashboard. Do not replace another app's registration.
    const scope = new URL("/welcome/", window.location.origin).href
    const script = new URL("/welcome-worker.js", window.location.origin).href
    const ours = reg => reg.scope === scope && [reg.active, reg.installing, reg.waiting]
      .every(worker => !worker || worker.scriptURL === script)
    const sw = navigator.serviceWorker
    let reg = (await sw.getRegistrations()).find(item => item.scope === scope)
    if (!reg) reg = await sw.register("/welcome-worker.js", { scope: "/welcome/", updateViaCache: "none" })
    if (!ours(reg) || !await activate(reg) || !ours(reg)) return null
    const existing = await reg.pushManager.getSubscription()
    if (existing && !matches(existing, bytes)) return null
    return { key, bytes, reg, existing }
  }
  async function finish(ready) {
    if (!ready || !installed()) return
    const { reg, key, bytes, existing } = ready
    const sub = existing || await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes })
    if (!sub || !matches(sub, bytes) || typeof sub.endpoint !== "string" || sub.endpoint.length > 4096) return
    const url = new URL(sub.endpoint)
    if (url.protocol !== "https:" || url.username || url.password || url.hash) return
    async function send() {
      // A lost HTTP response is ambiguous. Commit the attempt before sending and never replay it.
      if (!once(sent)) return
      const response = await window.fetch("/welcome", { ...request, method: "POST",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ endpoint: sub.endpoint, key }) })
      if (!response.redirected && (response.status === 201 || response.status === 204) && await response.text() === "") {
        window.localStorage.setItem(sent, "accepted")
      }
    }
    return navigator.locks?.request ? navigator.locks.request(sent, send) : send()
  }
  try {
    if (!window.isSecureContext || !installed() || !navigator.serviceWorker || !window.PushManager ||
        !window.Notification?.requestPermission || window.Notification.permission === "denied" ||
        window.localStorage.getItem(offered) !== null || window.localStorage.getItem(sent) !== null) return
    let ready
    const prepared = prepare().catch(() => null)
    const tap = event => {
      if (!event.isTrusted || door.dataset.view !== "door") return
      door.removeEventListener("click", tap, true)
      try {
        if (!installed() || !once(offered)) return
        // Call subscribe inside the trusted gesture. It prompts when permission is undecided.
        // An early tap can still request permission synchronously while the worker activates.
        const permission = window.Notification.permission
        if (permission !== "default" && permission !== "granted") return
        if (ready && (!ready.existing || permission === "granted")) finish(ready).catch(() => {})
        else {
          const response = permission === "default" ? window.Notification.requestPermission() : permission
          Promise.resolve(response).then(result => result === "granted" ? prepared : null).then(finish).catch(() => {})
        }
      } catch {}
    }
    door.addEventListener("click", tap, true)
    prepared.then(value => {
      ready = value
      if (!ready) door.removeEventListener("click", tap, true)
    })
  } catch {} // Unsupported or restricted browser storage leaves the dashboard untouched.
}
