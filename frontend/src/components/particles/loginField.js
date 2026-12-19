// The three local TESTHUB studies share one renderer. No form or account data enters it.
const TAU = 2 * Math.PI
const seeds = { converge: 20261215, flow: 20261216, wave: 20261217 }

function randomStream(seed) {
  return () => {
    seed = seed * 16807 % 2147483647
    return (seed - 1) / 2147483646
  }
}

function dot(ctx, x, y, radius, opacity, gold = false) {
  ctx.fillStyle = gold ? '#ffdaa1' : '#b6dcff'
  ctx.globalAlpha = opacity
  ctx.beginPath()
  ctx.arc(x, y, radius, 0, TAU)
  ctx.fill()
}

function convergence({ width, height, compact, random, ctx, pointer }) {
  const cx = width * (compact ? .765 : .32)
  const cy = compact ? Math.min(155, height * .19) : height * .36
  const r = compact ? Math.min(113, width * .21) : Math.min(width * .197, height * .295, 350)
  const targets = []
  function track(n, path) {
    for (let i = 0; i < n; i++) {
      const [x, y] = path(i / n * TAU)
      targets.push({
        x: cx + x * r, y: cy + y * r, fx: random() * width, fy: random() * height,
        a: random() * TAU, radius: .54 + random() * 1.05, gold: random() < .06, start: !i,
      })
    }
  }
  // The original converge study uses two elliptical orbits and two crossing paths.
  track(156, a => [Math.cos(a), Math.sin(a) * .62])
  track(85, a => [Math.cos(a) * .46, Math.sin(a) * .3])
  track(72, a => [(a / Math.PI - 1) * 1.3, (a / Math.PI - 1) * .43])
  track(56, a => [(a / Math.PI - 1) * .78, (1 - a / Math.PI) * .6])
  track(24, a => [Math.cos(a) * random() * .08, Math.sin(a) * random() * .06])
  const core = ctx.createRadialGradient(cx, cy, 0, cx, cy, r)
  core.addColorStop(0, '#96d7ff61')
  core.addColorStop(.36, '#5aa5f018')
  core.addColorStop(1, '#3c82dc00')
  return (t, dt, still) => {
    const k = still ? 1 : .5 + .5 * Math.cos((t - 176) * .009)
    const e = k * k * (3 - 2 * k)
    ctx.globalAlpha = .42 + e * .58
    ctx.fillStyle = core
    ctx.fillRect(cx - r, cy - r, r * 2, r * 2)
    ctx.beginPath()
    for (const p of targets) {
      const drift = Math.sin(p.a + t * .018) * 2
      let x = p.fx + (p.x - p.fx) * e + drift + (1 - e) * Math.cos(t * .008 + p.a) * 50
      let y = p.fy + (p.y - p.fy) * e + Math.cos(t * .02 + p.a) * 1.7
      const dx = x - pointer.x, dy = y - pointer.y
      const d = Math.hypot(dx, dy)
      if (d < 118 && d > 0) {
        const force = (1 - d / 118) ** 2 * 28
        x += dx * force / d
        y += dy * force / d
      }
      p.px = x
      p.py = y
      if (p.start) ctx.moveTo(x, y)
      else ctx.lineTo(x, y)
    }
    ctx.strokeStyle = '#69baff'
    ctx.globalAlpha = Math.max(0, e - .25) * .2
    ctx.lineWidth = .8
    ctx.stroke()
    for (const p of targets) dot(ctx, p.px, p.py, p.radius + e * .38, .67 + .26 * Math.sin(t * .025 + p.a), p.gold)
  }
}

function flow({ width, height, ctx, compact, pointer, random }) {
  const reset = () => ({
    x: random() * width, y: random() * height, speed: (1.2 + 2.2 * random()) * (compact ? .8 : 1),
    life: 0, age: 170 + random() * 260, gold: random() < .07,
  })
  const points = Array.from({ length: compact ? 158 : 390 }, () => ({ ...reset(), life: random() * 160 }))
  let fresh = true
  return (t, dt) => {
    // Pre-roll the trails once so paused and reduced-motion views have a complete frame.
    const count = fresh ? 32 : 1
    fresh = false
    for (let step = 0; step < count; step++) {
      ctx.globalAlpha = count > 1 ? .06 : .11
      ctx.fillStyle = '#060f1e'
      ctx.fillRect(0, 0, width, height)
      ctx.lineWidth = 1
      for (const p of points) {
        const { x, y } = p
        let a = Math.sin(x * .0024 + t * .0045) * 1.5 + Math.cos(y * .0028 - t * .0032) * 1.3 + Math.sin((x + y) * .0013 + t * .002)
        const dx = x - pointer.x, dy = y - pointer.y
        const d = Math.hypot(dx, dy)
        if (d < 230) a += (.55 * Math.atan2(dy, dx) + 1.05) * (1 - d / 230)
        p.x += Math.cos(a) * p.speed * dt
        p.y += Math.sin(a) * p.speed * dt
        p.life += dt
        if (p.x < -20 || p.x > width + 20 || p.y < -20 || p.y > height + 20 || p.life > p.age) {
          Object.assign(p, reset())
          continue
        }
        ctx.globalAlpha = .38 + .36 * Math.sin(p.life / p.age * Math.PI)
        ctx.strokeStyle = p.gold ? '#ffce90' : '#82c7ff'
        ctx.beginPath()
        ctx.moveTo(x, y)
        ctx.lineTo(p.x, p.y)
        ctx.stroke()
        if (random() < .045) dot(ctx, p.x, p.y, 1, .8)
      }
    }
  }
}

function wave({ width, height, compact, ctx, pointer }) {
  const cols = compact ? 19 : 40, rows = compact ? 14 : 23
  const points = Array.from({ length: cols * rows }, (_, i) => ({
    u: i % cols / (cols - 1), v: Math.floor(i / cols) / (rows - 1),
  }))
  return t => {
    for (const p of points) {
      const d = 1 / (1.25 - p.v * .92)
      const phase = pointer.x < 0 ? 0 : pointer.x / width * 2
      p.x = width * (.5 + (p.u - .5) * .93 * d)
      p.y = height * ((compact ? .16 : .32) + p.v * p.v * .64)
        + Math.sin(t * .018 + p.u * 7 + p.v * 5 + phase) * (24 + p.v * 12) * d
    }
    ctx.strokeStyle = '#83bfff'
    ctx.lineWidth = .8
    points.forEach((p, i) => {
      ctx.beginPath()
      if (p.u < 1) {
        ctx.moveTo(p.x, p.y)
        ctx.lineTo(points[i + 1].x, points[i + 1].y)
      }
      if (p.v < 1) {
        ctx.moveTo(p.x, p.y)
        ctx.lineTo(points[i + cols].x, points[i + cols].y)
      }
      ctx.globalAlpha = .15 + p.v * .2
      ctx.stroke()
      dot(ctx, p.x, p.y, .9 + p.v, .5 + p.v * .45, i % 23 === 0)
    })
  }
}

export function mountField(canvas) {
  const ctx = canvas.getContext('2d')
  if (!ctx) return null
  const pointer = { x: -999, y: -999 }
  let mode, active, draw, frame, then, width, height, time
  function paint(dt, still) {
    if (mode !== 'flow') ctx.clearRect(0, 0, width, height)
    draw(time, dt, still)
  }
  function animate(now) {
    const elapsed = now - then
    if (elapsed >= 1000 / 32) {
      then = now
      const dt = Math.min(3, elapsed / 16.67)
      time += dt
      paint(dt, false)
    }
    frame = requestAnimationFrame(animate)
  }
  function resize() {
    width = canvas.clientWidth
    height = canvas.clientHeight
    const ratio = Math.min(1.6, window.devicePixelRatio || 1)
    canvas.width = Math.round(width * ratio)
    canvas.height = Math.round(height * ratio)
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
    const factory = { converge: convergence, flow, wave }[mode]
    draw = factory({ width, height, compact: width <= 800, random: randomStream(seeds[mode]), ctx, pointer })
    paint(1, !active)
  }
  function set(next, play) {
    cancelAnimationFrame(frame)
    active = play
    if (mode !== next) {
      mode = next
      time = 0
      resize()
    }
    if (active && !document.hidden) {
      then = performance.now()
      frame = requestAnimationFrame(animate)
    }
  }
  function move(event) {
    if (!active) return
    const box = canvas.getBoundingClientRect()
    pointer.x = event.clientX - box.left
    pointer.y = event.clientY - box.top
  }
  function leave() { pointer.x = pointer.y = -999 }
  function visible() { set(mode, active) }
  const observer = new ResizeObserver(resize)
  observer.observe(canvas)
  window.addEventListener('pointermove', move, { passive: true })
  window.addEventListener('pointerout', leave)
  document.addEventListener('visibilitychange', visible)
  return {
    set,
    destroy() {
      cancelAnimationFrame(frame)
      observer.disconnect()
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerout', leave)
      document.removeEventListener('visibilitychange', visible)
    },
  }
}
