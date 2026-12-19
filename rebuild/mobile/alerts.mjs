// Notification state is independent of the one-minute dashboard poll.
function applicationKey(key) {
  if (typeof key !== "string" || !/^[A-Za-z0-9_-]{87}=?$/.test(key)) throw Error()
  const bytes = atob(key.replace(/-/g,"+").replace(/_/g,"/"))
  if (bytes.length !== 65 || bytes.charCodeAt(0) !== 4) throw Error()
  return Uint8Array.from(bytes, c => c.charCodeAt(0))
}

export async function alerts({panel,on,off,status},worker,notifications,request) {
  let registration, subscription, key, busy = false, enabled = false

  function show(message) {
    panel.hidden = !key && !subscription && !message
    on.hidden = !key || enabled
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
      if (!response.ok) throw Error()
      const result = await response.json()
      if (!action) return applicationKey(result.key)
      if (typeof result.subscribed !== "boolean") throw Error()
      return result.subscribed
    } finally { clearTimeout(timeout) }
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
    enabled = await api("subscribe",subscription.toJSON())
    return enabled ? "Alerts on" : "Could not enable alerts."
  }

  async function disable() {
    if (!subscription) return ""
    const body = subscription.toJSON()
    if (!await subscription.unsubscribe() && await registration.pushManager.getSubscription()) throw Error()
    subscription = null
    enabled = false
    try { if (!await api("unsubscribe",body)) return "Alerts off" } catch {}
    return "Off on this device. Server removal unconfirmed."
  }

  async function change(action) {
    if (busy) return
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

  on.onclick = () => change(enable)
  off.onclick = () => change(disable)
  try {
    registration = await worker.getRegistration("/")
    subscription = await registration?.pushManager.getSubscription()
    key = await api()
    if (subscription) enabled = await api("status",subscription.toJSON())
    show(enabled ? "Alerts on" : "")
  } catch { show(subscription ? "Alert status unavailable." : "") }
}

if (typeof document !== "undefined" && navigator.serviceWorker && window.PushManager && window.Notification) {
  const el = id => document.getElementById(id)
  alerts({panel:el("alerts"),on:el("alerts-on"),off:el("alerts-off"),status:el("alerts-status")},
         navigator.serviceWorker,window.Notification,window.fetch.bind(window))
}
