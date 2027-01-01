// The one-use Windows worker owns duplicate.claim and verifies the prior releases.
import { join } from "node:path"
import { fileURLToPath } from "node:url"

const program = "C:\\ProgramData\\AegisMaxRoth564"
const local = "C:\\Users\\AegisSvc\\AppData\\Local"

if (import.meta.main) {
  let response = "C564.10"
  if (process.argv.length === 2 && fileURLToPath(import.meta.url) === join(program, "duplicate.mjs")) {
    try {
      const { base, raw } = await import("./review.mjs")
      const { spinManifest, transferDuplicate } = await import("./transfer.mjs")
      const { budget, execute } = await import(new URL("pipe.mjs", base))
      budget(1050000)
      response = transferDuplicate({
        root: join(local, "AegisMaxRoth55"), folder: fileURLToPath(base),
        directory: join(local, "AegisMaxRoth533"), output: join(local, "AegisMaxRoth564"),
        pairedProgram: "C:\\ProgramData\\AegisMaxRoth548", pairedPrivate: join(local, "AegisMaxRoth548"),
        noticeProgram: "C:\\ProgramData\\AegisMaxRoth553", noticePrivate: join(local, "AegisMaxRoth553"),
        spinProgram: "C:\\ProgramData\\AegisMaxRoth554", spinPrivate: join(local, "AegisMaxRoth554"),
        pkg: spinManifest(raw(program, "release.json", 8192)),
        transfer: execute, clock: Date.now, before: process.env.AEGIS_DUPLICATE_BEFORE
      })
    } catch {}
  }
  process.stdout.write(response)
}
