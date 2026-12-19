const messages = new Map([
  ["problem","A system check needs attention."],
  ["resolved","A system check has recovered."],
  ["fill","New fills in the trading journal."]
])

self.addEventListener("push",event => {
  let data
  try { data = event.data.json() } catch { return }
  if (!messages.has(data?.kind) || typeof data.tag !== "string" || !data.tag.trim() ||
      data.tag.length > 160 || Object.keys(data).length !== 2) return
  event.waitUntil(self.registration.showNotification("Caesar’s Palace",{
    body:messages.get(data.kind),tag:data.tag,icon:"/icon.svg"
  }))
})

self.addEventListener("notificationclick",event => {
  event.notification.close()
  event.waitUntil((async () => {
    const pages = await self.clients.matchAll({type:"window",includeUncontrolled:true})
    const page = pages.find(client => client.url === self.registration.scope)
    return page ? page.focus() : self.clients.openWindow("/")
  })())
})
