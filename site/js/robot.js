// The robot smith, modelled from primitives at four levels of detail: the dense mesh a shape model
// would produce, the low-poly, and two LODs. Units: the robot is 3 tall, feet at y = 0, facing +z.

/** Interleaved vertex: position 3f, normal 3f, colour rgb + gloss 4ub, group/metal/emissive/ao 4ub. */
export const STRIDE = 32
export const BODY = 0
export const ARM = 1
export const DEBRIS = 2
export const EYES = 3
/** The hammer arm turns about this point. */
export const SHOULDER = [0.64, 1.36, 0]

const LEVELS = [
  { corner: 4, flat: 8, around: 36, rings: 16, small: true },
  { corner: 2, flat: 2, around: 14, rings: 7, small: true },
  { corner: 1, flat: 1, around: 9, rings: 5, small: true },
  { corner: 0, flat: 1, around: 6, rings: 3, small: false },
]

const PAINT = {
  shell: ['#d8d3c8', 0.55, 0, 0],
  teal: ['#137f8a', 0.6, 0, 0],
  copper: ['#c9783a', 0.7, 0.75, 0],
  scarf: ['#d23c3c', 0.2, 0, 0],
  dark: ['#1b262e', 0.75, 0.2, 0],
  boot: ['#252e35', 0.5, 0.1, 0],
  steel: ['#7d868d', 0.75, 0.85, 0],
  wood: ['#b07237', 0.25, 0, 0],
  eye: ['#ffe0a0', 0.6, 0, 1],
  tip: ['#fff1d6', 0.5, 0, 0.55],
}

// ── Transforms: a part is placed by a rotation (three axes) and an offset ──
const add = (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
const norm = (a) => {
  const l = Math.sqrt(dot(a, a)) || 1
  return [a[0] / l, a[1] / l, a[2] / l]
}
const UPRIGHT = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
/** Axes whose y runs from `a` to `b`. */
function along(a, b) {
  const y = norm(sub(b, a))
  const x = norm(cross(y, Math.abs(y[2]) > 0.9 ? [1, 0, 0] : [0, 0, 1]))
  return [x, y, cross(x, y)]
}
const turn = (m, v) => [0, 1, 2].map((i) => m[0][i] * v[0] + m[1][i] * v[1] + m[2][i] * v[2])
const unturn = (m, v) => [dot(m[0], v), dot(m[1], v), dot(m[2], v)]

// ── Primitives: each yields grids of points with normals, and a distance used for occlusion ──
function box(h, r) {
  return {
    distance(p) {
      const x = Math.abs(p[0]) - h[0] + r, y = Math.abs(p[1]) - h[1] + r, z = Math.abs(p[2]) - h[2] + r
      const ox = Math.max(x, 0), oy = Math.max(y, 0), oz = Math.max(z, 0)
      return Math.sqrt(ox * ox + oy * oy + oz * oz) + Math.min(Math.max(x, y, z), 0) - r
    },
    grids(level) {
      const c = r > 0 ? level.corner : 0
      const axis = (half) => {
        const inner = half - (c ? r : 0)
        const out = []
        for (let k = c; k > 0; k--) out.push(-inner - r * Math.tan((Math.PI / 4) * (k / c)))
        for (let k = 0; k <= level.flat; k++) out.push(-inner + (2 * inner * k) / level.flat)
        for (let k = 1; k <= c; k++) out.push(inner + r * Math.tan((Math.PI / 4) * (k / c)))
        return out
      }
      const lines = h.map(axis)
      const grids = []
      for (let n = 0; n < 3; n++)
        for (const side of [-1, 1]) {
          const [u, v] = side > 0 ? [(n + 1) % 3, (n + 2) % 3] : [(n + 2) % 3, (n + 1) % 3]
          grids.push({
            rows: lines[v].length,
            cols: lines[u].length,
            at(i, j) {
              const p = [0, 0, 0]
              p[n] = side * h[n]
              p[u] = lines[u][j]
              p[v] = lines[v][i]
              if (!c) return [p, [0, 1, 2].map((k) => (k === n ? side : 0))]
              const core = p.map((x, k) => Math.max(-(h[k] - r), Math.min(h[k] - r, x)))
              const d = norm(sub(p, core))
              return [add(core, d.map((x) => x * r)), d]
            },
          })
        }
      return grids
    },
  }
}

/** A profile of [radius, height] points turned about y. Points repeated in place make a hard edge. */
function lathe(profile, reach) {
  return {
    distance: reach,
    grids(level) {
      const n = level.around
      return [{
        rows: profile.length,
        cols: n + 1,
        at(i, j) {
          const a = (j / n) * Math.PI * 2
          const [r, y, nr, ny] = profile[i]
          return [[r * Math.sin(a), y, r * Math.cos(a)], norm([nr * Math.sin(a), ny, nr * Math.cos(a)])]
        },
      }]
    },
  }
}
const capsuleDistance = (r, half) => (p) => {
  const y = p[1] - Math.max(-half, Math.min(half, p[1]))
  return Math.sqrt(p[0] * p[0] + y * y + p[2] * p[2]) - r
}

function cylinder(r, half, bevel = 0) {
  const b = bevel
  return lathe(
    [
      [0, -half, 0, -1], [r - b, -half, 0, -1], [r - b, -half, b ? 0.7 : 0, -1], [r, -half + b, 1, b ? -0.7 : 0],
      [r, -half + b, 1, 0], [r, half - b, 1, 0], [r, half - b, 1, b ? 0.7 : 0], [r - b, half, b ? 0.7 : 0, 1],
      [r - b, half, 0, 1], [0, half, 0, 1],
    ],
    capsuleDistance(r, Math.max(half - r, 0)),
  )
}

function sphere(r) {
  return {
    distance: capsuleDistance(r, 0),
    grids(level) {
      const m = level.rings
      const profile = []
      for (let i = 0; i <= m; i++) {
        const a = -Math.PI / 2 + (Math.PI * i) / m
        profile.push([r * Math.cos(a), r * Math.sin(a), Math.cos(a), Math.sin(a)])
      }
      return lathe(profile).grids({ around: Math.max(6, level.around * 0.8 | 0) })
    },
  }
}

function torus(R, a, b) {
  return {
    distance: (p) => Math.hypot(Math.hypot(p[0], p[2]) - R, p[1]) - (a + b) / 2,
    grids(level) {
      const n = Math.max(8, (level.around * 1.4) | 0)
      const m = Math.max(5, level.rings)
      return [{
        rows: m + 1,
        cols: n + 1,
        at(i, j) {
          const t = (j / n) * Math.PI * 2
          const s = (i / m) * Math.PI * 2 - Math.PI
          const k = R + a * Math.cos(s)
          // A scarf is not a machined ring: it sags a little between folds.
          const y = b * Math.sin(s) + 0.012 * Math.sin(t * 5) * (level.corner > 1 ? 1 : 0)
          return [[k * Math.sin(t), y, k * Math.cos(t)], norm([(Math.cos(s) / a) * Math.sin(t), Math.sin(s) / b, (Math.cos(s) / a) * Math.cos(t)])]
        },
      }]
    },
  }
}

// ── The parts ──
function parts() {
  const list = []
  const put = (shape, paint, at, { axes = UPRIGHT, group = BODY, small = false } = {}) => list.push({ shape, paint, at, axes, group, small })
  const between = (a, b) => [0, 1, 2].map((i) => (a[i] + b[i]) / 2)
  const rod = (a, b, r, paint, opts = {}) => put(cylinder(r, Math.hypot(...sub(b, a)) / 2, opts.bevel ?? 0.012), paint, between(a, b), { ...opts, axes: along(a, b) })
  const FORWARD = along([0, 0, 0], [0, 0, 1])
  const SIDE = along([0, 0, 0], [1, 0, 0])

  // Head
  put(box([0.51, 0.415, 0.4], 0.14), 'shell', [0, 1.985, 0])
  put(box([0.41, 0.195, 0.05], 0.04), 'dark', [0, 1.97, 0.39])
  for (const x of [-0.19, 0.19]) put(cylinder(0.125, 0.04, 0.02), 'eye', [x, 1.975, 0.455], { axes: FORWARD, group: EYES })
  for (const x of [-0.55, 0.55]) put(cylinder(0.2, 0.055, 0.025), 'copper', [x, 1.99, 0], { axes: SIDE })
  put(cylinder(0.032, 0.12), 'steel', [0, 2.49, 0])
  put(lathe([[0, 2.56, 0, -1], [0.09, 2.62, 0.8, -0.8], [0.115, 2.68, 1, 0], [0.085, 2.76, 1, 0.3], [0, 3.02, 1, 0.3]], capsuleDistance(0.09, 0)), 'tip', [0, 0, 0])

  // Scarf and body
  put(torus(0.43, 0.155, 0.115), 'scarf', [0, 1.47, 0])
  put(box([0.09, 0.13, 0.035], 0.03), 'scarf', [0.27, 1.3, 0.43], { axes: along([0, 0, 0], [0.35, -1, 0.1]), small: true })
  put(box([0.58, 0.485, 0.39], 0.11), 'teal', [0, 1.02, 0])
  put(box([0.37, 0.27, 0.035], 0.028), 'copper', [0, 0.93, 0.395])
  for (const x of [-0.29, 0.29]) for (const y of [-0.19, 0.19]) put(sphere(0.045), 'steel', [x, 0.93 + y, 0.43], { small: true })
  for (const y of [-0.085, 0, 0.085]) put(box([0.2, 0.021, 0.016], 0.012), 'dark', [0, 0.93 + y, 0.43], { small: true })

  // The free arm
  put(sphere(0.155), 'copper', [-0.65, 1.32, 0])
  rod([-0.67, 1.27, 0], [-0.76, 0.82, 0.04], 0.105, 'teal')
  put(sphere(0.155), 'shell', [-0.77, 0.76, 0.05])

  // The hammer arm
  const arm = { group: ARM }
  put(sphere(0.15), 'copper', SHOULDER, arm)
  rod([0.66, 1.36, 0], [1.05, 1.44, 0], 0.1, 'teal', arm)
  put(sphere(0.16), 'shell', [1.08, 1.45, 0], arm)
  rod([1.08, 1.24, 0], [1.08, 2.32, 0], 0.055, 'wood', arm)
  put(box([0.4, 0.17, 0.21], 0.045), 'steel', [1.08, 2.45, 0], arm)
  put(box([0.415, 0.062, 0.225], 0.02), 'copper', [1.08, 2.45, 0], arm)

  // Legs
  for (const x of [-0.27, 0.27]) {
    put(cylinder(0.13, 0.2), 'steel', [x, 0.42, 0])
    put(box([0.18, 0.135, 0.255], 0.07), 'boot', [x, 0.136, 0.05])
  }
  return list
}

function writer() {
  let floats = new Float32Array(1 << 16)
  let bytes = new Uint8Array(floats.buffer)
  let count = 0
  return {
    vertex(p, n, rgba, misc) {
      if ((count + 1) * 8 > floats.length) {
        const grown = new Float32Array(floats.length * 2)
        grown.set(floats)
        floats = grown
        bytes = new Uint8Array(floats.buffer)
      }
      const o = count++ * 8
      floats.set(p, o)
      floats.set(n, o + 3)
      bytes.set(rgba, o * 4 + 24)
      bytes.set(misc, o * 4 + 28)
    },
    done: () => ({ data: floats.slice(0, count * 8), count }),
  }
}

const hex = (s) => [1, 3, 5].map((i) => parseInt(s.slice(i, i + 2), 16))

function emit(out, grid, place, rgba, misc, occlusion) {
  const { rows, cols, at } = grid
  const cells = []
  for (let i = 0; i < rows; i++)
    for (let j = 0; j < cols; j++) {
      const [p, n] = place(at(i, j))
      cells.push({ p, n, ao: occlusion(p, n) })
    }
  const triangle = (a, b, c) => {
    const area = cross(sub(b.p, a.p), sub(c.p, a.p))
    if (dot(area, area) < 1e-14) return
    for (const v of [a, b, c]) out.vertex(v.p, v.n, rgba, [misc[0], misc[1], misc[2], v.ao])
  }
  for (let i = 0; i + 1 < rows; i++)
    for (let j = 0; j + 1 < cols; j++) {
      const a = cells[i * cols + j], b = cells[i * cols + j + 1], c = cells[(i + 1) * cols + j + 1], d = cells[(i + 1) * cols + j]
      triangle(a, b, c)
      triangle(a, c, d)
    }
}

/** The radius of a part's bounding sphere, measured on its coarsest mesh. */
function reach(part) {
  let far = 0
  for (const { rows, cols, at } of part.shape.grids(LEVELS[3])) for (let i = 0; i < rows; i++) for (let j = 0; j < cols; j++) far = Math.max(far, Math.hypot(...at(i, j)[0]))
  return far * 1.02
}

const bytesOf = ([colour, gloss, metal, glow], group) => [[...hex(colour), gloss * 255], [group, metal * 255, glow * 255]]

/** Builds every level of detail. `count` is in vertices: three to a triangle. */
export function buildRobot() {
  const list = parts()
  // How much of the sky a point sees: walk out along the normal and compare with the nearest part.
  for (const part of list) part.reach = reach(part)
  const occlusion = (p, n) => {
    let dark = 0
    for (const [step, weight] of [[0.06, 0.9], [0.16, 0.75], [0.34, 0.5]]) {
      const x = p[0] + n[0] * step, y = p[1] + n[1] * step, z = p[2] + n[2] * step
      let near = Math.min(step, Math.max(y, 0))
      for (const part of list) {
        const dx = x - part.at[0], dy = y - part.at[1], dz = z - part.at[2]
        const far = near + part.reach
        // Most parts are too far away to matter; skip them on their bounding sphere.
        if (dx * dx + dy * dy + dz * dz > far * far) continue
        const d = part.shape.distance(unturn(part.axes, [dx, dy, dz]))
        if (d < near) near = d
      }
      dark += (weight * (step - Math.max(near, -0.05))) / step
    }
    return Math.max(0, Math.min(255, 255 * (1 - 0.46 * dark)))
  }
  return LEVELS.map((level) => {
    const out = writer()
    for (const part of list) {
      if (part.small && !level.small) continue
      const [rgba, misc] = bytesOf(PAINT[part.paint], part.group)
      const place = ([p, n]) => [add(part.at, turn(part.axes, p)), turn(part.axes, n)]
      for (const grid of part.shape.grids(level)) emit(out, grid, place, rgba, misc, occlusion)
    }
    return out.done()
  })
}

/** Loose fragments a shape model leaves in the air around its mesh. */
export function buildDebris() {
  const out = writer()
  const [[red, green, blue], misc] = bytesOf(PAINT.shell, DEBRIS)
  let seed = 7
  const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647
  for (let k = 0; k < 22; k++) {
    const a = random() * Math.PI * 2
    const r = 1 + random() * 0.55
    const at = [Math.sin(a) * r, 0.3 + random() * 2.6, Math.cos(a) * r * 0.8]
    const shape = box([0.03 + random() * 0.05, 0.02 + random() * 0.06, 0.03 + random() * 0.04], 0.015)
    const axes = along([0, 0, 0], [random() - 0.5, random() - 0.5, random() - 0.5])
    const rgba = [red, green, blue, random() * 255]
    for (const grid of shape.grids(LEVELS[2])) emit(out, grid, ([p, n]) => [add(at, turn(axes, p)), turn(axes, n)], rgba, misc, () => 255)
  }
  return out.done()
}

/** The glowing billet on the hero's anvil. */
export function buildBillet() {
  const out = writer()
  const [rgba, misc] = bytesOf(PAINT.steel, BODY)
  for (const grid of box([0.3, 0.09, 0.15], 0.03).grids(LEVELS[1])) emit(out, grid, ([p, n]) => [add(p, [1.02, 0.09, 0.8]), n], rgba, misc, () => 255)
  return out.done()
}
