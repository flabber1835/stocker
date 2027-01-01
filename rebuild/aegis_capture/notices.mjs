// The limited Windows worker authenticates the package, owns the claim and
// keeps the writer locked across this single read-only exchange.
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const program = "C:\\ProgramData\\AegisMaxRoth553"
const local = "C:\\Users\\AegisSvc\\AppData\\Local"

if (import.meta.main) {
  let code = "C553.10"
  if (process.argv.length === 2 && fileURLToPath(import.meta.url) === join(program, "notices.mjs")) {
    try {
      const { base, raw } = await import("./review.mjs")
      const { transferNotices } = await import("./transfer.mjs")
      const { budget, execute } = await import(new URL("pipe.mjs", base))
      budget(1050000)
      code = transferNotices({
        root: join(local, "AegisMaxRoth55"), folder: fileURLToPath(base),
        directory: join(local, "AegisMaxRoth533"), output: join(local, "AegisMaxRoth553"),
        pairedProgram: "C:\\ProgramData\\AegisMaxRoth548", pairedPrivate: join(local, "AegisMaxRoth548"),
        pkg: JSON.parse(raw(program, "release.json", 8192)),
        transfer: execute, clock: Date.now, before: process.env.AEGIS_NOTICE_BEFORE
      })
    } catch {}
  }
  process.stdout.write(code)
}
