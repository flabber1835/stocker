// A single, bounded binary exchange with a fixed command in the registered guest.
import { spawn, spawnSync } from "node:child_process"
import { once } from "node:events"
import { join, resolve } from "node:path"
import { pipeline } from "node:stream/promises"
import { isMainThread, MessageChannel, receiveMessageOnPort, Worker, workerData } from "node:worker_threads"
import { createHash } from "node:crypto"
import { createReadStream, existsSync, lstatSync, readFileSync, realpathSync } from "node:fs"

export const limit = 384 * 1024 * 1024
const day = ["context.json", "day.json", "observation.gz"]
const deployedReader = import.meta.url.endsWith("/watch568/pipe.mjs")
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

export const capacity = 2 * 1024 ** 3
const wsl = "C:\\Windows\\System32\\wsl.exe"
let deadline = Infinity

export function budget(ms) {
  check(Number.isSafeInteger(ms) && ms > 0 && ms <= 3000000)
  deadline = Math.min(deadline, performance.now() + ms)
}

export function remaining(minimum = 1) {
  const ms = Math.floor(deadline - performance.now())
  check(ms >= minimum)
  return ms
}

export function sharedFile(folder, item) {
  remaining()
  const { name, size, sha } = item
  check(object(name) && Number.isSafeInteger(size) && size > 0 && size <= limit && /^[a-f0-9]{64}$/.test(sha))
  const path = join(folder, name)
  const stat = lstatSync(path)
  check(stat.isFile() && stat.nlink === 1 && stat.size === size && realpathSync.native(path) === resolve(path))
  return path
}

// Skip the large aggregate allocation. Only constant reviewed modules, a
// bounded header and the small day payload travel in the worker message.
export function encode(header, ...sets) {
  const text = Buffer.from(JSON.stringify(header))
  const data = [size(text.length, 2), text]
  let total = 0, streamed = false
  for (const files of sets) {
    check(files.size <= 5000)
    data.push(size(files.size))
    if (files.archive) {
      const { folder, items } = files.archive
      check(items.length === files.size)
      for (const item of items) {
        sharedFile(folder, item)
        data.push(size(item.name.length, 1), Buffer.from(item.name), size(item.size), { folder, item })
        total += item.size
      }
      streamed = true
      continue
    }
    for (const [name, bytes] of files) {
      check(/^[a-z0-9_.-]{1,128}$/.test(name) && Buffer.isBuffer(bytes) && bytes.length > 0)
      data.push(size(name.length, 1), Buffer.from(name), size(bytes.length), bytes)
    }
  }
  const resident = data.reduce((n, chunk) => n + (chunk.length ?? 0), 0)
  check(resident <= limit && resident + total <= capacity)
  if (streamed) return { data, fill: n => text.fill(n) }
  try { return Buffer.concat(data) }
  finally { text.fill(0) }
}

export async function* chunks(data) {
  for (const part of data) {
    if (ArrayBuffer.isView(part)) {
      yield part
      continue
    }
    const digest = createHash("sha256")
    let left = part.item.size
    const input = createReadStream(sharedFile(part.folder, part.item), { highWaterMark: 256 << 10 })
    for await (const chunk of input) {
      left -= chunk.length
      check(left >= 0)
      digest.update(chunk)
      yield chunk
    }
    check(!left && digest.digest("hex") === part.item.sha)
  }
}

// The worker owns its WSL child, enforces the same timeout, and signals
// completion only after the full verified input and a clean output EOF.
async function streamRun(job) {
  // Display imports this module with a restricted file list. Only the Market
  // worker can load the checkpoint writer or receive a local review path.
  if (!job.review) return exchange(job)
  const { retain } = await import("./retention.mjs")
  return retain(receive => exchange(job, receive), job.review, decode, job.options.maxBuffer)
}

async function exchange({ args, data, options }, checkpoint) {
  const child = spawn(wsl, args, options)
  try {
    const receive = async () => {
      if (checkpoint) return checkpoint(child.stdout)
      const output = []
      let count = 0
      for await (const part of child.stdout) {
        count += part.length
        check(count <= options.maxBuffer)
        output.push(part)
      }
      check(count > 0)
      return Buffer.concat(output)
    }
    const [[code], , reply] = await Promise.all([once(child, "close"), pipeline(chunks(data), child.stdin), receive()])
    check(code === 0)
    return reply
  } finally {
    if (child.exitCode === null && child.signalCode === null) child.kill()
  }
}

if (!isMainThread && workerData?.role === "aegis-stream") {
  const { port, signal } = workerData
  try {
    const out = await streamRun(workerData)
    port.postMessage(out)
  } catch {
    // Fixed failure only. Never serialize command, payload or errors.
  } finally {
    port.close()
    Atomics.store(signal, 0, 1)
    Atomics.notify(signal, 0)
  }
}

export function execute(args, input, maxBuffer, maximum, review = null) {
  const timeout = Math.min(maximum, remaining())
  const options = { windowsHide: true, stdio: ["pipe", "pipe", "ignore"], maxBuffer, timeout,
    env: { SystemRoot: "C:\\Windows", WSL_UTF8: "1" } }
  if (!review && Buffer.isBuffer(input)) {
    const child = spawnSync(wsl, args, { ...options, input })
    check(!child.error && child.status === 0)
    return child.stdout
  }
  const signal = new Int32Array(new SharedArrayBuffer(4))
  const { port1, port2 } = new MessageChannel()
  // Small archives also need to drain stdout while the guest is alive.
  const data = Buffer.isBuffer(input) ? [input] : input.data
  const worker = new Worker(new URL(import.meta.url), {
    execArgv: [], transferList: [port2],
    workerData: { role: "aegis-stream", args, data, options, signal, port: port2, review }
  })
  worker.on("error", () => {})
  try {
    check(Atomics.wait(signal, 0, 0, timeout + 2000) !== "timed-out")
    const output = receiveMessageOnPort(port1)?.message
    check(output instanceof Uint8Array && output.length <= maxBuffer)
    return Buffer.from(output.buffer, output.byteOffset, output.byteLength)
  } finally {
    port1.close()
    void worker.terminate()
  }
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
    check((action === "collect" ? (day.includes(name) || name === "labels.json") : object(name)) && !files.has(name))
    files.set(name, take(number()))
  }
  check(offset === bytes.length)
  if (action === "collect") check(day.every(name => files.has(name)) &&
    (files.get("labels.json")?.length ?? 0) <= 2 << 20 && /^[a-f0-9]{64}$/.test(result.digest))
  return { result, files }
}

// Only the installed journal reader and offline Session projection use this
// framed prefix. The fixed interpreter, identity and network flags stay intact.
export function readerCommand(args) {
  const role = args.at(-1)
  check(["restore", "advance", "seed", "collect", "project"].includes(role) &&
    args.at(-3) === "-c" && (role !== "collect") === args.includes("--net"))
  const original = args.at(-2)
  const guest = role === "project" ?
    readFileSync(new URL("guest.py", import.meta.url), "utf8").replaceAll("\r\n", "\n") : original
  const implementation = guest.split("# Begin daily reader\n")[1]?.split("# End daily reader\n")[0]
  const before = "    from aegis_backup import portable, recovery\n"
  check(implementation?.startsWith("def install_reader(") && original.split(before).length === 2 &&
    original.indexOf(before) > original.indexOf("def main():") && !original.includes("    install_reader(sys.stdin.buffer)"))
  const script = (role === "project" ? implementation + "\n" : "") +
    original.replace(before, "    install_reader(sys.stdin.buffer)\n" + before)
  return [...args.slice(0, -2), script, role]
}

export function readerInput(input) {
  const url = new URL("watch568.bin", import.meta.url)
  const stat = lstatSync(url)
  check(stat.isFile() && stat.nlink === 1 && stat.size > 0 && stat.size <= 1048576)
  const source = readFileSync(url)
  check(source.length === stat.size)
  const parts = Buffer.isBuffer(input) ? [input] : input.data
  return { data: [size(source.length), source, ...parts] }
}

export function transact(action, pins, shared = new Map(), frame = new Map(), provider = null,
  probe = false, offset = 0, review = null) {
  check(typeof probe === "boolean" && (!probe || action === "collect"))
  check((action === "collect" && !probe) === Boolean(review))
  if (review) check(frame.size ? review.predecessor != null : review.predecessor === null)
  const modules = new Map()
  const names = action === "collect" ? ["collect.py", "provider.py"] : action === "advance" ? ["advance.py"] : []
  for (const name of names) modules.set(name, readFileSync(new URL(name, import.meta.url)))
  if (action === "collect" && !probe) {
    const name = "issuer-reference.json"
    const file = new URL(deployedReader ? "../" + name : name, import.meta.url)
    if (existsSync(file)) {
      const stat = lstatSync(file)
      check(stat.isFile() && stat.nlink === 1 && stat.size > 0 && stat.size <= 10 << 20)
      const data = readFileSync(file)
      check(data.length === stat.size)
      modules.set(name, data)
    }
  }
  check((action === "collect") === !!provider)
  const header = action === "seed" ? { pins, offset } : provider ? { pins, provider, probe } : { pins }
  if (review) header.retention = 1
  const input = encode(header, modules, shared, frame)
  try {
    const args = command(action)
    const output = execute(deployedReader ? readerCommand(args) : args, deployedReader ? readerInput(input) : input,
      limit, 1250000, review && { ...review, selected: pins })
    const reply = decode(output, probe ? "restore" : action)
    if (action === "advance") reply.delta = true
    if (action === "seed") check(reply.result.page)
    return reply
  } finally {
    input.fill(0)
  }
}
