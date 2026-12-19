<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps({ rows:{ type:Array, required:true } })

// Match the project ledger's Shanghai calendar, regardless of browser timezone.
const DAY = 86400000
const dayNumber = value => Math.floor((value + 8 * 3600000) / DAY)
const label = day => new Date(day * DAY).toISOString().slice(0,10)
const today = ref(dayNumber(Date.now()))
const shift = ref(0)
const start = computed(() => today.value + shift.value - 4)
const position = deadline => Math.max(0, Math.min(10, dayNumber(deadline) - start.value + 1))
const weekday = day => '周' + '日一二三四五六'[new Date(day*DAY).getUTCDay()]
const selection = ref(null)
const dates = computed(() => {
  const buckets = Array.from({length:11}, (_,i) => {
    const day = start.value + i - 1
    const edge = i === 0 ? '更早' : i === 10 ? '更晚' : ''
    return { day:edge ? null : day, title:edge || label(day), count:0, late:0 }
  })
  for (const row of props.rows) {
    if (!Number.isFinite(row.deadline)) continue
    const bucket = buckets[position(row.deadline)]
    bucket.count++
    if (row.late) bucket.late++
  }
  return buckets
})
const selected = computed(() => dates.value[selection.value])
watch(start, () => { selection.value = null })
watch(selected, bucket => { if (!bucket?.count) selection.value = null })
function navigate(offset) {
  selection.value = null
  shift.value = offset
}
function relation(deadline) {
  const index = position(deadline)
  if (index === 0) return '更早'
  if (index === 10) return '更晚'
  return dayNumber(deadline) === today.value ? '今天' : weekday(dayNumber(deadline))
}
const stamp = value => new Date(value + 8 * 3600000).toISOString().slice(0,16).replace('T',' ')
let timer
onMounted(() => {
  timer = setInterval(() => { today.value = dayNumber(Date.now()) }, 60000)
})
onBeforeUnmount(() => clearInterval(timer))
</script>

<template>
  <section class="schedule" aria-label="项目节点时间轴" @keydown.esc="selection=null">
    <header>
      <strong>{{ label(start) }}　—　{{ label(start+8) }}</strong>
      <small aria-live="polite">
        <template v-if="selected">{{ selected.title }} · {{ selected.count }} 个节点 · {{ selected.late }} 个延期</template>
        <template v-else>各项目的当前关键节点 · 北京时间</template>
      </small>
      <div>
        <button type="button" aria-label="前九天" @click="navigate(shift-9)">←</button>
        <button type="button" @click="navigate(0)">今天</button>
        <button type="button" aria-label="后九天" @click="navigate(shift+9)">→</button>
      </div>
    </header>
    <div class="viewport" tabindex="0" aria-label="按截止日期查看项目">
      <div class="sheet">
        <div class="track ruler">
          <span>项目 / 节点</span>
          <button v-for="({day,title,count,late},i) in dates" type="button" :key="i" :class="{ today:day===today }"
            :disabled="!count" :aria-pressed="selection===i" :aria-current="day===today ? 'date' : undefined"
            :aria-label="title+'，'+count+' 个节点，'+late+' 个延期'" @click="selection=selection===i ? null : i">
            <small>{{ day === today ? '今天' : day == null ? title : weekday(day) }}</small>
            <b>{{ day == null ? i === 0 ? '‹' : '›' : title.slice(8) }}</b>
            <small v-if="count" :class="{ late }">{{ count }} 项</small>
          </button>
        </div>
        <div v-for="row in rows" :key="row.id" class="track line"
          :class="{ matched:Number.isFinite(row.deadline) && selection === position(row.deadline) }">
          <button type="button" class="label" data-action="open-project" :data-project="row.id" :title="row.name">
            <strong>{{ row.name }}</strong>
            <small>{{ row.code }} · {{ row.node || row.state }}</small>
          </button>
          <div class="axis">
            <i v-if="shift===0" class="cursor" :style="{gridColumn:today-start+2}"/>
            <i v-if="selected" class="cursor highlight" :style="{gridColumn:selection+1}"/>
            <button v-if="Number.isFinite(row.deadline)" type="button" class="pin" :class="{alert:row.late}"
              data-action="open-project" :data-project="row.id" :style="{ gridColumn:position(row.deadline)+1 }"
              :title="row.node + ' · ' + stamp(row.deadline)" :aria-label="'打开' + row.name + '，' + row.node + '截止于' + stamp(row.deadline)">
              <span>{{ relation(row.deadline) }} · </span>{{ stamp(row.deadline).slice(5,10) }}
            </button>
            <span v-else class="unscheduled">{{ row.node ? '未设置截止时间' : row.state }}</span>
          </div>
        </div>
      </div>
    </div>
    <footer><i/> 延期节点　·　点日期突出对应项目，点节点或项目名称进入详情</footer>
  </section>
</template>

<style scoped>
.schedule { color:var(--ui-text); border-top:1px solid var(--ui-line); }
header,header div,footer { display:flex; align-items:center; gap:10px; }
header,footer { flex-wrap:wrap; padding:14px 18px; font-size:14px; }
header div { margin-left:auto; gap:3px; }
button { border:none; background:none; cursor:pointer; color:inherit; font:inherit; }
header button { padding:6px 11px; min-height:34px; border-radius:10px; background:var(--ui-subtle); }
small,footer { font-size:12px; color:var(--ui-muted); }
.viewport { overflow:auto; }
.sheet { min-width:820px; }
.track { display:grid; grid-template-columns:minmax(185px,1.25fr) repeat(11,minmax(56px,.46fr)); border-bottom:1px solid var(--ui-line); }
.ruler { text-align:center; font-size:14px; font-weight:600; }
.ruler button { display:grid; grid-template-rows:18px 24px 18px; align-items:center; justify-items:center; padding:7px 0; border-radius:10px 10px 0 0; }
.ruler button b { font-size:17px; }
.ruler button:disabled { cursor:default; }
.ruler button:enabled:is(:hover,:focus-visible),.ruler .today { background:var(--ui-tint); color:var(--ui-primary); }
.ruler button:focus-visible { outline-offset:-2px; }
.ruler .late { color:var(--ui-danger); }
.ruler button[aria-pressed=true]:enabled { background:var(--ui-brand); color:white; }
.ruler button[aria-pressed=true] small { color:inherit; }
.label,.ruler span:first-child { position:sticky; left:0; background:var(--ui-surface); z-index:1; text-align:left; justify-items:start; padding:11px 16px; }
.ruler span:first-child { display:grid; align-items:center; }
.label { display:grid; gap:4px; font-size:14px; }
.label strong,.label small { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.axis { grid-column:2/-1; display:grid; grid-template-columns:repeat(11,1fr); background:linear-gradient(to right,var(--ui-line) 1px,transparent 1px) 0 0/calc(100% / 11) 100%; }
.cursor,.pin { grid-row:1; }
.cursor { background:var(--ui-subtle); border-inline:1px dashed var(--ui-control-line); }
.cursor.highlight { background:var(--ui-tint); border-inline:1px solid var(--ui-control-line); }
.matched .label { box-shadow:inset 3px 0 0 var(--ui-primary); color:var(--ui-primary); }
.matched .axis,.matched .label { background-color:var(--ui-tint); }
.pin { align-self:center; z-index:0; padding:9px 0; margin:0 2px; font:600 12px ui-monospace,monospace; background:var(--ui-brand); color:white; border-radius:11px; box-shadow:0 4px 8px #242e3721; }
.pin.alert { color:#9e2036; background:#ffdce5; }
.unscheduled { grid-area:1/1/2/-1; align-self:center; justify-self:start; margin:0 12px; font-size:13px; color:var(--ui-muted); background:var(--ui-surface); padding:4px; }
footer i { width:9px; height:9px; border-radius:3px; background:#ec526f; }
.label:hover,header button:hover { background:var(--ui-tint); }
.line:hover .axis { background-color:var(--ui-subtle); }
@media(prefers-reduced-motion:no-preference) {
  .pin,.cursor { transition:transform .22s var(--ui-ease); animation:pin-in .36s var(--ui-ease); }
  .pin:hover { transform:translateY(-2px); }
}
@keyframes pin-in { from { opacity:.3; transform:scale(.85); } }
.pin span { display:none; }
@media(max-width:720px) {
  header button,.pin { min-height:44px; }
  .sheet { min-width:0; }
  .ruler { grid-template-columns:repeat(11,minmax(50px,1fr)); overflow:auto; scrollbar-width:thin; }
  .ruler span:first-child,.cursor { display:none; }
  .ruler button { border-radius:10px; }
  .track.line { grid-template-columns:minmax(0,1fr) auto; }
  .label { min-width:0; padding:10px 8px; }
  .axis { display:flex; align-items:center; background:none; padding-right:6px; }
  .pin { padding:8px; }
  .pin span { display:inline; }
  header { gap:6px; padding:10px 8px; }
  header small { width:100%; }
  header div { width:100%; justify-content:space-between; }
  .unscheduled { margin:0; }
  footer { padding:12px 8px; gap:4px; }
}
</style>
