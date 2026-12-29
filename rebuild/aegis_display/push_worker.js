// No fetch handler or cache. Never display, persist or follow arbitrary payload content.
const messages = new Map([
  ["close", "The daily close is ready."],
  ["plan", "The next PAPER trading plan is ready."],
  ["exposure", "The target exposure changed."],
  ["risk", "Check the risk alert."],
  ["clear", "The risk alert cleared."],
  ["fill", "New PAPER fills are available."],
  ["corporate", "A corporate action needs review."],
  ["problem", "Check the PAPER trading and monitoring status."],
  ["resolved", "A system check has recovered."],
  ["test", "Test notification for this device."]
])

self.addEventListener("push", event => {
  let data
  try { data = event.data.json() } catch { return }
  if (!messages.has(data?.kind) || data.tag !== "aegis-max-" + data.kind || Object.keys(data).length !== 2) return
  event.waitUntil(self.registration.showNotification("Aegis Max", {
    body: messages.get(data.kind), tag: data.tag, icon: "/icon.svg", renotify: true
  }))
})

self.addEventListener("notificationclick", event => {
  event.notification.close()
  event.waitUntil((async () => {
    const pages = await self.clients.matchAll({type: "window", includeUncontrolled: true})
    const page = pages.find(client => client.url === self.registration.scope)
    return page ? page.focus() : self.clients.openWindow("/")
  })())
})
