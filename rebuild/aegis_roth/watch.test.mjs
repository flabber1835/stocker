import test from "node:test"
import assert from "node:assert/strict"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { copyFileSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs"
import { pathToFileURL } from "node:url"
import { command, readerCommand } from "./pipe.mjs"
import { command as operation } from "../aegis_ops/ops.mjs"

test("production guest mounts exactly one authenticated reader ahead of all market inputs", () => {
  for (const action of ["collect", "seed", "restore", "advance"]) {
    const before = command(action)
    const args = readerCommand(before)
    assert.deepEqual(args.slice(0, -2), before.slice(0, -2))
    assert.equal(args.at(-1), action)
    assert.equal(args.includes("--net"), action !== "collect")
    const script = args.at(-2)
    assert.equal(script.replace("    install_reader(sys.stdin.buffer)\n", ""), before.at(-2))
    assert.match(script, /install_reader\(sys\.stdin\.buffer\)\n    from aegis_backup import portable, recovery/)
    assert.throws(() => readerCommand(args))
    assert.throws(() => readerCommand([...args.slice(0, -2), "", action]))
    // Allow headroom for Windows argv quoting, executable and terminator.
    assert.ok(JSON.stringify(args).length < 30000)
  }
  assert.throws(() => readerCommand(command("advance").filter(arg => arg !== "--net")))
  assert.throws(() => readerCommand(["--net", ...command("collect")]))
})

test("projection alone receives the reader, never the broker reader or execution drill", () => {
  for (const role of ["project", "read", "drill"]) {
    const args = operation(role)
    assert.equal(args.includes("--net"), role !== "read")
    assert.equal(args.at(-2).includes("    install_reader(sys.stdin.buffer)"), role === "project")
    assert.equal(args.at(-2).includes("def install_reader("), role === "project")
    assert.ok(JSON.stringify(args).length < 30000)
  }
})

test("deployed framing preserves buffers and streaming descriptors, refuses invalid sources", async t => {
  const folder = mkdtempSync(join(tmpdir(), "held-roth-"))
  t.after(() => rmSync(folder, { recursive: true, force: true }))
  const root = join(folder, "watch568")
  mkdirSync(root)
  const module = join(root, "pipe.mjs")
  copyFileSync(new URL("pipe.mjs", import.meta.url), module)
  const { readerInput } = await import(pathToFileURL(module))
  const path = join(root, "watch568.bin")
  const payload = Buffer.from("header")
  const descriptor = { folder, item: { size: 28 } }
  assert.throws(() => readerInput(payload))
  for (const size of [0, 1048577]) {
    writeFileSync(path, Buffer.alloc(size))
    assert.throws(() => readerInput(payload))
  }
  const bundle = Buffer.from("trusted")
  writeFileSync(path, bundle)
  const [length, bytes, original] = readerInput(payload).data
  assert.deepEqual(length, Buffer.from([0, 0, 0, bundle.length]))
  assert.deepEqual(bytes, bundle)
  assert.equal(original, payload)
  assert.deepEqual(readerInput({ data: [payload, descriptor] }).data, [length, bundle, payload, descriptor])
})
