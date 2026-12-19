<script setup>
import { computed, ref, useId } from 'vue'

const props = defineProps({ days: Array, withHours: Boolean })
defineEmits(['select'])
const highlighted = ref('')
const focus = computed(() => props.days.find(d => d.date === highlighted.value) || props.days.at(-1))
const useHours = ref(false)
const hours = computed(() => props.withHours && useHours.value)
const value = day => hours.value ? Number(day.hours ?? 0) : day.count
const peak = computed(() => Math.max(1, ...props.days.map(value)))
const reading = day => day.hours == null ? (day.count ? '未填' : '—') : Number(day.hours)
const gradient = useId()
// Split the curve at missing hours. Only a recorded zero belongs on the baseline.
const segments = computed(() => {
  const lines = []
  const step = 100 / props.days.length
  let previous
  props.days.forEach((day, i) => {
    if (hours.value && day.hours == null) { previous = null; return }
    const x = (i + 0.5) * step
    const y = 100 - value(day) * 100 / peak.value
    if (previous) {
      const mid = i * step
      lines.at(-1).path += ` C${mid},${previous.y} ${mid},${y} ${x},${y}`
      lines.at(-1).end = x
    } else {
      lines.push({ path:`M${x},${y}`, start:x, end:x })
    }
    previous = { y }
  })
  return lines
})
</script>

<template>
  <section class="rhythm" aria-label="近期工作记录">
    <header><strong>工作节奏</strong>
      <button v-if="withHours" class="metric" type="button" :aria-pressed="hours" @click="useHours=!useHours">工时</button>
      <small v-else>范围内 {{ days.length }} 天</small>
    </header>
    <div v-if="focus" class="reading">
      <b>{{ hours ? reading(focus) : focus.count }}</b> {{ hours ? (focus.hours == null ? '工时' : '小时') : '条记录' }}
      <span>{{ focus.date.slice(5).replace('-', ' / ') }}</span>
    </div>
    <div class="columns" @mouseleave="highlighted = ''">
      <svg class="trace" :key="hours" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        <defs>
          <linearGradient :id="gradient" x2="0" y2="1">
            <stop stop-color="currentColor" stop-opacity=".25" />
            <stop offset="1" stop-color="currentColor" stop-opacity=".035" />
          </linearGradient>
        </defs>
        <g v-for="line in segments" :key="line.start">
          <path :d="`${line.path} L${line.end},100 H${line.start} Z`" :fill="`url(#${gradient})`" />
          <path :d="line.path" stroke="currentColor" stroke-width="2.5" vector-effect="non-scaling-stroke" fill="none" />
        </g>
      </svg>
      <button v-for="day in days" :key="day.date" type="button"
        :class="{ active:day === focus, absent:hours && day.hours == null }"
        :aria-label="day.date + '，' + (hours ? (day.hours == null ? (day.count ? '未填工时' : '无记录') : reading(day) + ' 小时') : day.count + ' 条工作记录') + '，查看日历'"
        @mouseenter="highlighted = day.date" @focus="highlighted = day.date" @blur="highlighted = ''"
        @click="$emit('select', day.date)">
        <i v-if="!hours || day.hours != null" :style="{ bottom:value(day) / peak * 100 + '%' }"/>
        <span>{{ day.date.slice(5) }}</span>
      </button>
    </div>
    <footer><small>{{ days[0]?.date.slice(5) }}</small><span>点击日期查看日历</span><small>{{ days.at(-1)?.date.slice(5) }}</small></footer>
  </section>
</template>

<style scoped>
.rhythm { container-type:inline-size; min-width:0; display:flex; flex-direction:column; gap:6px; padding:18px 22px; border-radius:22px; color:var(--ui-text); background:var(--ui-surface); box-shadow:var(--ui-shadow); }
header, footer, .reading { display:flex; align-items:center; justify-content:space-between; font-size:14px; }
small,footer { font-size:12px; color:var(--ui-muted); }
.reading { justify-content:flex-start; gap:6px; }
.reading span { font-size:13px; margin-left:auto; font-variant-numeric:tabular-nums; }
.reading b { font-size:30px; line-height:1.15; }
.columns { position:relative; display:flex; height:94px; margin:10px 0 26px; border-bottom:1px solid var(--ui-line);
  background:linear-gradient(var(--ui-line),var(--ui-line)) center / 100% 1px no-repeat; }
.trace { position:absolute; inset:0; width:100%; height:100%; color:var(--ui-primary); overflow:visible; }
button { background:none; border:0; cursor:pointer; color:inherit; font:inherit; }
.columns button { position:relative; min-width:0; flex:1; border-radius:6px; padding:0; }
.columns .active::before { content:''; position:absolute; inset:0 50% 0 auto; border-left:1px dashed var(--ui-muted); }
.columns i { position:absolute; left:50%; transform:translate(-50%,50%); width:8px; height:8px;
  border-radius:50%; border:2px solid var(--ui-primary); background:var(--ui-surface); }
.columns span { position:absolute; top:calc(100% + 4px); left:50%; transform:translateX(-50%); font-size:12px; white-space:nowrap; color:var(--ui-muted); }
.columns .active i { width:12px; height:12px; background:var(--ui-primary); box-shadow:0 0 0 5px var(--ui-tint); }
.columns .active span { color:var(--ui-primary); font-weight:600; }
.metric { color:var(--ui-primary); border-radius:10px; padding:5px 14px; font-size:13px; background:var(--ui-tint); }
.metric[aria-pressed=true] { color:white; background:var(--ui-brand); }
.metric[aria-pressed=true]::after { content:' ✓'; }
@media(prefers-reduced-motion:no-preference) {
  .trace { animation:draw-trend .56s var(--ui-ease); }
  .columns i { transition:bottom .28s var(--ui-ease); }
}
@keyframes draw-trend { from { clip-path:inset(-6px 100% -6px 0); } to { clip-path:inset(-6px 0 -6px 0); } }
@media(min-width:961px) { footer small { visibility:hidden; } }
@media(max-width:960px) {
  .columns { margin-bottom:0; height:88px; }
  .columns span { display:none; }
}
@container (max-width:660px) {
  .columns button:nth-of-type(even):not(.active) span,
  .columns:has(:nth-of-type(even).active) button:nth-of-type(odd) span { display:none; }
}
</style>
