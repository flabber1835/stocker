import { LANES, sensorField } from "./motion.mjs"

// Fixed logical dimensions keep the dial centered over the same pixel on
// every phone. Bound the backing store independently of device pixel ratio.
const W = 720,
  H = 1560,
  scale = 0.75
const stageWidth = W * scale,
  stageHeight = H * scale
const cx = W / 2,
  cy = 738
const PI = Math.PI,
  T = PI * 2,
  { cos, sin, min, max, abs, pow, exp, floor, sqrt, hypot } = Math
const clamp = (x, a = 0, b = 1) => (x < a ? a : x > b ? b : x),
  mix = (a, b, t) => a + (b - a) * t,
  soft = (x) => x * x * (3 - 2 * x)
const seq = (n, fn) => Array.from({ length: n }, (_, i) => fn(i))
function random(seed) {
  return () => {
    seed = (Math.imul(1664525, seed) + 1013904223) >>> 0
    return seed / 4294967296
  }
}
function surface(w, h) {
  const c = document.createElement("canvas")
  c.width = w
  c.height = h
  return c.getContext("2d")
}
function ramp(list, n = 1024) {
  const cols = list.map((s) => [
    parseInt(s.slice(0, 2), 16),
    parseInt(s.slice(2, 4), 16),
    parseInt(s.slice(4, 6), 16)
  ])
  return seq(n, (i) => {
    const t = ((cols.length - 1) * i) / (n - 1),
      j = min(floor(t), cols.length - 2)
    return cols[j].map((v, k) => Math.round(mix(v, cols[j + 1][k], t - j)))
  })
}

function wash(g, x, y, r, col, xscale = 1) {
  g.save()
  g.translate(x, y)
  g.scale(xscale, 1)
  const grad = g.createRadialGradient(0, 0, 0, 0, 0, r)
  for (let i = 0; i < col.length; i++) grad.addColorStop(i / (col.length - 1), col[i])
  g.fillStyle = grad
  g.fillRect(-r, -r, 2 * r, 2 * r)
  g.restore()
}

// Safari versions without canvas filters use two separable passes over
// the quarter-size light buffer to approximate the same diffuse glow.
function boxBlur(src, dest, len, lines, stride, pitch, r) {
  const norm = 1 / (2 * r + 1)
  for (let row = 0; row < lines; row++) {
    const start = pitch * row
    let red = src[start] * (r + 1),
      green = src[start + 1] * (r + 1),
      blue = src[start + 2] * (r + 1)
    for (let j = 1; j <= r; j++) {
      const idx = start + stride * j
      red += src[idx]
      green += src[idx + 1]
      blue += src[idx + 2]
    }
    for (let j = 0; j < len; j++) {
      const p = start + stride * j
      dest[p] = red * norm
      dest[p + 1] = green * norm
      dest[p + 2] = blue * norm
      dest[p + 3] = 255
      const add = start + stride * min(len - 1, j + r + 1),
        sub = start + stride * max(0, j - r)
      red += src[add] - src[sub]
      green += src[add + 1] - src[sub + 1]
      blue += src[add + 2] - src[sub + 2]
    }
  }
}

function starlight(warm, rays) {
  const ctx = surface(64, 64)
  const light = warm ? "#ffbd74" : "#74b2ff"
  wash(ctx, 32, 32, 32, [light + "86", light + "2a", light + "0e", light + "00"])
  wash(ctx, 32, 32, 11, ["#ffffff", light + "bc", light + "4e", light + "00"])
  if (rays) {
    ctx.fillStyle = warm ? "#fff0c8c7" : "#c7edffce"
    ctx.translate(32, 32)
    for (let i = 0; i < 4; i++) {
      ctx.beginPath()
      ctx.moveTo(-1.8, 0)
      ctx.lineTo(0, i % 2 ? 19 : 26)
      ctx.lineTo(1.8, 0)
      ctx.fill()
      ctx.rotate(PI / 2)
    }
    ctx.translate(-32, -32)
  }
  ctx.fillStyle = "#fff"
  ctx.beginPath()
  ctx.arc(32, 32, 3.8, 0, T)
  ctx.fill()
  return ctx.canvas
}
function backdrop(seed) {
  const r = random(seed),
    b = surface(stageWidth, stageHeight)
  const sprites = [
    starlight(false, false),
    starlight(true, false),
    starlight(false, true),
    starlight(true, true)
  ]
  const stars = [],
    cloud = surface(W / 4, H / 4),
    mist = cloud.createImageData(W / 4, H / 4)
  const lattice = Float32Array.from(seq(4096, () => r()))
  function noise(x, y) {
    const i = floor(x),
      j = floor(y),
      u = soft(x - i),
      v = soft(y - j),
      q = i + 97 * j
    return mix(
      mix(lattice[q & 4095], lattice[(q + 1) & 4095], u),
      mix(lattice[(q + 97) & 4095], lattice[(q + 98) & 4095], u),
      v
    )
  }
  function band(x, y) {
    const d = (y + 0.58 * x + 55 * sin(x * 0.012 + y * 0.007) + 92 * noise(x / 110, y / 109)) % 860
    return exp(-pow((d - 576) / 152, 2))
  }
  for (let y = 0; y < H; y += 4)
    for (let x = 0; x < W; x += 4) {
      const idx = 4 * ((y / 4) * cloud.canvas.width + x / 4),
        u = x / 139,
        v = y / 119
      let fog = 0
      for (let f = 1; f <= 32; f *= 2) fog += (noise(u * f, v * f) - 0.5) / pow(f, 0.63)
      const intensity = band(x, y) * pow(max(0.04, 0.55 + fog), 1.75)
      const color = noise(u * 0.75, v * 0.7)
      mist.data[idx] = 2 + intensity * (10 + 12 * color)
      mist.data[idx + 1] = 3 + intensity * (14 + 14 * (1 - color))
      mist.data[idx + 2] = 10 + intensity * 47 + 6 * color
      mist.data[idx + 3] = 255
    }
  cloud.putImageData(mist, 0, 0)
  b.drawImage(cloud.canvas, 0, 0, stageWidth, stageHeight)
  b.scale(scale, scale)
  const tones = ["#93bdff", "#d9eaff", "#b8ccff", "#eaf9ff", "#fff6e4", "#a5c7ff", "#ffd5a1"]
  for (let i = 0; i < 4900; i++) {
    const x = r() * W,
      y = r() * H,
      dist = hypot(x - cx, y - cy)
    if (dist < 278 || r() > 0.55 + 0.45 * band(x, y)) continue
    const dx = abs(x - cx)
    const behindLabel =
      (dx < 265 && abs(y - 331) < 26) || (dx < 208 && abs(y - 1100) < 43) || (y < 90 && dx > 145)
    const behindLogo = y >= 120 && y < 301 && dx < 205
    const fade = behindLabel ? 0.12 : behindLogo ? 0.18 : y > 1140 && y < 1480 ? 0.7 : 1
    const luminosity = pow(r(), 4),
      size = 0.98 + 1.85 * luminosity
    b.globalAlpha = (0.36 + 0.52 * luminosity + 0.12 * r()) * fade
    b.fillStyle = tones[floor(r() * tones.length)]
    b.beginPath()
    b.arc(x, y, size * 0.5, 0, T)
    b.fill()
    if (luminosity > 0.86 && fade > 0.6 && r() < 0.46) {
      const warm = r() < 0.24
      const diameter = 10 + 10 * r()
      b.globalAlpha = 0.35
      b.drawImage(sprites[+warm], x - diameter / 2, y - diameter / 2, diameter, diameter)
      stars.push({
        x,
        y,
        d: diameter,
        img: sprites[+warm],
        strength: 0.86,
        phase: r() * T,
        rate: 0.7 + r() * 1.65
      })
    }
  }
  const beacons = [
    [89, 180, 29],
    [604, 105, 23],
    [672, 292, 34],
    [154, 419, 32],
    [579, 452, 25],
    [36, 536, 23],
    [662, 906, 29],
    [103, 1019, 35],
    [582, 1074, 31],
    [32, 1245, 23],
    [687, 1390, 30],
    [182, 1513, 23],
    [515, 1501, 19]
  ]
  for (const [i, [x, y, d]] of beacons.entries()) {
    stars.push({
      x,
      y,
      d,
      img: sprites[i % 4 === 1 ? 3 : 2],
      strength: 1,
      phase: r() * T,
      rate: 0.7 + 0.92 * r()
    })
  }
  return { base: b.canvas, stars }
}

const coronaColors = ramp([
  "016cff",
  "109cff",
  "1accff",
  "87f6ff",
  "a0dfdb",
  "ff9153",
  "ff6c34",
  "ff3e0b",
  "ff631b",
  "ff9321",
  "ffcc4f"
])

// The only inputs are the history, a fixed angle-to-sample lookup and
// elapsed animation time. All random values are seeded and generated once.
export function createCorona(canvas, rows, slot) {
  const { heat, consensus, warnings } = sensorField(rows)
  const heart = consensus.at(-1)
  const at = (x, y) => slot(Math.atan2(y - cy, x - cx))
  canvas.width = stageWidth
  canvas.height = stageHeight
  const g = canvas.getContext("2d", { alpha: false })
  g.setTransform(scale, 0, 0, scale, 0, 0)

  let work
  function soften(ctx, src, r) {
    const w = ctx.canvas.width,
      h = ctx.canvas.height
    if ("filter" in ctx) {
      ctx.filter = "blur(" + r + "px)"
      ctx.drawImage(src, 0, 0, w, h)
      ctx.filter = "none"
      return
    }
    ctx.drawImage(src, 0, 0, w, h)
    const frame = ctx.getImageData(0, 0, w, h)
    if (!work || work.length < frame.data.length) work = new Uint8ClampedArray(frame.data.length)
    const radius = max(1, Math.round(r * 1.22 - 0.5))
    for (let j = 0; j < 2; j++) {
      boxBlur(frame.data, work, w, h, 4, w * 4, radius)
      boxBlur(work, frame.data, h, w, w * 4, 4, radius)
    }
    ctx.putImageData(frame, 0, 0)
  }

  const starfield = backdrop(546)
  function sky(t) {
    g.drawImage(starfield.base, 0, 0, W, H)
    g.save()
    g.globalCompositeOperation = "lighter"
    for (const s of starfield.stars) {
      const wave = 0.5 + 0.5 * sin(t * s.rate + s.phase + 0.4 * sin(t * 0.63 + s.x))
      const d = s.d * (0.85 + 0.23 * wave)
      g.globalAlpha = s.strength * (0.46 + 0.54 * wave)
      g.drawImage(s.img, s.x - d / 2, s.y - d / 2, d, d)
    }
    g.restore()
  }
  function glow(src, r, intensity) {
    const small = glowBuf
    small.clearRect(0, 0, W / 4, H / 4)
    small.drawImage(src, 0, 0, W / 4, H / 4)
    g.save()
    g.globalCompositeOperation = "lighter"
    g.drawImage(src, 0, 0, W, H)
    const p = haloBuf
    p.clearRect(0, 0, W / 4, H / 4)
    soften(p, small.canvas, r)
    g.globalAlpha = clamp(intensity)
    g.drawImage(p.canvas, 0, 0, W, H)
    p.clearRect(0, 0, W / 4, H / 4)
    soften(p, small.canvas, r * 3.8)
    g.globalAlpha = clamp(intensity * 0.66)
    g.drawImage(p.canvas, 0, 0, W, H)
    g.restore()
  }
  const glowBuf = surface(W / 4, H / 4),
    haloBuf = surface(W / 4, H / 4)
  const rnd = random(248110)
  const trail = seq(3300, () => ({ u: rnd(), h: rnd(), k: rnd(), p: rnd() * T, f: rnd() }))
  const arcN = 212,
    arc = seq(arcN + 1, (j) => (T * j) / arcN)

  // Accumulate the strands in one shared light buffer so neighboring colors bleed together.
  const surf = surface(stageWidth, stageHeight),
    im = surf.createImageData(stageWidth, stageHeight),
    data = im.data,
    packed = new Uint32Array(data.buffer)
  function clearLight() {
    packed.fill(0xff000000)
  }
  function pixel(idx, r, g, b, w) {
    data[idx] += r * w
    data[idx + 1] += g * w
    data[idx + 2] += b * w
  }
  function emitPoint(x, y, col, a) {
    if (x < 0 || y < 0 || x >= stageWidth - 1 || y >= stageHeight - 1) return
    const xx = x | 0,
      yy = y | 0,
      i = (xx + yy * stageWidth) << 2
    const fx = x - xx,
      fy = y - yy,
      r = col[0] * a,
      g = col[1] * a,
      b = col[2] * a
    pixel(i, r, g, b, (1 - fx) * (1 - fy))
    pixel(i + 4, r, g, b, fx * (1 - fy))
    pixel(i + stageWidth * 4, r, g, b, (1 - fx) * fy)
    pixel(i + stageWidth * 4 + 4, r, g, b, fx * fy)
  }
  function stroke(x, y, dx, dy, intensity, col) {
    const n = max(abs(dx), abs(dy)),
      steps = 1 + (n | 0),
      k = (intensity * sqrt(dx * dx + dy * dy)) / steps
    const sx = dx / steps,
      sy = dy / steps
    const c = coronaColors[clamp(col * 1023, 0, 1023) | 0]
    for (let i = 0; i < steps; i++, x += sx, y += sy) emitPoint(x, y, c, k)
  }
  function flush(strength) {
    surf.putImageData(im, 0, 0)
    glow(surf.canvas, 2.4, strength)
  }

  // Faint plumes at the poles extend the light into the star field.
  function plumes(t, base, rot) {
    for (let pole = 0; pole < 2; pole++) {
      const sign = pole === 0 ? -1 : 1
      for (let i = 0; i < LANES; i++) {
        const q = i / (LANES - 1) - 0.5
        let px = 0,
          py = 0
        for (let j = 0; j < 80; j++) {
          const u = j / 79
          const radius = base + u * ((pole === 0 ? cy : H - 1 - cy) - base)
          const y = cy + sign * radius
          const a = 1.45 * sin(q * 2.7 + u * 4 + 0.88 * sin(t * 0.45) + pole * 1.63) + 2.2 * q
          const bend = 1.17 * sin(u * 5 + q * 1.6 - 0.87 * cos(t * 0.42) + pole * 3) + q * 2.3
          const x0 = cx + sign * (140 + 42 * sin(q * 8 + u * 2)) * (sin(a) * 0.72 + sin(bend) * 0.47)
          const x = x0 + 23 * (heat[at(x0, y) * LANES + i] - 0.5)

          const light =
            (0.031 + 0.12 * heat[at(x, y) * LANES + i]) *
            (1 - 0.7 * u) *
            (0.72 + 0.28 * cos(u * 14 - i * 0.12 + sin(t * 0.86) * 1.51))
          if (j)
            stroke(
              px,
              py,
              x * scale - px,
              y * scale - py,
              light,
              0.5 + sign * 0.36 * cos(rot + 0.08) + q * 0.13
            )
          px = x * scale
          py = y * scale
        }
      }
    }
  }

  // Sample at the final on-screen angle, including each strand's twist
  // and local displacement. Motion never rotates the calendar itself.
  function strands(t, base, rot) {
    const sr = sin(rot),
      cr = cos(rot)
    const shape = arc.map((A) => {
      const scallop = sin(A * 3 + t * 0.66) + 0.51 * sin(A * 8 - t * 0.39) + 0.28 * cos(A * 13 + t * 0.81)
      return {
        r: base + scallop * 8 + 6 * sin(A * 2 + t),
        amp: 30 + 34 * (1 + cos(A * 5 + 1.8 * sin(A * 2 + t * 0.6) + t * 0.32)),
        phase:
          3.7 * sin(A * 3 + t * 0.45) +
          1.46 * sin(A * 10 - t * 0.59) +
          0.91 * cos(A * 19 + t * 0.63) +
          0.24 * sin(A * 39 - t),
        angle: A
      }
    })
    for (let i = 0; i < LANES; i++) {
      const q = i / (LANES - 1)
      const fan = 1 + 0.067 * sin(1.5 * t + 13 * q)
      for (let j = 0; j < 2; j++) {
        const b = (i + j * 0.5) / LANES
        let px = 0,
          py = 0
        const strand = 0.07 + 0.028 * cos(i * 78),
          alpha = (1 - 0.44 * b) * (j === 0 ? 1.92 : 1.18) * scale
        for (let z = 0; z <= arcN; z++) {
          const { r, amp: shapeAmp, phase, angle } = shape[z]
          const f = phase + b * 7.35 + 0.6 * sin(b * 13 + t * 0.8) + t * 0.82
          const wave = 0.5 + 0.5 * cos(f)
          const twist = 0.2 * b * sin(f) + b * 0.59 + 0.054 * sin(4 * angle + f * 1.3)
          const st = slot(angle + twist + rot),
            amp = shapeAmp + (consensus[st] * 31 + warnings[st] * 42)
          const heatValue = heat[st * LANES + i],
            dr = heatValue - 0.5
          const R =
            r +
            0.8 * amp * b * (0.17 + 0.83 * wave) * fan +
            (10 + 20 * b) * dr +
            9 * sin(angle * 8 + 5 * b + t * 0.53) +
            2.7 * sin(17 * angle + f)
          const a = angle + twist
          const x = cos(a) * R,
            y = sin(a) * R
          const xx = scale * (cx + cr * x - sr * y),
            yy = scale * (cy + sr * x + cr * y)
          if (z)
            stroke(
              px,
              py,
              xx - px,
              yy - py,
              alpha * (strand + 0.09 * heatValue) * (0.52 + heatValue),
              0.5 + (x - 0.29 * y) / 536 + 0.29 * dr
            )
          px = xx
          py = yy
        }
      }
    }
  }

  function rays(t, base, rot) {
    for (let j = 0; j < LANES; j++) {
      const angle = (T * j) / LANES + 0.18 * sin(j * 12.9 + t * 0.56),
        v = heat[slot(angle + rot) * LANES + j]
      const ext = 16 + v * v * 116 + 22 * (0.5 + 0.5 * cos(j * 489 + t * 0.66))
      const r = base + 7 * sin(angle * 3 + t * 0.66) + 6 * sin(angle * 2 + t)
      for (let m = 0; m < 4; m++) {
        const q = m / 4
        let px = 0,
          py = 0
        for (let l = 0; l <= 24; l++) {
          const z = l / 24,
            R = r - 5 + ext * z * (2.3 - z * 1.4 - q * 0.34)
          const A = angle + rot + 0.66 * z * z + z * q * 0.18
          const xx = scale * (cx + cos(A) * R),
            yy = scale * (cy + sin(A) * R)
          if (l)
            stroke(
              px,
              py,
              xx - px,
              yy - py,
              0.05 * (1 - q * 0.65) * (0.6 + heat[slot(A) * LANES + j]),
              0.5 + 0.47 * cos(angle)
            )
          px = xx
          py = yy
        }
      }
    }
  }

  function dust(t, base) {
    for (let i = 0; i < trail.length; i++) {
      const dot = trail[i],
        life = dot.h
      const y = life * (H - 1)
      const x = dot.u * W + 22 * sin(6 * life + dot.p + t * 0.18) + 6 * sin(17 * life + t * 0.3)
      const q = heat[at(x, y) * LANES + (i % LANES)]
      const dist = hypot(x - cx, y - cy),
        z = (0.64 + dot.f * dot.f * 1.54) * (0.75 + 0.25 * sin(t * (0.46 + dot.k) + dot.p))
      const color = clamp(0.14 + 0.52 * q + 0.16 * cos(dot.p) + (0.29 * (x - cx)) / cx)
      emitPoint(
        scale * x,
        scale * y,
        coronaColors[floor(1023 * color)],
        z * z * scale * scale * clamp((0.035 + 0.51 * exp(-abs(dist - base) / 132)) * (0.3 + q))
      )
    }
  }

  return function paint(t) {
    sky(t)
    const base = 164 * 1.39 + 4 * sin(t * 0.71) + 8 * heart
    const rot = 0.25 * sin(t * 0.33) + 0.075 * sin(t * 0.79)

    g.save()
    g.translate(cx, cy)
    g.rotate(rot)
    wash(g, -145, 90, 492, ["#146ddb58", "#0c346532", "#04153000"], 1.45)
    wash(g, 142, -48, 485, ["#ed451146", "#9d1f0d30", "#8d1e0300"], 1.37)
    g.restore()
    clearLight()

    plumes(t, base, rot)
    strands(t, base, rot)
    rays(t, base, rot)
    dust(t, base)
    flush(0.94)
    const shade = g.createRadialGradient(cx, cy, 0, cx, cy, base + 10)
    shade.addColorStop(0, "#000")
    shade.addColorStop(0.79, "#000")
    shade.addColorStop(0.86, "#000000ef")
    shade.addColorStop(1, "#00000000")
    g.fillStyle = shade
    g.fillRect(0, 0, W, H)
  }
}
