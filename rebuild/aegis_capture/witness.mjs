// Offline comparison only. The caller authenticates custody and the prior job.
import { base } from "./review.mjs"
import { verify } from "./vault.mjs"

const { decode, hash } = await import(new URL("pipe.mjs", base))
const report = "Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate"
const json = value => Buffer.from(JSON.stringify(value))
const pin = value => typeof value === "string" && /^[a-f0-9]{64}$/.test(value) && value !== "0".repeat(64)

function check(ok) {
  if (!ok) throw Error("Invalid held witness")
}

function rateResult(result) {
  check(["R548.ONE.63.60", "R548.TWO.63.60"].includes(result))
}

export function checkedDay(custody) {
  rateResult(custody.result)
  return checkedCapture(custody)
}

export function checkedCapture({ wire, receipt, receiptSha256, claim, selected }) {
  check(Buffer.isBuffer(receipt) && receipt.length > 0 && receipt.length < 4096 &&
    pin(receiptSha256) && hash(receipt) === receiptSha256 &&
    typeof claim === "string" && /^[a-f0-9]{32}$/.test(claim))
  const { close, lineage, shared_sha256 } = selected
  check(Object.keys(selected).length === 3 &&
    ["close", "lineage", "shared_sha256"].every(name => Object.hasOwn(selected, name)) &&
    close === "2026-12-30" && pin(lineage) && pin(shared_sha256))
  let files
  const sealed = verify(wire, (data, mode) => {
    const frame = decode(data, mode)
    files = frame.files
    return frame
  })
  const { captured, digest } = sealed
  check(sealed.report === report && pin(digest) && receipt.equals(json({
    sha256: hash(wire), claim, report, held: true, trading: false, admitted: false,
    selected: { close, lineage, shared_sha256 }, captured, digest
  })))
  const day = JSON.parse(files.get("day.json"))
  const supplement = hash(files.get("context.json"))
  check(pin(day.digest) && pin(day.receipt_sha256) && pin(supplement))
  return { captured, digest, files, day, supplement }
}

function match(response, custody, requireResult, result = custody.result) {
  check(Buffer.isBuffer(response) && response.length > 0 && response.length <= 1024)
  const { selected: { lineage, shared_sha256 } } = custody
  requireResult(custody.result)
  const { captured, digest, day, supplement } = checkedCapture(custody)
  // Only an independent rebuild can corroborate the three guest output pins.
  const output = JSON.parse(response)
  check(pin(output.reviews) && pin(output.lineage) && output.lineage !== lineage &&
    pin(output.shared_sha256) && output.shared_sha256 !== shared_sha256)
  const expected = json({
    admitted: false, books: 63, close: captured, format: "aegis-held-review/1", frame: digest, held: true,
    lineage: output.lineage, observation: day.digest, previous: lineage, prior_shared: shared_sha256,
    receipt: day.receipt_sha256, result, reviews: output.reviews, shared_sha256: output.shared_sha256,
    supplement, trading: false, voters: 60
  })
  check(response.equals(expected))
  return expected
}

export function verifyWitness(response, custody) {
  try { return match(response, custody, rateResult) }
  catch { throw Error("Invalid held witness") }
}

// Independent output allowlist. Keep the frozen 5.33 vault unchanged.
const families = new Set([
  "capital_gains_distributions", "cash_dividends", "forward_splits", "stock_dividends", "reverse_splits",
  "spin_offs", "rights_distributions", "unit_splits", "cash_mergers", "stock_mergers", "stock_and_cash_mergers",
  "reorganizations", "redemptions", "partial_calls", "worthless_removals", "name_changes", "unknown"
])
const dates = new Set(["process_date", "ex_date", "payable_date", "record_date", "effective_date"])
const rates = new Set(["rate", "old_rate", "new_rate"])

function day(value) {
  return /^(?:19|20)\d{2}-\d{2}-\d{2}$/.test(value) && Number.isFinite(Date.parse(value)) &&
    new Date(value).toISOString().slice(0, 10) === value
}

function changes(text) {
  if (text === "none") return
  let last = ""
  for (const item of text.split(",")) {
    const [name, pair, ...rest] = item.split("=")
    check(!rest.length && last < name)
    last = name
    if (["other", "symbol", "cusip"].includes(name)) {
      check(pair === undefined)
      continue
    }
    check(rates.has(name) || dates.has(name) || ["special", "foreign", "currency"].includes(name))
    if (pair === undefined) continue
    const values = pair.split(">")
    check(values.length === 2)
    for (const value of values) {
      if (value === "X" || value === "N") continue
      if (rates.has(name)) check(/^(?:0|[1-9]\d{0,7})(?:\.\d{1,18})?$/.test(value))
      else if (dates.has(name)) check(day(value))
      else if (name === "currency") check(/^[A-Z]{3}$/.test(value))
      else check(value === "T" || value === "F")
    }
  }
}

export function checkedNotices(response) {
  check(Buffer.isBuffer(response) && response.length > 0 && response.length <= 8192)
  const text = response.toString("latin1")
  if (/^C553\.2[0-9]$/.test(text)) return text
  const [prefix, ...rows] = text.split("|")
  if (rows.at(-1) === "MORE") rows.pop()
  check(prefix === "R553" && rows.length > 0 && rows.length <= 32)
  for (const row of rows) {
    const fields = row.split(":")
    const [symbol, family, due, source, kind, flags, terms] = fields
    check(fields.length === 7 && /^[A-Z][A-Z0-9.-]{0,14}$/.test(symbol) && families.has(family) &&
      day(due) && due > "2026-12-30" && ["P", "C", "B"].includes(source) &&
      ["CHANGED", "MISSING", "FILTERED", "CARRIED"].includes(kind) &&
      (flags === "????" || /^[01]{4}$/.test(flags)))
    changes(terms)
  }
  return text
}

// Two symbols and their identifiers, two rates, then five dates. Only
// category codes leave the comparison, never raw identifiers or terms.
const spinCodes = /^(?:[MNEOFVWA][MNEOY]){2}[MNEO1]{2}[MNEOD]{5}$/

export function checkedSpin(response) {
  check(Buffer.isBuffer(response) && response.length > 0 && response.length <= 128)
  const text = response.toString("latin1")
  if (/^C554\.[23][0-9]$/.test(text)) return text
  const fields = text.split("|")
  const [prefix, result, prior, current, changed] = fields
  check(fields.length === 5 && prefix === "R554" && /^(?:HELD|STEP2[0-9]|MATCH)$/.test(result) &&
    spinCodes.test(prior) && spinCodes.test(current) && /^[01]{12}$/.test(changed) && changed.includes("1"))
  if (result !== "HELD") {
    const mask = [...prior].map((code, i) => code === current[i] ? "0" : "1").join("") + "0"
    check(/^F[YEMN][WAEMN][YEMN]11DDDD[MND]$/.test(prior) && /^FYAY11DDDD[MND]$/.test(current) &&
      ("AW".includes(prior[2]) || prior[3] === "Y") && prior.slice(4) === current.slice(4) && changed === mask)
  }
  return text
}

export function spinResult(result) {
  check(typeof result === "string" && result.length <= 128 && result.startsWith("R554|MATCH|") &&
    checkedSpin(Buffer.from(result)) === result)
}

export function verifySpinWitness(response, custody) {
  try { return match(response, custody, spinResult) }
  catch { throw Error("Invalid held witness") }
}

// The prior refusal is an input to this one comparison. It can never
// stand in for the distinct result of replaying the original records.
export function duplicatePrior(result) {
  check(result === "R554|HELD|FYFO11DDDDM|FYWY11DDDDM|001100000000")
}

function heldOutcome(response, custody, allowed, result) {
  try {
    if (Buffer.isBuffer(response) && response.length <= 10) {
      duplicatePrior(custody.result)
      const status = response.toString("latin1")
      check(allowed.test(status))
      checkedCapture(custody)
      return status
    }
    return match(response, custody, duplicatePrior, result)
  } catch { throw Error("Invalid held witness") }
}

export function verifyDuplicateWitness(response, custody) {
  return heldOutcome(response, custody, /^(?:R564\|OTHER|C564\.[2-4][0-9])$/, "R564|DUPLICATE|63|60")
}

export function verifyWatchWitness(response, custody) {
  return heldOutcome(response, custody, /^C567\.[2-4][0-9]$/, "R567|WATCH|63|60")
}

export function verifyInventory(response, custody) {
  try {
    duplicatePrior(custody.result)
    check(Buffer.isBuffer(response) && response.length <= 40)
    const status = response.toString("latin1")
    if (!/^C565\.[2-4][0-9]$/.test(status)) {
      const report = /^R565\|(2[1-9])\|([01]{32})$/.exec(status)
      // The original failure must be the first failed identity check.
      check(report && report[2].indexOf("1") === Number(report[1]) - 21)
    }
    checkedCapture(custody)
    return status
  } catch { throw Error("Invalid held witness") }
}
