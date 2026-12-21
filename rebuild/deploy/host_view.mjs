// Console adapter for the private Windows task. No filesystem or task registration.
import {execFile} from "node:child_process"
import {join} from "node:path"
import {promisify} from "node:util"
import {validView} from "../mobile/view.mjs"

const execute = promisify(execFile)
const limit = 256 * 1024
const expected = ["manager","database","timers","services","close","backup","opening","issuers"]

async function command(file,args,seconds) {
  const result = await execute(file,args,{
    windowsHide:true,timeout:seconds*1000,maxBuffer:limit,encoding:"buffer"
  })
  return result.stdout
}

function unavailable(detail="Current report unavailable") {
  return {version:2,observed:new Date().toISOString(),plan:null,fills:null,
          health:[{name:"Dell",ok:false,detail}]}
}

function localView(view) {
  return view?.version === 2 && !Object.hasOwn(view,"account") && validView(view)
}

function pathOK(path) {
  return typeof path === "string" && /^\/[A-Za-z0-9_.-]+(?:\/[A-Za-z0-9_.-]+)*$/.test(path) &&
    !path.split("/").some(part => part === "." || part === "..")
}

function linuxChecks(result,view) {
  try {
    const health = JSON.parse(result.toString("utf8"))
    if (localView({...view,health}) && health.length === expected.length &&
        health.every((check,i) => check.name === expected[i])) return health
  } catch {}
  return [{name:"Linux checks",ok:false,detail:"Status unavailable"}]
}

export async function collect(args,run=command) {
  try {
    const [release,revision,state,config,mode,publisher=release] = args
    if (![5,6].includes(args.length) || ![release,state,config,publisher].every(pathOK) ||
        !/^[a-f0-9]{40}$/.test(revision) || !["disabled","opening"].includes(mode)) return unavailable()
    const system = join(process.env.SystemRoot || "C:\\Windows","System32")
    const wsl = join(system,"wsl.exe")
    const raw = await run(wsl,["--list","--running","--quiet"],5)
    const names = raw.toString(raw.includes(0) ? "utf16le" : "utf8").replace(/^\uFEFF/,"").split(/\r?\n/)
    if (!names.some(name => name.trim() === "Ubuntu")) return unavailable()

    const guest = (source,job,tail,seconds) => run(wsl,[
      "--distribution","Ubuntu","--user","stocker-rc1","--cd","/","--exec","/usr/bin/env","-i",
      "PATH=/usr/bin:/bin","/usr/bin/timeout","-k","3s",String(seconds-5)+"s",
      release+"/.venv/bin/python","-IB",source+"/rebuild/deploy/"+job+".py",...tail
    ],seconds)
    const checks = [revision,state]
    if (mode === "opening") checks.push("--opening")
    const [mobile,linux,storage] = await Promise.allSettled([
      guest(publisher,"mobile",["--config",config,"--state",state,"--stdout"],90),
      guest(release,"health_probe",checks,30),
      run(join(system,"WindowsPowerShell","v1.0","powershell.exe"),
          ["-NoLogo","-NoProfile","-NonInteractive","-File",join(import.meta.dirname,"Test-RC1Capacity.ps1")],30)
    ])
    if (mobile.status !== "fulfilled")
      return mobile.reason?.code === 78 ? unavailable("Journal configuration mismatch") : unavailable()
    const view = JSON.parse(mobile.value.toString("utf8"))
    if (!localView(view)) return unavailable()
    const ok = storage.status === "fulfilled"
    view.health.push(...linuxChecks(linux.value,view),
      {name:"Storage",ok,detail:ok ? "Within thresholds" : "Check Windows and Linux space"})
    return localView(view) ? view : unavailable()
  } catch { return unavailable() }
}

// ASCII on the Windows PowerShell 5.1 pipe, independent of the console code page.
export function encode(view) {
  if (!localView(view)) return JSON.stringify(unavailable())
  const data = JSON.stringify(view).replace(/[^\x20-\x7e]/g,
    ch => "\\u"+ch.charCodeAt(0).toString(16).padStart(4,"0"))
  return data.length <= limit ? data : JSON.stringify(unavailable())
}

if (import.meta.main) console.log(encode(await collect(process.argv.slice(2))))
