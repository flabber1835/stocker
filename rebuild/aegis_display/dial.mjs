const deg = Math.PI / 180
const polar = (angle, r) => [-Math.sin(angle * deg) * r, -Math.cos(angle * deg) * r]

// The SVG labels and keyboard control stay fixed over the moving canvas.
export function createDial(screen, scene, toggle, signal) {
  const { sessions, days, stops: stop } = scene
  const center = screen.querySelector(".cp-center")
  const dateText = sessions.map((d) =>
    d.toLocaleDateString("en-US", { timeZone: "UTC", weekday: "short", month: "short", day: "numeric" })
  )
  let age = 0,
    running = false
  const orbit = screen.querySelector(".cp-orbit"),
    slider = orbit.querySelector("input")
  const marks = orbit.querySelector(".cp-marks"),
    numbers = orbit.querySelector(".cp-numbers")
  const status = center.querySelector(".cp-status"),
    past = center.querySelector(".cp-past")
  const count = past.querySelector(".cp-count"),
    unit = past.querySelector(".cp-unit"),
    day = past.querySelector(".cp-day")
  const limit = stop.length - 1,
    labels = []
  const amber = "#ffda8a",
    milk = "#f2f5ff",
    cool = "#a2c9ee"
  marks.replaceChildren()
  numbers.replaceChildren()
  slider.max = limit
  function element(kind, attrs, parent = marks) {
    const n = document.createElementNS("http://www.w3.org/2000/svg", kind)
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v)
    parent.append(n)
    return n
  }
  function mark(angle, r1, r2, width, stroke, opacity = 1) {
    const [x1, y1] = polar(angle, r1),
      [x2, y2] = polar(angle, r2)
    return element("line", {
      x1,
      y1,
      x2,
      y2,
      stroke,
      opacity,
      "stroke-width": width,
      "stroke-linecap": "round"
    })
  }
  function curve(first, end, r) {
    return (
      "M" +
      polar(end, r).join(" ") +
      " A" +
      r +
      " " +
      r +
      " 0 " +
      (end - first > 180 ? 1 : 0) +
      " 1 " +
      polar(first, r).join(" ")
    )
  }
  function sector(first, end, r, width, stroke, opacity = 1) {
    return element("path", {
      d: curve(first, end, r),
      fill: "none",
      stroke,
      opacity,
      "stroke-linecap": "round",
      "stroke-width": width
    })
  }
  function label(j, r, text, style = "") {
    const [x, y] = polar(stop[j], r),
      tag = document.createElement("span")
    tag.className = "cp-notes " + style
    tag.style.left = 50 + x / 5.76 + "%"
    tag.style.top = 50 + y / 5.76 + "%"
    tag.textContent = text
    labels[j] = tag
    numbers.append(tag)
    return tag
  }
  element("path", { d: "M -8 -207 H 8 L 0 -189 Z", fill: amber })
  const month = (d) => d.toLocaleDateString("en-US", { timeZone: "UTC", month: "short" }).toUpperCase()
  label(0, 159, month(sessions[0]) + " " + sessions[0].getUTCDate(), "cp-now")
  for (let j = 1; j <= limit; j++) {
    const labeled = scene.labels.has(j)
    if (days[j] - days[j - 1] === 1) sector(stop[j - 1], stop[j], 206, 1.5, cool, 0.65)
    mark(stop[j], labeled ? 187 : 196, 206, labeled ? 3.1 : 2.3, labeled ? amber : milk, labeled ? 1 : 0.83)
    if (labeled) {
      const n = label(j, 155, "", "cp-date-mark")
      const m = document.createElement("small"),
        num = document.createElement("b")
      m.textContent = month(sessions[j])
      num.textContent = sessions[j].getUTCDate()
      n.append(m, num)
    }
  }
  const direction = element("g", {})
  for (let j = 0; j < 8; j++) {
    element(
      "path",
      {
        d: curve(6 + 4 * j, 10.2 + 4 * j, 213),
        fill: "none",
        stroke: amber,
        "stroke-width": 2.4,
        opacity: 1 - j * 0.11
      },
      direction
    )
  }
  element("path", { d: "M-26 -217 L-10 -213 L-25 -206 Z", fill: amber })
  const trace = sector(0, 1, 214, 2, amber, 0.8)
  const pointer = element("g", {})
  element("circle", { cx: 0, cy: -214, r: 10, fill: "#ffc361", opacity: 0.23 }, pointer)
  element(
    "circle",
    { cx: 0, cy: -214, r: 5.7, fill: "#fff5c7", stroke: "#ffb53b", "stroke-width": 1.7 },
    pointer
  )
  element(
    "path",
    { d: "M0 -204 V-181", stroke: "#fff0ab", "stroke-width": 3.4, "stroke-linecap": "round" },
    pointer
  )
  function sync(playing = running) {
    running = playing
    center.setAttribute(
      "aria-label",
      age ? "Latest close" : (running ? "Pause" : "Play") + " Corona, star field and holding animations"
    )
    center.setAttribute("aria-describedby", age ? past.id : status.id)
  }

  function seek(value) {
    age = value
    const offset = days[age]
    const suffix = "day" + (offset === 1 ? "" : "s") + " ago"
    slider.value = limit - age
    slider.setAttribute(
      "aria-valuetext",
      (age ? offset + " " + suffix : "Latest close") +
        ", " +
        dateText[age] +
        ", " +
        sessions[age].getUTCFullYear()
    )
    pointer.style.display = trace.style.display = age ? "" : "none"
    direction.style.display = age ? "none" : ""
    status.hidden = age !== 0
    past.hidden = !age
    labels.forEach((el, j) => el.classList.toggle("cp-active", age === j))
    if (age) {
      pointer.setAttribute("transform", "rotate(" + -stop[age] + ")")
      trace.setAttribute("d", curve(0, stop[age], 214))
      count.textContent = offset
      unit.textContent = suffix
      day.textContent = dateText[age]
    }
    sync()
  }
  let drag = null,
    travel = null
  function scrub(e) {
    const rect = orbit.getBoundingClientRect()
    const x = e.clientX - rect.x - rect.width / 2,
      y = e.clientY - rect.y - rect.height / 2
    if (Math.hypot(x, y) < 0.15 * rect.width) return
    const angle = (Math.atan2(-x, -y) / deg + 360) % 360
    // Unwrap a continuous drag so crossing noon never wraps back to the oldest close.
    if (travel === null) travel = angle > (360 + stop[limit]) / 2 ? angle - 360 : angle
    else travel = angle + 360 * Math.round((travel - angle) / 360)
    const next = scene.nearest(Math.max(0, Math.min(travel, stop[limit])))
    if (age !== next) seek(next)
  }

  orbit.addEventListener(
    "pointerdown",
    (e) => {
      if (e.button !== 0 || !e.isPrimary) return
      // WebKit can retarget a touch's synthetic click to the nearby center
      // button and immediately undo the date selection.
      if (e.pointerType === "touch") e.preventDefault()
      drag = e.pointerId
      travel = null
      orbit.setPointerCapture(drag)
      scrub(e)
    },
    { signal }
  )
  orbit.addEventListener(
    "pointermove",
    (e) => {
      if (e.pointerId === drag) scrub(e)
    },
    { signal }
  )
  orbit.addEventListener(
    "lostpointercapture",
    (e) => {
      if (e.pointerId === drag) drag = null
    },
    { signal }
  )
  slider.addEventListener("input", () => seek(limit - slider.valueAsNumber), { signal })
  slider.addEventListener(
    "keydown",
    (e) => {
      if (e.key === "Escape") seek(0)
    },
    { signal }
  )
  center.addEventListener(
    "click",
    () => {
      if (age) seek(0)
      else toggle()
    },
    { signal }
  )
  seek(0)
  return sync
}
