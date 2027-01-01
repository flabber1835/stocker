// The limited worker verifies the package and owns the exclusive claim.
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const program = "C:\\ProgramData\\AegisMaxRoth554"
const local = "C:\\Users\\AegisSvc\\AppData\\Local"

if (import.meta.main) {
  let code = "C554.10"
  if (process.argv.length === 2 && fileURLToPath(import.meta.url) === join(program, "spin.mjs")) {
    try {
      const { base, raw } = await import("./review.mjs")
      const { spinManifest, transferSpin } = await import("./transfer.mjs")
      const { budget, execute } = await import(new URL("pipe.mjs", base))
      budget(1050000)
      code = transferSpin({
        root: join(local, "AegisMaxRoth55"), folder: fileURLToPath(base),
        directory: join(local, "AegisMaxRoth533"), output: join(local, "AegisMaxRoth554"),
        pairedProgram: "C:\\ProgramData\\AegisMaxRoth548", pairedPrivate: join(local, "AegisMaxRoth548"),
        noticeProgram: "C:\\ProgramData\\AegisMaxRoth553", noticePrivate: join(local, "AegisMaxRoth553"),
        pkg: spinManifest(raw(program, "release.json", 8192)),
        transfer: execute, clock: Date.now, before: process.env.AEGIS_SPIN_BEFORE
      })
    } catch {}
  }
  process.stdout.write(code)
}
