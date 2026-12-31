// No network interception, cache, or subscription renewal.
self.addEventListener("push", event => {
  event.waitUntil(self.registration.showNotification("Welcome to Caesar’s Palace"))
})
