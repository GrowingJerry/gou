<script setup>
import { computed, useId } from 'vue'

const props = defineProps({
  busy: Boolean,
  finished: Boolean,
  local: Boolean,
  enabled: Boolean,
  review: Boolean,
  fields: { type: Array, required: true },
  caseCount: Number,
  count: Number,
  reviewed: Number,
  canDecide: Boolean,
})
const id = useId()
const entries = computed(() => props.fields.length ? props.fields : [props.caseCount > 0])
const filled = computed(() => entries.value.filter(Boolean).length)
const phase = computed(() => {
  if (props.local) return '本地规则'
  if (!props.enabled) return 'AI 未接入'
  if (props.review && !props.busy && !props.finished) return '本地或 AI'
  return props.busy ? '分析中' : '模型分析'
})
const progress = computed(() => {
  if (!props.finished || !props.count || (!props.local && !props.canDecide)) return '人工核验'
  return (props.local ? '知悉 ' : '决定 ') + props.reviewed + '/' + props.count
})
</script>

<template>
  <div class="analysis-signal" :class="{ busy, finished }">
    <svg v-if="!finished" viewBox="0 0 440 124" aria-hidden="true">
      <defs>
        <linearGradient :id="id + 'glass'" x2="1" y2=".55">
          <stop stop-color="#60c9fb" />
          <stop offset=".38" stop-color="#a2d4ff" />
          <stop offset=".7" stop-color="#5572ff" />
          <stop offset="1" stop-color="#8254e4" />
        </linearGradient>
        <linearGradient :id="id + 'edge'" x2=".95" y2=".1">
          <stop stop-color="#76deff" />
          <stop offset=".46" stop-color="#3655e5" />
          <stop offset=".52" stop-color="#193ec2" />
          <stop offset="1" stop-color="#b189f8" />
        </linearGradient>
        <radialGradient :id="id + 'shadow'">
          <stop stop-color="#3051da" stop-opacity=".36" />
          <stop offset="1" stop-color="#5363ed" stop-opacity="0" />
        </radialGradient>
        <g :id="id + 'lens'" stroke="#f3fbff" stroke-linejoin="round" stroke-width=".85">
          <path d="M168 44v7l52 27 52-27v-7z" :fill="'url(#' + id + 'edge)'" />
          <path d="M168 44l52-27 52 27-52 27z" :fill="'url(#' + id + 'glass)'" />
          <path d="M168 44l52-27 14 25-14 29z" fill="#fff" opacity=".22" stroke="none" />
          <path d="M181 44l39-20 39 20-39 20z" fill="none" opacity=".58" />
        </g>
      </defs>
      <ellipse cx="220" cy="99" rx="89" ry="19" :fill="'url(#' + id + 'shadow)'" />
      <g fill="none" stroke="currentColor" stroke-linecap="round">
        <g v-for="(filledIn, i) in entries" :key="i"
          :transform="`translate(0 ${62 + (i - (entries.length - 1) / 2) * 33})`"
          :class="{ connected:filledIn }">
          <path :d="`M37 0H93C133 0 121 ${((entries.length - 1) / 2 - i) * 26} 171 ${((entries.length - 1) / 2 - i) * 26}H201`"
            class="channel" pathLength="100" />
          <rect x="24" y="-6" width="12" height="12" rx="3" class="socket" />
          <path v-if="filledIn" d="M27 0l2 2 4-4" stroke="var(--ui-on-primary)" stroke-width="1.6" />
        </g>
        <g :class="{ connected:busy }">
          <path v-for="n in 9" :key="n" class="beam" pathLength="100" opacity=".65"
            :d="`M252 62 C325 62 326 ${62 + (n - 5) * 10} 409 ${62 + (n - 5) * 10}`" />
        </g>
      </g>
      <g class="lens">
        <use :href="'#' + id + 'lens'" y="32" opacity=".78" />
        <use :href="'#' + id + 'lens'" y="16" opacity=".86" />
        <use :href="'#' + id + 'lens'" />
        <path d="M220 29q1 14 23 15-21 1-23 15-2-14-23-15 21-1 23-15Z" fill="white" />
      </g>
    </svg>
    <ol aria-label="当前分析过程">
      <li :class="{ active:filled }">{{ fields.length ? `${review ? '用例' : '资料'} ${filled}/${entries.length}` : `${caseCount} 条用例` }}</li>
      <li :class="{ active:busy || finished }">{{ phase }}</li>
      <li :class="{ active:finished }">{{ progress }}</li>
    </ol>
  </div>
</template>

<style scoped>
.analysis-signal {
  padding:6px 0 15px;
  background:radial-gradient(ellipse at 50% 30%,var(--ui-tint),transparent 70%),linear-gradient(var(--ui-subtle),transparent);
}
.analysis-signal svg { display:block; width:100%; max-width:500px; height:auto; margin:auto; color:var(--ui-control-line); }
.socket { fill:var(--ui-surface); stroke-width:1.5; }
.connected { color:var(--ui-primary); }
.connected .socket { fill:var(--ui-brand); stroke:var(--ui-brand); }
.connected .channel { stroke-width:2; }
ol { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); padding:0; margin:0 auto; max-width:500px; list-style:none; color:var(--ui-muted); font-size:13px; }
li { position:relative; text-align:center; font-variant-numeric:tabular-nums; }
li + li::before { content:''; position:absolute; top:50%; left:0; width:16%; transform:translateX(-50%); height:1px; background:var(--ui-line); }
li.active { color:var(--ui-primary); font-weight:650; }
.finished { padding:14px 0; background:var(--ui-subtle); border-bottom:1px solid var(--ui-line); }
.finished li::before { background:var(--ui-primary); }
@media(prefers-reduced-motion:no-preference) {
  .lens { animation:assemble .45s var(--ui-ease); transform-origin:center; }
  .connected .channel { stroke-dasharray:100; animation:connect .38s var(--ui-ease); }
  .busy .beam { stroke-dasharray:28 72; animation:transmit 1.6s linear infinite; }
  .busy .beam:nth-child(odd) { animation-delay:-.8s; }
}
@keyframes assemble { from { opacity:.25; transform:translateY(6px) scale(.9); } }
@keyframes connect { from { stroke-dashoffset:100; } }
@keyframes transmit { to { stroke-dashoffset:-100; } }
</style>
