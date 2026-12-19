<script setup>
import { useId } from 'vue'

const id = useId()
// 逐层遮挡远处的等高线，避免密集线条在交叠区变黑。
const ridges = Array.from({length:84}, (_, i) => {
  const t = i / 83
  const y = 37 + 182*t
  return `M -20 ${138+t*170} C 82 ${90+t*126} 114 ${220-62*t} 227 ${135+93*t}
    S ${364+108*t} ${y-66} ${475+62*t} ${y}
    S 593 ${138+t*145} 750 ${22+110*t} V 340 H -20 Z`
})
</script>

<template>
  <svg class="terrain" aria-hidden="true" viewBox="0 0 720 270" preserveAspectRatio="none">
    <defs>
      <linearGradient :id="id" x1="0" x2="1" y1=".2" y2=".65">
        <stop stop-color="#e4f2ff"/><stop offset=".34" stop-color="#b4c9ec"/>
        <stop offset=".51" stop-color="#5874b9"/><stop offset=".68" stop-color="#f1fbff"/>
        <stop offset=".84" stop-color="#91afe4"/><stop offset="1" stop-color="#415498"/>
      </linearGradient>
      <linearGradient :id="id + '-silk'" x1="0" x2="1" y1="0" y2=".25">
        <stop stop-color="#75ddff" stop-opacity="0"/>
        <stop offset=".28" stop-color="#5b98f8" stop-opacity=".32"/>
        <stop offset=".5" stop-color="#f7ffff" stop-opacity=".94"/>
        <stop offset=".69" stop-color="#66dcff" stop-opacity=".54"/>
        <stop offset=".9" stop-color="#8375ee" stop-opacity=".48"/>
        <stop offset="1" stop-color="#fff" stop-opacity=".9"/>
      </linearGradient>
    </defs>
    <g class="silk" :fill="'url(#' + id + '-silk)'">
      <path d="M95 230 C358 223 340 -109 756 60 C379 -42 362 247 95 230Z"/>
      <path opacity=".72" d="M155 206 C352 249 404 -56 758 49 C439 -18 385 278 155 206Z"/>
    </g>
    <g :fill="'url(#' + id + ')'" stroke="#284681" stroke-width=".72">
      <path v-for="(d,i) in ridges" :key="i" :d="d" :stroke-opacity=".22 + .36 * Math.sin(i/19)**2" />
    </g>
    <path :d="ridges[37]" fill="none" stroke="#fff" stroke-width="2.3" />
    <path :d="ridges[38]" fill="none" stroke="#ff713c" stroke-width="2" />
    <path class="pulse" d="M90 221 C357 239 387 -90 760 53" fill="none" stroke="#fff" stroke-width="3" pathLength="100"/>
  </svg>
</template>

<style scoped>
.terrain { position:absolute; inset:0 0 0 auto; width:87%; height:100%; z-index:-1; pointer-events:none;
  mask-image:linear-gradient(90deg, transparent 3%,#0002 24%,black 56%); }
:global(html.dark .terrain) { opacity:.55; }
.pulse { opacity:0; }
@media(prefers-reduced-motion:no-preference) {
  .silk { transform-origin:70% 48%; animation:unfold 1.45s var(--ui-ease); }
  .terrain > .pulse { stroke-dasharray:22 100; animation:pass 1.38s .12s ease-in-out; }
  .terrain { animation:terrain-enter .88s var(--ui-ease); }
  .terrain > path { stroke-dasharray:1800; animation:trace 1.12s var(--ui-ease); }
}
@keyframes terrain-enter { from { opacity:0; transform:translate(3%,8%) scale(1.05); } }
@keyframes trace { from { stroke-dashoffset:1800; } }
@keyframes unfold {
  from { transform:translateY(30%) rotate(14deg) scaleY(.3); opacity:0; }
  60% { transform:translateY(-3%) rotate(-2deg) scaleY(1.06); }
}
@keyframes pass {
  from { stroke-dashoffset:22; opacity:0; }
  28%,65% { opacity:1; }
  to { stroke-dashoffset:-100; opacity:0; }
}
</style>
