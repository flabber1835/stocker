import {createServer} from "node:http"
import {open, readFile} from "node:fs/promises"
import {isAbsolute} from "node:path"
import {validView} from "./view.mjs"
import {companyLabels} from "./names.mjs"
import {configure,enrollment,monitor} from "./notifications.mjs"

const assets = new Map([
  ["/",["index.html","text/html; charset=utf-8"]],
  ["/theme.css",["theme.css","text/css"]],
  ["/C64_Pro_Mono-STYLE.woff2",["C64_Pro_Mono-STYLE.woff2","font/woff2"]],
  ["/mobile.css",["mobile.css","text/css"]],
  ["/screen.mjs",["screen.mjs","text/javascript"]],
  ["/view.mjs",["view.mjs","text/javascript"]],
  ["/alerts.mjs",["alerts.mjs","text/javascript"]],
  ["/worker.js",["worker.js","text/javascript"]],
  ["/icon.svg",["icon.svg","image/svg+xml"]],
  ["/forum.svg",["forum.svg","image/svg+xml"]],
  ["/app.webmanifest",["app.webmanifest","application/manifest+json"]]
])
const headers = {
  "Cache-Control":"no-store",
  "Content-Security-Policy":"default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
  "Referrer-Policy":"no-referrer",
  "X-Content-Type-Options":"nosniff"
}

export async function snapshot(path) {
  const file = await open(path,"r")
  try {
    const info = await file.stat()
    if (!info.isFile() || info.size > 512 * 1024) return null
    const data = JSON.parse(await file.readFile("utf8"))
    return validView(data) ? data : null
  } finally { await file.close() }
}

export function settings(env) {
  const {STOCKER_MOBILE_LOGIN:login,STOCKER_MOBILE_ORIGIN:origin,STOCKER_MOBILE_VIEW:path} = env
  const url = new URL(origin)
  if (url.protocol !== "https:" || url.origin !== origin || !url.hostname.endsWith(".ts.net") ||
      !login?.trim() || !isAbsolute(path)) throw Error("Check private mobile settings")
  return {origin,login,host:url.host,path}
}

export function displayServer(config,push=null,{pushFailed=false,secContact}={}) {
  const server = createServer({requestTimeout:15000,headersTimeout:10000}, async (req,res) => {
    const reply = (status,data="",type="text/plain") =>
      res.writeHead(status,{...headers,"Content-Type":type}).end(data)
    const h = req.headers
    if (req.socket.remoteAddress !== "127.0.0.1" || h.host !== config.host ||
        h["tailscale-user-login"] !== config.login || (h.origin && h.origin !== config.origin))
      return reply(403)
    try {
      if (req.url === "/alerts.json" || req.url.startsWith("/alerts/")) {
        if (pushFailed) return reply(503)
        return await enrollment(req,reply,config.origin,push)
      }
      if (req.method !== "GET") return reply(405)
      if (req.url === "/view.json") {
        const view = await snapshot(config.path)
        if (!view) return reply(503)
        label(view.plan)
        if (pushFailed) view.health.push({name:"Notifications",ok:false,detail:"Push unavailable"})
        return reply(200,JSON.stringify(view),"application/json")
      }
      const asset = assets.get(req.url)
      if (!asset) return reply(404)
      return reply(200,await readFile(new URL(asset[0],import.meta.url)),asset[1])
    } catch { return reply(503) }
  })
  const label = companyLabels(server,secContact)
  return server
}

export async function prepareDisplay(env,setup=configure,report=console.error) {
  const config = settings(env)
  const secContact = env.STOCKER_MOBILE_SEC_CONTACT
  let push
  try { push = await setup(env) }
  catch {
    report("Check private push configuration")
    return displayServer(config,null,{pushFailed:true,secContact})
  }
  const server = displayServer(config,push,{secContact})
  if (push) server.once("listening",() => {
    const poll = monitor(push,() => snapshot(config.path),report)
    setInterval(poll,60000).unref()
    void poll()
  })
  return server
}

if (import.meta.main) (await prepareDisplay(process.env)).listen(8185,"127.0.0.1")
