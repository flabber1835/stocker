// Exercise the installed display without starting its queue, SEC lookup or public listener.
import { randomUUID } from "node:crypto"
import { once } from "node:events"
import { readFile } from "node:fs/promises"
import { get } from "node:http"
import { join } from "node:path"
import { pathToFileURL } from "node:url"
import { parseEnv } from "node:util"

function requireCheck(ok) {
  if (!ok) throw Error("Display qualification failed")
}

async function view(port, host, login, status) {
  const headers = { host }
  if (login !== undefined) headers["tailscale-user-login"] = login
  const req = get({ hostname: "127.0.0.1", port, path: "/view.json", headers,
    agent: false, signal: AbortSignal.timeout(5000) })
  const [res] = await once(req, "response")
  const parts = []
  let size = 0
  for await (const chunk of res) {
    size += chunk.length
    requireCheck(size <= 128 * 1024)
    parts.push(chunk)
  }
  requireCheck(res.statusCode === status && res.headers["cache-control"] === "no-store")
  if (status === 403) return requireCheck(size === 0)
  requireCheck(res.headers["content-type"] === "application/json")
  return JSON.parse(Buffer.concat(parts).toString("utf8"))
}

export async function qualifyRoute(root, modules) {
  const display = join(root, "AegisMax")
  const env = {
    ...parseEnv(await readFile(join(display, "display.env"), "utf8")),
    ...parseEnv(await readFile(join(display, "push", "sender.env"), "utf8"))
  }
  const watch = JSON.parse(await readFile(join(root, "AegisMaxWatch", "settings.json"), "utf8"))
  const { displayServer, settings, validView } = await import(pathToFileURL(join(modules, "server.mjs")))
  const { sender } = await import(pathToFileURL(join(modules, "max_push.mjs")))
  const config = settings(env)
  requireCheck(config.origin === watch.origin && config.path === join(display, "state", "view.json"))
  requireCheck(env.AEGIS_MAX_PUSH === "1")
  sender(env, config.secContact, null) // Validate the configured pair without opening the queue.
  const login = randomUUID()
  const server = displayServer({ host: config.host, origin: config.origin, login, path: config.path })
  try {
    server.listen(0, "127.0.0.1")
    await once(server, "listening")
    const { port } = server.address()
    await view(port, config.host, undefined, 403)
    await view(port, config.host, "unrecognized", 403)
    requireCheck(validView(await view(port, config.host, login, 200)))
  } finally {
    server.close()
    server.closeAllConnections()
  }
}

if (import.meta.main) {
  try {
    const release = process.argv[2]
    requireCheck(process.argv.length === 3 && /^app-[0-9a-f]{40}$/.test(release))
    const root = "C:\\Users\\AegisSvc\\AppData\\Local"
    await qualifyRoute(root, join(root, "AegisMax", release, "rebuild", "aegis_display"))
  } catch {
    process.exitCode = 1
  }
}
