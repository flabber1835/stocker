// Optional display metadata. Only a scheduled bulk request ever reaches the SEC.
const directory = "https://www.sec.gov/files/company_tickers_exchange.json"
const day = 86400000
const ticker = symbol => symbol.replace(/^([A-Z0-9]+)\.([A-Z])$/,"$1-$2")

function company(name) {
  if (!name || name.length > 160 || /[\p{C}<>]/u.test(name)) return null
  const full = name.trim().replace(/\s+/g," ")
  return full.replace(/,? (?:Inc(?:orporated)?|Corp(?:oration)?|Ltd|PLC|LLC)\.?$/i,"").trim()
}

async function download(contact) {
  const response = await fetch(directory,{
    headers:{Accept:"application/json","User-Agent":"Stocker-RC1-display/1.0 ("+contact+")"},
    redirect:"error",signal:AbortSignal.timeout(8000)
  })
  if (response.status !== 200 || response.url !== directory) {
    await response.body?.cancel()
    throw Error()
  }
  const bytes = new Uint8Array(2*1024*1024)
  let size = 0
  for await (const part of response.body) {
    if (size + part.length > bytes.length) throw Error()
    bytes.set(part,size)
    size += part.length
  }
  const {fields,data} = JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(bytes.subarray(0,size)))
  if (JSON.stringify(fields) !== '["cik","name","ticker","exchange"]' ||
      !Array.isArray(data) || !data.length || data.length > 30000) throw Error()
  const names = new Map()
  for (const row of data) {
    if (!Array.isArray(row) || row.length !== 4) throw Error()
    const [cik,name,symbol,exchange] = row
    if (!Number.isSafeInteger(cik) || cik <= 0 || cik >= 1e10 ||
        typeof name !== "string" || typeof symbol !== "string" ||
        (exchange !== null && typeof exchange !== "string")) throw Error()
    const key = ticker(symbol.trim().toUpperCase())
    // The display has no exchange identifier to resolve multiple matches.
    names.set(key,names.has(key) ? null : company(name))
  }
  return names
}

export function companyLabels(server,contact) {
  if (typeof contact !== "string" || contact.length > 254 ||
      !/^[A-Za-z0-9][A-Za-z0-9.!#$%&'*+/=?^_{}|~-]{0,63}@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}$/.test(contact))
    return () => {}
  let names = new Map(), observed = 0
  const current = () => Date.now() >= observed && Date.now()-observed < 3*day
  async function refresh() {
    try {
      names = await download(contact)
      observed = Date.now()
    } catch {
      if (!current()) names.clear()
    }
  }
  server.once("listening",() => {
    const timer = setInterval(refresh,day).unref()
    server.once("close",() => clearInterval(timer))
    return refresh()
  })
  return plan => {
    if (!plan || !current()) return
    for (const slot of plan.slots) {
      const symbol = slot.symbol ?? slot.entry
      const label = symbol && names.get(ticker(symbol))
      if (label) slot.company = label
    }
  }
}
