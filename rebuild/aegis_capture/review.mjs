// A single offline comparison. No provider input, publication, or acknowledgment.
import { lstatSync, readFileSync, readdirSync, realpathSync } from "node:fs"
import { join, resolve } from "node:path"
import { fileURLToPath } from "node:url"
import { verify } from "./vault.mjs"

const file = fileURLToPath(import.meta.url)
const rehearsal = file === "C:\\ProgramData\\AegisMaxRoth548\\review.mjs"
const installed = rehearsal || file === "C:\\ProgramData\\AegisMaxRoth540\\review.mjs"
// Later diagnostics use the same 5.5 engine, without a 5.40 or 5.48 entry point.
const staged = installed || file === "C:\\ProgramData\\AegisMaxRoth553\\review.mjs" ||
  file === "C:\\ProgramData\\AegisMaxRoth554\\review.mjs" || file === "C:\\ProgramData\\AegisMaxRoth564\\review.mjs" ||
  file === "C:\\ProgramData\\AegisMaxRoth565\\review.mjs" || file === "C:\\ProgramData\\AegisMaxRoth567\\review.mjs"
export const base = new URL(staged ? "../AegisMaxRoth55/" : "../aegis_roth/", import.meta.url).href
const local = "C:\\Users\\AegisSvc\\AppData\\Local"
const report = "Q533.CONFLICT.OK|ESLT:cash_dividends:2026-12-21:changed:rate"
const bytes = value => Buffer.from(JSON.stringify(value))

function check(ok) {
  if (!ok) throw Error("Held rate comparison failed")
}

export function raw(dir, name, limit) {
  const path = join(dir, name)
  const stat = lstatSync(path)
  check(stat.isFile() && stat.nlink === 1 && stat.size > 0 && stat.size <= limit &&
    realpathSync.native(path) === resolve(path))
  const data = readFileSync(path)
  check(data.length === stat.size)
  return data
}

const helpers = ["difference.py", "rate.py", "rate_rule.py", "replay.py", "advance.py"]
const noticeHelpers = [...helpers, "notices.py"]
const spinHelpers = [...noticeHelpers, "spin.py"]
const watchHelpers = [...spinHelpers, "watch.py"]
const withExpectedHeader = new Set(["spin_witness", "duplicate_witness", "identity_inventory", "watch_witness"])

function helperNames(operation) {
  if (operation === "watch_witness") return watchHelpers
  if (operation === "spin_review" || withExpectedHeader.has(operation)) return spinHelpers
  if (operation === "announcements") return noticeHelpers
  return helpers
}
// Keep the Python guest and Node host on one closed, ASCII-only protocol.
const replayCode = "(?:R548[.](?:ONE|TWO)[.]63[.]60|C548[.]2(?:[0-357-9]|[46][.][0-9]{2}[.][0-9]{2}))"
const replayResult = new RegExp("^" + replayCode + "$")

export function sources(pkg, hash, operation = "rehearse") {
  const code = new Map()
  const pins = {}
  const names = helperNames(operation)
  for (const name of names) {
    const dir = !staged && name === "advance.py" ? base : new URL(".", import.meta.url)
    const data = raw(fileURLToPath(dir), name, 1 << 20)
    const pin = hash(data)
    check(typeof pkg.files[name] === "string" && (names === helpers ? pkg.files[name].toLowerCase() : pkg.files[name]) === pin)
    code.set(name, data)
    pins[name] = pin
  }
  return { code, pins }
}

function loader(pins, operation) {
  const names = helperNames(operation)
  check(Object.keys(pins).length === names.length &&
    names.every(name => typeof pins[name] === "string" && /^[a-f0-9]{64}$/.test(pins[name])))
  return `
def load_replay(root, pipe):
    from hashlib import sha256
    expected = ${JSON.stringify(Object.fromEntries(names.map(name => [name, pins[name]])))}
    trusted = root / "reviewed"
    trusted.mkdir(mode=0o700)
    modules = receive(pipe, trusted / "aegis_capture", expected.__contains__, [${names.length} << 20])
    check({item.name for item in modules.iterdir()} == set(expected))
    for name, digest in expected.items():
        path = modules / name
        check(0 < path.stat().st_size <= 1 << 20 and sha256(path.read_bytes()).hexdigest() == digest)
    engine = trusted / "aegis_roth"
    engine.mkdir(mode=0o700)
    (modules / "advance.py").rename(engine / "advance.py")
    for folder in (modules, engine):
        check(folder.name not in sys.modules)
        (folder / "__init__.py").touch(mode=0o600, exist_ok=False)
    sys.path.insert(0, str(trusted))
    from aegis_capture.replay import ${operation}
    from aegis_roth import advance
    check(Path(advance.__file__) == engine / "advance.py" and
          Path(sys.modules[${operation}.__module__].__file__) == modules / "replay.py")
    return ${operation}
`
}

// Keep the guest's network namespace, restricted Linux account and offline
// audit hook. Replace only its operation inside the disposable scratch tree.
export function offline(command, pins = null) {
  return build(command, pins, null)
}

// Only the separate witness caller may request the longer response. Never
// interpolate untrusted text in the guest program.
export function heldCommand(command, pins, result) {
  check(pins && ["R548.ONE.63.60", "R548.TWO.63.60"].includes(result))
  return build(command, pins, result)
}

export function noticeCommand(command, pins) {
  check(pins)
  return build(command, pins, null, "announcements")
}

export function spinCommand(command, pins) {
  check(pins)
  return build(command, pins, null, "spin_review")
}

export function spinWitnessCommand(command, pins) {
  check(pins)
  return build(command, pins, null, "spin_witness")
}

export function duplicateCommand(command, pins) {
  check(pins)
  return build(command, pins, null, "duplicate_witness")
}

export function inventoryCommand(command, pins) {
  check(pins)
  return build(command, pins, null, "identity_inventory")
}

export function watchCommand(command, pins) {
  check(pins)
  return build(command, pins, null, "watch_witness")
}

function heldCall(operation, result) {
  const expected = operation === "witness" ? JSON.stringify(result) : 'header["expected"]'
  const failure = { witness: "C552", spin_witness: "C560", duplicate_witness: "C564",
    identity_inventory: "C565", watch_witness: "C567" }[operation]
  check(failure)
  return `try:
        data = ${operation}(shared, header["pins"], frame, root, header["digest"], expected=${expected})
        check(type(data) is bytes and 0 < len(data) <= ${operation === "identity_inventory" ? 40 : 1024})
    except Exception:
        terms = "${failure}.20"
    else:
        output.write(data)
        return`
}

function diagnosticCall(operation) {
  const spin = operation === "spin_review"
  return `try:
        data = ${operation}(shared, header["pins"], frame, root, header["digest"])
        check(type(data) is bytes and 0 < len(data) <= ${spin ? 128 : 8192})
    except Exception:
        terms = "${spin ? "C554" : "C553"}.20"
    else:
        output.write(data)
        return`
}

function build(command, pins, result, diagnostic = null) {
  const operation = diagnostic ?? (result ? "witness" : "rehearse")
  const witness = withExpectedHeader.has(operation)
  const fields = witness ? '{"pins", "digest", "expected"}' : '{"pins", "digest"}'
  const args = command("restore")
  check(args.includes("--net") && args.at(-3) === "-c" && args.at(-1) === "restore")
  const code = pins ? loader(pins, operation) : ["difference.py", "rate.py"].map(name =>
    readFileSync(new URL(name, import.meta.url), "utf8").replaceAll("\r\n", "\n")).join("\n")
  args[args.length - 2] = "__name__='aegis_rate'\n" + args.at(-2) + "\n" + code + `
def run(root, action, pipe, output):
    from stocker_batch.json_fields import unique_keys
    check(action == "restore")
    header = json.loads(exact(pipe, int.from_bytes(exact(pipe, 2))), object_pairs_hook=unique_keys)
    check(header.keys() == ${fields} and header["pins"].keys() == {"shared_sha256","lineage","close"})
    ${witness ? 'check(type(header["expected"]) is str and 0 < len(header["expected"]) <= 128)' : ""}
    check(header["pins"]["close"] == "2026-12-30" and re.fullmatch(r"[a-f0-9]{64}", header["digest"]))
    ${pins ? operation + " = load_replay(root, pipe)" : ""}
    budget = [2 << 30]
    shared = receive(pipe, root / "shared", OBJECT.fullmatch, budget)
    budget[0] = min(budget[0], LIMIT)
    frame = receive(pipe, root / "day", DAY.__contains__, budget)
    check({p.name for p in frame.iterdir()} == DAY and not pipe.read(1))
    ${witness || result ? heldCall(operation, result) : diagnostic ? diagnosticCall(operation) : pins ? `try:
        terms = rehearse(shared, header["pins"], frame, root, header["digest"])
        check(type(terms) is str and re.fullmatch(r"${replayCode}", terms))
    except Exception:
        terms = "C548.20"` : `try:
        terms = review(shared, header["pins"], frame, root, header["digest"])
    except Exception as failure:
        # No exception text or locals leave the offline guest.
        stage = 20
        stages = {_rate_load.__code__: 21, _rate_review.__code__: 22,
                  _rate_event.__code__: 23, _rate_exposure.__code__: 24}
        trace = (failure.__context__ or failure).__traceback__
        while trace is not None:
            stage = stages.get(trace.tb_frame.f_code, stage)
            trace = trace.tb_next
        terms = "C540." + str(stage)`}
    output.write(terms.encode("ascii"))

try:
    main()
except (Exception, KeyboardInterrupt):
    sys.exit(1)
`
  check(args.reduce((n, value) => n + value.length + value.split('"').length + 4, 128) < 32000)
  return args
}

function terms(response) {
  check(Buffer.isBuffer(response) && response.length <= 160)
  if (/^C540\.2[0-4]$/.test(response.toString("latin1"))) return response.toString("latin1")
  const fields = response.toString("latin1").split("|")
  const [kind, old, current, currency, day, comparison, held, claims] = fields
  const price = value => {
    check(/^(0|[1-9]\d{0,7})(\.\d{1,18})?$/.test(value) && /[1-9]/.test(value))
    const [whole, part = ""] = value.split(".")
    return BigInt(whole + part.padEnd(18, "0"))
  }
  check(fields.length === 8 && kind === "R540" && ["USD", "XXX"].includes(currency) &&
    /^\d{4}-\d{2}-\d{2}$/.test(day) && day >= "2026-12-21" &&
    new Date(day).toISOString().slice(0, 10) === day &&
    comparison === (price(old) === price(current) ? "EQUAL" : "CHANGED") &&
    ["YES", "NO", "UNKNOWN"].includes(held) && ["YES", "NO"].includes(claims))
  return fields.join("|")
}

export async function compare({ root, folder, directory, output, pkg, clock, transfer, before, replay = false }) {
  let stage = 10
  try {
    const { command, hash, encode, decode, limit } = await import(new URL("pipe.mjs", base))
    const { json, load, pins, readObjects } = await import(new URL("store.mjs", base))
    check(typeof replay === "boolean" && (!installed || replay === rehearsal))
    const start = clock()
    check(Number.isSafeInteger(start) && typeof before === "string" && String(pkg.latest) === before &&
      Number.isSafeInteger(pkg.latest) && start < pkg.latest && /^[a-f0-9]{32}$/.test(pkg.run) &&
      /^[a-f0-9]{32}$/.test(pkg.claim) && pkg.claim !== pkg.run)
    const selection = () => {
      const { seed } = json(join(folder, "settings.json"))
      const row = load(root, seed)
      const published = json(join(root, "published.json"))
      check(row.source === "seed" && row.result.close === "2026-12-30" && row.result.next === "2026-12-31" &&
        published.source === "seed" && published.held === true && published.trading === false &&
        bytes(pins(published)).equals(bytes(pins(seed))))
      check(!readdirSync(root).some(name => /\.(pending|ahead)$/i.test(name)) &&
        !lstatSync(join(root, "shared", "2026-12-31.sha256"), { throwIfNoEntry: false }))
      return { row, selected: hash(bytes([row, published])) }
    }
    stage = 11
    const { row, selected } = selection()
    const source = pins(row.result)
    const evidence = () => {
      check(readdirSync(directory).sort().join("|") === "capture.claim|capture.code|review.bin|review.json" &&
        raw(directory, "capture.claim", 32).equals(Buffer.from(pkg.claim)) &&
        raw(directory, "capture.code", 1280).equals(Buffer.from(report)) &&
        readdirSync(output).join("|") === "rate.claim" && raw(output, "rate.claim", 32).equals(Buffer.from(pkg.run)))
      const receipt = raw(directory, "review.json", 4096)
      check(hash(receipt) === pkg.receipt.toLowerCase())
      return receipt
    }
    stage = 12
    const receipt = evidence()
    const wire = raw(directory, "review.bin", limit)
    const { digest, captured, report: result } = verify(wire, decode)
    const { close, lineage, shared_sha256 } = source
    const expected = { sha256: hash(wire), claim: pkg.claim, report, held: true, trading: false,
      admitted: false, selected: { close, lineage, shared_sha256 }, captured, digest }
    check(result === report && receipt.equals(bytes(expected)))
    stage = 13
    const shared = readObjects(join(root, "shared"), row)
    const modules = replay ? sources(pkg, hash) : null
    const frame = encode({ pins: source, digest }, ...(replay ? [modules.code] : []), shared, decode(wire, "collect").files)
    const args = offline(command, modules?.pins)
    check(selection().selected === selected && receipt.equals(evidence()))
    const launch = clock()
    check(Number.isSafeInteger(launch) && start <= launch && launch < pkg.latest)
    stage = 14
    const response = transfer(args, frame, 160, 1000000)
    stage = 15
    check(selection().selected === selected && receipt.equals(evidence()) &&
      hash(raw(directory, "review.bin", limit)) === expected.sha256)
    const end = clock()
    check(Number.isSafeInteger(end) && end >= launch && end - start < 1200000)
    stage = 16
    if (replay) {
      check(Buffer.isBuffer(response) && response.length <= 16)
      const code = response.toString("latin1")
      check(replayResult.test(code))
      return code
    }
    return terms(response)
  } catch { return (replay ? "C548." : "C540.") + stage }
}

if (import.meta.main) {
  let code = rehearsal ? "C548.10" : "C540.10"
  if (installed && process.argv.length === 2) {
    try {
      const { budget, execute } = await import(new URL("pipe.mjs", base))
      budget(1050000)
      code = await compare({ root: join(local, "AegisMaxRoth55"), folder: fileURLToPath(base),
        directory: join(local, "AegisMaxRoth533"), output: join(local, rehearsal ? "AegisMaxRoth548" : "AegisMaxRoth540"),
        replay: rehearsal,
        pkg: JSON.parse(raw(fileURLToPath(new URL(".", import.meta.url)), "release.json", 32768)),
        transfer: execute, clock: Date.now, before: process.env.AEGIS_RATE_BEFORE })
    } catch {}
  }
  process.stdout.write(code)
}
