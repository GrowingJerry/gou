<script setup>
import { computed, ref, watch } from 'vue'
import { ArrowRight, EditPen, Search, View } from '@element-plus/icons-vue'
import { stages } from './workbench'
const props = defineProps({ title: String, rows: Array, total: Number, full: Boolean, showVoided: Boolean, loadMore: Boolean, busy: Boolean })
const query = ref('')
const category = ref('')
const filters = [
  { id:'editable', label:'可更正', accepts:row => row.can_edit },
  { id:'missing', label:'未填工时', accepts:row => row.hours == null && !row.voided_at },
]
const shortcuts = computed(() => !props.full ? [] : filters.map(filter => ({
  ...filter, count:props.rows.filter(filter.accepts).length,
})))
const active = computed(() => shortcuts.value.find(filter => filter.id === category.value))
watch(active, filter => { if (!filter?.count) category.value = '' })
const term = computed(() => props.full && query.value.trim().toLowerCase())
const matches = computed(() => {
  const list = active.value ? props.rows.filter(active.value.accepts) : props.rows
  return !term.value ? list : list.filter(row =>
    [row.person, row.project_name, stages[row.stage], row.content, row.outcome, row.task, row.work_date]
      .some(value => value?.toLowerCase().includes(term.value)))
})
const emit = defineEmits(['all', 'detail', 'project', 'task', 'voided', 'more'])
</script>

<template>
  <section class="wb-panel" :class="{ 'log-ledger': full }">
    <header class="wb-panel-head"><h2>{{ title }}</h2>
      <div v-if="full" class="log-tools">
        <label class="log-search search"><Search aria-hidden="true" />
          <input v-model="query" type="search" aria-label="搜索已加载工作记录" :placeholder="loadMore ? '搜索已加载的记录' : '搜索人员、项目、工作内容'" @keydown.esc="query = ''"/>
        </label>
        <label class="wb-check"><input :checked="showVoided" type="checkbox" @change="emit('voided', $event.target.checked)" />显示作废记录</label>
      </div>
      <button v-else class="wb-text" @click="emit('all')">查看全部 <ArrowRight /></button>
    </header>
    <div v-if="full && (rows.length || term)" class="log-shortcuts">
      <div role="group" aria-label="筛选已加载的工作记录">
        <button type="button" :aria-pressed="!category" @click="category = ''">已加载 <b>{{ rows.length }}</b></button>
        <button v-for="filter in shortcuts" :key="filter.id" type="button" :aria-pressed="category === filter.id"
          :disabled="!filter.count" :title="filter.id === 'missing' ? '仅统计未作废记录' : undefined"
          @click="category = category === filter.id ? '' : filter.id">{{ filter.label }} <b>{{ filter.count }}</b></button>
      </div>
      <p v-if="term || active" class="log-matches" role="status">
        匹配 {{ matches.length }} 条{{ loadMore ? '，可在下方加载更多' : '' }}
        <button type="button" class="wb-text" @click="query = ''; category = ''">{{ active ? '清除筛选' : '清除搜索' }}</button>
      </p>
    </div>
    <div v-if="matches.length" class="wb-table-scroll" tabindex="0" aria-label="工作记录列表">
      <table class="wb-table worklog-table">
        <thead><tr><th scope="col">日期 / 人员</th><th scope="col">工作内容 / 成果</th><th scope="col">项目 / 阶段</th><th scope="col">关联任务</th><th scope="col">工时 / 状态</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="row in matches" :key="row.id" :class="{ 'voided-entry': row.voided_at }">
          <td>
            <div v-if="full" class="log-identity">
              <time class="log-date" :datetime="row.work_date"><span>{{ row.work_date.slice(0,7).replace('-', '.') }}</span><strong>{{ row.work_date.slice(8,10) }}</strong></time>
              <span>{{ row.person }}</span>
            </div>
            <template v-else><time class="log-date" :datetime="row.work_date">{{ row.work_date.replaceAll('-', '.') }}</time><small>{{ row.person }}</small></template>
          </td>
          <td><button class="wb-text" @click="emit('detail', row)">{{ row.content }}</button><small v-if="row.outcome" class="log-outcome">{{ row.outcome }}</small></td>
          <td><button class="wb-text" @click="emit('project', row.project_id)">{{ row.project_name }}</button><small>{{ stages[row.stage] }}</small></td>
          <td><button v-if="row.task_id || row.pm_task_id" class="wb-text" @click="emit('task', row)">{{ row.task }}</button><span v-else>{{ row.task || '不关联任务' }}</span></td>
          <td><span class="log-hours" :class="{ missing: row.hours == null }">{{ row.hours == null ? '未填写' : `${Number(row.hours)} 小时` }}</span><small class="log-state" :class="{ voided:row.voided_at }">{{ row.voided_at ? '已作废' : '有效记录' }}</small></td>
          <td>
            <button type="button" class="wb-text log-action" :class="{ editable: row.can_edit }" @click="emit('detail', row)">
              <component v-if="full" :is="row.can_edit ? EditPen : View" aria-hidden="true" />
              {{ row.can_edit ? '查看 / 更正' : '查看' }}
            </button>
          </td>
        </tr></tbody>
      </table>
    </div>
    <p v-else-if="!term" class="wb-empty" role="status">{{ busy ? '正在加载工作记录…' : '当前筛选范围内没有工作记录' }}</p>
    <footer class="wb-panel-foot"><small role="status" aria-atomic="true">{{ total }} 条记录 · 工时只汇总实际填写值；任务状态单独维护</small>
      <button v-if="loadMore" class="wb-button" :disabled="busy" @click="emit('more')">{{ busy ? '加载中…' : '加载更多' }}</button>
    </footer>
  </section>
</template>

<style scoped>
@media (max-width: 767px) {
  .worklog-table { min-width: 0; }
  .worklog-table thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .worklog-table tbody, .worklog-table tr { display: block; }
  .worklog-table tr { padding: 12px 16px; border-bottom: 1px solid var(--wb-line); }
  .worklog-table td { display: block; width: auto; border: 0; padding: 2px 0; overflow-wrap: anywhere; }
  .worklog-table td small { display: inline; margin-inline-start: 8px; }
  .worklog-table td .wb-text { display: inline; }
}
.wb-panel-head,.log-tools { display:flex; align-items:center; flex-wrap:wrap; gap:12px; }
.log-search { display:flex; gap:8px; align-items:center; color:var(--ui-muted); border-radius:11px; background:var(--ui-subtle); padding-inline:12px; border:1px solid var(--ui-line); }
.log-search:focus-within { border-color:var(--ui-primary); box-shadow:0 0 0 3px var(--ui-tint); }
.log-search svg { width:16px; flex:none; }
.log-search input[type=search] { min-height:38px; width:15em; max-width:55vw; border:none; padding:0; outline:none; font:inherit; font-size:13px; background:transparent; color:var(--ui-text); }
.log-ledger { container-type:inline-size; }
.log-ledger .wb-panel-head { min-height:0; padding-block:16px 10px; border:0; }
.log-shortcuts, .log-shortcuts [role=group], .log-matches { display:flex; align-items:center; flex-wrap:wrap; gap:4px; }
.log-shortcuts { justify-content:space-between; padding:0 18px 10px; border-bottom:1px solid var(--ui-line); }
.log-shortcuts [role=group] button {
  display:inline-flex; align-items:center; gap:7px; padding:0 10px; min-height:34px;
  border:0; border-radius:9px; background:none; color:var(--ui-muted); font:inherit; font-size:13px; cursor:pointer;
}
.log-shortcuts [role=group] button:disabled { cursor:default; }
.log-shortcuts [role=group] button:not(:disabled):hover { background:var(--ui-subtle); color:var(--ui-primary); }
.log-shortcuts [role=group] button[aria-pressed=true] { background:var(--ui-tint); color:var(--ui-primary); font-weight:600; }
.log-shortcuts b { font-variant-numeric:tabular-nums; font-size:14px; }
.log-matches { margin:0; gap:12px; font-size:13px; color:var(--ui-muted); min-height:34px; }
.log-ledger button:focus-visible { outline:2px solid var(--ui-primary); outline-offset:2px; }
.log-ledger .worklog-table td { vertical-align:middle; overflow-wrap:anywhere; }
.log-ledger .worklog-table tbody tr:hover { background:var(--ui-subtle); }
.log-identity { display:flex; align-items:center; gap:10px; font-size:13px; overflow-wrap:anywhere; }
.log-identity .log-date {
  display:grid; gap:1px; justify-items:center; padding:6px 8px; border:1px solid var(--ui-line);
  border-radius:11px; background:var(--ui-subtle); color:var(--ui-muted); font-variant-numeric:tabular-nums;
  line-height:1.15; font-size:12px; white-space:nowrap;
}
.log-date strong { font-size:20px; font-weight:650; color:var(--ui-primary); }
.log-ledger .wb-table small { font-size:13px; }
.log-hours { white-space:nowrap; font-variant-numeric:tabular-nums; }
.log-ledger .log-hours { font-weight:600; }
.log-hours.missing { color:var(--ui-warning); }
.log-ledger .worklog-table :is(.log-action, .log-state) { white-space:nowrap; }
.log-ledger .worklog-table .log-action { display:inline-flex; align-items:center; gap:6px; min-height:38px; text-decoration:none; }
.log-ledger .log-action svg { width:16px; height:16px; flex:none; }
.log-ledger .worklog-table .log-action:not(.editable):not(:hover) { color:var(--ui-muted); background:var(--ui-subtle); }
.log-ledger .worklog-table .voided-entry { background:var(--ui-subtle); }
.log-ledger .voided-entry .log-date strong { color:var(--ui-muted); }
.log-ledger .voided-entry td:nth-child(2) button { text-decoration:line-through; }
@media(prefers-reduced-motion:no-preference) {
  .log-ledger button, .log-ledger tr { transition:background-color .16s, color .16s; }
  .log-matches { animation:match-in .22s var(--ui-ease); }
}
@keyframes match-in { from { transform:translateY(3px); opacity:.45; } }
.worklog-table small.log-state { color:var(--ui-success); }
.worklog-table small.log-state::before { content:''; display:inline-block; width:6px; height:6px; background:currentColor; margin:0 5px 2px 0; border-radius:50%; }
.worklog-table small.log-state.voided { color:var(--ui-muted); }
.worklog-table td:nth-child(2) .wb-text { color:var(--ui-text); font-weight:600; }
.worklog-table td:last-child .wb-text { background:var(--ui-tint); padding:6px 10px; border-radius:9px; }
.worklog-table td:last-child .wb-text:hover { background:var(--ui-primary); color:var(--ui-on-primary); }
@media(max-width:720px) {
  .log-tools { width:100%; gap:6px; }
  .log-search { flex:auto; }
  .log-search input[type=search] { flex:1; min-height:42px; }
}
@container (max-width:960px) {
  .log-ledger .worklog-table :is(th,td) { padding-inline:10px; }
  .log-identity { flex-direction:column; gap:4px; }
}
@container (max-width:795px) {
  .log-ledger .worklog-table { min-width:0; }
  .log-ledger .worklog-table thead { position:absolute; width:1px; height:1px; overflow:hidden; clip-path:inset(50%); }
  .log-ledger .worklog-table tbody { display:block; }
  .log-ledger .worklog-table tr {
    display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:center;
    gap:6px; padding:12px 16px; border-bottom:1px solid var(--ui-line);
  }
  .log-ledger .worklog-table tbody tr td { display:block; grid-column:1/-1; width:auto; padding:0; border:0; }
  .log-ledger .worklog-table tbody tr td:first-child { grid-column:1; }
  .log-identity { flex-direction:row; gap:8px; }
  .log-ledger .worklog-table tbody tr td:last-child { grid-row:1; grid-column:2; }
  .log-ledger .worklog-table .wb-text { display:inline-flex; min-height:44px; }
  .log-ledger .worklog-table td small { display:inline; margin:0 0 0 8px; }
  .log-ledger .worklog-table td .log-outcome { display:block; margin:0; }
  .log-ledger .worklog-table tbody tr td:nth-child(5) { display:flex; align-items:center; }
  .log-shortcuts { padding-inline:10px; }
  .log-shortcuts [role=group] button, .log-matches button { min-height:44px; padding-inline:6px; }
  .log-ledger .wb-panel-foot { flex-wrap:wrap; }
}
</style>
