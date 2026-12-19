import test from "node:test"
import assert from "node:assert/strict"
import {subscription,transport} from "./push.mjs"

const bytes = n => Buffer.alloc(n,4).toString("base64url")
const env = {STOCKER_PUSH_CONTACT:"mailto:test@example.invalid",
  STOCKER_PUSH_PUBLIC:bytes(65), STOCKER_PUSH_PRIVATE:bytes(32)}
const device = {endpoint:"https://web.push.apple.com/fixture",
                keys:{auth:bytes(16),p256dh:bytes(65)}}
const event = {kind:"fill",tag:"stocker-fill"}

test("only a normalized browser subscription is stored",() => {
  assert.deepEqual(subscription({...device,other:1,expirationTime:null}),device)
  for (const endpoint of ["http://web.push.apple.com/a","https://example.invalid/unrelated",""]) {
    assert.throws(() => subscription({...device,endpoint}))
  }
  assert.throws(() => subscription({...device,keys:{...device.keys,auth:"bad"}}))
  assert.throws(() => transport({...env,STOCKER_PUSH_PRIVATE:""},{}))
})

test("generic signals only, bounded provider lifetime and redacted failures",async () => {
  const calls = []
  const adapter = {setVapidDetails(){},async sendNotification(...args) {
    calls.push(args)
    return {statusCode:201}
  }}
  const {send,key} = transport(env,adapter)
  assert.equal(key,env.STOCKER_PUSH_PUBLIC)
  assert.equal(await send(device,{...event,extra:"unused"}),201)
  assert.deepEqual(calls,[[device,JSON.stringify(event),{TTL:600,timeout:10000,urgency:"normal"}]])
  await assert.rejects(send(device,{kind:"other",tag:"stocker-fill"}))
  await assert.rejects(send(device,{kind:"fill",tag:"other"}))
  await assert.rejects(send(device,{kind:"fill",tag:"stocker-health"}))
  assert.equal(calls.length,1)
  adapter.sendNotification = async () => {throw {statusCode:410,body:"private"}}
  assert.equal(await send(device,event),410)
  adapter.sendNotification = async () => {throw Error("private")}
  assert.equal(await send(device,event),0)
})
