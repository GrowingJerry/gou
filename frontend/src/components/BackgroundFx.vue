<template>
  <!-- 全站背景层：天空渐变 + 漂移光斑 + 细网格 + 上浮粒子（蓝白毛玻璃设计系统地基） -->
  <div class="bgfx" aria-hidden="true">
    <div class="bgfx-orbs">
      <div class="orb orb-1"></div>
      <div class="orb orb-2"></div>
      <div class="orb orb-3"></div>
    </div>
    <div class="bgfx-mesh"></div>
    <canvas ref="canvasRef" class="bgfx-particles"></canvas>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'

const canvasRef = ref(null)
let rafId = 0
let resizeHandler = null
let themeObserver = null

// 粒子色读全局 token（--orb-ice），主题切换（html.dark）时 MutationObserver 重取
const particleColor = { r: 143, g: 194, b: 255 }
const readParticleColor = () => {
  const raw = getComputedStyle(document.documentElement).getPropertyValue('--orb-ice').trim()
  const hex = raw.match(/^#([0-9a-f]{6})$/i)
  if (hex) {
    const v = parseInt(hex[1], 16)
    particleColor.r = v >> 16
    particleColor.g = (v >> 8) & 255
    particleColor.b = v & 255
    return
  }
  const rgb = raw.match(/^rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/)
  if (rgb) {
    particleColor.r = +rgb[1]
    particleColor.g = +rgb[2]
    particleColor.b = +rgb[3]
  }
}

onMounted(() => {
  const canvas = canvasRef.value
  const ctx = canvas.getContext && canvas.getContext('2d')
  if (!ctx) return  // jsdom/无 canvas 实现环境：静态背景已足，粒子跳过
  const DPR = Math.min(window.devicePixelRatio || 1, 2)
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  let W = 0
  let H = 0
  let dots = []

  const resize = () => {
    W = window.innerWidth
    H = window.innerHeight
    canvas.width = W * DPR
    canvas.height = H * DPR
    canvas.style.width = `${W}px`
    canvas.style.height = `${H}px`
    ctx.setTransform(DPR, 0, 0, DPR, 0, 0)
  }
  resize()
  resizeHandler = resize
  window.addEventListener('resize', resize)

  const COUNT = Math.min(44, Math.floor(W / 34))
  for (let i = 0; i < COUNT; i++) {
    dots.push({
      x: Math.random() * W,
      y: Math.random() * H,
      r: 0.8 + Math.random() * 1.8,
      vy: 0.08 + Math.random() * 0.22,
      vx: (Math.random() - 0.5) * 0.08,
      sway: Math.random() * Math.PI * 2,
      swaySpeed: 0.004 + Math.random() * 0.008,
      alpha: 0.12 + Math.random() * 0.3,
    })
  }

  const draw = () => {
    ctx.clearRect(0, 0, W, H)
    for (const d of dots) {
      d.sway += d.swaySpeed
      d.x += d.vx + Math.sin(d.sway) * 0.12
      d.y -= d.vy
      if (d.y < -8) { d.y = H + 8; d.x = Math.random() * W }
      if (d.x < -8) d.x = W + 8
      if (d.x > W + 8) d.x = -8
      ctx.beginPath()
      ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2)
      ctx.fillStyle = `rgba(${particleColor.r}, ${particleColor.g}, ${particleColor.b}, ${d.alpha.toFixed(3)})`
      ctx.fill()
    }
    if (!reduceMotion) rafId = requestAnimationFrame(draw)
  }
  readParticleColor()
  themeObserver = new MutationObserver(readParticleColor)  // html.dark 切换 → 下一帧即用新色
  themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] })
  draw()
})

onBeforeUnmount(() => {
  cancelAnimationFrame(rafId)
  if (resizeHandler) window.removeEventListener('resize', resizeHandler)
  if (themeObserver) themeObserver.disconnect()
})
</script>

<style scoped>
.bgfx {
  position: fixed;
  inset: 0;
  z-index: 0;
  pointer-events: none;
  background:
    radial-gradient(1200px 620px at 82% -10%, color-mix(in oklab, var(--orb-blue), transparent 84%), transparent 60%),
    radial-gradient(900px 560px at -12% 28%, color-mix(in oklab, var(--orb-ice), transparent 66%), transparent 62%),
    radial-gradient(1100px 700px at 50% 118%, color-mix(in oklab, var(--orb-deep), transparent 86%), transparent 58%),
    linear-gradient(178deg, var(--sky-top) 0%, var(--sky-mid) 44%, var(--sky-bottom) 100%);
  background-attachment: fixed;
}

.bgfx-orbs { position: absolute; inset: 0; overflow: hidden; }
.orb {
  position: absolute; border-radius: 50%;
  filter: blur(72px); opacity: 0.55;
  mix-blend-mode: multiply;
  animation: orb-drift 26s var(--ease-standard) infinite alternate;
}
/* 深色底 multiply 会被吞掉，改 screen 让压暗后的 orb token 微微发光 */
html.dark .orb { mix-blend-mode: screen; }
.orb-1 { width: 46vw; height: 46vw; left: -12vw; top: -14vw; background: radial-gradient(circle, var(--orb-ice), transparent 68%); }
.orb-2 { width: 38vw; height: 38vw; right: -10vw; top: 6vh; background: radial-gradient(circle, var(--orb-blue), transparent 70%); opacity: 0.34; animation-duration: 32s; animation-delay: -8s; }
.orb-3 { width: 42vw; height: 42vw; left: 30vw; bottom: -22vw; background: radial-gradient(circle, var(--orb-deep), transparent 72%); opacity: 0.26; animation-duration: 38s; animation-delay: -16s; }
@keyframes orb-drift {
  0%   { transform: translate3d(0, 0, 0) scale(1); }
  50%  { transform: translate3d(4vw, 3vh, 0) scale(1.12); }
  100% { transform: translate3d(-3vw, -2vh, 0) scale(0.94); }
}

.bgfx-mesh {
  position: absolute; inset: 0; opacity: 0.5;
  background-image:
    linear-gradient(var(--mesh-line) 1px, transparent 1px),
    linear-gradient(90deg, var(--mesh-line) 1px, transparent 1px);
  background-size: 56px 56px;
  mask-image: radial-gradient(1200px 800px at 50% 30%, #000 30%, transparent 78%);
  -webkit-mask-image: radial-gradient(1200px 800px at 50% 30%, #000 30%, transparent 78%);
}

.bgfx-particles { position: absolute; inset: 0; }
</style>
