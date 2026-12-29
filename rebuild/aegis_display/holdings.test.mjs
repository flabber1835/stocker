import assert from "node:assert/strict"
import test from "node:test"
import { coreLots } from "./holdings.mjs"

test("the Core grid contains only occupied model lots and retains pending exits and duplicate symbols", () => {
  const slots = [
    { symbol: "BUY", action: "OPEN" },
    { symbol: null, action: "COOL" },
    { symbol: null, action: "-" },
    { symbol: "AAA", action: "HOLD", company: "Example" },
    { symbol: "AAA", action: "CLOSE", company: "Example" },
    { symbol: "BBB", action: "-" },
    { symbol: "CCC", action: "TRIM" },
    { symbol: "DDD", action: "ADD" }
  ]
  assert.deepEqual(coreLots(slots), [
    { index: 3, symbol: "AAA", company: "Example" },
    { index: 4, symbol: "AAA", company: "Example" },
    { index: 5, symbol: "BBB", company: "BBB" },
    { index: 6, symbol: "CCC", company: "CCC" },
    { index: 7, symbol: "DDD", company: "DDD" }
  ])
  assert.deepEqual(coreLots(slots.slice(0, 3)), [])
})
