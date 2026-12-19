<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({
  focus: { type: Number, default: -1 },
  compact: Boolean,
})
const canvas = ref(null)
const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)')
const dark = window.matchMedia?.('(prefers-color-scheme: dark)')
let observer, theme, context, frame, width, height
const poses = [
  [-.32, -.26, 0],
  [.62, .28, .41],
  [-.66, .35, -.56],
  [.24, -.62, -.31],
  [-.24, .26, .86],
  [.28, -.22, -1.2],
  [-.62, -.35, 1.56],
]
let view = poses[0]
const rows = []
const { cos, sin, PI } = Math
const tau = PI * 2

// A closed trefoil swept with a twisting elliptical section. View changes rotate
// the 3D samples before projection. The smaller header uses an open section.
function strands([tilt, roll, phase], count, span) {
  const cx = cos(tilt), sx = sin(tilt), cr = cos(roll), sr = sin(roll)
  for (let i = 0; i <= count; i++) {
    const u = i / count * tau
    const radius = 1 + .39 * cos(3 * u)
    const a = 2 * u + .45 + phase
    const x = radius * cos(a), y = radius * sin(a), z = .76 * sin(3 * u)
    const twist = 2 * u + phase
    const row = rows[i]?.length === span * 3 ? rows[i] : new Float32Array(span * 3)
    for (let j = 0; j < span; j++) {
      const v = j / span * tau
      if (props.compact) {
        const f = j / span - .5
        const wave = .51 + .18 * sin(u * 1.12 + phase - .5) + .1 * sin(u * 2.2 + f * 2)
        row[3 * j] = i / count * width
        row[3 * j + 1] = (wave + f * (.54 + .38 * cos(u * 1.2 + phase))) * height
        row[3 * j + 2] = cos(u + v)
      } else {
        const b = cos(v) * .39, c = sin(v) * .24
        const radial = b * cos(twist) - c * sin(twist)
        const px = x + radial * cos(a), py = y + radial * sin(a)
        const pz = z + b * sin(twist) + c * cos(twist)
        const ry = py * cx - pz * sx
        const depth = py * sx + pz * cx
        const scale = Math.min(width * .28, height * .278) * (1 + depth * .095)
        row[3 * j] = width / 2 + (px * cr - ry * sr) * scale
        row[3 * j + 1] = height / 2 + (px * sr + ry * cr) * scale
        row[3 * j + 2] = depth
      }
    }
    rows[i] = row
  }
}

function paint() {
  if (!context || !width || !height) return
  const low = props.compact || width < 380
  const count = low ? 128 : 220
  const span = low ? 50 : 92
  rows.length = count + 1
  strands(view, count, span)
  const night = document.documentElement.classList.contains('dark')
  const ctx = context
  ctx.clearRect(0, 0, width, height)
  const ramp = ctx.createLinearGradient(0, height * .25, width, height * .8)
  const colors = night ? ['#827dff','#74bdff','#7afffa','#5c91ff','#b998ff']
    : ['#642ff7','#153ace','#008dcb','#1b39de','#8739f5']
  colors.forEach((color, i) => ramp.addColorStop(i / 4, color))
  ctx.strokeStyle = ctx.fillStyle = ramp
  ctx.lineWidth = props.compact ? .98 : 1.32
  for (let j = 0; j < span; j++) {
    ctx.globalAlpha = props.compact ? .4 : .26 + .45 * (1 + cos(j * .16)) / 2
    ctx.beginPath()
    for (const row of rows) ctx.lineTo(row[j * 3], row[j * 3 + 1])
    ctx.stroke()
  }
  // Sample the same surface for the floating points. The deterministic offsets
  // prevent shimmer when users move between controls.
  for (let i = 0; i < count; i += 2) {
    const row = rows[i]
    for (let j = 0; j < span; j += 2) {
      const x = row[j * 3], y = row[j * 3 + 1], z = row[j * 3 + 2]
      const size = (.9 + .7 * (z + 1.2)) * (low ? .82 : 1)
      ctx.globalAlpha = .44 + cos(i * 43 + j) * .14 + .14 * z
      ctx.fillRect(x, y, size, size)
      if (!props.compact && j % 6 === 0) {
        const spread = 10 + 47 * cos(i + j * 9) ** 4
        ctx.globalAlpha = .45 - spread * .005
        ctx.fillRect(x + spread * sin(j * 19 + i), y + spread * cos(i * 32 - j), size, size)
      }
    }
  }
  ctx.globalAlpha = 1
}

function resize() {
  width = canvas.value.clientWidth
  height = canvas.value.clientHeight
  const ratio = Math.min(2, Math.max(1.4, window.devicePixelRatio || 1))
  canvas.value.width = Math.round(width * ratio)
  canvas.value.height = Math.round(height * ratio)
  context.setTransform(ratio, 0, 0, ratio, 0, 0)
  paint()
}
function position(entrance = false) {
  cancelAnimationFrame(frame)
  const target = poses[props.focus + 1] || poses[0]
  if (!context || reduce?.matches || document.hidden) {
    view = target
    paint()
    return
  }
  const start = performance.now()
  const from = entrance ? [.45, -.9, -.7] : view
  const duration = entrance ? 1220 : 540
  function tick(now) {
    const t = Math.min(1, Math.max(0, (now - start) / duration))
    view = target.map((p, i) => p + (from[i] - p) * (1 - t) ** 4)
    paint()
    if (t < 1) frame = requestAnimationFrame(tick)
  }
  frame = requestAnimationFrame(tick)
}
function settle() {
  cancelAnimationFrame(frame)
  view = poses[props.focus + 1] || poses[0]
  if (!document.hidden) paint()
}
watch(() => props.focus, () => position())
onMounted(() => {
  if (!window.ResizeObserver || !window.CanvasRenderingContext2D) return
  context = canvas.value.getContext('2d')
  if (!context) return
  observer = new ResizeObserver(resize)
  observer.observe(canvas.value)
  theme = new MutationObserver(paint)
  theme.observe(document.documentElement, { attributes:true, attributeFilter:['class'] })
  reduce?.addEventListener?.('change', settle)
  dark?.addEventListener?.('change', settle)
  document.addEventListener('visibilitychange', settle)
  position(true)
})
onBeforeUnmount(() => {
  cancelAnimationFrame(frame)
  observer?.disconnect()
  theme?.disconnect()
  reduce?.removeEventListener?.('change', settle)
  dark?.removeEventListener?.('change', settle)
  document.removeEventListener('visibilitychange', settle)
})
</script>

<template>
  <canvas ref="canvas" class="filament" :data-focus="focus" aria-hidden="true" />
</template>

<style scoped>
.filament { display:block; width:100%; height:100%; pointer-events:none; }
</style>
