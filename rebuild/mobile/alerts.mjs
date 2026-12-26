// Notification state is independent of the one-minute dashboard poll.
function applicationKey(key) {
  if (typeof key !== "string" || !/^[A-Za-z0-9_-]{87}=?$/.test(key)) throw Error()
  const bytes = atob(key.replace(/-/g,"+").replace(/_/g,"/"))
  if (bytes.length !== 65 || bytes.charCodeAt(0) !== 4) throw Error()
  return Uint8Array.from(bytes, c => c.charCodeAt(0))
}

export async function alerts({panel,on,off,status},worker,notifications,request) {
  let registration, subscription, key, busy = false, enabled = false, checking = false, generation = 0
  let retryAt = 0, delay = 60000

  function show(message) {
    panel.hidden = !key && !subscription && !message
    on.hidden = (!key && !retryAt) || enabled
    on.textContent = retryAt ? "Retry alerts" : "Enable alerts"
    off.hidden = !subscription
    status.textContent = message
    on.disabled = off.disabled = busy
  }

  async function api(action,body) {
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(),10000)
    try {
      const options = {cache:"no-store",signal:controller.signal,redirect:"error",mode:"same-origin"}
      if (action) Object.assign(options,{method:"POST",referrerPolicy:"same-origin",referrer:"/",
                                         headers:{"Content-Type":"application/json"},
                                         body:JSON.stringify(body)})
      const response = await request(action ? "/alerts/"+action : "/alerts.json",options)
      if (!action && response.status === 404 && !subscription) return null
      if (!response.ok) throw Error()
      const result = await response.json()
      if (!action) return applicationKey(result.key)
      if (typeof result.subscribed !== "boolean" || typeof result.deliveryUnconfirmed !== "boolean") throw Error()
      return result
    } finally { clearTimeout(timeout) }
  }

  function registered(result) {
    enabled = result.subscribed
    if (!enabled) return ""
    return result.deliveryUnconfirmed ? "Registered · Delivery unconfirmed" : "Alerts on"
  }

  async function refresh(manual=false) {
    if (busy || checking || (!subscription && (key !== undefined || (!manual && Date.now() < retryAt)))) return
    const before = generation
    checking = true
    try {
      if (!key) {
        if (!subscription) {
          registration = await worker.getRegistration("/")
          subscription = await registration?.pushManager.getSubscription()
        }
        const recovered = await api()
        if (before !== generation) return
        key = recovered
        retryAt = 0
        if (!subscription) return show("")
      }
      const result = await api("status",subscription.toJSON())
      if (before === generation) show(registered(result))
    } catch {
      if (before === generation) {
        if (!subscription) {
          retryAt = Date.now() + delay
          delay = Math.min(300000,delay*2)
        }
        show("Alert status unavailable.")
      }
    } finally { checking = false }
  }

  async function enable() {
    if (!key || enabled) return ""
    if (notifications.permission !== "granted" && await notifications.requestPermission() !== "granted")
      return "Allow notifications in browser settings."
    if (!registration) {
      await worker.register("/worker.js",{scope:"/"})
      registration = await worker.ready
    }
    subscription ??= await registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key})
    return registered(await api("subscribe",subscription.toJSON())) || "Could not enable alerts."
  }

  async function disable() {
    if (!subscription) return ""
    const body = subscription.toJSON()
    if (!await subscription.unsubscribe() && await registration.pushManager.getSubscription()) throw Error()
    subscription = null
    enabled = false
    try { if (!(await api("unsubscribe",body)).subscribed) return "Alerts off" } catch {}
    return "Off on this device. Server removal unconfirmed."
  }

  async function change(action) {
    if (busy) return
    generation++
    busy = true
    show("Updating…")
    let message
    try { message = await action() }
    catch {
      message = action === disable ? "Check browser settings to turn off alerts." : "Could not enable alerts."
    } finally {
      busy = false
      show(message)
    }
  }

  on.onclick = () => retryAt ? refresh(true) : change(enable)
  off.onclick = () => change(disable)
  await refresh()
  return refresh
}

if (typeof document !== "undefined" && navigator.serviceWorker && window.PushManager && window.Notification) {
  const el = id => document.getElementById(id)
  alerts({panel:el("alerts"),on:el("alerts-on"),off:el("alerts-off"),status:el("alerts-status")},
         navigator.serviceWorker,window.Notification,window.fetch.bind(window)).then(refresh => {
    const check = () => { if (!document.hidden) refresh() }
    document.addEventListener("visibilitychange",check)
    setInterval(check,60000)
  })
}
