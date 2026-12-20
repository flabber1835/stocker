import assert from "node:assert/strict"
import test from "node:test"
import {configure,enrollment,monitor} from "./notifications.mjs"

test("enrollment is disabled by default and only the configured owner origin can opt in",async () => {
  assert.equal(await configure({}),null)
  const origin = "https://display.example.ts.net"
  const rows = new Set()
  const push = {key:"fixture",journal:{
    subscribe:device => rows.add(device.endpoint),
    unsubscribe:endpoint => rows.delete(endpoint), has:endpoint => rows.has(endpoint),
    unconfirmed:endpoint => rows.has(endpoint)
  }}
  const key = n => Buffer.alloc(n,4).toString("base64url")
  const body = JSON.stringify({endpoint:"https://web.push.apple.com/fixture",
    keys:{auth:key(16),p256dh:key(65)}})
  const run = (action,owner,enabled=true) => {
    const req = {url:"/alerts/"+action,method:"POST",headers:{origin:owner,"content-type":"application/json"},
                 async *[Symbol.asyncIterator]() { yield Buffer.from(body) }}
    return enrollment(req,(code,data)=>code===200 ? JSON.parse(data) : code,origin,enabled && push)
  }
  assert.equal(await run("subscribe",origin,false),404)
  assert.equal(await run("subscribe",undefined),403)
  const off = {subscribed:false,deliveryUnconfirmed:false}
  const warning = {subscribed:true,deliveryUnconfirmed:true}
  assert.deepEqual(await run("status",origin),off)
  assert.deepEqual(await run("subscribe",origin),warning)
  assert.deepEqual(await run("status",origin),warning)
  assert.deepEqual(await run("unsubscribe",origin),off)
})

test("a slow provider cannot hide a health transition or start a duplicate delivery", async () => {
  let finish
  const wait = new Promise(resolve => { finish = resolve })
  const seen = []
  let deliveries = 0
  const journal = {
    observe(view) { seen.push(view) },
    async deliver() { deliveries++; await wait; return {} }
  }
  const poll = monitor({journal}, async () => seen.length ? null : "fresh",assert.fail)
  const first = poll()
  await new Promise(resolve => setImmediate(resolve))
  await poll()
  finish()
  await first
  assert.deepEqual(seen,["fresh",null])
  assert.equal(deliveries,1)
})
