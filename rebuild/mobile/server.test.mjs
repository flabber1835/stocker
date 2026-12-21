import assert from "node:assert/strict"
import {createHash} from "node:crypto"
import {existsSync} from "node:fs"
import {once} from "node:events"
import {mkdtemp, writeFile, rm} from "node:fs/promises"
import {request} from "node:http"
import {tmpdir} from "node:os"
import {join} from "node:path"
import test from "node:test"
import {displayServer,prepareDisplay,settings} from "./server.mjs"
import {openAlerts} from "./alert_journal.mjs"
import {configure,monitor} from "./notifications.mjs"

async function fixture(t,push) {
  const root = await mkdtemp(join(tmpdir(),"display-test-"))
  let server
  t.after(async () => {
    if (server?.listening) await new Promise(resolve => server.close(resolve))
    push?.journal?.close()
    await rm(root,{recursive:true})
  })
  const path = join(root,"view.json")
  const config = settings({STOCKER_MOBILE_LOGIN:"fixture", STOCKER_MOBILE_VIEW:path,
    STOCKER_MOBILE_ORIGIN:"https://display.example.ts.net"})
  if (push) {
    push.journal = openAlerts(join(root,"queue.sqlite"))
  }
  server = displayServer(config,push)
  server.listen(0,"127.0.0.1")
  await once(server,"listening")
  const get = (url,headers={},method="GET",body) => new Promise((resolve,reject) => {
    const r = request({host:"127.0.0.1",port:server.address().port,path:url,method,
      headers:{host:config.host,"tailscale-user-login":config.login,...headers}},res => {
      const chunks = []
      res.on("data",part => chunks.push(part))
      res.on("end",() => resolve({status:res.statusCode,headers:res.headers,data:Buffer.concat(chunks)}))
    })
    r.on("error",reject)
    r.end(body)
  })
  return {get,path,config}
}

test("private RGB theme uses a local, unmodified C64 font with a system fallback",async t => {
  const {get} = await fixture(t)
  const css = (await get("/theme.css")).data.toString()
  const name = "C64_Pro_Mono-STYLE.woff2"
  assert.deepEqual(css.match(/url\([^)]+\)/g),['url("/'+name+'")'])
  assert.match(css,/font-display:\s*swap/)
  assert.match(css,/"C64 Pro Mono",.*monospace/)
  const app = JSON.parse((await get("/app.webmanifest")).data)
  assert.equal(app.theme_color,"#706deb")
  assert.equal(app.background_color,app.theme_color)
  assert.ok((await get("/")).data.includes('name="theme-color" content="'+app.theme_color+'"'))
  for (const rgb of ["#ff0000","#00ff00",app.theme_color,"#2e2c9b","#ffff00","#000000","#ffffff"])
    assert.ok(css.includes(rgb))
  assert.equal((await get("/"+name,{"tailscale-user-login":"other"})).status,403)
  const font = await get("/"+name)
  if (!existsSync(new URL(name,import.meta.url))) {
    // A source checkout intentionally contains no licensed binary.
    assert.equal(font.status,503)
    return
  }
  assert.equal(font.status,200)
  assert.equal(font.headers["content-type"],"font/woff2")
  assert.equal(createHash("sha256").update(font.data).digest("hex"),
    "c61ff9e64e3ae6742ec168181d5ee92dc4b570bed77b8a2c70bd4e062a419834")
})

test("broken push setup preserves valid reports and disables enrollment",async t => {
  const root = await mkdtemp(join(tmpdir(),"display-setup-"))
  t.after(() => rm(root,{recursive:true}))
  const path = join(root,"view.json")
  const env = {STOCKER_MOBILE_LOGIN:"fixture",STOCKER_MOBILE_VIEW:path,
               STOCKER_MOBILE_ORIGIN:"https://display.example.ts.net"}
  const view = {version:2,observed:new Date().toISOString(),plan:null,fills:[],
                health:[{name:"Journal",ok:true,detail:"Ready"}]}
  await writeFile(path,JSON.stringify(view))
  const messages = []
  const setup = async () => { throw Error("private failure") }
  const log = message => messages.push(message)
  await assert.rejects(prepareDisplay({},setup,log))
  const server = await prepareDisplay(env,setup,log)
  assert.deepEqual(messages,["Check private push configuration"])
  const disabled = await prepareDisplay(env)
  assert.equal(server.listenerCount("listening"),disabled.listenerCount("listening"))
  // Exercise the request handler without binding a socket or contacting a provider.
  const request = async (url,method="GET") => {
    const headers = {host:settings(env).host,"tailscale-user-login":"fixture"}
    const req = {method,url,headers,socket:{remoteAddress:"127.0.0.1"}}
    return server.listeners("request")[0](req,{writeHead:status => ({end:body => ({status,body})})})
  }
  assert.equal((await request("/alerts.json")).status,503)
  assert.equal((await request("/alerts/subscribe","POST")).status,503)
  const result = await request("/view.json")
  assert.equal(result.status,200)
  assert.deepEqual(JSON.parse(result.body),{...view,health:[
    ...view.health,{name:"Notifications",ok:false,detail:"Push unavailable"}]})
  await writeFile(path,"{}")
  assert.equal((await request("/view.json")).status,503)
})

test("display serves only fresh projections and installed assets for the configured owner",async t => {
  const {get,path} = await fixture(t)
  assert.equal(await configure({}),null)
  assert.equal((await get("/alerts.json")).status,404)
  assert.throws(() => settings({STOCKER_MOBILE_LOGIN:"fixture",
    STOCKER_MOBILE_ORIGIN:"https://display.example.ts.net"}))
  for (const url of ["/","/theme.css","/mobile.css","/app.webmanifest","/icon.svg","/forum.svg","/view.mjs","/screen.mjs"])
    assert.equal((await get(url)).status,200)
  assert.equal((await get("/",{"tailscale-user-login":"other"})).status,403)
  assert.equal((await get("/",{host:"other"})).status,403)
  assert.equal((await get("/server.mjs")).status,404)
  assert.equal((await get("/view.json",{},"POST")).status,405)
  assert.equal((await get("/view.json")).status,503)
  await writeFile(path,"{")
  assert.equal((await get("/view.json")).status,503)
  const data = {version:2,observed:new Date().toISOString(),plan:null,
    health:[{name:"Collector",ok:false,detail:"Unavailable"}],fills:null}
  for (const invalid of [{...data,observed:"2020-01-01T00:00:00Z"},{...data,account:{}}]) {
    await writeFile(path,JSON.stringify(invalid))
    assert.equal((await get("/view.json")).status,503)
  }
  await writeFile(path,JSON.stringify(data)+" ".repeat(512*1024))
  assert.equal((await get("/view.json")).status,503)
  await writeFile(path,JSON.stringify(data))
  const result = await get("/view.json")
  assert.equal(result.headers["cache-control"],"no-store")
  assert.deepEqual(JSON.parse(result.data),data)
})

test("opt-in, current health, recovery, new fills and opt-out with no provider calls",async t => {
  const deliveries = []
  const push = {key:"public",send:async (_,message) => { deliveries.push(message.kind); return 201 }}
  const {get,config} = await fixture(t,push)
  assert.deepEqual(JSON.parse((await get("/alerts.json")).data),{key:"public"})
  const headers = {origin:config.origin,"content-type":"application/json"}
  const key = n => Buffer.alloc(n,4).toString("base64url")
  const body = JSON.stringify({endpoint:"https://web.push.apple.com/fixture",
    keys:{auth:key(16),p256dh:key(65)}})
  const submit = (action,h=headers,data=body) => get("/alerts/"+action,h,"POST",data)
  assert.equal((await submit("subscribe",{})).status,403)
  assert.equal((await submit("subscribe",headers,"{}")).status,400)
  assert.equal((await submit("subscribe",headers," ".repeat(8193))).status,413)
  const status = async action => JSON.parse((await submit(action)).data).subscribed
  assert.equal(await status("status"),false)
  assert.equal(await status("subscribe"),true)
  let stamp = Date.now()-9000
  let id = 1, calls = 0, available = true
  const poll = monitor(push,async () => {
    calls++
    if (!available) throw Error()
    return {observed:new Date(++stamp).toISOString(),health:[{ok:true}],plan:{},
      fills:[{id:String(id),day:"2026-12-18"}]}
  },assert.fail)
  await Promise.all([poll(),poll()])
  assert.equal(calls,1)
  assert.deepEqual(deliveries,[])
  available = false
  await poll()
  await poll()
  available = true
  await poll()
  id++
  await poll()
  assert.equal(await status("unsubscribe"),false)
  id++
  await poll()
  assert.deepEqual(deliveries,["problem","resolved","fill"])
})
