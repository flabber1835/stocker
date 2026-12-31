import assert from "node:assert/strict"
import test from "node:test"
import { runInNewContext } from "node:vm"
import { readFileSync } from "node:fs"
import { renderFace, renderMissing } from "./face.mjs"
import { effects, reelPlan } from "./reels.mjs"
import { validPortrait } from "./portrait.mjs"

test("only the temporary suffix can change, with the true sign always last", () => {
  const digits = [7, 4, 3, 9]
  const next = () => digits.shift()
  const first = reelPlan(1200, false, next)
  assert.deepEqual(Array.from({ length: 4 }, (_, i) => first.faces.slice(-1 - i)), ["4", "74", "274", "1274"])
  assert.deepEqual(first.steps, ["127", "12"])
  assert.equal(first.amount, 12)
  assert.equal(first.stops.length, 5)
  assert.ok(first.stops[4] > 4.11)
  const second = reelPlan(-1200, false, next)
  assert.equal(second.faces, "1239")
  assert.deepEqual(second.steps, ["123", "12"])
  assert.equal(second.amount, -12)
  assert.deepEqual(first.stops, second.stops)
  assert.equal(digits.length, 0)
  for (const n of [1, 10, 101, 9999]) {
    for (const v of [n, -n]) {
      const p = reelPlan(100 * v, false, () => 0)
      assert.equal(p.amount, v)
      assert.equal(p.faces, String(n).padEnd(4, "0"))
      assert.equal(p.steps.at(-1) ?? p.faces, String(n))
    }
  }
})

test("neutral, inaccessible, overflow and reduced-motion cases", () => {
  for (const bad of [null, undefined, NaN, Infinity, true, 0.9, "100", 999950, -999950]) {
    assert.equal(reelPlan(bad), null)
  }
  for (const bad of [-1, 10, "3", 2.1]) assert.equal(reelPlan(1200, false, () => bad), null)
  assert.equal(reelPlan(999949).amount, 9999)
  assert.equal(reelPlan(-50).amount, -1)
  assert.equal(reelPlan(50).amount, 1)
  for (const v of [0, -49, 49]) {
    const zero = reelPlan(v, false, assert.fail)
    assert.equal(zero.amount, 0)
    assert.equal(zero.faces, "0")
    assert.deepEqual(zero.steps, [])
  }
  const quiet = reelPlan(1200, true, assert.fail)
  assert.equal(quiet.faces, "12")
  assert.deepEqual(quiet.steps, [])
})

test("mechanical spin, five stops, and no sign-specific sound until the final stop", () => {
  const sampleRate = 24000
  const context = {
    sampleRate,
    createBuffer(channels, n, rate) {
      assert.equal(rate, sampleRate)
      assert.equal(channels, 1)
      const wave = new Float32Array(n)
      return { getChannelData: () => wave }
    }
  }
  const { stops } = reelPlan(1200)
  const last = stops.at(-1)
  const [win, loss, flat] = [12, -12, 0].map(n => effects(context, stops, n).getChannelData(0))
  const part = (samples, at, length = 0.05) => samples.subarray(Math.round(at * sampleRate), Math.round((at + length) * sampleRate))
  const peak = (samples, at) => part(samples, at).reduce((p, x) => Math.max(p, Math.abs(x)), 0)
  const original = effects(context, reelPlan(127400).stops, 1274).getChannelData(0)
  assert.deepEqual(part(win, 0, 3.31), part(original, 0, 3.31))
  for (const clip of [win, loss, flat]) {
    assert.ok(clip.every(v => Math.abs(v) < 1))
    assert.ok(part(clip, 0, last + 0.13).every((sample, i) => sample === flat[i]))
    assert.ok(peak(clip, 0.5) > 0.01)
    for (const at of stops) assert.ok(peak(clip, at) > 0.15)
  }
  for (const delay of [0.135, 0.347, 0.559]) assert.ok(peak(win, last + delay) > 0.15)
  assert.ok(peak(loss, last + 0.87) > 0.2)
  assert.equal(peak(flat, last + 0.3), 0)
})

test("sub-dollar moves and exact zero are described distinctly", () => {
  for (const [cents, expected] of [[-49,"Rounds to "], [1,"Rounds to "], [0,"No change, "]])
    assert.equal(spin(cents).within(".rx-read").textContent, expected + "0 US dollars")
})

function spin(cents, check = () => {}) {
  let clock = 0
  const timers = [], nodes = new Map(), digits = [.74, .42]
  const node = () => ({
    children: [], dataset: {}, style: {}, attributes: new Set(),
    addEventListener(k, cb) { this[k] = cb },
    setAttribute(k) { this.attributes.add(k) }, removeAttribute(k) { this.attributes.delete(k) },
    appendChild(x) { this.children.push(x) }, append(x) { this.children.push(x) }
  })
  const within = selector => {
    if (!nodes.has(selector)) nodes.set(selector, node())
    return nodes.get(selector)
  }
  const js = readFileSync(new URL("./reels.mjs", import.meta.url), "utf8").replace(/^export /gm, "")
  runInNewContext(js + "\nwireReels(within, {}, () => ({cents,kind:'close',date:'2026-12-31'}), () => true, () => false)", {
    within, cents, Math: Object.assign(Object.create(Math), { random: () => digits.shift() }),
    document: { hidden: false, createElementNS: node, createElement: node },
    performance: { now: () => clock }, requestAnimationFrame: () => 1,
    cancelAnimationFrame() {}, clearTimeout() {},
    setTimeout(fn, delay) { timers.push({ fn, delay }) }
  })
  within(".rx-door").click()
  timers.sort((a,b) => a.delay - b.delay)
  for (const [ms, expected] of [[3100,"*1274"],[3500,"*127*"],[4020,"*127 "],[4300,"*12* "],
    [4950,"*12  "],[5410,"+12  "]]) {
    clock = ms
    while (timers.length && timers[0].delay <= ms) timers.shift().fn()
    const state = within(".rx-strips").children.map(reel => {
      if (reel.attributes.has("data-moving")) return "*"
      const drum = reel.children[0]
      if (drum.style.visibility === "hidden") return " "
      const face = drum.children.find(x => !x.hidden && x.style.transform.startsWith("translateY(0"))
      return face.children[0].children[0].textContent
    })
    check(state.join(""), expected, ms, within)
  }
  return { within }
}

test("only one extra reel respins at once and the significant reels stay left", () => {
  const { within } = spin(1200, (state, expected, ms, lookup) => {
    assert.equal(state, expected)
    assert.equal(lookup(".rx-read").textContent, ms < 5310 ? "Reels spinning" : "Profit of 12 US dollars")
  })
  assert.equal(within(".rx-timing").textContent, "Close 12/31 · USD")
})

const now = Date.UTC(2026, 11, 30, 22)
const close = "2026-12-30"
const status = { version: 1, boot: now - 160000, observed: now - 1000, source: "independent",
  held: true, trading: false, bound: false, close, due: close, books: 60, voters: 60, target: 0.6 }
const published = { ...status, lineage: "a".repeat(64), shared_sha256: "b".repeat(64) }
const days = Array.from({ length: 16 }, (_, i) => ({
  date: "2026-12-" + (15 + i), first: 0, scores: Array(60).fill(0), affected: 0
}))
const slots = Array.from({ length: 20 }, () => ({ action: "HOLD", symbol: "ABC", cooldown: 0 }))
const row = { version: 1, boot: status.boot, close, deadline: now + 5000, days, slots, target: status.target,
  lineage: published.lineage, shared_sha256: published.shared_sha256 }
const input = { status, portrait: null, now, bell: { at: now + 61000, open: false },
  key: "test", overdue: false, expires: now + 5000 }

test("model requires a fresh held current generation and complete, narrow evidence", () => {
  assert.equal(validPortrait(row, status, published, now), true)
  for (const change of [{ boot: 1 }, { lineage: "c".repeat(64) }, { shared_sha256: "d".repeat(64) },
    { deadline: now }, { close: "2026-02-30" }, { target: 0.1 }, { dollars: 42 }, { slots: slots.slice(1) },
    { days: days.slice(1) }, { days: [...days].reverse() }]) {
    assert.equal(validPortrait({ ...row, ...change }, status, published, now), false)
  }
  for (const change of [{ held: false }, { trading: true }, { bound: true }, { observed: now - 150000 },
    { observed: now + 1 }, { voters: 59 }, { due: "2026-12-31" }]) {
    assert.equal(validPortrait(row, { ...status, ...change }, published, now), false)
  }
  for (const change of [{ scores: [1] }, { affected: 1 }, { first: -1 }, { first: 2 }]) {
    const changed = [...days.slice(0, -1), { ...days.at(-1), ...change }]
    assert.equal(validPortrait({ ...row, days: changed }, status, published, now), false)
  }
  for (const change of [{ symbol: "<" }, { action: "OPEN" }, { cooldown: 5 }, { balance: 0 }]) {
    const changed = [...slots.slice(0, -1), { ...slots.at(-1), ...change }]
    assert.equal(validPortrait({ ...row, slots: changed }, status, published, now), false)
  }
})

test("only rolling defers refresh, with one reload on a visible return", () => {
  const html = renderFace({ ...input, expires: now + 140000 })
  const script = html.match(/<script nonce="test">([\s\S]*)<\/script>/)[1]
  for (const view of ["profit", "loss", "flat", "rolling", "door"]) {
    const callbacks = {}, timeouts = [], nodes = new Map()
    const querySelector = sel => {
      if (!nodes.has(sel)) nodes.set(sel, { dataset:{}, addEventListener(){}, setAttribute(){}, removeAttribute(){} })
      return nodes.get(sel)
    }
    const register = (key, fn) => { callbacks[key] = fn }
    let reloads = 0
    runInNewContext(script, {
      document: { hidden:false, querySelector, addEventListener:register },
      addEventListener:register, performance:{now:()=>0}, matchMedia:()=>({matches:true}),
      location: {reload(){ reloads++ }}, cancelAnimationFrame(){}, clearTimeout(){},
      setTimeout(fn, ms){ timeouts.push({ fn, ms }) }
    })
    querySelector(".rx-door").dataset.view = view
    timeouts.find(x => x.ms === 30000).fn()
    if (view === "rolling") {
      assert.equal(reloads, 0)
      querySelector(".rx-door").dataset.view = "profit"
      timeouts.at(-1).fn()
    }
    assert.equal(reloads, 1)
    callbacks.pageshow({persisted:true})
    callbacks.visibilitychange()
    assert.equal(reloads, 1)
    assert.equal(querySelector("main").hidden, true)
  }
})

test("status alone cannot provide a result, and an expired view hides everything", () => {
  const html = renderFace({ ...input, status: { ...status, cents: 123456, balance: 77777 } })
  assert.doesNotMatch(html, /"cents"|"balance"|call mipsu|Wealth Core exposure/i)
  const listeners = {}
  const nodes = new Map()
  const querySelector = name => {
    if (!nodes.has(name)) nodes.set(name, {
      hidden: true, dataset: {}, addEventListener: (key, run) => { listeners[key] = run },
      setAttribute() {}, removeAttribute() {}
    })
    return nodes.get(name)
  }
  const events = []
  const script = html.match(/<script nonce="test">([\s\S]*)<\/script>/)[1]
  runInNewContext(script, {
    document: { hidden: false, querySelector, addEventListener() {} },
    addEventListener() {}, performance: { now: () => 0 }, matchMedia: () => ({ matches: false }),
    setTimeout(fn, delay) { events.push({ fn, delay }) }, clearTimeout() {}, cancelAnimationFrame() {}
  })
  assert.equal(querySelector("main").hidden, false)
  listeners.click()
  assert.equal(querySelector(".rx-door").dataset.view, "unavailable")
  assert.equal(querySelector(".rx-unavailable").hidden, false)
  assert.equal(querySelector(".rx-machine").hidden, true)
  listeners.click()
  assert.equal(querySelector(".rx-door").dataset.view, "door")
  events.find(e => e.fn.name === "hide").fn()
  assert.equal(querySelector("main").hidden, true)
  assert.equal(querySelector("#unavailable").hidden, false)
  assert.equal(renderFace({ ...input, expires: now }), renderMissing("test"))
  const overdue = renderFace({ ...input, portrait: { days, slots }, overdue: true })
  assert.match(overdue, /data-state="stale" data-model="missing"/)
  assert.doesNotMatch(overdue, /"scores"/)
})
