// The scroll scene: one WebGL2 canvas that is the hero's painting, then the forge the robot is made
// in. Everything is a function of `s`, the scroll position in stages (0 is the hero, 1 to 8 the
// pipeline's stages), plus a little idle time. No library: the page ships what it draws.
import { STRIDE, buildBillet, buildDebris, buildRobot } from './robot.js'
import * as GLSL from './shaders.js'

const DISTANCE = 9
const HEIGHT = 3 // the robot's, in units
const PITCH = 0.17
const REFERENCE = -0.44 // how the picture shows the robot
const AT_WORK = 0.5 // how he stands on the anvil, side on to the blow
const SHAPED = 3.42 // the blow that gives the picture its shape
const ART = { width: 1536, height: 1024, feet: [716, 324], anvil: [560, 1050] }
const HALL = { width: 1672, height: 941 }
const SPARKS = 130

const clamp = (v, a = 0, b = 1) => (v < a ? a : v > b ? b : v)
const mix = (a, b, k) => a + (b - a) * k
const ramp = (a, b, v) => {
  const k = clamp((v - a) / (b - a))
  return k * k * (3 - 2 * k)
}

// Column-major 3×3, as GLSL wants them.
const rotX = (a) => [1, 0, 0, 0, Math.cos(a), Math.sin(a), 0, -Math.sin(a), Math.cos(a)]
const rotY = (a) => [Math.cos(a), 0, -Math.sin(a), 0, 1, 0, Math.sin(a), 0, Math.cos(a)]
const mul = (a, b) => {
  const o = new Array(9)
  for (let c = 0; c < 3; c++) for (let r = 0; r < 3; r++) o[c * 3 + r] = a[r] * b[c * 3] + a[3 + r] * b[c * 3 + 1] + a[6 + r] * b[c * 3 + 2]
  return o
}
const apply = (m, v) => [0, 1, 2].map((r) => m[r] * v[0] + m[3 + r] * v[1] + m[6 + r] * v[2])

/** An orthographic view from the key light, in camera space. */
function lightMatrix() {
  const len = (v) => Math.hypot(...v)
  const n = (v) => v.map((x) => x / len(v))
  const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
  const z = n([-0.5, 0.72, 0.62])
  const x = n(cross([0, 1, 0], z))
  const y = cross(z, x)
  const k = 1 / 2.6
  return [x[0] * k, y[0] * k, -z[0] * 0.25, 0, x[1] * k, y[1] * k, -z[1] * 0.25, 0, x[2] * k, y[2] * k, -z[2] * 0.25, 0, 0, 0, 0, 1]
}

export async function loadArt(base) {
  const names = ['anvil', 'anvil-map', 'hall', 'hall-map']
  return Promise.all(
    names.map(async (name) => {
      const img = new Image()
      img.src = `${base}${name}.webp`
      await img.decode()
      return img
    }),
  )
}

export function createStage(canvas, art) {
  const gl = canvas.getContext('webgl2', { alpha: false, antialias: false, depth: false, powerPreference: 'high-performance' })
  if (!gl) return null

  // ── Programs ──
  const compile = (type, source) => {
    const shader = gl.createShader(type)
    gl.shaderSource(shader, source)
    gl.compileShader(shader)
    return shader
  }
  const program = (vs, fs) => {
    const p = gl.createProgram()
    const shaders = [compile(gl.VERTEX_SHADER, vs), compile(gl.FRAGMENT_SHADER, fs)]
    for (const s of shaders) gl.attachShader(p, s)
    gl.linkProgram(p)
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(shaders.map((s) => gl.getShaderInfoLog(s)).join('\n') || gl.getProgramInfoLog(p))
    const u = {}
    const n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS)
    for (let i = 0; i < n; i++) {
      const { name, type } = gl.getActiveUniform(p, i)
      const at = gl.getUniformLocation(p, name)
      u[name] = {
        [gl.FLOAT]: (v) => gl.uniform1f(at, v),
        [gl.FLOAT_VEC2]: (v) => gl.uniform2fv(at, v),
        [gl.FLOAT_VEC3]: (v) => gl.uniform3fv(at, v),
        [gl.FLOAT_VEC4]: (v) => gl.uniform4fv(at, v),
        [gl.FLOAT_MAT3]: (v) => gl.uniformMatrix3fv(at, false, v),
        [gl.FLOAT_MAT4]: (v) => gl.uniformMatrix4fv(at, false, v),
        [gl.BOOL]: (v) => gl.uniform1i(at, v),
      }[type] ?? ((v) => gl.uniform1i(at, v))
    }
    return { p, u }
  }
  const use = (prog, values) => {
    gl.useProgram(prog.p)
    for (const name in values) prog.u[name]?.(values[name])
  }
  const P = {
    painting: program(GLSL.SCREEN_VS, GLSL.PAINTING_FS),
    robot: program(GLSL.ROBOT_VS, GLSL.ROBOT_FS),
    shadow: program(GLSL.ROBOT_VS, GLSL.SHADOW_FS),
    card: program(GLSL.PLANE_VS, GLSL.CARD_FS),
    dais: program(GLSL.PLANE_VS, GLSL.DAIS_FS),
    blob: program(GLSL.PLANE_VS, GLSL.SHADOW_BLOB_FS),
    spark: program(GLSL.SPARK_VS, GLSL.SPARK_FS),
    bright: program(GLSL.SCREEN_VS, GLSL.BRIGHT_FS),
    blur: program(GLSL.SCREEN_VS, GLSL.BLUR_FS),
    final: program(GLSL.SCREEN_VS, GLSL.FINAL_FS),
  }

  // ── Meshes ──
  const upload = ({ data, count }) => {
    const vao = gl.createVertexArray()
    gl.bindVertexArray(vao)
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer())
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW)
    ;[[3, gl.FLOAT, false, 0], [3, gl.FLOAT, false, 12], [4, gl.UNSIGNED_BYTE, true, 24], [4, gl.UNSIGNED_BYTE, true, 28]].forEach(([n, type, unit, at], i) => {
      gl.enableVertexAttribArray(i)
      gl.vertexAttribPointer(i, n, type, unit, STRIDE, at)
    })
    return { vao, count }
  }
  const [dense, low, half, quarter] = buildRobot().map(upload)
  const debris = upload(buildDebris())
  const billet = upload(buildBillet())
  const nothing = gl.createVertexArray()

  // ── Textures and targets ──
  const texture = (img, mips) => {
    const t = gl.createTexture()
    gl.bindTexture(gl.TEXTURE_2D, t)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, img)
    gl.generateMipmap(gl.TEXTURE_2D)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, mips ? gl.LINEAR_MIPMAP_LINEAR : gl.LINEAR)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE)
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE)
    return t
  }
  const [anvil, anvilMap, hall, hallMap] = art.map((img) => texture(img, true))
  const target = (w, h) => {
    const t = gl.createTexture()
    gl.bindTexture(gl.TEXTURE_2D, t)
    gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, w, h)
    for (const k of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, k, gl.LINEAR)
    for (const k of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, k, gl.CLAMP_TO_EDGE)
    const f = gl.createFramebuffer()
    gl.bindFramebuffer(gl.FRAMEBUFFER, f)
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t, 0)
    return { t, f, w, h, free: () => (gl.deleteTexture(t), gl.deleteFramebuffer(f)) }
  }
  const SHADOW = 1024
  const shadowMap = gl.createTexture()
  gl.bindTexture(gl.TEXTURE_2D, shadowMap)
  gl.texStorage2D(gl.TEXTURE_2D, 1, gl.DEPTH_COMPONENT24, SHADOW, SHADOW)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_MODE, gl.COMPARE_REF_TO_TEXTURE)
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_COMPARE_FUNC, gl.LEQUAL)
  const shadowBuffer = gl.createFramebuffer()
  gl.bindFramebuffer(gl.FRAMEBUFFER, shadowBuffer)
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.TEXTURE_2D, shadowMap, 0)
  gl.drawBuffers([gl.NONE])
  const LIGHT = lightMatrix()

  let size = null // targets for the current canvas size
  function allocate(w, h) {
    size?.all.forEach((x) => x.free())
    const scene = target(w, h)
    const buffer = gl.createFramebuffer()
    const colour = gl.createRenderbuffer()
    const depth = gl.createRenderbuffer()
    const samples = Math.min(4, gl.getParameter(gl.MAX_SAMPLES))
    gl.bindFramebuffer(gl.FRAMEBUFFER, buffer)
    gl.bindRenderbuffer(gl.RENDERBUFFER, colour)
    gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.RGBA8, w, h)
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, colour)
    gl.bindRenderbuffer(gl.RENDERBUFFER, depth)
    gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.DEPTH_COMPONENT24, w, h)
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, depth)
    const at = (d) => [Math.max(1, Math.round(w / d)), Math.max(1, Math.round(h / d))]
    const near = [target(...at(4)), target(...at(4))]
    const far = [target(...at(16)), target(...at(16))]
    const multisampled = { free: () => (gl.deleteFramebuffer(buffer), gl.deleteRenderbuffer(colour), gl.deleteRenderbuffer(depth)) }
    size = { w, h, scene, buffer, near, far, all: [scene, multisampled, ...near, ...far] }
  }

  // ── State that is not a function of scroll ──
  const view = { w: 1, h: 1, dpr: 1, still: false }
  const mouse = [0, 0]
  const pointer = [0, 0]
  const bursts = [] // { x, y, at, power }
  let flashAt = -10
  let flashPower = 0
  let swing = { at: 1.4, struck: false } // the hero's hammer: when this cycle began
  let spin = 0
  let drag = 0
  let last = 0
  let before = 0 // s on the previous frame
  const born = { at: null }

  function strike(x, y, now, power) {
    bursts.push({ x, y, at: now, power })
    if (bursts.length > 4) bursts.shift()
    flashAt = now
    flashPower = power
  }

  // ── Where things stand on the canvas, in CSS pixels ──
  /** The painting covers the canvas, except on tall screens, where the anvil's width decides. */
  function anvilRect(zoom) {
    const span = ART.anvil[1] - ART.anvil[0]
    const cover = Math.max((view.w / ART.width) * 1.05, Math.min(view.h / ART.height, (view.w * 1.06) / span))
    const top = view.w < 720 ? clamp(view.h * 0.36 - ART.feet[1] * cover, -60, 0) : clamp(view.h * 0.378 - ART.feet[1] * cover, -80 * cover, 0)
    const [fx, fy] = ART.feet
    const middle = view.w < 720 ? (ART.anvil[0] + ART.anvil[1]) / 2 + 20 : ART.width / 2 + 24
    const x = clamp(view.w / 2 - middle * cover, view.w - ART.width * cover, 0)
    // Zoom about the robot.
    const px = x + fx * cover, py = top + (fy - 60) * cover
    const k = cover * zoom
    return { x: px - fx * k, y: py - (fy - 60) * k, w: ART.width * k, h: ART.height * k, k }
  }
  function hallRect(zoom) {
    const k = Math.max(view.w / HALL.width, view.h / HALL.height) * zoom
    return { x: (view.w - HALL.width * k) / 2, y: (view.h - HALL.height * k) * 0.6, w: HALL.width * k, h: HALL.height * k }
  }
  /** The turntable's place once the job runs: beside the caption, or above it on narrow screens. */
  function bench() {
    if (view.still) return { x: view.w / 2, y: view.h * 0.5, unit: (view.h * 0.74) / HEIGHT }
    if (view.w < 900) return { x: view.w / 2, y: view.h * 0.345, unit: Math.min((view.h * 0.4) / HEIGHT, view.w / 3.9) }
    return { x: view.w * 0.685, y: view.h * 0.475, unit: Math.min((view.h * 0.6) / HEIGHT, (view.w * 0.46) / 3.6) }
  }

  /** Everything the scene shows at scroll `s` and time `t`. */
  function pose(s, t) {
    const toHall = view.still ? 1 : ramp(0.42, 0.92, s)
    const travel = view.still ? 1 : ramp(0.12, 0.92, s)
    const zoom = 1 + 1.5 * travel * travel + (1 - (view.still ? 1 : ramp(0, 2.6, t - (born.at ?? t)))) * 0.05
    const a = anvilRect(zoom)
    const b = hallRect(1.16 - 0.1 * ramp(0.4, 1.2, s) + 0.008 * s)
    const lean = [mouse[0] * 0.013 * 0.16 * a.w, mouse[1] * 0.009 * 0.16 * a.h]

    // On the anvil, then on the bench.
    const heroUnit = (256 / HEIGHT) * a.k
    const hero = { x: a.x + ART.feet[0] * a.k - lean[0], y: a.y + ART.feet[1] * a.k - lean[1] - HEIGHT * 0.5 * heroUnit * Math.cos(PITCH), unit: heroUnit }
    const stand = bench()
    // He jumps down from the anvil rather than sliding off it.
    const place = { x: mix(hero.x, stand.x, travel), y: mix(hero.y, stand.y, travel) - Math.sin(travel * Math.PI) * view.h * 0.05, unit: Math.exp(mix(Math.log(hero.unit), Math.log(stand.unit), travel)) }

    const shaped = s >= SHAPED
    const flat = shaped ? 1 - ramp(SHAPED, SHAPED + 0.2, s) : ramp(0.72, 0.97, s)
    const printed = ramp(0.72, 0.97, s) * (1 - ramp(2.2, 2.7, s))
    const wobble = view.still ? 0.28 : Math.sin(t * 0.8) * 0.26 + mouse[0] * 0.35
    const tilt = mul(rotY(flat * wobble), rotX(flat * (view.still ? 0 : Math.sin(t * 0.6) * 0.05 + mouse[1] * 0.12)))
    const trio = ramp(8.08, 8.55, s)
    return {
      s, a, b, place, hero, toHall, travel, flat, tilt, trio, shaped,
      yaw: mix(AT_WORK + mouse[0] * 0.22, REFERENCE, ramp(0.12, 0.7, s)) + (shaped ? ramp(SHAPED, SHAPED + 0.5, s) * (spin + drag) : 0),
      printed,
      photo: shaped ? 0 : 1,
      card: ramp(0.7, 0.95, s) * (s < 3 ? 1 : 0),
      cut: ramp(1.22, 1.82, s),
      frame: ramp(2.15, 2.65, s),
      frameAlpha: ramp(2.04, 2.2, s) * (1 - ramp(3.0, 3.25, s)),
      heat: shaped ? 1 - ramp(SHAPED + 0.42, 4.7, s) : ramp(3.08, SHAPED, s) * 0.85,
      raw: shaped ? 1 - ramp(4.25, 4.75, s) : 0,
      drop: ramp(4.15, 4.8, s),
      lowLine: mix(3.4, -0.2, ramp(5.12, 5.62, s)),
      denseWire: ramp(4.8, 5.1, s) * 0.5,
      lowWire: 0.95 * (1 - ramp(6.55, 6.95, s)) + 0.42 * ramp(8.2, 8.5, s),
      paint: mix(-0.2, 3.4, ramp(6.12, 6.72, s)),
      normals: mix(-0.2, 3.4, ramp(7.08, 7.42, s)),
      final: mix(-0.2, 3.4, ramp(7.52, 7.92, s)),
      dais: ramp(0.7, 1, s) * (0.4 + 0.6 * ramp(3.2, SHAPED, s)),
    }
  }

  /** The hero's hammer blow: [arm pitch, body lean, hop, squash] at `u` seconds into the cycle. */
  function hammer(u) {
    const raise = ramp(0, 0.5, u) * (1 - ramp(0.55, 0.68, u))
    const fall = ramp(0.55, 0.68, u) * (1 - ramp(0.84, 1.7, u))
    const settle = u > 0.68 && u < 1.4 ? Math.sin((u - 0.68) * 26) * Math.exp(-(u - 0.68) * 9) : 0
    return [-0.5 * raise + (1.98 + settle * 0.12) * fall, -0.1 * raise + 0.3 * fall, 0.05 * raise, 0.045 * fall + settle * 0.03]
  }
  const BLOW = 0.68

  /** A point of the robot, in CSS pixels. */
  function locate(point, p) {
    const c = apply(mul(rotX(PITCH), rotY(p.yaw)), [point[0], point[1] - HEIGHT / 2, point[2]])
    const w = (DISTANCE - c[2]) / DISTANCE
    return [p.place.x + (c[0] * p.place.unit) / w, p.place.y - (c[1] * p.place.unit) / w]
  }

  const placeOf = (x, y, unit) => [(2 * unit) / view.w, (2 * unit) / view.h, (2 * x) / view.w - 1, 1 - (2 * y) / view.h]
  const bind = (unit, t) => {
    gl.activeTexture(gl.TEXTURE0 + unit)
    gl.bindTexture(gl.TEXTURE_2D, t)
  }
  const screen = (prog, to, values) => {
    gl.bindFramebuffer(gl.FRAMEBUFFER, to ? to.f : null)
    gl.viewport(0, 0, to ? to.w : canvas.width, to ? to.h : canvas.height)
    use(prog, values)
    gl.drawArrays(gl.TRIANGLES, 0, 3)
  }

  function render(s, t) {
    if (!size || size.w !== canvas.width || size.h !== canvas.height) allocate(canvas.width, canvas.height)
    const dt = Math.min(0.05, Math.max(0, t - last))
    last = t
    if (born.at === null) born.at = t
    for (let i = 0; i < 2; i++) mouse[i] += (pointer[i] - mouse[i]) * (1 - Math.exp(-dt * 4))
    // The finished shape turns by itself; back at the picture it unwinds the short way round.
    if (s > SHAPED + 0.1) spin += dt * 0.42
    else {
      spin = spin - Math.round(spin / (2 * Math.PI)) * 2 * Math.PI
      spin *= Math.exp(-dt * 5)
      drag *= Math.exp(-dt * 5)
    }

    const p = pose(s, t)
    const px = view.dpr

    // The smith works while the hero is on screen.
    let arm = [0, 0, 0, 0]
    const working = view.still ? 0 : 1 - ramp(0.1, 0.45, s)
    if (working > 0) {
      const u = t - born.at - swing.at
      if (u > 3.6) swing = { at: t - born.at, struck: false }
      if (u >= 0) {
        arm = hammer(u).map((v) => v * working)
        if (u >= BLOW && !swing.struck) {
          swing.struck = true
          if (working > 0.6) strike(...locate([1.02, 0.2, 0.86], p), t, 0.62)
        }
      }
    }
    if ((before < SHAPED) !== (s < SHAPED) && Math.abs(before - s) < 1.5 && !view.still) strike(p.place.x, p.place.y, t, 1.25)
    before = s

    const flash = flashPower * Math.exp(-(t - flashAt) * 5.5)
    if (flash > 0.01) {
      const k = flash * flash * (p.toHall > 0.5 ? 9 : 2.5)
      p.place.x += Math.sin(t * 71) * k
      p.place.y += Math.cos(t * 83) * k
    }
    const turn = mul(rotX(PITCH), rotY(p.yaw))
    const pop = p.shaped && p.flat > 0 ? 0.08 * Math.sin(p.flat * Math.PI) : 0
    const narrow = view.w < 900 || view.still
    const main = {
      x: mix(p.place.x, narrow ? view.w * 0.19 : view.w * 0.525, p.trio),
      unit: p.place.unit * mix(1, narrow ? 0.5 : 0.57, p.trio) * (1 + pop) * mix(1, 0.82, p.printed),
      y: p.place.y,
    }
    main.x -= p.printed * p.place.unit * 0.24
    main.y += p.printed * p.place.unit * 0.1
    // LODs stand on the same ground line.
    main.y += (p.place.unit - main.unit) * (view.w < 900 && !view.still ? 0.8 : 1.45) * p.trio

    const common = {
      u_turn: turn, u_tilt: p.tilt, u_light: LIGHT, u_time: t, u_flat: p.flat, u_raw: p.raw, u_drop: p.drop,
      u_shadow: 4, u_arm: arm,
      u_blink: view.still ? 1 : 1 - 0.94 * Math.exp(-(((t % 4.3) - 2.6) ** 2) * 900) * (1 - p.printed),
    }

    // 1. Shadows, from the unflattened robot.
    gl.bindFramebuffer(gl.FRAMEBUFFER, shadowBuffer)
    gl.viewport(0, 0, SHADOW, SHADOW)
    gl.enable(gl.DEPTH_TEST)
    gl.disable(gl.BLEND)
    gl.clear(gl.DEPTH_BUFFER_BIT)
    use(P.shadow, { ...common, u_shadowPass: 1, u_place: [1, 1, 0, 0] })
    const caster = p.lowLine > 3 ? dense : low
    gl.bindVertexArray(caster.vao)
    gl.drawArrays(gl.TRIANGLES, 0, caster.count)

    // 2. The painting.
    const flashOrigin = p.toHall > 0.5 ? [p.place.x, p.place.y] : locate([1.02, 0.2, 0.86], p)
    gl.bindFramebuffer(gl.FRAMEBUFFER, size.buffer)
    gl.viewport(0, 0, size.w, size.h)
    gl.clearColor(0.055, 0.067, 0.086, 1)
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT)
    gl.disable(gl.DEPTH_TEST)
    gl.bindVertexArray(nothing)
    ;[anvil, anvilMap, hall, hallMap, shadowMap].forEach((tex, i) => bind(i, tex))
    const scaled = (r) => [r.x * px, r.y * px, r.w * px, r.h * px]
    use(P.painting, {
      u_res: [size.w, size.h], u_time: t, u_hall: p.toHall, u_flash: flash, u_px: px, u_kindle: view.still ? 1 : ramp(0, 1.5, t - born.at),
      u_mouse: mouse, u_strike: flashOrigin.map((v) => v * px), u_rectA: scaled(p.a), u_rectB: scaled(p.b), u_a: 0, u_aMap: 1, u_b: 2, u_bMap: 3,
    })
    gl.drawArrays(gl.TRIANGLES, 0, 3)

    // 3. What the robot stands on and in front of.
    gl.enable(gl.BLEND)
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA)
    const floor = rotX(PITCH + 0.03)
    if (p.dais > 0) {
      use(P.dais, {
        u_place: placeOf(p.place.x, mix(p.place.y, p.place.y + p.place.unit * 0.02, p.trio), p.place.unit * mix(1, narrow ? 1.02 : 1.28, p.trio)), u_tilt: floor, u_size: [2, 2, 0], u_light: LIGHT, u_shadow: 4,
        u_alpha: p.dais * (1 - p.trio), u_heat: p.heat * (p.shaped ? 1 : 0.4), u_stage: s - 0.75, u_time: t, u_flash: flash,
      })
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
    }
    const lods = [0, 1, 2].map((i) => ({ x: main.x + view.w * (narrow ? 0.3 : 0.152) * i * p.trio, y: main.y, unit: main.unit * (i ? 0.6 + 0.4 * p.trio : 1) }))
    if (p.trio > 0)
      for (const at of lods) {
        use(P.dais, { u_place: placeOf(at.x, at.y + at.unit * 0.55, at.unit * 0.62), u_tilt: mul(floor, [1, 0, 0, 0, 1.25, 0, 0, 0, 1]), u_size: [2, 2, 0], u_light: LIGHT, u_shadow: 4, u_alpha: p.trio, u_heat: 0, u_stage: 9, u_time: t, u_flash: 0 })
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
      }
    if (p.travel < 0.8) {
      use(P.blob, { u_place: placeOf(p.place.x, p.place.y, p.place.unit), u_tilt: floor, u_size: [1.9, 1.9, 0], u_light: LIGHT, u_alpha: 0.8 * (1 - p.travel / 0.8) })
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
    }
    if ((p.card > 0 && p.cut < 1) || p.frameAlpha > 0) {
      use(P.card, {
        u_place: placeOf(p.place.x, p.place.y, p.place.unit), u_tilt: p.tilt, u_size: [2.3, 2.3, 1], u_light: LIGHT, u_cut: p.cut, u_alpha: p.card * (p.cut < 1 ? 1 : 0),
        u_frame: p.frame, u_frameAlpha: p.frameAlpha, u_time: t, u_heat: 0, u_foot: [-0.24, -1.33],
      })
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4)
    }

    // 4. The robot, as whichever meshes this moment of the job has.
    gl.disable(gl.BLEND)
    gl.enable(gl.DEPTH_TEST)
    const look = {
      ...common, u_shadowPass: 0, u_heat: p.heat, u_photo: p.photo, u_env: 1 - p.toHall, u_flash: flash, u_lit: 1, u_seam: view.still ? 0 : 1,
      u_paint: p.paint, u_normals: p.normals, u_final: p.final,
    }
    const draw = (mesh, at, extra) => {
      use(P.robot, { ...look, u_place: placeOf(at.x, at.y, at.unit), ...extra })
      gl.bindVertexArray(mesh.vao)
      gl.drawArrays(gl.TRIANGLES, 0, mesh.count)
    }
    const ember = [1, 0.62, 0.24]
    if (p.lowLine > -0.1) draw(dense, main, { u_clip: [-1, p.lowLine >= 3.4 ? 9 : p.lowLine], u_wire: p.denseWire, u_wireColor: [0.98, 0.78, 0.5] })
    if (p.lowLine < 3.4) draw(low, main, { u_clip: [p.lowLine, 9], u_wire: p.lowWire, u_wireColor: ember })
    if (p.shaped && p.drop < 1) draw(debris, main, { u_clip: [-9, 9], u_wire: p.denseWire * 0.6, u_wireColor: ember, u_seam: 0 })
    if (p.trio > 0) {
      draw(half, lods[1], { u_clip: [-1, 9], u_wire: p.lowWire, u_wireColor: ember })
      draw(quarter, lods[2], { u_clip: [-1, 9], u_wire: p.lowWire, u_wireColor: ember })
    }
    if (p.travel < 0.3) {
      const heat = 0.78 + 0.22 * Math.exp(-(t - flashAt) * 2.2)
      draw(billet, main, { u_clip: [-9, 0.2 * (1 - p.travel / 0.3)], u_wire: 0, u_heat: heat, u_photo: 1, u_arm: [0, 0, 0, 0], u_seam: 0 })
    }

    // 5. Embers and sparks.
    gl.disable(gl.DEPTH_TEST)
    gl.enable(gl.BLEND)
    gl.blendFunc(gl.ONE, gl.ONE)
    gl.bindVertexArray(nothing)
    if (!view.still) {
      const air = { u_res: [size.w, size.h], u_time: t, u_px: px, u_mouse: mouse, u_scroll: s }
      use(P.spark, { ...air, u_amount: mix(1, 0.6, p.toHall), u_burst: [0, 0, 0, 0] })
      gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, view.w < 720 ? 50 : 110)
      for (const b of bursts) {
        const age = t - b.at
        if (age > 1.4) continue
        use(P.spark, { ...air, u_burst: [b.x * px, b.y * px, age, b.power] })
        gl.drawArraysInstanced(gl.TRIANGLE_STRIP, 0, 4, SPARKS)
      }
    }
    gl.disable(gl.BLEND)

    // 6. Resolve, bloom, finish.
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, size.buffer)
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, size.scene.f)
    gl.blitFramebuffer(0, 0, size.w, size.h, 0, 0, size.w, size.h, gl.COLOR_BUFFER_BIT, gl.NEAREST)
    const [n0, n1] = size.near, [f0, f1] = size.far
    bind(0, size.scene.t)
    screen(P.bright, n0, { u_src: 0, u_texel: [1 / size.w, 1 / size.h] })
    const blur = (from, to, x, y) => {
      bind(0, from.t)
      screen(P.blur, to, { u_src: 0, u_texel: [x / from.w, y / from.h] })
    }
    blur(n0, n1, 1, 0)
    blur(n1, n0, 0, 1)
    blur(n0, f0, 2, 0)
    blur(f0, f1, 0, 1)
    blur(f1, f0, 1.6, 0)
    blur(f0, f1, 0, 1.6)
    bind(0, size.scene.t)
    bind(1, n0.t)
    bind(2, f1.t)
    screen(P.final, null, { u_src: 0, u_near: 1, u_far: 2, u_res: [size.w, size.h], u_time: view.still ? 0 : t, u_bloom: mix(0.4, 0.85, p.toHall) })
    return { ...p, main, lods, flash }
  }

  return {
    render,
    /** Sizes the canvas for `w`×`h` CSS pixels at `dpr`. */
    resize(w, h, dpr, still = false) {
      Object.assign(view, { w, h, dpr, still })
      const [cw, ch] = [Math.max(1, Math.round(w * dpr)), Math.max(1, Math.round(h * dpr))]
      if (canvas.width !== cw || canvas.height !== ch) Object.assign(canvas, { width: cw, height: ch })
    },
    /** `x`, `y` from -1 to 1 across the canvas. */
    point(x, y) {
      pointer[0] = x
      pointer[1] = y
    },
    turn(by) {
      drag += by
    },
    /** The visitor hits the anvil: the smith swings at once. */
    strike() {
      const u = last - (born.at ?? 0) - swing.at
      if (u > 0.3 && u < 0.95) return
      swing = { at: last - (born.at ?? 0) - 0.3, struck: false }
    },
    triangles: { dense: dense.count / 3, low: low.count / 3, half: half.count / 3, quarter: quarter.count / 3 },
  }
}
