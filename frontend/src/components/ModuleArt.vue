<script setup>
import { computed, useId } from 'vue'

const props = defineProps({
  kind: { type: String, default: 'desk' },
  focus: { type: Number, default: -1 },
})
const id = useId()
const fill = name => 'url(#' + id + '-' + name + ')'
const shape = computed(() => {
  if (['ai-generate', 'ai-review'].includes(props.kind)) return 'facet'
  if (props.kind === 'data-factory') return 'core'
  return 'tile'
})
const tile = 'M-106 -6 L-13 -53 Q0 -60 13 -53 L106 -6 Q119 1 106 8 L13 55 Q0 62 -13 55 L-106 8 Q-119 1 -106 -6Z'
const edge = 'M-112.5 1 Q-112 5 -106 8 L-13 55 Q0 62 13 55 L106 8 Q112 5 112.5 1 V14 Q112 18 106 21 L13 68 Q0 75 -13 68 L-106 21 Q-112 18 -112.5 14Z'
const disk = 'M-87 0 A87 39 0 1 1 87 0 A87 39 0 1 1 -87 0Z'
const rim = 'M-87 0 A87 39 0 0 0 87 0 V22 A87 39 0 0 1 -87 22Z'
const mark = computed(() => ({
  'api-test': 'M-19 -22 L-42 0 L-19 22 M19 -22 L42 0 L19 22 M8 -28 L-8 28',
  'perf-test': 'M-46 11 H-29 L-17 -14 L-1 28 L16 -28 L27 11 H46',
  'ui-testing': 'M-38 -28 H38 V18 H-38Z M0 18 V31 M-19 31 H19',
  deployments: 'M0 16 V-30 M-24 -6 L0 -30 L24 -6 M-33 14 V30 H33 V14',
  zentao: 'M-12 -15 H-30 A16 16 0 0 0 -30 17 H-12 M12 -15 H30 A16 16 0 0 1 30 17 H12 M-19 1 H19',
  projects: 'M-44 -24 H-12 L-4 -12 H42 V28 H-44Z',
  records: 'M-26 -21 H26 M-26 0 H26 M-26 21 H8',
  knowledge: 'M0 -20 Q-19 -32 -43 -25 V24 Q-19 17 0 29 Q19 17 43 24 V-25 Q19 -32 0 -20 V29',
  documents: 'M-32 -34 H12 L32 -14 V34 H-32Z M-13 -6 H12 M-13 12 H4',
  'test-reports': 'M-30 25 V-3 M0 25 V-26 M30 25 V-14',
  activity: 'M-47 1 H-23 L-12 -21 L8 23 L22 1 H46',
}[props.kind] || 'M-39 -1 L-11 23 L39 -23'))
</script>

<template>
  <svg class="module-art" viewBox="0 0 540 240" aria-hidden="true" focusable="false" :data-shape="shape">
    <defs>
      <linearGradient :id="id+'-surface'" x1=".1" y1="0" x2=".86" y2=".85">
        <stop stop-color="#b4faff"/><stop offset=".28" stop-color="#779fff"/>
        <stop offset=".56" stop-color="#3169fe"/><stop offset=".88" stop-color="#3535db"/>
        <stop offset="1" stop-color="#8878ff"/>
      </linearGradient>
      <linearGradient :id="id+'-ice'" x2=".75" y2="1">
        <stop stop-color="#d0fcff" stop-opacity=".94"/><stop offset=".44" stop-color="#fdfdff" stop-opacity=".73"/>
        <stop offset=".7" stop-color="#609aff" stop-opacity=".6"/><stop offset="1" stop-color="#c7ceff"/>
      </linearGradient>
      <linearGradient :id="id+'-wall'">
        <stop stop-color="#5582fa"/><stop offset=".025" stop-color="#ceedff"/><stop offset=".23" stop-color="#4481fe"/>
        <stop offset=".45" stop-color="#275add"/><stop offset=".493" stop-color="#95d5ff"/>
        <stop offset=".517" stop-color="#4334e4"/><stop offset=".87" stop-color="#3520a1"/>
        <stop offset=".985" stop-color="#9d95ff"/><stop offset="1" stop-color="#5f67ff"/>
      </linearGradient>
      <linearGradient :id="id+'-beam'">
        <stop stop-color="#97c9ff" stop-opacity="0"/><stop offset=".37" stop-color="#619df9"/>
        <stop offset=".69" stop-color="#fff"/><stop offset="1" stop-color="#7275ff" stop-opacity="0"/>
      </linearGradient>
      <radialGradient :id="id+'-shade'"><stop stop-color="#1922bb" stop-opacity=".56"/><stop offset="1" stop-color="#4b50d6" stop-opacity="0"/></radialGradient>
    </defs>
    <g fill="none" :stroke="fill('beam')" stroke-width="1.1">
      <path v-for="i in 13" :key="i" :d="'M-65 '+(212-i*5)+' C130 '+(253-i*7)+' 144 '+(37+i*7)+' 302 129 S532 '+(135-i*8)+' 600 '+(-38+i*4)" :opacity=".86-i*.042"/>
      <path d="M-20 38 L301 196 Q326 209 351 196 L584 79 M64 255 L438 68 L562 6" opacity=".83"/>
    </g>
    <g transform="translate(309 117)">
      <ellipse cy="82" rx="144" ry="43" :fill="fill('shade')"/>
      <g class="assembly" :style="{ '--offset': focus < 0 ? '0px' : (focus % 3 - 1) * 7 + 'px' }">
        <g v-if="shape === 'facet'">
          <path d="M0 -94 L88 -18 L0 72 L-89 -18Z" :fill="fill('surface')" stroke="#e5ffff" stroke-width="2"/>
          <path d="M0 -94 L30 -26 L0 72 L-89 -18Z" :fill="fill('ice')"/>
          <path d="M-89 -18 L30 -26 L0 72Z" :fill="fill('surface')"/>
          <path d="M30 -26 L88 -18 L0 72Z" :fill="fill('wall')" opacity=".88"/>
          <path d="M-93 -24 L-36 -14 L10 79 M0 -94 L30 -26 L88 -18 M30 -26 L0 72" stroke="#f2ffff" fill="none" opacity=".88"/>
          <ellipse rx="145" ry="45" transform="rotate(-15)" stroke="#f8fdff" stroke-width="2.3" fill="none"/>
          <circle cx="131" cy="-52" r="8" :fill="fill('surface')" stroke="#fff"/>
        </g>
        <g v-else>
          <g v-for="n in [2,1,0]" :key="n" :transform="'translate(0 '+(n*38-44)+')'">
            <g class="plate" :style="{ '--delay': (2-n)*85+'ms', '--lift': (n-1)*6+'px' }">
              <path :d="shape === 'core' ? rim : edge" :fill="fill('wall')" :opacity="n ? .54 : 1" stroke="#f0fbff" stroke-width=".8"/>
              <path :d="shape === 'core' ? disk : tile" :fill="fill(n ? 'ice' : 'surface')" stroke="#f1ffff" stroke-width="1.6"/>
              <path :d="shape === 'core' ? disk : tile" transform="scale(.926)" stroke="white" stroke-opacity=".6" fill="none"/>
              <g v-if="!n">
                <path v-if="shape === 'tile'" :d="mark" :transform="['desk','api-test','perf-test','zentao','deployments'].includes(kind) ? 'matrix(1 .04 -.02 .87 0 2)' : 'matrix(.91 .46 -.91 .46 0 1)'" stroke="#fff" :stroke-width="kind === 'desk' ? 13 : 7" fill="none" stroke-linejoin="round" stroke-linecap="round"/>
                <g v-else stroke="#dcfbff" fill="none" stroke-width="2.5">
                  <ellipse rx="47" ry="20"/><ellipse rx="33" ry="14" opacity=".65"/><ellipse rx="17" ry="7" fill="white"/>
                </g>
              </g>
            </g>
          </g>
        </g>
      </g>
      <g stroke="white" stroke-width="1">
        <circle cx="-172" cy="25" r="5" :fill="fill('surface')"/><circle cx="168" cy="38" r="4" fill="#7971ff"/>
        <path d="M-144 -51h12m-6 -6v12 M131 -78h19m-9.5 -9.5v19" stroke-width="2"/>
      </g>
    </g>
  </svg>
</template>

<style scoped>
.module-art { display:block; pointer-events:none; overflow:visible; }
.assembly { transform:translateY(var(--offset)); }
@media(prefers-reduced-motion:no-preference) {
  .assembly { transition:transform .45s var(--ui-ease); }
  .plate { animation:assemble .62s var(--ui-ease) backwards; animation-delay:var(--delay); transition:transform .4s var(--ui-ease); }
  [data-shape=facet] .assembly { animation:refract .72s var(--ui-ease); }
  :is(.wb-heading,.portfolio-hero,.quality-heading):hover .plate { transform:translateY(var(--lift)); }
}
@keyframes assemble { from { transform:translateY(-40px); opacity:.06; } }
@keyframes refract { from { transform:scale(.8) rotate(-14deg); opacity:.26; } }
</style>
