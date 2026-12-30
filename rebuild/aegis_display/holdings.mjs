// Proposed entries do not own a lot yet. A pending exit still does.
// Preserve the slot number to distinguish separate lots of the same symbol.
export function coreTiles(slots) {
  return slots.flatMap(({ symbol, action, company, cooldown }, index) => {
    if (action === "COOL") return [{ index, cooldown }]
    return symbol && action !== "OPEN" ? [{ index, symbol, company: company || symbol }] : []
  })
}

function cooldownTile(days) {
  const tile = document.createElement("span")
  tile.className = "cp-asset cp-cooldown"
  const unit = days === 1 ? "day" : "days"
  tile.textContent = String(days)
  tile.setAttribute("role", "img")
  tile.setAttribute("aria-label", "Cooldown, " + days + " trading " + unit + " remaining")
  return tile
}

export function createHoldings(screen) {
  const grid = screen.querySelector(".cp-grid")
  const title = screen.querySelector(".cp-title")
  let selection = null,
    assets = [],
    previous,
    time = 0
  const flare = document.createElement("canvas")
  flare.className = "cp-flare"
  flare.setAttribute("aria-hidden", "true")
  const rim = flare.getContext("2d")
  let contour = null,
    perimeter = 0
  function fitHighlight() {
    if (!selection || !rim) return
    const box = flare.getBoundingClientRect(),
      tile = getComputedStyle(selection, "::before")
    if (!box.width || !box.height) return
    const inset = 8.5 + parseFloat(tile.top),
      r = parseFloat(tile.borderTopLeftRadius) - 0.5
    const w = box.width - 2 * inset,
      h = box.height - 2 * inset
    const dpr = Math.min(3, Math.max(2, window.devicePixelRatio || 1))
    flare.width = Math.ceil(box.width * dpr)
    flare.height = Math.ceil(box.height * dpr)
    rim.setTransform(flare.width / box.width, 0, 0, flare.height / box.height, 0, 0)
    contour = new Path2D()
    contour.moveTo(inset + r, inset)
    contour.arcTo(inset + w, inset, inset + w, inset + h, r)
    contour.arcTo(inset + w, inset + h, inset, inset + h, r)
    contour.arcTo(inset, inset + h, inset, inset, r)
    contour.arcTo(inset, inset, inset + w, inset, r)
    contour.closePath()
    perimeter = 2 * (w + h - 4 * r) + 2 * Math.PI * r
    drawHighlight()
  }
  function drawHighlight() {
    if (!selection || !contour) return
    rim.clearRect(0, 0, flare.width, flare.height)
    rim.save()
    rim.lineCap = "round"
    const phase = time / 3.5 + 0.13 + 0.016 * Math.sin(time * 2.1)
    const breath = 0.5 + 0.5 * Math.sin(time * 2.25)
    rim.lineWidth = 1
    rim.strokeStyle = "rgba(255,203,113," + (0.23 + 0.48 * breath) + ")"
    rim.stroke(contour)
    function streak(tip, tail, color, weight, blur) {
      const length = perimeter * tail
      rim.setLineDash([length, perimeter - length])
      rim.lineDashOffset = length - tip * perimeter
      rim.strokeStyle = color
      rim.lineWidth = weight
      rim.shadowColor = color
      rim.shadowBlur = blur * rim.getTransform().a
      rim.stroke(contour)
    }
    for (let i = 0; i < 2; i++) {
      const tip = phase + i * 0.5
      streak(tip, 0.3, i ? "#ff8e335c" : "#ff862e85", 1.45, 4)
      streak(tip, 0.185, i ? "#ffb848bd" : "#ffc65ae3", 1.65, 3.4)
      streak(tip, 0.095, i ? "#ffe6a8" : "#ffefae", 1.6, 2)
      streak(tip, 0.025, "#fffde2", 2.15, 3.3)
    }
    rim.restore()
  }
  function select(asset) {
    selection = asset || null
    for (const b of assets) b.setAttribute("aria-pressed", String(b === selection))
    title.toggleAttribute("data-active", !!selection)
    if (!selection) {
      title.textContent = grid.childElementCount ? "Core holdings" : "No Core holdings"
      flare.remove()
      contour = null
      return
    }
    const detail = document.createElement("a")
    detail.className = "cp-detail"
    const { symbol, company } = selection.dataset
    const ticker = symbol.replace(/[./]/g, "-")
    detail.href = "https://finance.yahoo.com/quote/" + encodeURIComponent(ticker) + "/"
    detail.target = "_blank"
    detail.rel = "noopener noreferrer"
    detail.textContent = company
    detail.title = company + " on Yahoo Finance"
    detail.setAttribute("aria-label", detail.title + " (opens in a new tab)")
    // Keep the link attached until native navigation has handled the activation.
    function clearAfterOpen() {
      setTimeout(() => {
        if (selection === asset) select(null)
      }, 0)
    }
    detail.addEventListener("click", clearAfterOpen)
    detail.addEventListener("auxclick", event => {
      if (event.button === 1) clearAfterOpen()
    })
    title.replaceChildren(detail)
    selection.append(flare)
    fitHighlight()
  }

  function update(slots) {
    const tiles = coreTiles(slots)
    const key = JSON.stringify(tiles)
    if (previous === key) return
    previous = key
    const selected = selection?.dataset.slot
    const symbol = selection?.dataset.symbol
    assets = []
    const children = tiles.map(({ index, symbol, company, cooldown }) => {
      if (cooldown) return cooldownTile(cooldown)
      const button = document.createElement("button")
      button.type = "button"
      button.className = "cp-asset"
      if (symbol.length > 6) button.classList.add("long")
      button.textContent = symbol
      button.dataset.slot = index
      button.dataset.symbol = symbol
      button.dataset.company = company
      button.setAttribute("aria-label", symbol === company ? symbol : symbol + ", " + company)
      button.addEventListener("click", () => select(selection === button ? null : button))
      assets.push(button)
      return button
    })
    grid.replaceChildren(...children)
    select(assets.find(b => b.dataset.slot === selected && b.dataset.symbol === symbol))
  }
  new ResizeObserver(fitHighlight).observe(screen)
  return {
    update,
    paint(seconds) {
      time = seconds
      drawHighlight()
    }
  }
}
