<script setup>
import { computed, ref, useId, watch } from 'vue'

const props = defineProps({
  coverage: { type: Number, required: true },
  active: { type: Number, required: true },
  delay: { type: Number, required: true },
  quality: { type: Number, required: true },
  leads: Object,
  points: Array,
  highest: Object,
  top: Object,
})

const chartId = useId()
const preview = ref(null)
const focused = ref(null)
const current = computed(() => preview.value ?? focused.value)
const pins = computed(() => props.points?.slice(0, 6) ?? [])
const selected = computed(() => {
  if (typeof current.value !== 'number') return current.value
  const risk = pins.value[current.value]?.risk
  if (!risk) return 'clear'
  return ['phase','stage'].includes(risk.kind) ? 'delay' : 'quality'
})
watch(() => props.points, () => { preview.value = focused.value = null })

function stepPin(event) {
  const buttons = [...event.currentTarget.children]
  const index = buttons.indexOf(event.target)
  const next = { ArrowRight:index+1, ArrowLeft:index-1, Home:0, End:buttons.length-1 }[event.key]
  if (next == null) return
  event.preventDefault()
  preview.value = null
  buttons[(next + buttons.length) % buttons.length].focus()
}

// Only the inlet encodes share. Equal-height outlets align with the three keyboard-accessible actions.
const groups = computed(() => {
  if (!props.active) return []
  let start = 15
  return [
    ['节点延期', props.delay, 'delay', '#eb741b', '#ffab52'],
    ['质量事项', props.quality, 'quality', '#da336a', '#ec709f'],
    ['未识别风险', props.active - props.delay - props.quality, 'clear', '#345bee', '#54b0fe'],
  ].map(([title,count,key,color,tint], i) => {
    const share = count / props.active
    const center = 25 + 50 * i
    const y = start
    const height = share * 120
    start += height
    const line = t => 'M 8 ' + (y + height * t) + ' C 144 ' + (y + height * t) + ' 183 ' + (center - 11 + 22 * t) + ' 327 ' + (center - 11 + 22 * t)
    const band = line(0) + ' v 22 C 183 ' + (center + 11) + ' 144 ' + start + ' 8 ' + start + ' Z'
    const percentage = share > 0 && share < .001 ? '<0.1%' : share < 1 && share > .999 ? '>99.9%' : Math.round(share * 1000) / 10 + '%'
    return { title,count,key,color,tint,share,percentage,center,y,height,band,
      lines:Array.from({length:5}, (_,j) => line((j + 1) / 6)) }
  })
})
</script>

<template>
  <section class="portfolio-overview" aria-label="项目风险概览">
    <div class="project-inspector">
      <div class="portfolio-values">
        <div v-for="[label, n] in [['已授权项目', coverage], ['未归档', active], ['有风险', delay + quality]]" :key="label">
          {{ label }} <strong :key="n">{{ n }}</strong>
        </div>
      </div>
      <!-- Keep all previews in one cell so hovering a long project name never moves the shortcuts. -->
      <div class="lead-region">
        <div class="portfolio-lead" :class="{ concealed: typeof current === 'number' }">
          <template v-if="highest">
            <span>最高风险项目</span>
            <span class="pill" :class="highest.tone">{{ highest.label }}</span>
            <button type="button" class="focus-name" data-action="open-project" :data-project="top.id" :title="top.name">
              {{ top.name }} <span aria-hidden="true">↗</span>
            </button>
            <span class="detail">{{ highest.title }} · 影响 {{ highest.scope }}</span>
          </template>
          <span v-else>{{ coverage ? '当前范围暂无已识别风险' : '当前范围暂无可查看进度的项目' }}</span>
        </div>
        <div v-for="(item,i) in pins" :key="item.id" class="portfolio-lead" :class="{ concealed: current !== i }">
          <span>当前项目</span>
          <span v-if="item.risk" class="pill" :class="item.risk.tone">{{ item.risk.label }}</span>
          <strong class="focus-name">{{ item.name }}</strong>
          <span class="detail">{{ item.risk ? item.risk.title + ' · 影响 ' + item.risk.scope : '暂无已识别风险' }}</span>
        </div>
      </div>
      <div v-if="pins.length" class="project-pins" role="group" aria-label="项目快捷入口" @keydown="stepPin">
        <button v-for="(item,i) in pins" :key="item.id" class="prism-pin" type="button"
          @focus="focused=i" @blur="focused=null" @mouseenter="preview=i" @mouseleave="preview=null"
          data-action="open-project" :data-project="item.id" :title="item.name"
          :aria-label="'打开项目 · '+item.name+' · '+item.code">
          <i v-if="item.risk" aria-hidden="true" />{{ item.code || item.name }}
        </button>
      </div>
    </div>
    <section class="distribution" aria-label="按未归档授权项目的最高风险分类">
      <div class="caption"><h2>最高风险分布</h2><small>未归档 · 每项目计一次</small></div>
      <template v-if="active">
        <svg class="streams" viewBox="0 0 340 150" preserveAspectRatio="none" aria-hidden="true">
          <g v-for="group in groups" :key="group.key" :class="{ faded:selected && selected !== group.key }">
            <template v-if="group.count">
              <linearGradient :id="chartId + group.key" gradientUnits="userSpaceOnUse" x2="330">
                <stop :stop-color="group.color" stop-opacity=".7" />
                <stop offset=".45" :stop-color="group.tint" stop-opacity=".5" />
                <stop offset="1" :stop-color="group.color" stop-opacity=".85" />
              </linearGradient>
              <path :d="group.band" :fill="'url(#' + chartId + group.key + ')'" />
              <path v-for="line in group.lines" :key="line" :d="line" fill="none" stroke-width=".85"
                stroke="white" opacity=".46" />
              <rect x="3" :y="group.y" :height="group.height" width="6" rx="2" :fill="group.color" />
              <rect x="325" :y="group.center - 11" height="22" width="6" rx="3" :fill="group.color" />
            </template>
            <path v-else :d="'M 245 ' + group.center + ' h 80'" stroke="var(--ui-control-line)" stroke-dasharray="3 5" />
          </g>
        </svg>
        <div class="categories">
          <button v-for="{title,count,key,color,percentage,share} in groups" :key="key" class="portfolio-bar" type="button"
            :style="{ '--ink':color, '--share':share }" :class="{ highlighted:selected === key }"
            @focus="focused=key" @blur="focused=null" @mouseenter="preview=count ? key : null" @mouseleave="preview=null"
            :disabled="!leads?.[key]" :data-project="leads?.[key]?.id" :data-action="leads?.[key] ? 'open-project' : undefined"
            :aria-label="leads?.[key] ? title + ' ' + count + ' 个项目，打开首项 ' + leads[key].name : undefined"
            :title="leads?.[key] ? '打开 · ' + leads[key].name : undefined">
            <span>{{ title }}</span>
            <b>{{ count }}</b>
            <small>{{ percentage }}</small>
            <span aria-hidden="true">{{ leads?.[key] ? '↗' : '' }}</span>
          </button>
        </div>
      </template>
      <p v-else>当前范围无未归档的授权项目</p>
    </section>
  </section>
</template>

<style scoped>
.portfolio-overview {
  grid-column:1/-1;
  display:grid;
  grid-template-columns:minmax(340px,.83fr) minmax(0,1.17fr);
  align-items:center;
  gap:clamp(16px,3vw,56px);
  padding:18px 24px;
  min-width:0;
  color:var(--ui-text);
  background:radial-gradient(ellipse 34% 115% at 57% 72%,var(--ui-tint),transparent),var(--ui-surface);
  border:1px solid var(--ui-line);
  border-radius:var(--ui-raised-radius);
  box-shadow:var(--module-elevation,var(--ui-shadow));
}
button { padding:0; border:none; background:none; cursor:pointer; color:inherit; font:inherit; }
.project-inspector { display:grid; gap:11px; min-width:0; grid-template-columns:minmax(0,1fr); }
.portfolio-values { display:flex; flex-wrap:wrap; gap:14px; font-size:13px; color:var(--ui-muted); }
.portfolio-values div { display:flex; align-items:center; gap:6px; }
.portfolio-values strong { display:inline-block; font-size:26px; line-height:1.2; letter-spacing:-.035em; }
.lead-region { display:grid; grid-template-columns:minmax(0,1fr); }
.portfolio-lead {
  grid-area:1/1; display:flex; align-content:center; align-items:center; flex-wrap:wrap;
  gap:3px 8px; min-width:0; font-size:13px; color:var(--ui-muted);
}
.concealed { visibility:hidden; }
.portfolio-lead .focus-name {
  display:block; width:100%; font-size:20px; font-weight:650; line-height:1.4;
  letter-spacing:-.025em; text-align:left; color:var(--ui-text);
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
}
.focus-name span,button.focus-name:hover { color:var(--ui-primary); }
.detail { width:100%; overflow-wrap:anywhere; }
.project-pins { display:flex; gap:6px; overflow:auto; padding:4px; margin:-4px; scrollbar-width:thin; }
.prism-pin {
  flex:none; max-width:75%; padding:4px 10px; border-radius:10px; background:var(--ui-subtle);
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis; color:var(--ui-muted); font-weight:600;
}
.prism-pin i { display:inline-block; width:6px; height:6px; margin-right:6px; border-radius:100%; background:var(--ui-warning); vertical-align:middle; }
.prism-pin:is(:hover,:focus-visible) { background:var(--ui-tint); color:var(--ui-primary); }
.distribution {
  display:grid; grid-template-columns:minmax(0,1fr) minmax(225px,.7fr);
  gap:7px 2px; min-width:0; container-type:inline-size;
}
.caption { grid-column:1/-1; display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 12px; }
.caption h2 { margin:0; font-size:17px; font-weight:650; letter-spacing:-.025em; }
small,.distribution p { color:var(--ui-muted); font-size:13px; }
.distribution p { grid-column:1/-1; }
.streams { display:block; width:100%; height:150px; }
.categories { display:grid; grid-template-rows:repeat(3,1fr); }
.categories .portfolio-bar {
  display:grid; grid-template-columns:1fr auto 48px 16px; gap:8px; align-items:center;
  position:relative; min-height:46px; padding:4px 10px; border-radius:10px;
  font-size:14px; text-align:left; font-weight:550;
}
.portfolio-bar b { font-size:21px; font-weight:650; letter-spacing:-.02em; }
.portfolio-bar small { text-align:right; font-weight:400; }
.portfolio-bar span:last-child { color:var(--ui-muted); }
.categories .portfolio-bar:disabled { cursor:default; color:var(--ui-muted); opacity:1; }
.portfolio-bar:enabled:is(:hover,:focus-visible,.highlighted) {
  background:color-mix(in srgb,var(--ink) 10%,var(--ui-surface));
}
.streams .faded { opacity:.22; }
.portfolio-bar::after {
  display:none; content:""; position:absolute; inset:auto 10px 0; height:3px; border-radius:5px;
  background:var(--ink); transform-origin:left; transform:scaleX(var(--share));
}
@container (max-width:400px) {
  .streams { display:none; }
  .categories { grid-column:1/-1; gap:4px; }
  .categories .portfolio-bar { min-height:40px; }
  .portfolio-bar::after { display:block; }
}
@media(max-width:1080px) {
  .portfolio-overview { grid-template-columns:minmax(315px,1fr) minmax(224px,1fr); gap:14px; padding:16px; }
}
@media(max-width:890px) {
  .portfolio-overview { grid-template-columns:minmax(0,1fr); }
  .categories { grid-column:1/-1; grid-template-columns:repeat(3,minmax(0,1fr)); grid-template-rows:auto; gap:6px; }
  .streams,.portfolio-bar span:last-child { display:none; }
  .categories .portfolio-bar { grid-template-columns:1fr auto; gap:0 4px; padding:5px 10px; background:var(--ui-subtle); }
  .portfolio-bar span:first-child { grid-column:1/-1; font-size:13px; }
  .portfolio-bar small { font-size:12px; }
  .portfolio-bar::after { display:block; }
}
@media(max-width:540px) {
  .portfolio-overview { padding:12px; }
  .portfolio-values { font-size:12px; }
  .portfolio-values strong,.portfolio-lead .focus-name { font-size:18px; }
  .caption h2 { font-size:15px; }
  .caption small { font-size:12px; }
  .categories .portfolio-bar { padding:5px 7px; }
  .portfolio-bar b { font-size:17px; }
}
@media(prefers-reduced-motion:no-preference) {
  .streams { animation:stream-in .62s var(--ui-ease); }
  .streams g { transition:opacity .2s ease; }
  .portfolio-bar { transition:background-color .2s ease; }
  .portfolio-values strong,.portfolio-lead:not(.concealed) .focus-name { animation:ui-enter .22s var(--ui-ease); }
}
@keyframes stream-in { from { clip-path:inset(0 100% 0 0); } to { clip-path:inset(0); } }
</style>
