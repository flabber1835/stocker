import { phase, scoreAt } from "./motion.mjs"

// Project the physical annuli, dark caps and lit bevels. A separate, lower
// resolution light pass adds the bloom without softening the main surface.
export function createDisc(canvas) {
  const ctx = canvas.getContext("2d", { alpha: false }),
    off = () => document.createElement("canvas").getContext("2d", { alpha: false })
  const glow = off(),
    blur1 = off(),
    blur2 = off(),
    ambient = off(),
    mask = off()
  const PI = Math.PI,
    TAU = PI * 2,
    step = TAU / 60,
    { sin, cos, abs, pow, sqrt, min, max, round, hypot } = Math
  const clamp = (v, a = 0, b = 1) => min(b, max(a, v)),
    seq = (n) => Array.from({ length: n }, (_, i) => i),
    mix = (a, b, t) => a + (b - a) * t
  const blend = (a, b, t) => [mix(a[0], b[0], t), mix(a[1], b[1], t), mix(a[2], b[2], t)]
  const rgb = (v, s = 1, a = 1) =>
    "rgba(" + round(v[0] * s) + "," + round(v[1] * s) + "," + round(v[2] * s) + "," + clamp(a) + ")"
  const mode = (v) => (v === undefined ? 3 : v < -2000 ? 2 : v < -1500 ? 1 : 0)
  const BASE = [1, 4, 10],
    ICE = [185, 249, 255],
    CYAN = [0, 196, 255],
    BLUE = [12, 101, 232],
    AIR = [66, 215, 255]
  const materials = [
    {
      fluor: [2, 196, 255],
      core: [184, 251, 255],
      mid: [6, 70, 112],
      dark: [2, 10, 20],
      edge: [55, 218, 251]
    },
    {
      fluor: [255, 145, 9],
      core: [255, 244, 158],
      mid: [153, 62, 3],
      dark: [23, 10, 2],
      edge: [255, 177, 43]
    },
    { fluor: [255, 39, 5], core: [255, 187, 104], mid: [154, 25, 8], dark: [22, 5, 6], edge: [255, 74, 16] },
    {
      fluor: [77, 101, 117],
      core: [146, 170, 181],
      mid: [31, 51, 65],
      dark: [4, 11, 19],
      edge: [86, 117, 137]
    }
  ]
  const reduce = matchMedia("(prefers-reduced-motion: reduce)")
  const pitch = 34
  let day,
    days = [],
    yaw,
    startTime,
    frame,
    lastFrame,
    previousSession
  let W,
    H,
    SS,
    S,
    u,
    cameraSin,
    cameraCos,
    camZ,
    ox,
    oy,
    cacheKey = ""
  const style = { radiance: 1, spill: 1, height: 1, seam: 1 }
  function project(x, y, z) {
    const t = y - 0.04,
      k = 5.45 / (5.45 - z * cameraCos - t * cameraSin)
    return [ox + S * x * k, oy + S * (z * cameraSin - t * cameraCos) * k, k]
  }
  const at = (a, r, y) => project(sin(a) * r, y, -cos(a) * r)
  function setView() {
    cameraSin = sin((pitch * PI) / 180)
    cameraCos = cos((pitch * PI) / 180)
    camZ = 5.45 * cameraCos
    S = 1
    ox = oy = 0
    let l = 0,
      r = 0,
      t = 0,
      b = 0
    for (const [rad, h] of [
      [1.057, -0.17],
      [1.061, 0.145],
      [0.74, 0.322],
      [0.48, 0.388]
    ]) {
      for (let i = 0; i < 60; i++) {
        const [x, y] = at(i * step, rad, h)
        l = min(x, l)
        r = max(x, r)
        t = min(y, t)
        b = max(y, b)
      }
    }
    S = min((W * (W < 470 ? 0.951 : 0.914)) / (r - l), (H * 0.897) / (b - t))
    u = S / 385
    ox = W * 0.5
    oy = H * 0.483 - (b + t) * 0.5 * S
  }
  function prep(c, w, h, ratio) {
    const x = max(1, round(w * ratio)),
      y = max(1, round(h * ratio))
    if (c.canvas.width !== x || c.canvas.height !== y) {
      c.canvas.width = x
      c.canvas.height = y
    }
    c.setTransform(x / w, 0, 0, y / h, 0, 0)
    c.lineCap = "round"
    c.lineJoin = "round"
  }
  function path(c, p, closed = false) {
    c.beginPath()
    c.moveTo(p[0][0], p[0][1])
    for (let i = 1; i < p.length; i++) c.lineTo(p[i][0], p[i][1])
    if (closed) c.closePath()
  }
  function fill(c, p, f) {
    path(c, p, true)
    c.fillStyle = f
    c.fill()
  }
  function solid(p, f, g = "#000") {
    fill(ctx, p, f)
    fill(glow, p, g)
  }
  function stroke(c, p, f, width) {
    if (width <= 0) return
    path(c, p)
    c.strokeStyle = f
    c.lineWidth = width
    c.stroke()
  }
  function trace(p, f, l, g, b = l) {
    stroke(ctx, p, f, l)
    stroke(glow, p, g, b)
  }
  function grad(c, a, b, stops) {
    const g = c.createLinearGradient(a[0], a[1], b[0], b[1])
    for (let j = 0; j < stops.length; j++) {
      const p = stops[j]
      if (typeof p === "string") g.addColorStop(j / (stops.length - 1), p)
      else g.addColorStop(clamp(p[0]), p[1])
    }
    return g
  }
  function arc(r, h, a = 0, b = TAU, n = max(2, Math.ceil(abs(b - a) * 42))) {
    const p = []
    for (let i = 0; i <= n; i++) p.push(at(mix(a, b, i / n), r, h))
    return p
  }
  function pnt(c, x, y, rr, f) {
    c.beginPath()
    c.arc(x, y, rr, 0, TAU)
    c.fillStyle = f
    c.fill()
  }
  function aura(c, x, y, rx, ry, stops, angle = 0) {
    c.save()
    c.translate(x, y)
    if (angle) c.rotate(angle)
    c.scale(max(0.01, rx), max(0.01, ry))
    const g = c.createRadialGradient(0, 0, 0, 0, 0, 1)
    for (const [k, v] of stops) g.addColorStop(k, v)
    c.fillStyle = g
    c.fillRect(-1, -1, 2, 2)
    c.restore()
  }
  function halo(c, p, rx, ry, co, v, a = 0) {
    aura(
      c,
      p[0],
      p[1],
      rx,
      ry,
      [
        [0, rgb(co, 1, v)],
        [0.21, rgb(co, 1, v * 0.59)],
        [0.51, rgb(co, 1, v * 0.22)],
        [1, rgb(co, 1, 0)]
      ],
      a
    )
  }
  function glint(c, p, co, k, rx = 1) {
    c.save()
    c.globalCompositeOperation = "lighter"
    halo(c, p, 18 * u, 18 * u, co, 0.44 * k)
    halo(c, p, 90 * u * rx, 1.6 * u, co, 0.81 * k)
    halo(c, p, 6 * u, 5 * u, [198, 250, 255], k)
    c.restore()
  }
  function rng(seed) {
    return () => {
      seed = (Math.imul(1664525, seed) + 1013904223) >>> 0
      return seed / 4294967296
    }
  }

  function floorLight(c) {
    c.fillStyle = "#01040a"
    c.fillRect(0, 0, W, H)
    const rand = rng(812711),
      a = at(0, 1.06, -0.18),
      b = at(PI, 1.06, -0.18)
    const cy = (a[1] + b[1]) * 0.5,
      rh = (b[1] - a[1]) * 0.5
    const under = style.spill
    aura(c, ox, oy - S * 0.15, S * 1.6, S * 1.15, [
      [0, "#0b2536"],
      [0.54, "#051325"],
      [1, "#01040a00"]
    ])
    c.globalCompositeOperation = "lighter"
    halo(c, [ox - S * 0.51, oy - S * 0.28], S * 0.94, S * 0.62, [0, 112, 187], 0.13)
    halo(c, [ox + S * 0.72, oy - S * 0.34], S * 0.75, S * 0.44, [0, 70, 156], 0.14)
    const ring = (rad, h, profile) => {
      const front = at(PI, rad, h),
        back = at(0, rad, h)
      const rx = (S * rad * 5.45) / sqrt(pow(5.45 - (h - 0.04) * cameraSin, 2) - pow(rad * cameraCos, 2))
      const ry = (front[1] - back[1]) * 0.5,
        m = (front[1] + back[1]) * 0.5
      const stops = profile.map(([d, col, v]) => [(1 + d) / 1.46, rgb(col, 1, v * under)])
      aura(c, ox, m, rx * 1.46, ry * 1.46, stops)
    }
    const deep = [0, 80, 168],
      sea = [0, 128, 237],
      spark = [0, 214, 255]
    ring(1.015, -0.122, [
      [-1, deep, 0.08],
      [-0.26, deep, 0.19],
      [-0.09, sea, 0.38],
      [-0.033, sea, 0.68],
      [-0.005, spark, 0.85],
      [0.009, sea, 0.86],
      [0.046, sea, 0.56],
      [0.108, deep, 0.32],
      [0.185, deep, 0.16],
      [0.35, deep, 0.028],
      [0.46, deep, 0]
    ])
    ring(1.0, -0.14, [
      [-1, BLUE, 0],
      [-0.1, BLUE, 0.05],
      [-0.028, CYAN, 0.2],
      [0.002, ICE, 0.48],
      [0.012, CYAN, 0.31],
      [0.032, sea, 0.06],
      [0.065, sea, 0.16],
      [0.11, deep, 0.02],
      [0.23, deep, 0]
    ])
    for (const ang of [PI - 0.63, PI + 0.58, PI + 0.94, PI - 1.21]) {
      const p = at(ang, 1.005, -0.15)
      halo(c, p, S * 0.275, S * 0.105, sea, 0.44 * under, ang - PI)
    }
    for (let i = 0; i < 200; i++) {
      const angle = (i * TAU) / 200,
        x = at(angle, 1.002, -0.138),
        y = at(angle, 1.25 + rand() * 0.38, -0.15)
      const p = project(sin(angle) * 0.72, -0.14, -cos(angle) * 0.72),
        v = 0.012 * rand() * under
      fill(
        c,
        [p, y, at(angle + 0.012 + rand() * 0.02, 1.23 + rand() * 0.33, -0.15)],
        grad(c, x, y, [
          [0, rgb([4, 179, 255], 1, v)],
          [1, "#00183100"]
        ])
      )
    }
    const glowPt = at(PI, 0.96, -0.12)
    halo(c, glowPt, S * 0.82, S * 0.13, CYAN, 0.19 * under)
    halo(c, glowPt, S * 0.45, S * 0.091, ICE, 0.21 * under)
    const edge = at(PI, 1.03, -0.23)
    halo(c, edge, S * 0.97, S * 0.215, [0, 72, 142], 0.17 * under)
    // Fans of light spread over the dark, slightly brushed ground.
    for (let i = 0; i < 60; i++) {
      const ang = i * step,
        ray = at(ang, 1.01, -0.131),
        out = at(ang, 1.26 + rand() * 0.12, -0.148)
      const w = 0.009 + rand() * 0.01
      const v = (0.3 + rand() * 0.6) * under
      for (let k = 0; k < 3; k++) {
        const l = w * (k + 1),
          s = grad(c, ray, out, [
            [0, rgb(AIR, 1, v * (0.223 / (1 + k)))],
            [1, "#003f7100"]
          ])
        fill(
          c,
          [
            at(ang - 0.003, 1, -0.128),
            at(ang - l, 1.35, -0.16),
            at(ang + l, 1.35, -0.16),
            at(ang + 0.003, 1, -0.128)
          ],
          s
        )
      }
    }
    // The near lip casts broken, elongated bands of reflected light.
    for (let i = 0; i < 2700; i++) {
      const ang = PI + (rand() - 0.5) * 2.97
      const depth = -0.15 - 0.315 * rand() ** 2,
        r = 0.99 + rand() * 0.046
      const pt = at(ang, r, depth)
      const intensity = clamp((depth + 0.49) * 2.9) * under
      const width = (rand() ** 2 * 13 + 0.2) * u
      stroke(
        c,
        [
          [pt[0] - width, pt[1]],
          [pt[0] + width, pt[1]]
        ],
        rgb(AIR, 1, intensity * rand() * 0.125),
        max(0.3, u * rand())
      )
    }
    const horizon = oy - S * 0.46
    for (let i = 0; i < 1000; i++) {
      const xx = rand() * W,
        yy = rand() * H
      if (yy < horizon || hypot((xx - ox) / S, (yy - cy) / rh) > 0.96) continue
      const k = rand() * 0.023
      stroke(
        c,
        [
          [xx, yy],
          [xx + u * (3 + rand() * 19), yy]
        ],
        rgb(ICE, 1, k),
        u * 0.5
      )
    }
    for (let i = 0; i < 220; i++) {
      const x = rand() * W,
        y = rand() * H,
        k = rand() ** 3 * clamp(1 - (abs(y - oy) / H) * 1.4)
      const pt = [x, y],
        n = (rand() * 0.78 + 0.16) * u
      if (hypot((x - ox) / S, (y - oy) / (S * 0.62)) < 0.94) continue
      if (k > 0.6) halo(c, pt, 6 * u, 6 * u, CYAN, k * 0.14)
      pnt(c, x, y, max(0.28, n), rgb(ICE, 1, k * 0.58))
    }
    c.globalCompositeOperation = "source-over"
    const vign = c.createRadialGradient(
      ox,
      H * 0.47,
      S * 0.73,
      ox,
      H * 0.48,
      max(S * 0.74, hypot(ox, H * 0.53))
    )
    vign.addColorStop(0, "#00030b00")
    vign.addColorStop(1, "#000207ce")
    c.fillStyle = vign
    c.fillRect(0, 0, W, H)
  }
  function ground() {
    const key = [W, H, SS, pitch, style.spill, S, oy].join("|")
    if (key !== cacheKey) {
      prep(ambient, W, H, SS)
      floorLight(ambient)
      cacheKey = key
    }
    ctx.drawImage(ambient.canvas, 0, 0, W, H)
    glow.fillStyle = "#000"
    glow.fillRect(0, 0, W, H)
  }
  function body(r, y0, y1, col, light = "#000") {
    const pts = arc(r, y1)
    if (camZ > r) {
      const a = Math.acos(-r / camZ)
      const p = arc(r, y0, a, TAU - a, 128),
        t = arc(r, y1, TAU - a, a, 128)
      solid([...p, ...t], col, light)
    }
    solid(pts, col, light)
  }
  function chassis() {
    const under = style.spill
    const alloy = (r) =>
      grad(ctx, at(-PI / 2, r, 0), at(PI / 2, r, 0), [
        [0, "#152630"],
        [0.036, "#092736"],
        [0.063, "#48738b"],
        [0.1, "#0a1626"],
        [0.195, "#132c42"],
        [0.272, "#437189"],
        [0.32, "#0b202d"],
        [0.52, "#081522"],
        [0.59, "#112334"],
        [0.71, "#254353"],
        [0.73, "#0f2033"],
        [0.84, "#030916"],
        [0.94, "#33586f"],
        [0.97, "#0b1c23"],
        [1, "#48899e"]
      ])
    body(1.025, -0.105, -0.089, "#54edff", rgb(CYAN, 1, under))
    trace(arc(1.025, -0.101), "#d4ffff", 2.6 * u, rgb(ICE, 1, under), 5 * u)
    body(1.035, -0.087, -0.068, alloy(1))
    trace(arc(1.035, -0.085), "#17cbff", 1.2 * u, rgb(CYAN, 0.88 * under), 3 * u)
    body(1.042, -0.073, -0.058, "#030613")
    trace(arc(1.042, -0.069), "#1683a9", 0.9 * u, "#006887", 0.8 * u)
    body(1.05, -0.058, -0.053, alloy(1))
    trace(arc(1.05, -0.056), "#377492", 0.91 * u, "#00355e", 1.1 * u)
    body(1.05, -0.052, -0.019, "#042037", "#001326")
    body(1.051, -0.046, -0.034, "#35e6ff", rgb(CYAN, 1, under))
    trace(arc(1.051, -0.04), "#e3ffff", 2.64 * u, rgb(ICE, 1, under), 4.15 * u)
    body(1.052, -0.027, -0.011, alloy(1))
    trace(arc(1.052, -0.019), "#07152b", 1.2 * u, "#000", 1.2 * u)
    body(1.053, -0.012, 0.004, alloy(1))
    trace(arc(1.053, 0.003), "#6193a7", 1.12 * u, "#05283c", 1.25 * u)
    body(1.05, 0.004, 0.009, "#0a1b28")
    // Black clamps interrupt the glowing sidewall and tie the two rails together.
    if (camZ > 1.05) {
      const stop = Math.acos(-1.05 / camZ)
      for (let i = 0; i < 60; i++) {
        const angle = (yaw + step * i + TAU) % TAU
        if (angle < stop || angle > TAU - stop) continue
        const w = i % 5 === 0 ? 0.016 : 0.002
        if (i % 5 === 0) {
          const p = [
            at(angle - w, 1.055, 0.006),
            at(angle + w, 1.055, 0.006),
            at(angle + w, 1.055, -0.056),
            at(angle - w, 1.055, -0.056)
          ]
          solid(p, "#031424")
          stroke(ctx, [p[0], p[3]], "#88d9f0", 0.78 * u)
          trace(
            [at(angle - w * 0.6, 1.056, -0.028), at(angle + w * 0.6, 1.056, -0.028)],
            "#4cdfff",
            1.05 * u,
            "#008ace",
            1.5 * u
          )
        } else {
          const p = at(angle, 1.054, -0.013),
            q = at(angle, 1.054, -0.003)
          stroke(ctx, [p, q], "#0a0d1b", max(0.4, u * 1.6))
        }
      }
    }
    const rail = (r, c, w, e = "#000", v = w) => trace(arc(r, 0.01), c, w * u, e, v * u)
    rail(1.047, "#133d54", 1.72)
    rail(1.042, "#468298", 0.74)
    rail(1.034, "#030813", 4)
    rail(1.023, "#166583", 1.26)
    rail(1.018, "#9cfbff", 1.55, "#18e7ff", 2.4)
    for (let i = 0; i < 180; i++) {
      const a = yaw + (step * i) / 3
      const len = i % 15 === 0 ? 0.022 : i % 3 === 0 ? 0.014 : 0.007
      stroke(
        ctx,
        [at(a, 1.046, 0.011), at(a, 1.046 - len, 0.011)],
        i % 3 === 0 ? "#9bdbed" : "#2e526b",
        i % 15 === 0 ? 2 * u : 0.91 * u
      )
    }
    for (let i = 0; i < 12; i++) {
      const a = yaw + (i * TAU) / 12
      trace(arc(1.031, 0.011, a + 0.058, a + 0.288, 13), "#8eefff", 1.02 * u, "#0080ae", 1.2 * u)
    }
    solid(arc(1.011, 0.012), "#155e79", "#032a40")
    solid(arc(1.004, 0.012), "#a2ffff", rgb(CYAN, 1, under))
  }

  function tiles(offset) {
    const dr = 0.0875,
      r0 = 0.302,
      out = [],
      R = []
    for (let age = -1; age <= 8; age++) {
      const d = age - offset
      if (d <= -1 || d >= 8) continue
      const start = r0 + max(0, d) * dr,
        end = r0 + min(8, d + 1) * dr
      const r = (end + start) * 0.5,
        appear = min(1, 8 - d, 1 + d),
        g = min(0.0041 * style.seam, (end - start) * 0.26)
      const prior = days[day - age]
      const row = []
      for (let i = 0; i < 60; i++) {
        const v = scoreAt(prior, i),
          k = mode(v)
        const a = yaw + (i + 0.5) * step,
          ca = cos(a),
          sa = sin(a)
        const z = -r * ca
        const height =
          0.078 + style.height * (v > 0 ? -0.062 * Math.tanh(v / 1750) : 0.0605 * min(-v / 1000, 4.65))
        const y = 0.016 + max(0.009, height - 0.016) * min(1, appear * 1.38)
        const item = {
          i,
          k,
          age,
          a,
          sa,
          ca,
          r,
          appear,
          start: start + g,
          end: end - g,
          gap: min(0.0037 * style.seam, 0.018 * r),
          y,
          z,
          dist: z - (r * r) / (2 * max(0.001, camZ)),
          m: materials[k]
        }
        row.push(item)
        if (appear > 0.018) out.push(item)
      }
      R.push(row)
    }
    R.forEach((row, j) =>
      row.forEach((t, i) => (t.next = [row[(i + 59) % 60], R[j + 1]?.[i], row[(i + 1) % 60], R[j - 1]?.[i]]))
    )
    out.sort((a, b) => a.dist - b.dist)
    return out
  }
  function paintTile(t, fast) {
    const { i, k, age, a, r, start, end, y, ca, sa, m, gap, appear } = t
    const { core, fluor, dark, mid, edge } = m
    const s0 = step * 0.5 - gap / start,
      s1 = step * 0.5 - gap / end
    const A = [a - s0, a - s1, a + s1, a + s0],
      R = [start, end, end, start]
    const V = (j, h) => at(A[j], R[j], h)
    const top = seq(4).map((i) => V(i, y))
    const p = at(a, r, y),
      ss = u * p[2],
      L = 0.53 * sa - 0.85 * ca
    const toFront = [-sin(a - s0), -ca - end / max(camZ, 0.0001), sin(a + s0), ca + start / max(camZ, 0.0001)]
    const energy = style.spill * appear
    const sideWidth = max(0.34, 0.92 * ss)
    const corners = seq(4).map((i) => V(i, 0.012))
    for (let j = 0; j < 4; j++) {
      if (toFront[j] <= 0) continue
      const l = (j + 1) % 4,
        n = t.next[j]
      const B = corners[j],
        C = corners[l],
        E = top[j],
        F = top[l]
      const side = [B, C, F, E],
        span = y - 0.012
      const z = n ? min(y - 0.002, n.y) : 0.014
      const spot = clamp((z - 0.012) / span, 0, 1)
      const nf = n && n.k !== 3 ? n.m.fluor : fluor
      const hot = blend(fluor, nf, n && n.k !== k ? 0.23 : 0)
      const contact = clamp((y - z) * 1.6 + 0.16, 0.14, 0.52)
      const facing = j === 1 ? -0.6 * sa : j === 3 ? 0.6 * sa : j === 0 ? 0.47 * ca : -0.47 * ca
      const shade = clamp(0.48 + 0.38 * facing + 0.12 * ca)
      const base = blend(dark, mid, shade * 0.37),
        upper = blend(dark, mid, 0.15 + 0.31 * shade)
      if (fast) {
        const ratio = clamp((y - z) * 80)
        if (ratio < 0.48) {
          solid(side, rgb(blend(hot, core, 0.3), energy), rgb(hot, energy * 0.91))
        } else {
          solid(
            side,
            grad(ctx, B, E, [
              [0, rgb(mid)],
              [spot, rgb(blend(hot, core, 0.32), energy)],
              [min(1, spot + 0.19), rgb(hot, 0.52 * energy)],
              [1, rgb(upper)]
            ]),
            grad(glow, B, E, [
              [0, rgb(fluor, 0.27)],
              [spot, rgb(fluor, 0.94 * energy)],
              [1, "#000"]
            ])
          )
          stroke(ctx, [B, E], rgb(fluor, 0.9), sideWidth)
          stroke(ctx, [C, F], rgb(fluor, 0.9), sideWidth)
        }
        continue
      }
      const stops = [
        [0, rgb(hot, 0.92 * energy)],
        [max(0, spot - contact), rgb(mid, 0.45 + 0.05 * shade)],
        [max(0, spot - 0.063), rgb(hot, 0.72 * energy)],
        [spot, rgb(blend(hot, core, 0.46), 1.08 * energy)],
        [min(1, spot + contact * 0.4), rgb(hot, (0.61 + 0.16 * shade) * energy)],
        [min(1, spot + contact * 1.23), rgb(base)],
        [max(0.77, min(0.9999, spot + contact * 1.25)), rgb(upper)],
        [1, rgb(upper)]
      ]
      const stopsLight = [
        [0, rgb(fluor, 0.45 * energy)],
        [max(0, spot - contact), rgb(fluor, 0.06 * energy)],
        [spot, rgb(hot, 0.95 * energy)],
        [spot + (1 - spot) * 0.44, rgb(hot, 0.08 * energy)],
        [1, "#000"]
      ]
      solid(side, grad(ctx, B, E, stops), grad(glow, B, E, stopsLight))
      // Clear, internally lit vertical edges, shadowed metal just under each cap.
      const h0 = max(0.012, z - 0.009)
      if (y - h0 > 0.015) {
        const c = V(j, h0),
          b = V(l, h0)
        trace([c, E], rgb(fluor, 0.92), sideWidth, rgb(fluor, 0.83 * energy), sideWidth * 1.6)
        trace([b, F], rgb(edge, 0.7), sideWidth * 0.83, rgb(fluor, 0.47 * energy), sideWidth * 1.3)
        if (y - h0 > 0.045 && !fast) {
          const ref = grad(ctx, b, c, [
            [0, rgb(fluor, 1, 0.18)],
            [0.15, rgb(fluor, 1, 0.02)],
            [0.62, rgb(BASE, 1, 0.04)],
            [1, rgb(edge, 1, 0.44)]
          ])
          fill(ctx, [c, b, F, E], ref)
          stroke(ctx, [V(j, y - 0.011), V(l, y - 0.011)], rgb(dark, 1, 0.92), 1.85 * ss)
          stroke(ctx, [V(j, y - 0.015), V(l, y - 0.015)], rgb(fluor, 0.68), 0.62 * ss)
        }
      }
      if (spot > 0.85 || !n) {
        const H = min(y - 0.0015, z + 0.002)
        trace(
          [V(j, H), V(l, H)],
          rgb(blend(hot, core, 0.55), 1.15 * energy),
          max(0.5, 1.62 * ss),
          rgb(hot, 1.12 * energy),
          max(1.2, 3.25 * ss)
        )
      }
    }
    const theta = (i + age * 3) * 27.67,
      varied = sin(theta) * 0.035 + cos(i * 8.92) * 0.028
    const spec = pow(max(0, -sa * 0.82 + ca * 0.57), 14) * 0.25 + pow(max(0, sa * 0.92 + ca * 0.4), 18) * 0.48
    const shade = clamp(0.21 + varied + 0.1 * ca - 0.12 * sa + 0.07 * (1 - r))
    const gleam = k === 2 ? 0.26 : k === 1 ? 0.25 : 0
    const main = blend(dark, mid, clamp(shade + gleam))
    const sun = clamp(0.065 + 0.14 * spec + 0.07 * max(0, ca) + 0.26 * gleam)
    const chilled = blend(main, edge, sun)
    const refColor = blend(chilled, k === 0 ? ICE : core, 0.38 * spec)
    const rimLight = blend(main, mid, 0.04)
    const opaque = grad(
      ctx,
      [p[0] - S * 0.044, p[1] - S * 0.036],
      [p[0] + S * 0.033, p[1] + S * 0.048],
      [
        [0, rgb(refColor, 1.24)],
        [0.4, rgb(chilled, 0.95)],
        [0.55, rgb(main)],
        [1, rgb(rimLight, 0.86)]
      ]
    )
    solid(top, opaque, rgb(fluor, k === 0 ? 0.01 : k === 1 ? 0.09 : 0.11))
    if (fast) {
      path(ctx, top, true)
      ctx.lineWidth = max(0.7, 1.26 * ss)
      ctx.strokeStyle = rgb(edge, 0.96)
      ctx.stroke()
      path(glow, top, true)
      glow.lineWidth = max(1.35, 2.35 * ss)
      glow.strokeStyle = rgb(fluor, 0.72 * energy)
      glow.stroke()
      return
    }
    const visible = max(0.47, 0.94 * ss)
    for (let j = 0; j < 4; j++) {
      const l = (j + 1) % 4,
        b = top[j],
        c = top[l],
        n = t.next[j]
      const raised = n && n.y - y > 0.02
      const lightDir = [
        ca * 0.7 + sa * 0.56,
        ca * 0.8 - sa * 0.63,
        -ca * 0.7 - sa * 0.56,
        -ca * 0.8 + sa * 0.63
      ][j]
      const power = clamp(0.61 + 0.19 * lightDir + sin(i * 0.74 + j * 1.3) * 0.06 + 0.11 * ca + 0.1 * spec)
      const hot = raised ? blend(fluor, n.m.fluor, n.k !== k ? 0.75 : 0.3) : fluor
      const cold = blend(hot, core, clamp(0.12 + 0.46 * lightDir + 0.28 * spec))
      if (!fast) {
        const g = clamp((0.17 + max(0, lightDir) * 0.065 + (raised ? 0.13 : 0)) / max(0.38, appear))
        const n1 = mixVec2(b, p, g),
          n2 = mixVec2(c, p, g)
        const shine = grad(ctx, b, n1, [
          [0, rgb(hot, 1, raised ? 0.69 : 0.38)],
          [1, rgb(hot, 1, 0)]
        ])
        fill(ctx, [b, c, n2, n1], shine)
        stroke(ctx, [mixVec2(b, p, 0.074), mixVec2(c, p, 0.074)], rgb(dark, 1, 0.74), 0.8 * ss)
      }
      trace(
        [b, c],
        rgb(cold, 0.35 + power * 0.9),
        visible * 1.35,
        rgb(hot, power * energy),
        max(0.99, 2.35 * ss)
      )
      if (!fast && lightDir > 0.12) stroke(ctx, [b, c], rgb(core, 1, 0.55 * lightDir), visible * 0.74)
    }
  }
  function mixVec2(a, b, t) {
    return [mix(a[0], b[0], t), mix(a[1], b[1], t)]
  }
  function hub(tiles, offset) {
    let h = 0.164
    for (const t of tiles) {
      if (t.r > 0.86) continue
      const slope = cameraSin / max(cameraCos, 0.01)
      const horizontal = sqrt(t.start * t.start - 0.155 * 0.155)
      const minHeight = t.y - horizontal * slope + 0.124
      h = max(h, minHeight)
    }
    h = min(0.408, h)
    const front = at(PI, 0.292, h),
      back = at(0, 0.292, h),
      cp = project(0, h + 0.002, 0)
    const r = 0.29 * S * cp[2]
    body(0.287, 0.015, h - 0.031, "#062439")
    body(0.29, h - 0.031, h - 0.018, "#28deff", "#0bcaff")
    body(0.29, h - 0.018, h, grad(ctx, back, front, ["#274253", "#010b1c", "#126290"]))
    solid(arc(0.29, h), grad(ctx, back, front, ["#041322", "#07243b", "#020915"]))
    trace(arc(0.286, h), "#77f6ff", 1.9 * u, "#00b4ff", 3.2 * u)
    trace(arc(0.274, h), "#0ba3cb", 0.93 * u, "#035779", 1.5 * u)
    solid(arc(0.269, h), grad(ctx, back, front, ["#061720", "#01050c", "#031425"]))
    for (let i = 0; i < 60; i++) {
      const a = yaw + step * i
      const lit = i % 5 === 0
      stroke(
        ctx,
        [at(a, 0.264, h), at(a, lit ? 0.247 : 0.255, h)],
        lit ? "#5adff5" : "#2e758e",
        lit ? 1.62 * u : 0.85 * u
      )
    }
    for (let i = 0; i < 3; i++) {
      const a = (TAU * i) / 3
      trace(arc(0.237, h, a + 0.02, a + TAU / 3 - 0.02, 58), "#0c687c", 1.24 * u, "#004c6e", 1.25 * u)
      trace(arc(0.237, h, a + 0.03, a + 0.47, 19), "#c5ffff", 1.5 * u, "#00d0fc", 3.5 * u)
    }
    const { affected, date } = days[day]
    const pulse = abs(offset) * 2
    const f = 0.81,
      size = S * 0.134
    halo(ctx, cp, r * 0.97, r * 0.83 * cameraSin, [21, 154, 203], 0.19 + 0.12 * pulse)
    const title = date.slice(5).replace("-", "/")
    for (const c of [ctx, glow]) {
      c.save()
      c.translate(cp[0], cp[1] - S * 0.004)
      c.scale(1, f)
      c.textAlign = "center"
      c.textBaseline = "middle"
      c.fillStyle = c === ctx ? "#e0ffff" : rgb(CYAN, 0.55 + 0.31 * pulse)
      c.font = "600 " + size + 'px "Segoe UI",Arial,sans-serif'
      c.fillText(String(affected), 0, -size * 0.19)
      c.font = "600 " + S * 0.062 + 'px "Segoe UI",Arial,sans-serif'
      c.fillStyle = c === ctx ? "#85eeff" : "#027ea4"
      c.fillText(title, 0, size * 0.45)
      c.restore()
    }
  }
  function optics(fast) {
    const a = glow.canvas
    const bloom = (layer, k, sigma, gain) => {
      const w = round(W * k),
        h = round(H * k)
      if (layer.canvas.width !== w || layer.canvas.height !== h) {
        layer.canvas.width = w
        layer.canvas.height = h
      }
      layer.globalCompositeOperation = "copy"
      layer.drawImage(a, 0, 0, w, h)
      if (mask.canvas.width !== w || mask.canvas.height !== h) {
        mask.canvas.width = w
        mask.canvas.height = h
      }
      mask.globalCompositeOperation = "copy"
      mask.filter = "blur(" + max(0.55, sigma * u * k) + "px)"
      mask.drawImage(layer.canvas, 0, 0)
      mask.filter = "none"
      ctx.globalAlpha = clamp(gain * style.radiance)
      ctx.drawImage(mask.canvas, 0, 0, W, H)
    }
    ctx.save()
    ctx.globalCompositeOperation = "lighter"
    bloom(blur1, fast ? 0.55 : 0.87, 2.6, 0.48)
    bloom(blur2, 0.32, 10, 0.4)
    if (!fast) bloom(blur2, 0.155, 36, 0.32)
    ctx.globalAlpha = 1
    const arcTan = Math.acos(clamp(-1.042 / max(0.00001, camZ), -1, 1))
    if (camZ > 1.05) {
      for (const a of [arcTan + 0.13, TAU - arcTan - 0.12, PI - 0.57, PI + 0.82]) {
        glint(ctx, at(a, 1.044, -0.031), CYAN, 0.55 * style.radiance, 0.7)
      }
    }
    ctx.restore()
  }
  function draw(offset = 0, fast = false) {
    W = canvas.clientWidth
    H = canvas.clientHeight
    if (!W || !H) return
    SS = min(2.35, max(1.82, window.devicePixelRatio || 1), 1400 / W)
    prep(ctx, W, H, SS)
    prep(glow, W, H, fast ? 1 : 1.35)
    setView()
    const out = tiles(offset)
    let top = H
    for (const t of out)
      top = min(
        top,
        at(t.a, t.end, t.y)[1],
        at(t.a - step * 0.5, t.end, t.y)[1],
        at(t.a + step * 0.5, t.end, t.y)[1]
      )
    const lower = at(PI, 1.035, -0.113)[1],
      extra = max(0, H * 0.053 - top)
    if (extra > 0) {
      const ratio = min(1, (0.862 * H) / (lower - top))
      oy = (oy - top) * ratio + H * 0.053
      S *= ratio
      u = S / 385
    }
    ground()
    chassis()
    let core = false
    for (const t of out) {
      if (!core && t.dist >= 0) {
        hub(out, offset)
        core = true
      }
      paintTile(t, fast)
    }
    if (!core) hub(out, offset)
    optics(fast)
    canvas.dataset.session = days[day].date
  }

  function animate(now) {
    frame = undefined
    if (document.hidden || !days.length) return
    if (!lastFrame || now - lastFrame >= 38 || reduce.matches) {
      const view = phase(now - startTime, reduce.matches)
      yaw = view.yaw
      day = days.length - 1 - view.back
      draw(view.offset, !reduce.matches)
      lastFrame = now
    }
    if (!reduce.matches) frame = requestAnimationFrame(animate)
  }

  function restart() {
    cancelAnimationFrame(frame)
    startTime = performance.now()
    lastFrame = undefined
    animate(startTime)
  }
  reduce.addEventListener("change", restart)
  document.addEventListener("visibilitychange", restart)
  new ResizeObserver(() => {
    if (W !== canvas.clientWidth || H !== canvas.clientHeight) restart()
  }).observe(canvas)

  return (rows) => {
    if (previousSession === rows.at(-1)?.date) return
    days = rows
    const latest = days.at(-1)
    previousSession = latest?.date
    canvas.setAttribute(
      "aria-label",
      latest
        ? latest.date +
            " close. " +
            latest.affected +
            " of 60 helpers warn. Each ring outward is one earlier session. Cyan is clear, amber is near threshold and orange-red is a warning."
        : "Waiting for the latest model close."
    )
    restart()
  }
}
