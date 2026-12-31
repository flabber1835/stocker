import assert from "node:assert/strict"
import { copyFile, mkdtemp, readFile, rmdir, unlink, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import test from "node:test"
import { pathToFileURL } from "node:url"
import { bells } from "./bells.mjs"

const path = new URL("./calendar.json", import.meta.url)
const calendar = await readFile(path, "utf8")

function expect(now, open, at) {
  assert.deepEqual(bells(Date.parse(now)), { open, at: Date.parse(at) })
}

test("scheduled bells include the opening instant and exclude the closing instant", () => {
  expect("2026-12-31T14:29:59.999Z", false, "2026-12-31T14:30:00Z")
  expect("2026-12-31T14:30:00Z", true, "2026-12-31T21:00:00Z")
  expect("2026-12-31T20:59:59.999Z", true, "2026-12-31T21:00:00Z")
  expect("2026-12-31T21:00:00Z", false, "2027-01-04T14:30:00Z")
  expect("2027-01-01T16:30:00Z", false, "2027-01-04T14:30:00Z")
  expect("2027-01-03T23:59:59Z", false, "2027-01-04T14:30:00Z")
})

test("Thanksgiving and shortened Friday use the exchange bell, not the collection deadline", () => {
  expect("2026-11-26T16:00:00Z", false, "2026-11-27T14:30:00Z")
  expect("2026-11-27T14:30:00Z", true, "2026-11-27T18:00:00Z")
  expect("2026-11-27T18:00:00Z", false, "2026-11-30T14:30:00Z")
})

test("both New York daylight saving transitions change the UTC session", () => {
  expect("2027-03-12T21:00:00Z", false, "2027-03-15T13:30:00Z")
  expect("2027-03-15T13:30:00Z", true, "2027-03-15T20:00:00Z")
  expect("2027-11-05T20:00:00Z", false, "2027-11-08T14:30:00Z")
  expect("2027-11-08T14:30:00Z", true, "2027-11-08T21:00:00Z")
})

test("every transition has one future target until the last close", () => {
  const times = JSON.parse(calendar)
  assert.equal(times.length, 2 * 3012)
  for (let index = 0; index < times.length; index++) {
    const at = times[index]
    assert.ok(Number.isSafeInteger(at) && (!index || times[index - 1] < at))
    assert.deepEqual(bells(at - 1), { open: index % 2 === 1, at })
    if (index + 1 < times.length)
      assert.deepEqual(bells(at), { open: index % 2 === 0, at: times[index + 1] })
  }
})

test("invalid clocks and instants outside supported coverage omit the countdown", () => {
  expect("2024-01-01T05:00:00Z", false, "2024-01-02T14:30:00Z")
  expect("2035-12-31T14:30:00Z", true, "2035-12-31T21:00:00Z")
  const now = Date.parse("2026-12-31T14:30:00Z")
  for (const invalid of [null, undefined, NaN, Infinity, true, String(now), now + 0.5, new Date(now),
    Date.parse("2024-01-01T04:59:59.999Z"), Date.parse("2035-12-31T21:00:00Z"), Date.parse("2036-01-08T11:00:00Z")])
    assert.equal(bells(invalid), null)
})

test("a missing file or even one shifted bell suppresses the countdown", async t => {
  const dir = await mkdtemp(join(tmpdir(), "roth-bells-"))
  const script = join(dir, "bells.mjs")
  const data = join(dir, "calendar.json")
  t.after(async () => {
    await unlink(script)
    await unlink(data)
    await rmdir(dir)
  })
  await copyFile(new URL("./bells.mjs", import.meta.url), script)
  const url = pathToFileURL(script).href
  const now = Date.parse("2026-12-31T14:30:00Z")
  assert.equal((await import(url)).bells(now), null)
  const end = Date.parse("2026-12-31T21:00:00Z")
  await writeFile(data, calendar.replace(String(end), String(end + 60_000)), { flag: "wx" })
  assert.equal((await import(url + "?changed")).bells(now), null)
})
