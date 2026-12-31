// Ties the page to the scroll scene (stage.js), and runs the smaller things below it.
import { createStage, loadArt } from './stage.js'

const root = document.documentElement
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches
const $ = (sel, el = document) => el.querySelector(sel)
const $$ = (sel, el = document) => Array.from(el.querySelectorAll(sel))
const clamp = (v, a = 0, b = 1) => (v < a ? a : v > b ? b : v)

// ── The forge ──
const UNIT = 0.85 // of a screen, per stage; keep in step with .live .forge in site.css
// Seconds into the measured hero-character run at which each stage ends (README, "The app").
const ENDS = [0, 1.32, 1.41, 27.97, 30.55, 32.0, 67.68, 76.53, 78.6]

async function forge() {
  const canvas = $('#stage')
  const stage = createStage(canvas, await loadArt('art/'))
  if (!stage) throw new Error('WebGL2 is not available')
  if (reduced) return stills(stage, canvas)

  const section = $('.forge'), scene = $('.scene'), hero = $('.hero'), job = $('.job')
  const anvil = $('.anvil'), clock = $('#clock'), sizeTag = $('#size'), lods = $('#lods')
  const cards = $$('.stages li'), bars = $$('.track a'), lodTags = $$('li', lods)
  let w = 0, h = 0, detail = 1, s = 0, current = -1, frame = 0, then = 0, shown = ''
  const pace = { sum: 0, frames: 0, before: 0, settled: false }

  const target = () => clamp(-section.getBoundingClientRect().top / (h * UNIT), 0, 9.15)
  function measure() {
    w = scene.clientWidth
    h = scene.clientHeight
    // Enough pixels to be sharp, never more than the GPU can turn over in a frame.
    const dpr = Math.min(devicePixelRatio || 1, 2, Math.sqrt(3.2e6 / (w * h))) * detail
    stage.resize(w, h, Math.max(dpr, 0.5))
  }

  /** A GPU that cannot keep up gets fewer pixels rather than fewer frames. */
  function keepUp(dt) {
    if (pace.settled || dt >= 0.1) return
    pace.sum += dt
    if (++pace.frames < 45) return
    const mean = pace.sum / pace.frames
    pace.sum = pace.frames = 0
    if (pace.before && mean > pace.before * 0.88) {
      // Fewer pixels did not help, so the frame rate is capped elsewhere: give them back.
      detail /= 0.75
      pace.settled = true
    } else if (mean > 0.024 && detail > 0.45) {
      pace.before = mean
      detail *= 0.75
    } else {
      pace.before = 0
      return
    }
    measure()
  }

  function overlay(p) {
    const away = clamp(s / 0.42)
    scene.style.setProperty('--away', away.toFixed(3))
    hero.classList.toggle('gone', away >= 1)
    anvil.classList.toggle('gone', away > 0.3)
    if (away < 0.3) {
      const { x, y, k } = p.a
      anvil.style.transform = `translate(${x + 388 * k}px, ${y + 60 * k}px)`
      anvil.style.width = `${655 * k}px`
      anvil.style.height = `${520 * k}px`
    }
    const now = s < 0.8 ? 0 : clamp(Math.floor(s + 0.06), 1, 8)
    if (now !== current) {
      current = now
      job.classList.toggle('on', now > 0)
      cards.forEach((el, i) => {
        el.classList.toggle('on', i + 1 === now)
        el.classList.toggle('past', i + 1 < now)
      })
      bars.forEach((el, i) => {
        el.classList.toggle('now', i + 1 === now)
        el.classList.toggle('done', i + 1 < now)
        if (i + 1 === now) el.setAttribute('aria-current', 'step')
        else el.removeAttribute('aria-current')
      })
    }
    const within = clamp((s - now) / 0.85)
    bars.forEach((el, i) => el.style.setProperty('--p', i + 1 < now ? 1 : i + 1 === now ? within.toFixed(3) : 0))
    const seconds = now ? (ENDS[now - 1] + (ENDS[now] - ENDS[now - 1]) * within).toFixed(1) : '0.0'
    if (seconds !== shown) clock.textContent = shown = seconds
    sizeTag.style.setProperty('--o', p.frame * p.frameAlpha)
    if (p.frameAlpha > 0) sizeTag.style.transform = `translate(${p.place.x}px, ${p.place.y + p.place.unit * 1.66 + 16}px) translateX(-50%)`
    lods.style.setProperty('--o', clamp(p.trio * 3 - 2))
    if (p.trio > 0) p.lods.forEach((at, i) => (lodTags[i].style.transform = `translate(${at.x}px, ${at.y + at.unit * 2.15}px)`))
  }

  function tick(ms) {
    frame = requestAnimationFrame(tick)
    const dt = Math.min(0.1, (ms - then) / 1000)
    then = ms
    const goal = target()
    // Ease toward the scroll position, so a wheel's steps do not show; a jump just cuts.
    s = Math.abs(goal - s) > 2.5 ? goal : s + (goal - s) * (1 - Math.exp(-dt * 10))
    keepUp(dt)
    overlay(stage.render(s, ms / 1000))
  }

  measure()
  s = target()
  // Resizing clears the canvas after this frame's tick, so it is drawn again before anyone sees it.
  new ResizeObserver(() => {
    measure()
    overlay(stage.render(s, performance.now() / 1000))
  }).observe(scene)
  new IntersectionObserver(([e]) => {
    cancelAnimationFrame(frame)
    if (e.isIntersecting) {
      then = performance.now()
      frame = requestAnimationFrame(tick)
    }
  }).observe(scene)
  requestAnimationFrame(() => root.classList.add('lit'))

  // The mouse leans the scene; dragging turns the robot once it has a shape to turn.
  addEventListener('pointermove', (e) => e.pointerType === 'mouse' && stage.point((e.clientX / w) * 2 - 1, (e.clientY / h) * 2 - 1), { passive: true })
  let from = null
  scene.addEventListener('pointerdown', (e) => {
    if (e.pointerType === 'mouse' && s > 3.4 && !e.target.closest('a, button')) from = e.clientX
  })
  addEventListener('pointermove', (e) => {
    if (from === null) return
    stage.turn((e.clientX - from) * 0.009)
    from = e.clientX
  })
  addEventListener('pointerup', () => (from = null))
  anvil.addEventListener('click', () => stage.strike())

  // Each stage has a place on the page: where its work is well under way.
  const go = (id, behavior) => {
    const n = cards.findIndex((el) => `#${el.id}` === id) + 1
    if (!n) return false
    scrollTo({ top: section.offsetTop + (n + (n === 1 ? 0.06 : 0.5)) * UNIT * h, behavior })
    return true
  }
  document.addEventListener('click', (e) => {
    const link = e.target.closest?.('a[href^="#stage-"]')
    if (link && go(link.hash, 'smooth')) {
      e.preventDefault()
      history.replaceState(null, '', link.hash)
    }
  })
  if (location.hash) go(location.hash, 'instant')
  addEventListener('hashchange', () => go(location.hash, 'instant'))
}

/** Reduced motion: one still of each stage, drawn by the same scene, above its text. */
function stills(stage, canvas) {
  stage.resize(560, 400, 2, true)
  $$('.stages li').forEach((li, i) => {
    stage.render([1.1, 2.75, 3.75, 4.5, 5.9, 6.45, 7.62, 8.9][i], 10 + i)
    const still = Object.assign(document.createElement('canvas'), { width: canvas.width, height: canvas.height, className: 'still' })
    still.getContext('2d').drawImage(canvas, 0, 0)
    li.prepend(still)
  })
}

forge().catch((error) => {
  // The page reads the same without the scene: the painting, then the stages as a list.
  console.warn('Forja: the animated scene is off.', error)
  root.classList.remove('live')
  root.classList.add('plain')
})

// ── Top bar ──
{
  const bar = $('.top')
  const update = () => bar.classList.toggle('solid', scrollY > innerHeight * 0.3)
  addEventListener('scroll', update, { passive: true })
  update()
}

// ── Turntables: 48 frames of the real model, eight to a row ──
for (const el of $$('.turntable')) {
  const { sheet, w, h } = el.dataset
  const canvas = $('canvas', el), ctx = canvas.getContext('2d')
  const img = new Image()
  let at = 0, speed = reduced ? 0 : 6, held = null, raf = 0, then = 0, drawn = -1
  const draw = () => {
    const k = ((Math.round(at) % 48) + 48) % 48
    if (k === drawn || !img.naturalWidth) return
    drawn = k
    ctx.clearRect(0, 0, w, h)
    ctx.drawImage(img, (k % 8) * w, (k >> 3) * h, w, h, 0, 0, w, h)
    el.setAttribute('aria-valuenow', Math.round(k * 7.5))
  }
  const spin = (now) => {
    raf = requestAnimationFrame(spin)
    const dt = Math.min(0.05, (now - then) / 1000)
    then = now
    if (held === null) {
      at += speed * dt
      // A thrown turntable settles back to its slow turn.
      speed += ((reduced ? 0 : Math.sign(speed || 1) * 6) - speed) * (1 - Math.exp(-dt * 1.6))
    }
    draw()
  }
  img.onload = draw
  new IntersectionObserver(([e]) => {
    cancelAnimationFrame(raf)
    if (!e.isIntersecting) return
    if (!img.src) img.src = sheet
    then = performance.now()
    raf = requestAnimationFrame(spin)
  }, { rootMargin: '300px' }).observe(el)
  el.addEventListener('pointerdown', (e) => {
    held = { x: e.clientX, t: e.timeStamp }
    speed = 0
    el.setPointerCapture(e.pointerId)
  })
  el.addEventListener('pointermove', (e) => {
    if (!held) return
    const by = (e.clientX - held.x) * (48 / 460)
    at += by
    speed = clamp(by / Math.max(0.008, (e.timeStamp - held.t) / 1000), -90, 90)
    held = { x: e.clientX, t: e.timeStamp }
  })
  for (const type of ['pointerup', 'pointercancel']) el.addEventListener(type, () => (held = null))
  el.addEventListener('keydown', (e) => {
    const by = { ArrowRight: 2, ArrowUp: 2, ArrowLeft: -2, ArrowDown: -2 }[e.key]
    if (!by) return
    e.preventDefault()
    at = Math.round(at) + by
    speed = 0
    draw()
  })
}

// ── The app's window swings to face the reader ──
if (!reduced) {
  const win = $('.window')
  const update = () => {
    const r = win.getBoundingClientRect()
    if (r.bottom < 0 || r.top > innerHeight) return
    win.style.setProperty('--tilt', clamp((r.top + r.height * 0.5 - innerHeight * 0.5) / (innerHeight * 0.6)).toFixed(3))
  }
  addEventListener('scroll', update, { passive: true })
  update()
}

// ── The smith's tips, as he gives them in the app ──
{
  const tips = [
    'Give me one clear subject against a plain background. Even a dwarf has trouble forging a crowd!',
    'Leave a little space around your subject. I can’t forge the tip of a horn if it’s outside the frame.',
    'Drop a whole folder on the anvil and I’ll forge a separate asset from each image.',
    'Try Draft to check the silhouette before you spend time on textures.',
    'Got a favorite piece? Open it in the Library to inspect the mesh and export it.',
  ]
  let i = 0
  $('#next-tip').addEventListener('click', () => {
    const tip = $('#tip')
    tip.textContent = tips[(i = (i + 1) % tips.length)]
    if (!reduced) tip.animate([{ opacity: 0, transform: 'translateY(4px)' }, { opacity: 1, transform: 'none' }], { duration: 260, easing: 'cubic-bezier(.2,.7,.2,1)' })
  })
}

// ── Channels from the clients, through the core, to the engines ──
{
  const net = $('#network'), svg = $('.wires', net)
  const core = $('[data-core]', net), from = $$('[data-from]', net), to = $$('[data-to]', net)
  const NS = 'http://www.w3.org/2000/svg'
  const make = (tag, attrs, parent) => {
    const el = document.createElementNS(NS, tag)
    for (const k in attrs) el.setAttribute(k, attrs[k])
    return parent.appendChild(el)
  }
  const wires = [...from, ...to].map((el, i) => {
    const id = `wire-${i}`
    const bed = make('path', { class: 'bed' }, svg)
    const vein = make('path', { class: 'vein', id }, svg)
    return { el, bed, vein, id, out: i >= from.length }
  })
  if (!reduced)
    wires.forEach(({ id, out }, i) => {
      const packet = (cls, begin, back) => {
        const g = make('path', { class: cls, d: 'M0-6 6 0 0 6-6 0z' }, svg)
        const dur = 2.4 + i * 0.35
        const move = make('animateMotion', { dur: `${dur}s`, begin: `${begin}s`, repeatCount: 'indefinite', calcMode: 'linear', ...(back ? { keyPoints: '1;0', keyTimes: '0;1' } : {}) }, g)
        make('mpath', { href: `#${id}` }, move)
      }
      packet('hot', -i * 0.7)
      if (out) packet('cold', -i * 0.7 - 1.3, true)
    })
  const lay = () => {
    const o = net.getBoundingClientRect()
    const box = (el) => {
      const r = el.getBoundingClientRect()
      return { l: r.left - o.left, r: r.right - o.left, t: r.top - o.top, b: r.bottom - o.top, x: (r.left + r.right) / 2 - o.left, y: (r.top + r.bottom) / 2 - o.top }
    }
    const c = box(core)
    const stacked = box(to[0]).t > c.b
    for (const { el, bed, vein, out } of wires) {
      const b = box(el)
      let d
      if (!stacked) {
        const [x0, y0, x1, y1] = out ? [c.r, c.y, b.l, b.y] : [b.r, b.y, c.l, c.y]
        const bend = Math.min(Math.abs(y1 - y0), Math.abs(x1 - x0) * 0.5)
        const m = (x0 + x1) / 2
        d = `M${x0} ${y0}H${m - bend / 2}L${m + bend / 2} ${y1}H${x1}`
      } else if (out) d = `M${c.x} ${c.b}V${c.b + 12}L${c.x - 10} ${c.b + 20}H18L8 ${c.b + 30}V${b.y - 10}L18 ${b.y}H${b.l}`
      else d = `M${b.x} ${b.b}V${c.t - 16}L${c.x + (b.x < c.x ? -40 : 40)} ${c.t - 16}V${c.t}`
      bed.setAttribute('d', d)
      vein.setAttribute('d', d)
    }
  }
  new ResizeObserver(lay).observe(net)
}

// ── The terminal types its command, then the stages report in, at the pace of the real run ──
if (!reduced) {
  const term = $('#term')
  const command = $('.t', term), outputs = $$('.o', term), caret = $('.caret', term), prompt = $$('.p', term)[1]
  const text = command.textContent
  const lines = outputs.map((el) => el.textContent.split('\n').map((line, i) => {
    if (i === 0) el.textContent = ''
    const span = document.createElement('span')
    span.textContent = (i ? '\n' : '') + line
    span.style.visibility = 'hidden'
    el.append(span)
    return span
  })).flat()
  prompt.style.visibility = 'hidden'
  const home = caret.parentNode
  const rest = document.createElement('span')
  rest.style.visibility = 'hidden'
  rest.textContent = text
  command.textContent = ''
  const typed = document.createTextNode('')
  command.append(typed, caret, rest)
  const wait = (ms) => new Promise((done) => setTimeout(done, ms))
  const seen = new IntersectionObserver(async ([e]) => {
    if (!e.isIntersecting) return
    seen.disconnect()
    await wait(400)
    for (const letter of text) {
      typed.data += letter
      rest.textContent = rest.textContent.slice(1)
      await wait(14 + Math.random() * 30)
    }
    await wait(300)
    for (const line of lines) {
      const took = Number(/in ([\d.]+)s$/.exec(line.textContent)?.[1] ?? 0)
      await wait(line.textContent.startsWith('✓') ? 260 : 60 + took * 42)
      line.style.visibility = ''
    }
    prompt.style.visibility = ''
    home.append(caret)
  }, { threshold: 0.4 })
  seen.observe(term)
}

// ── Copy the build commands ──
$('#copy').addEventListener('click', async (e) => {
  const button = e.currentTarget
  try {
    await navigator.clipboard.writeText($('#commands').textContent.replace(/^\$ /gm, ''))
    button.textContent = 'Copied'
  } catch {
    getSelection().selectAllChildren($('#commands'))
    button.textContent = 'Press Ctrl+C'
  }
  setTimeout(() => (button.textContent = 'Copy'), 1800)
})

// ── Content rises in as it is reached; neighbours follow one another ──
if (!reduced) {
  const watch = new IntersectionObserver((entries) => {
    for (const e of entries) {
      if (!e.isIntersecting) continue
      e.target.classList.add('in')
      watch.unobserve(e.target)
    }
  }, { rootMargin: '0px 0px -7% 0px' })
  for (const el of $$('.rise')) {
    const peers = Array.from(el.parentElement.children).filter((x) => x.classList.contains('rise'))
    el.style.setProperty('--i', Math.min(peers.indexOf(el), 6))
    watch.observe(el)
  }
}
