// A single, bounded binary exchange with a fixed command in the registered guest.
import { spawnSync } from "node:child_process"
import { createHash } from "node:crypto"
import { readFileSync } from "node:fs"

export const limit = 384 * 1024 * 1024
const day = ["context.json", "day.json", "observation.gz"]
const python = "/home/stocker-testudo/testudo/release-0a1c5525d/.venv/bin/python"
export const hash = data => createHash("sha256").update(data).digest("hex")

export function check(ok) {
  if (!ok) throw Error("Roth qualification blocked")
}

export function object(name) {
  return typeof name === "string" && /^(?:aegis-archive\.role|\d{4}-\d{2}-\d{2}\.sha256|[a-f0-9]{64}\.(?:aegis|verified\.json))$/.test(name)
}

export function command(action) {
  check(["seed", "restore", "collect", "advance"].includes(action))
  const script = readFileSync(new URL("./guest.py", import.meta.url), "utf8").replaceAll("\r\n", "\n")
  return ["-d", "AegisRoth54", "--cd", "/", "-u", "root", "--exec", "/usr/bin/env", "-i",
    "HOME=/home/stocker-testudo", "LANG=C.UTF-8", "PATH=/usr/bin:/bin",
    "OPENBLAS_NUM_THREADS=1", "OMP_NUM_THREADS=1", "/usr/bin/unshare",
    ...(action === "collect" ? [] : ["--net"]), "--mount", "--propagation", "private", "--pid",
    "--fork", "--mount-proc", "--", "/usr/bin/timeout", "-k", "15s", action === "collect" ? "1200s" : "960s",
    "/usr/bin/setpriv", "--reuid=1002", "--regid=1003", "--clear-groups", "--no-new-privs",
    "--bounding-set=-all", python, "-IB", "-c", script, action]
}

function size(n, width = 4) {
  const bytes = Buffer.alloc(width)
  bytes.writeUIntBE(n, 0, width)
  return bytes
}

export function encode(header, ...sets) {
  const text = Buffer.from(JSON.stringify(header))
  const data = [size(text.length, 2), text]
  for (const files of sets) {
    data.push(size(files.size))
    for (const [name, bytes] of files) {
      check(/^[a-z0-9_.-]{1,128}$/.test(name) && Buffer.isBuffer(bytes) && bytes.length > 0)
      data.push(size(name.length, 1), Buffer.from(name), size(bytes.length), bytes)
    }
  }
  check(data.reduce((n, chunk) => n + chunk.length, 0) <= limit)
  return Buffer.concat(data)
}

export function decode(bytes, action, width = 4) {
  let offset = 0
  function take(n) {
    check(n > 0 && n <= bytes.length - offset)
    offset += n
    return bytes.subarray(offset - n, offset)
  }
  const number = () => take(4).readUInt32BE()
  const length = take(width).readUIntBE(0, width)
  check(length <= 2048)
  const result = JSON.parse(take(length).toString("utf8"))
  const count = number()
  check(count <= 5000 && (action !== "restore" || !count))
  const files = new Map()
  for (let i = 0; i < count; i++) {
    const name = take(take(1)[0]).toString("utf8")
    check((action === "collect" ? day.includes(name) : object(name)) && !files.has(name))
    files.set(name, take(number()))
  }
  check(offset === bytes.length)
  if (action === "collect") check(count === 3 && /^[a-f0-9]{64}$/.test(result.digest))
  return { result, files }
}

export function transact(action, pins, shared = new Map(), frame = new Map(), provider = null, probe = false) {
  const modules = new Map()
  const names = action === "collect" ? ["collect.py", "provider.py"] : action === "advance" ? ["advance.py"] : []
  for (const name of names) modules.set(name, readFileSync(new URL(name, import.meta.url)))
  check((action === "collect") === !!provider)
  check(!probe || action === "collect")
  const input = encode(provider ? { pins, provider, probe } : { pins }, modules, shared, frame)
  try {
    const child = spawnSync("C:\\Windows\\System32\\wsl.exe", command(action), {
      windowsHide: true, input, stdio: ["pipe", "pipe", "ignore"], maxBuffer: limit,
      env: { SystemRoot: "C:\\Windows", WSL_UTF8: "1" }, timeout: 1250000
    })
    check(!child.error && child.status === 0)
    return decode(child.stdout, probe ? "restore" : action)
  } finally {
    input.fill(0)
  }
}
