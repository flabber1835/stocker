import { gzipSync } from "node:zlib"
import { hash } from "../aegis_roth/pipe.mjs"

const json = value => Buffer.from(JSON.stringify(value))

function number(n, width = 4) {
  const bytes = Buffer.alloc(width)
  if (width === 8) bytes.writeBigUInt64BE(BigInt(n))
  else bytes.writeUIntBE(n, 0, width)
  return bytes
}

// Only the wire layout is under test. The held guest performs the native market decoding.
export function wire(report = "Q533.CLEAR.OK", change = {}) {
  const session = "2026-12-31"
  const receipt = JSON.stringify({ session, version: "rc1-daily-1" })
  const payload = json({ actions: {}, catalog: {}, prices: {}, receipt })
  const digest = hash(Buffer.concat([Buffer.from("testudo-evidence/1\0"), payload]))
  const pin = hash(Buffer.from(receipt))
  const files = {
    "context.json": json({ captured_at: "2026-12-31T22:31:00+00:00", equity: {}, observation: digest,
      receipt: pin, schema: "aegis-context/5", session, sources: {}, ...change.context }),
    "day.json": json({ digest, receipt_sha256: pin, session, ...change.day }),
    "observation.gz": gzipSync(payload),
    ...change.files
  }
  const rows = Object.entries(files)
  const index = json(rows.map(([key, data]) => [key, data.length, hash(data)]))
  const archive = Buffer.concat([Buffer.from("AEGIS-BACKUP/1\n"), ...Object.values(files), index, number(index.length, 8)])
  const result = json({ digest: hash(archive), captured: session, report, ...change.result })
  return Buffer.concat([number(result.length), result, number(rows.length),
    ...rows.flatMap(([name, data]) => [number(name.length, 1), Buffer.from(name), number(data.length), data])])
}
