import assert from "node:assert/strict"
import test from "node:test"
import { setTimeout as delay } from "node:timers/promises"
import { coreTiles, createHoldings } from "./holdings.mjs"

test("Core slots retain cooldowns, pending exits and separate lots in order but omit entries and vacancies", () => {
  const slots = [
    { symbol: "BUY", action: "OPEN" },
    { symbol: null, action: "COOL", cooldown: 14 },
    { symbol: null, action: "-" },
    { symbol: "AAA", action: "HOLD", company: "Example" },
    { symbol: "AAA", action: "CLOSE", company: "Example" },
    { symbol: "BBB", action: "-" },
    { symbol: "CCC", action: "TRIM" },
    { symbol: "DDD", action: "ADD" }
  ]
  assert.deepEqual(coreTiles(slots), [
    { index: 1, cooldown: 14 },
    { index: 3, symbol: "AAA", company: "Example" },
    { index: 4, symbol: "AAA", company: "Example" },
    { index: 5, symbol: "BBB", company: "BBB" },
    { index: 6, symbol: "CCC", company: "CCC" },
    { index: 7, symbol: "DDD", company: "DDD" }
  ])
  assert.deepEqual(coreTiles([slots[0], slots[2]]), [])
})

test("cooldowns refresh without changing selection and opening a quote clears it", async t => {
  const element = tag => ({
    tag, dataset: {}, children: [],
    getContext() { return null },
    setAttribute(key, value) { this[key] = value },
    toggleAttribute(key, value) { this[key] = value },
    addEventListener(event, handler) { this[event] = handler },
    append(...nodes) { this.children.push(...nodes) },
    replaceChildren(...nodes) { this.children = nodes },
    set textContent(text) { this.children = []; this.text = text },
    get textContent() { return this.text },
    get childElementCount() { return this.children.length },
    remove() {}
  })
  globalThis.document = { createElement: element }
  globalThis.ResizeObserver = class { observe() {} }
  t.after(() => {
    delete globalThis.document
    delete globalThis.ResizeObserver
  })
  const grid = element("div"), title = element("h2")
  const holdings = createHoldings({ querySelector: key => key === ".cp-grid" ? grid : title })
  const cool = cooldown => ({ symbol: null, action: "COOL", cooldown })
  const share = { symbol: "BRK.B", action: "HOLD", company: "Berkshire Hathaway" }
  const other = { symbol: "XYZ", action: "CLOSE" }
  holdings.update([share, cool(14), other])
  const [button, tile] = grid.children
  assert.equal(tile.tag, "span")
  assert.equal(tile.click, undefined)
  assert.equal(tile["aria-pressed"], undefined)
  assert.equal(tile.textContent, "14")
  assert.equal(tile.className, "cp-asset cp-cooldown")
  assert.equal(tile.role, "img")
  assert.equal(tile["aria-label"], "Cooldown, 14 trading days remaining")
  assert.equal(title.children.length, 0)
  button.click()
  const [link] = title.children
  assert.equal(link.tag, "a")
  assert.equal(link.textContent, share.company)
  assert.equal(link.href, "https://finance.yahoo.com/quote/BRK-B/")
  assert.equal(link.target, "_blank")
  assert.equal(link.rel, "noopener noreferrer")
  holdings.update([share, cool(1), other])
  assert.equal(grid.children[1].textContent, "1")
  assert.equal(grid.children[1]["aria-label"], "Cooldown, 1 trading day remaining")
  assert.equal(grid.children[0]["aria-pressed"], "true")
  assert.equal(title.children[0].href, link.href)
  const [refreshed] = title.children
  refreshed.auxclick({ button: 2 })
  await delay(0)
  assert.equal(title.children[0], refreshed)
  refreshed.click()
  assert.equal(title.children[0], refreshed)
  await delay(0)
  assert.equal(grid.children[0]["aria-pressed"], "false")
  assert.equal(title.children.length, 0)
  assert.equal(title.textContent, "Core holdings")
  assert.equal(title["data-active"], false)
  grid.children[2].click()
  assert.equal(title.children[0].textContent, "XYZ")
  assert.equal(title.children[0].href, "https://finance.yahoo.com/quote/XYZ/")
  title.children[0].auxclick({ button: 1 })
  await delay(0)
  assert.equal(grid.children[2]["aria-pressed"], "false")
  assert.equal(title.textContent, "Core holdings")
  grid.children[0].click()
  title.children[0].click()
  grid.children[2].click()
  await delay(0)
  assert.equal(grid.children[2]["aria-pressed"], "true")
  assert.equal(title.children[0].textContent, "XYZ")
  holdings.update([share, other, cool(21)])
  assert.equal(title.textContent, "Core holdings")
  assert.equal(title["data-active"], false)
  holdings.update([])
  assert.equal(title.textContent, "No Core holdings")
})
