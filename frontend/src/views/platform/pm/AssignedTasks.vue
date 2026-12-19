<script setup>
import { computed, ref, watch } from 'vue'
import MetricDial from '../MetricDial.vue'
import { ArrowRight, Calendar, EditPen, Search } from '@element-plus/icons-vue'
import { stages } from '../workbench'

const props = defineProps({ rows: { type:Array, required:true }, inbox:Boolean })
defineEmits(['open', 'record', 'handle'])
const all = ref(false)
const running = computed(() => props.rows.filter(row => row.status === 'in_progress'))
const status = ref('')
const pending = computed(() => props.rows.length - running.value.length)
watch([() => running.value.length, pending], ([started, waiting]) => {
  if ((!started && status.value === 'in_progress') || (!waiting && status.value === 'pending')) status.value = ''
})
const search = ref('')
const limit = computed(() => props.inbox ? 2 : 3)
const projectFilter = ref('')
const groups = computed(() => {
  const result = new Map()
  for (const row of props.rows) {
    if (row.project_id == null) continue
    const id = String(row.project_id)
    if (!result.has(id)) result.set(id, { id, name: row.project_name, count: 0 })
    result.get(id).count++
  }
  return [...result.values()]
})
watch(groups, list => {
  if (list.length < 2 || !list.some(item => item.id === projectFilter.value)) projectFilter.value = ''
})
const filtering = computed(() => !!(search.value.trim() || projectFilter.value || (props.inbox && status.value)))
function reset() {
  search.value = ''
  projectFilter.value = ''
  status.value = ''
}
const matches = computed(() => {
  const list = status.value ? props.rows.filter(row => row.status === status.value) : props.rows
  if (!all.value && !filtering.value) return list.slice(0, limit.value)
  const text = search.value.trim().toLowerCase()
  return list.filter(row => (!projectFilter.value || String(row.project_id) === projectFilter.value) &&
    (!text || [row.title, row.project_name, stages[row.stage]].some(s => s?.toLowerCase().includes(text))))
})
watch(() => props.rows.length, n => { if (n <= limit.value) { all.value = false; search.value = '' } })
</script>

<template>
  <section class="my-delivery" :class="{ 'inbox-queue': inbox && rows.length }" aria-label="我负责的任务">
    <aside v-if="inbox && rows.length" class="task-index" aria-label="我的交付任务">
      <div class="task-summary">
        <MetricDial :value="running.length" :total="rows.length" aria-hidden="true" />
        <div>
          <small>我的交付任务</small>
          <strong :key="rows.length">{{ rows.length }} 项未完成</strong>
          <span>进行中 {{ running.length }} · 待接收 {{ pending }}</span>
        </div>
      </div>
      <template v-if="groups.length > 1">
        <h2>按项目筛选 <small>未完成任务分布</small></h2>
        <div class="delivery-projects" role="group" aria-label="按项目查看我的交付任务">
          <button v-for="item in groups" :key="item.id" type="button" :aria-pressed="projectFilter === item.id"
            :aria-label="'按项目筛选交付任务，' + item.name + '，' + item.count + ' 项'" :title="item.name + ' · ' + item.count + ' / ' + rows.length + ' 项'"
            @click="projectFilter = projectFilter === item.id ? '' : item.id">
            <span>{{ item.name }}</span><strong>{{ item.count }}</strong>
            <i aria-hidden="true"><b :style="{ width: 100 * item.count / rows.length + '%' }" /></i>
          </button>
        </div>
      </template>
    </aside>
    <div class="delivery-body">
      <div class="delivery-head">
        <h2>我负责的任务 <span>{{ rows.length }}</span></h2>
        <small v-if="!inbox" class="delivery-scope">当前项目与阶段范围 · 不限日期</small>
        <label v-else-if="rows.length > limit" class="task-search">
          <Search aria-hidden="true" />
          <input v-model="search" class="delivery-search" type="search" placeholder="搜索任务、项目或阶段"
            aria-label="搜索我负责的任务" @keydown.esc="search = ''" />
        </label>
        <button v-if="inbox && filtering" class="delivery-link reset-tasks" type="button" @click="reset">清除筛选</button>
        <button v-else-if="rows.length > limit" class="delivery-link" type="button" :aria-expanded="all" @click="all = !all; search = ''">
          {{ all ? '收起' : '查看全部' }} <ArrowRight />
        </button>
      </div>
      <input v-if="!inbox && all" v-model="search" class="delivery-search" type="search"
        placeholder="搜索任务、项目或阶段" aria-label="搜索我负责的任务" @keydown.esc="search = ''" />
      <div v-if="running.length || (inbox && rows.length)" class="delivery-switch" role="group" aria-label="按任务状态筛选">
        <button type="button" :aria-pressed="!status" @click="status = ''">全部任务</button>
        <button v-if="inbox" type="button" :aria-pressed="status === 'pending'" :disabled="!pending"
          @click="status = status === 'pending' ? '' : 'pending'">待接收 · {{ pending }}</button>
        <button type="button" :class="{ 'task-wave': inbox }" :aria-pressed="status === 'in_progress'" :disabled="!running.length"
          @click="status = inbox && status === 'in_progress' ? '' : 'in_progress'">进行中 · {{ running.length }}</button>
        <p v-if="inbox && filtering" class="delivery-hint" role="status">当前筛选显示 {{ matches.length }} 项</p>
      </div>
      <p v-if="!inbox && rows.length && filtering" class="delivery-hint" role="status">当前筛选显示 {{ matches.length }} 项 <button type="button" class="reset-tasks" @click="reset">清除筛选</button></p>
      <p v-if="!matches.length" class="delivery-hint">{{ rows.length ? '没有匹配的任务，请调整筛选条件。' : '当前范围内没有你负责的未完成任务。如需分派，请联系项目负责人。' }}</p>
      <ul v-else :key="status + all + projectFilter" :class="{ 'delivery-expanded': all || filtering }">
        <li v-for="(row,i) in matches" :key="row.key" :class="{ 'focus-next':inbox && i===0 }">
          <span class="delivery-state" :class="{ running: row.status === 'in_progress' }">{{ row.status === 'in_progress' ? '进行中' : '待接收' }}</span>
          <button class="delivery-title" type="button" @click="$emit('open', row)">
            <strong>{{ row.title }}</strong>
            <small>{{ row.project_name }} · {{ row.stage === 'project' ? '项目收尾' : stages[row.stage] || row.stage }}{{ row.planned ? ' · 阶段未启动' : '' }}</small>
          </button>
          <time v-if="row.due_at" :datetime="row.due_at.slice(0,10)"><Calendar v-if="inbox" aria-hidden="true" />{{ row.due_at.slice(0,10) }} 截止</time>
          <div class="delivery-actions">
            <button class="delivery-record" type="button" :aria-label="'记录进展 · ' + row.title" @click="$emit('record', row)"><EditPen />记录进展</button>
            <button v-if="inbox" class="delivery-handle" type="button" @click="$emit('handle',row)">
              {{ row.status === 'pending' ? '接收并开始' : '提交成果' }}
            </button>
          </div>
        </li>
      </ul>
      <p v-if="inbox && rows.length && !filtering" class="delivery-guide">记录进展后，可在下方的工作记录待办中跟进。</p>
    </div>
  </section>
</template>

<style scoped>
.my-delivery { background:var(--ui-surface); color:var(--ui-text); border:1px solid var(--ui-line); border-radius:var(--ui-raised-radius); padding:12px 20px 6px; min-width:0; box-shadow:var(--ui-shadow); }
.delivery-head, .delivery-head h2, .my-delivery button, .my-delivery li { display:flex; align-items:center; gap:8px; }
.delivery-head { flex-wrap:wrap; min-height:36px; }
.delivery-scope { font-size:12px; color:var(--ui-muted); }
.delivery-link { margin-inline-start:auto; }
.delivery-head h2 { font-size:16px; margin:0; }
.delivery-head span { font-size:13px; color:var(--ui-primary); background:var(--ui-tint); padding:2px 8px; border-radius:20px; }
.my-delivery button { cursor:pointer; font:inherit; border:none; background:transparent; padding:0; min-height:36px; color:var(--ui-primary); font-size:14px; }
.my-delivery button:hover { color:var(--ui-primary-hover); }
.my-delivery svg { width:15px; height:15px; }
.my-delivery ul { margin:6px 0 0; padding:0; list-style:none; }
.delivery-switch { display:flex; gap:5px; padding:6px 0; }
.my-delivery .delivery-switch button { padding:0 12px; font-size:13px; color:var(--ui-muted); border-radius:9px; }
.my-delivery .delivery-switch [aria-pressed=true] { background:var(--ui-tint); color:var(--ui-primary); font-weight:600; }
.my-delivery .delivery-record { flex-shrink:0; }
.my-delivery .running { background:var(--ui-success-bg); color:var(--ui-success); }
@media(prefers-reduced-motion:no-preference) {
  .my-delivery ul { animation:tasks-in .23s var(--ui-ease); }
  .delivery-record { transition:transform .16s ease, background-color .16s ease; }
  .delivery-record:active { transform:scale(.96); }
}
@keyframes tasks-in { from { opacity:.35; transform:translateY(5px); } }
.delivery-expanded { overflow-y:auto; max-height:min(54vh,520px); }
.my-delivery li { border-top:1px solid var(--ui-line); padding:9px 0; gap:16px; flex-wrap:wrap; }
.my-delivery li:hover { background:var(--ui-subtle); }
.delivery-state { color:var(--ui-muted); background:var(--ui-subtle); padding:4px 9px; border-radius:6px; font-size:12px; }
.running { color:var(--ui-primary); background:var(--ui-tint); }
.my-delivery .delivery-title { min-width:0; flex:1; flex-direction:column; align-items:flex-start; text-align:left; gap:4px; color:var(--ui-text); overflow-wrap:anywhere; }
.delivery-title:hover strong { color:var(--ui-primary); text-decoration:underline; }
.delivery-title small, .delivery-hint, time { font-size:13px; color:var(--ui-muted); }
.delivery-hint { padding:3px 0 9px; margin:0; }
.my-delivery .delivery-record { padding:0 12px; border-radius:8px; background:var(--ui-tint); }
.my-delivery .delivery-record:hover { color:var(--ui-on-primary); background:var(--ui-primary); }
.delivery-search { width:100%; padding:8px 12px; background:var(--ui-surface); color:inherit; border:1px solid var(--ui-control-line); border-radius:8px; }
@media (max-width:720px) {
  .delivery-scope { order:3; width:100%; }
  .my-delivery { padding:10px 12px 5px; }
  .my-delivery li { display:grid; grid-template-columns:1fr auto; gap:6px; }
  .delivery-title { grid-column:1/-1; grid-row:1; }
  .delivery-state { justify-self:start; }
  .my-delivery button { min-height:44px; }
  .delivery-actions { grid-column:1/-1; justify-content:flex-end; }
  .my-delivery .delivery-title { grid-row:1; grid-column:1/-1; }
}
.delivery-body { display:contents; }
.inbox-queue {
  display:grid; grid-template-columns:min(100%,clamp(265px,24%,330px)) minmax(0,1fr);
  padding:0; container-type:inline-size;
}
.task-index {
  min-width:0; border-radius:var(--ui-raised-radius) 0 0 var(--ui-raised-radius);
  background:linear-gradient(155deg,var(--ui-tint),var(--ui-subtle) 70%);
  padding:16px; font-variant-numeric:tabular-nums;
}
.task-summary { display:flex; align-items:center; gap:12px; }
.task-summary .metric-dial { --dial-size:80px; --dial-font:18px; }
.task-summary .metric-dial::after { content:'进行中'; font-size:12px; color:var(--ui-muted); position:absolute; bottom:21%; }
.task-summary .metric-dial :deep(b) { margin-top:-14px; }
.task-summary > div { display:grid; gap:3px; font-size:12px; color:var(--ui-muted); }
.task-summary small { font-size:13px; }
.task-summary strong { font-size:23px; line-height:1.35; color:var(--ui-text); }
.task-index h2 { display:flex; align-items:baseline; justify-content:space-between; gap:8px; margin:16px 8px 2px; font-size:14px; }
.task-index h2 small { font-size:12px; color:var(--ui-muted); font-weight:400; }
.delivery-projects { display:grid; gap:2px; max-height:212px; overflow:auto; padding:3px; }
.delivery-projects button {
  --ink:var(--ui-primary); display:grid; grid-template-columns:minmax(0,1fr) auto; gap:6px 10px;
  padding:7px 9px; min-width:0; color:var(--ui-text); text-align:left; border-radius:10px;
}
.delivery-projects button:nth-child(3n+2) { --ink:#0082ac; }
.delivery-projects button:nth-child(3n) { --ink:#8158d8; }
.delivery-projects button:hover { background:var(--ui-surface); }
.delivery-projects button[aria-pressed=true] { background:var(--ui-surface); box-shadow:inset 0 0 0 1.5px var(--ink); font-weight:600; }
.delivery-projects span { white-space:nowrap; text-overflow:ellipsis; overflow:hidden; }
.delivery-projects strong { font-size:16px; }
.delivery-projects i { grid-column:1/-1; border-radius:8px; background:var(--ui-line); height:5px; }
.delivery-projects b { display:block; background:var(--ink); border-radius:inherit; height:100%; }
.inbox-queue .delivery-body { display:block; padding:18px 22px 12px; min-width:0; }
.inbox-queue .delivery-head { gap:16px; }
.inbox-queue .delivery-link { flex:none; min-width:80px; justify-content:flex-end; }
.inbox-queue .delivery-link[aria-expanded=true] svg { transform:rotate(-90deg); }
.task-search { display:flex; align-items:center; position:relative; margin-left:auto; width:min(46%,340px); }
.task-search svg { position:absolute; z-index:1; left:13px; pointer-events:none; color:var(--ui-muted); }
.inbox-queue .task-search .delivery-search { min-height:40px; border-radius:12px; padding-left:36px; color:var(--ui-text); font:inherit; font-size:14px; }
.task-search input:focus-visible { border-color:var(--ui-primary); box-shadow:0 0 0 3px var(--ui-tint); }
.task-search + .delivery-link { margin-left:0; }
.inbox-queue .delivery-switch { padding:12px 0 6px; align-items:center; flex-wrap:wrap; }
.inbox-queue .delivery-switch button:disabled { cursor:default; }
.inbox-queue .delivery-switch .delivery-hint { padding:0; margin-left:auto; }
.delivery-hint .reset-tasks { display:inline-flex; padding-inline:10px; color:var(--ui-primary); }
.delivery-guide { font-size:13px; color:var(--ui-muted); margin:4px 0 0; }
.inbox-queue li { padding:14px 9px; gap:12px; }
.inbox-queue time { display:inline-flex; align-items:center; gap:6px; font-variant-numeric:tabular-nums; }
.inbox-queue :is(ul,button,input):focus-visible { outline:2px solid var(--ui-primary); outline-offset:1px; }
.inbox-queue .delivery-title { flex-basis:160px; }
.inbox-queue .delivery-expanded { padding-inline:3px; }
@media(prefers-reduced-motion:no-preference) {
  .delivery-projects b { transform-origin:left; animation:fill-share .5s var(--ui-ease); transition:width .28s var(--ui-ease); }
  .delivery-projects button, .delivery-switch button { transition:background-color .16s, box-shadow .16s; }
  .delivery-link svg { transition:transform .2s var(--ui-ease); }
  .task-summary strong { animation:tasks-in .32s var(--ui-ease); }
}
@keyframes fill-share { from { transform:scaleX(0); } }
@container (max-width:960px) {
  .task-index, .inbox-queue .delivery-body { grid-column:1/-1; }
  .task-index {
    display:flex; align-items:center; gap:18px; border-inline:none; border-bottom:1px solid var(--ui-line);
    border-radius:var(--ui-raised-radius) var(--ui-raised-radius) 0 0;
  }
  .task-summary { flex:none; }
  .task-index h2 { display:none; }
  .delivery-projects { display:flex; flex:1; gap:6px; }
  .delivery-projects button { flex:1; min-width:min(174px,85%); }
}
@container (max-width:705px) {
  .task-index { display:grid; grid-template-columns:minmax(0,1fr); gap:8px; padding:12px; }
  .delivery-projects { display:grid; max-height:142px; gap:0; }
  .delivery-projects button { grid-template-columns:minmax(0,1fr) 30% auto; min-width:0; }
  .delivery-projects i { grid-area:1/2; }
  .delivery-projects strong { min-width:2ch; text-align:right; }
  .inbox-queue .delivery-body { padding:12px; }
  .inbox-queue .delivery-head { gap:8px; }
  .task-search { order:3; width:100%; }
  .task-search + .delivery-link { margin-left:auto; }
  .inbox-queue li { display:grid; grid-template-columns:1fr auto; gap:8px; padding:12px 6px; }
  .inbox-queue .delivery-title { grid-column:1/-1; grid-row:1; }
  .inbox-queue .delivery-state { justify-self:start; }
  .inbox-queue .delivery-actions { grid-column:1/-1; justify-content:flex-end; }
  .inbox-queue .delivery-switch { gap:3px; }
  .inbox-queue .delivery-switch button { padding-inline:7px; }
  .inbox-queue button, .inbox-queue .task-search .delivery-search { min-height:44px; }
}
@container (min-width:345px) and (max-width:705px) {
  .inbox-queue li:not(:has(time)) .delivery-actions { grid-column:2; }
}
.delivery-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.my-delivery .delivery-handle { background:var(--ui-primary); color:var(--ui-on-primary); border-radius:9px; padding:0 14px; font-weight:600; }
.my-delivery .delivery-handle:hover { background:var(--ui-primary-hover); }
@media(prefers-reduced-motion:no-preference) {
  .my-delivery li { transition:background-color .18s; }
}
.my-delivery li:focus-within { background:var(--ui-subtle); }
.my-delivery li.focus-next {
  border-top-color:transparent; border-radius:12px; padding-inline:9px;
  background:linear-gradient(105deg,var(--ui-tint),var(--ui-surface));
}
.focus-next .delivery-title strong { color:var(--ui-primary-hover); }
.my-delivery .delivery-state { display:inline-flex; align-items:center; gap:5px; }
.delivery-state::before { content:''; width:6px; height:6px; border-radius:50%; background:currentColor; }
.my-delivery .delivery-state.running { color:var(--ui-primary-hover); background:var(--ui-tint); }
@media(prefers-reduced-motion:no-preference) {
  .delivery-state.running::before { animation:started .56s var(--ui-ease); }
}
@keyframes started { from { box-shadow:0 0 0 6px #377aff52; } }
</style>
