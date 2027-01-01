// Offline comparison only. The caller authenticates custody and the prior 5.48 job.
import { decode, hash } from "../aegis_roth/pipe.mjs"
import { verify } from "./vault.mjs"

const report = "Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate"
const json = value => Buffer.from(JSON.stringify(value))
const pin = value => typeof value === "string" && /^[a-f0-9]{64}$/.test(value) && value !== "0".repeat(64)

function check(ok) {
  if (!ok) throw Error("Invalid held witness")
}

export function checkedDay({ wire, receipt, receiptSha256, claim, selected, result }) {
  check(["R548.ONE.63.60", "R548.TWO.63.60"].includes(result))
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

function match(response, custody) {
  check(Buffer.isBuffer(response) && response.length > 0 && response.length <= 1024)
  const { selected: { lineage, shared_sha256 }, result } = custody
  const { captured, digest, day, supplement } = checkedDay(custody)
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
  try { return match(response, custody) }
  catch { throw Error("Invalid held witness") }
}
