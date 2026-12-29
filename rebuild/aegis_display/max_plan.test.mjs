// Exercise the real reducer, monitor and retry queue. No Web Push library, endpoints or transmissions.
import { test } from "node:test"
import assert from "node:assert/strict"
import { mkdtempSync, unlinkSync, rmdirSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { openQueue } from "./max_queue.mjs"
import { monitor } from "./max_push.mjs"
const start=Date.parse("2026-12-30T13:00:00Z")
const original=Date.now
async function run(mode) {
  const dir=mkdtempSync(join(tmpdir(),"max-synthetic-"))
  const db=join(dir,"synthetic.sqlite")
  const queue=openQueue(db)
  const record=[]
  const phone={endpoint:"synthetic"}
  let at=0, attempts=0
  try {
    Date.now=()=>start+at*1000
    const stamp=()=>new Date(Date.now()).toISOString().replace(".000Z","Z")
    queue.subscribe(phone)
    const view=async()=>({observed:stamp(),session:"2026-12-29",nextOpen:"2026-12-30",target:.55,
      attention:false,risk:{peer:false,rates:false},paper:{observed:stamp(),plan:{status:at===0?"pending":"ready"},fills:[]}})
    const health=async()=>at===90 && mode==='outage'?null:
         {observed:stamp(),filled:null,issues:at===90&&['hold','write_error'].includes(mode)?['hold']:[]}
    let q=queue
    if(mode==="write_error") q={...queue,observe(...args){
      if(at===90) throw new Error("injected one-cycle observation write failure")
      return queue.observe(...args)
    }}
    const cb=monitor({queue:q,send:async(_,notice)=>{
      const status=notice.kind==="plan"&&++attempts===1?503:201
      record.push({at,notice:notice.kind,status})
      return status
    }},view,health)
    const observations=[]
    for (at of [0,30,90,120,180,480,720]) {
      await cb.tick()
      if (mode==='hold' && (at===90 || at===120 || at===180)) {
        const check=await view()
        await cb.applyStatus(check)
        assert.equal(check.paper.plan.status,at===180?'ready':'blocked')
      }
      observations.push({at,issues:cb.status().issues,unconfirmed:queue.unconfirmed(phone.endpoint)})
    }
    return {mode,record,observations}
  } finally {
    Date.now=original
    queue.close()
    unlinkSync(db)
    rmdirSync(dir)
  }
}
test('a failed observation cannot send a queued plan, and a transient outage preserves a retry', async () => {
const rows=[]
for(const mode of ['healthy','outage','hold','write_error']) rows.push(await run(mode))
const delivered=rows.map(x=>x.record.filter(y=>y.notice==='plan'&&y.status===201).map(y=>y.at))
assert.deepEqual(delivered,[[90],[120],[180],[180]])
})
