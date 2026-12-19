<script setup>
import { phaseCountdown } from './pm/phases'
import { selectProjectBrief } from './pm/projectBrief'
import { linkedTaskLocation, stageLocation } from './pmRoutes'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { ArrowRight, Bell, Bottom, Calendar, Clock, DataAnalysis, EditPen, Grid, List, Plus, Refresh, Top, Warning } from '@element-plus/icons-vue'
import { taskWorkLogs, workspace, workLog } from '@/api/platform'
import { useUserStore } from '@/stores/user'
import WorkbenchCalendar from './WorkbenchCalendar.vue'
import ProjectWorkspace from './ProjectWorkspace.vue'
import WorkLogDialog from './WorkLogDialog.vue'
import WorkLogTable from './WorkLogTable.vue'
import { calendarDays, dateRange, dayKey, matchesWorkLogFilters, monthRange, offset, recordTaskOptions, stages, taskStates, toDay } from './workbench'
import './workbench.css'
import DeliveryPulse from './DeliveryPulse.vue'
import AssignedTasks from './pm/AssignedTasks.vue'
import { assignedWorkspace } from './pm/assigned'
import RecordRhythm from './RecordRhythm.vue'

const props = defineProps({ projects: Array, loading: Boolean, loadError: Boolean, invalidProject: Boolean })
const emit = defineEmits(['retry-projects'])
const route = useRoute(), router = useRouter(), user = useUserStore()
const tabs = [
  ['workspace', '总览', Grid, '查看负责的任务，记录进展或跟进复核。'],
  ['todos', '我的待办', Bell, '查看我负责的任务和由工作记录产生的待办。'],
  ['calendar', '工作日历', Calendar, '按日期查看工作与计划，点击事件继续办理。'],
  ['analytics', '数据分析', DataAnalysis, '从实际记录与任务状态，了解进展和工作分布。'],
  ['records', '工作记录', List, '集中查看工作过程，保留每次更正与来源。'],
]
const compact = ref(false)
const modes = [['progress', '项目进度', Grid], ['team', '团队日历', Calendar], ['quick', '快速记录', EditPen]]
const fallback = { rows: [], total: 0, metrics: {}, trend: {}, task_states: {}, projects: [], project_options: [], writable_project_ids: [], blockers: [], tasks: [], events: [], daily: [], calendar_rows: [], calendar_total: 0, people: [], people_counts: [], team: false }
const now = new Date(), today = dayKey(now)
const requestedStage = () => Object.hasOwn(stages, route.query.stage) ? route.query.stage : ''
const filters = ref({ person: '', stage: requestedStage(), ...monthRange(now) })
watch(() => route.query.stage, () => { filters.value.stage = requestedStage() })
const calendarDay = ref(today), calendarMode = ref('day')
const showVoided = ref(false), data = ref(fallback), loadingData = ref(false), exporting = ref(false), error = ref(''), info = ref('')
const loadingMore = ref(false), retryMore = ref(false)
const nextPage = ref(1), workbench = ref(null)
const mode = ref('progress'), draft = ref(''), modal = ref(null), related = ref(null), dialogKey = ref(0)
const projectDrafts = new Map()
const account = computed(() => data.value.people.find((p) => p.id === user.user?.id)?.name || user.user?.username || '当前用户')
const personOptions = computed(() => {
  const people = [...data.value.people, ...(data.value.pm_people || [])]
  const counts = new Map()
  for (const p of people) counts.set(p.name, (counts.get(p.name) || 0) + 1)
  return people.filter(p => p.id !== user.user?.id).map(p => ({...p, label:counts.get(p.name) > 1 ? `${p.name}（#${p.id}）` : p.name}))
})
const selectedPerson = computed({
  get: () => filters.value.person || (data.value.team ? 'all' : String(user.user?.id || '')),
  set: value => { filters.value.person = value },
})
const projectId = computed(() => String(route.query.project || ''))
const taskFilter = computed(() => typeof route.query.task === 'string' && /^[1-9]\d{0,9}$/.test(route.query.task) ? route.query.task : '')
const tab = computed(() => tabs.some(([key]) => key === route.query.tab) ? route.query.tab : 'workspace')
const activeTab = computed(() => tabs.find(([key]) => key === tab.value))
watch(tab, () => workbench.value?.closest('main')?.scrollTo({ top: 0, left: 0 }), { flush: 'post' })
const calDays = computed(() => calendarDays(calendarDay.value, calendarMode.value))
const params = computed(() => ({
  ...filters.value, project: projectId.value, task: taskFilter.value, voided: tab.value === 'records' && showVoided.value ? '1' : '',
  cal_start: calDays.value[0], cal_end: calDays.value.at(-1),
}))
const periodDays = computed(() => {
  const defaults = monthRange(now)
  const byDay = new Map(data.value.daily.map(item => [item.date, item]))
  return dateRange(filters.value.start || defaults.start, filters.value.end || defaults.end)
    .map(date => byDay.get(date) || { date, count: 0, hours: null })
})
const days = computed(() => periodDays.value.filter(({ date }) => date <= today).slice(-14))
const trendMax = computed(() => Math.max(1, ...days.value.map(({ count }) => count)))
const stats = computed(() => {
  const m = data.value.metrics
  return [
    ['records', '有效工作记录', m.count ?? 0, `${m.people ?? 0} 位记录人 · 所选日期范围`, List],
    ['verified', '已独立验证任务', m.verified ?? 0, `${m.tasks ?? 0} 项日期范围内任务 · 依据实际状态`, Grid],
    ['hours', '已填写工时', Number(m.hours || 0), `${m.filled ?? 0} 条已填 · ${(m.count ?? 0) - (m.filled ?? 0)} 条未填`, Clock, '小时'],
    ['reviews', '待复核交付任务', data.value.pm_review_count ?? 0, '所选人员和阶段 · 当前已提交的交付成果', Warning],
  ]
})
const totalRows = computed(() => data.value.total)
const canRecord = computed(() => !props.loading && !props.loadError && !loadingData.value && writableProjects.value.length > 0)
const myTasks = computed(() => assignedWorkspace(data.value, user.user?.id, projectId.value, filters.value.stage))
const overviewCaption = computed(() => {
  if (tab.value !== 'workspace' || mode.value !== 'progress' || taskFilter.value ||
      loadingData.value || error.value || !['all', String(user.user?.id)].includes(selectedPerson.value) ||
      !myTasks.value.length) return activeTab.value[3]
  const running = myTasks.value.filter(task => task.status === 'in_progress').length
  return `我的任务 · ${myTasks.value.length - running} 项待接收，${running} 项进行中`
})
const filterSummary = computed(() => {
  const { stage, start, end } = filters.value
  const project = data.value.project_options.find(p => String(p.id) === projectId.value)
  const person = personOptions.value.find(p => String(p.id) === selectedPerson.value)
  return [project?.name || (projectId.value ? '所选项目' : '全部项目'), stages[stage],
    selectedPerson.value === 'all' ? '全部人员' : person?.label || '本人',
    (start || '不限') + ' 至 ' + (end || '不限')].filter(Boolean).join(' · ')
})
const taskLabels = computed(() => Object.entries(data.value.task_states).map(([key, n]) => [taskStates[key], n]))
const writableProjects = computed(() => {
  const ids = new Set(data.value.writable_project_ids || [])
  return data.value.project_options.filter(p => ids.has(p.id) && (!projectId.value || String(p.id) === projectId.value))
})
const recordTasks = computed(() => {
  const entry = modal.value?.value === 'correct' ? modal.value.entry : null
  const otherAuthor = entry && entry.person_id !== user.user?.id ? entry : null
  return recordTaskOptions([...data.value.tasks, ...(data.value.pm_tasks || [])], otherAuthor)
})
const pmReviews = computed(() => data.value.pm_reviews || [])
const showAllReviews = ref(false)
const deliveryPercent = item => item?.percent == null ? '—' : `${item.percent}%`
const example = computed(() => {
  const project = writableProjects.value.find(p => String(p.id) === projectId.value) || writableProjects.value[0]
  return project ? `今天在${project.name}完成配置项测试，用时 2 小时；成果：补齐核对记录。` : ''
})
const loadingTaskLogs = ref(false)
let loadSequence = 0, detailSequence = 0, exportSequence = 0

function pickTab(value) {
  const { tab: _old, ...query } = route.query
  if (value !== 'workspace') query.tab = value
  if (value !== tab.value) return router.push({ query })
}
async function openStat(key) {
  const destination = ({
    records: ['records', 'workbench-record-list'],
    verified: ['analytics', 'workbench-analysis-tables'],
    hours: ['analytics', 'workbench-analysis-hours'],
    reviews: ['workspace', 'workbench-reviews'],
  })[key]
  if (!destination) return
  if (key === 'reviews') {
    mode.value = 'progress'
    showAllReviews.value = true
  }
  await pickTab(destination[0])
  await nextTick()
  if (destination[0] === 'analytics') document.getElementById('workbench-analysis-tables')?.setAttribute('open', '')
  document.getElementById(destination[1])?.scrollIntoView?.({ block: 'start' })
}
function tabKey(event, index) {
  const delta = { ArrowRight: 1, ArrowLeft: -1 }[event.key]
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
    : delta ? (index + delta + tabs.length) % tabs.length : null
  if (next === null) return
  event.preventDefault()
  const id = tabs[next][0]
  pickTab(id)
  document.getElementById(`workbench-tab-${id}`)?.focus()
}
function setProject(id) {
  const { project, task, ...query } = route.query
  if (id) query.project = String(id)
  filters.value.person = ''
  return router.push({ query })
}
function setStage(stage) {
  const query = { ...route.query }
  if (stage) query.stage = stage
  else delete query.stage
  router.replace({ query })
}
function resetFilters() {
  const { project, task, stage, ...query } = route.query
  filters.value = { person: '', stage: '', ...monthRange(now) }
  calendarDay.value = today
  showVoided.value = false
  router.push({ query })
}
function openDay(date) {
  navigateCalendar(date, 'day')
  pickTab('calendar')
}
function navigateCalendar(date, view = calendarMode.value) {
  const dates = calendarDays(date, view)
  Object.assign(filters.value, { start: dates[0], end: dates.at(-1) })
  calendarDay.value = date
  calendarMode.value = view
}
const dateShortcuts = [
  ['今天', { start:today, end:today }],
  ['近 7 天', { start:dayKey(offset(toDay(today), -6)), end:today }],
  ['本月', monthRange(now)],
]
function applyDates(range) {
  Object.assign(filters.value, range)
  calendarDay.value = today
}
function changeDate(key, value) {
  filters.value[key] = value
  const { start, end } = filters.value
  if (start && end && start <= end && (calendarDay.value < start || calendarDay.value > end)) calendarDay.value = start
}
function projectRoute(id) {
  return { path: '/project-management', query: { project: String(id) } }
}
async function load(more = false) {
  const tag = ++loadSequence
  loadingMore.value = more
  retryMore.value = false
  error.value = ''
  if (props.loading || props.loadError) { data.value = fallback; loadingData.value = false; return }
  if (filters.value.start && filters.value.end && filters.value.start > filters.value.end) {
    error.value = '起始日期不能晚于结束日期。'
    data.value = fallback
    loadingData.value = false
    return
  }
  loadingData.value = true
  const snapshot = params.value
  const page = more ? nextPage.value : 1
  try {
    const result = await workspace({ ...snapshot, page })
    if (tag !== loadSequence) return
    data.value = { ...result, rows: more ? [...data.value.rows, ...result.rows] : result.rows }
    nextPage.value = page + 1
  } catch (e) {
    if (tag !== loadSequence) return
    if (!more) data.value = fallback
    retryMore.value = more
    error.value = e.response?.data?.message || '工作台加载失败，请重试。'
  } finally {
    if (tag === loadSequence) loadingData.value = false
  }
}
function clearScope() {
  exportSequence++
  exporting.value = false
  close()
  related.value = null
  data.value = fallback
}
watch([() => user.user?.id, () => user.user?.role], () => {
  clearScope()
  projectDrafts.clear()
  filters.value = { ...filters.value, person: '' }
  draft.value = ''
  info.value = ''
})
watch(projectId, (current, previous) => {
  if (draft.value) projectDrafts.set(previous, draft.value)
  else projectDrafts.delete(previous)
  clearScope()
  draft.value = projectDrafts.get(current) || ''
  info.value = ''
})
watch(params, () => {
  if (exporting.value) {
    exportSequence++
    exporting.value = false
    info.value = '筛选条件已变更，请按当前范围重新导出。'
  }
})
watch([params, tab, () => props.loading, () => props.loadError], ([, currentTab]) => {
  if (currentTab === 'todos') {
    loadSequence++
    loadingData.value = false
    return
  }
  load()
}, { immediate: true })
const phaseNow = ref(Date.now())
let phaseTimer
let riskRetryAt = 0, refreshingRisk = false
async function tickPhase() {
  const now = phaseNow.value = Date.now()
  if (tab.value === 'todos' || refreshingRisk || loadingData.value || now < riskRetryAt) return
  if (!data.value.projects.some(p => !p.archived && (Date.parse(p.current_phase_info?.next_risk_at) <= now || p.brief?.stages?.some(s => Date.parse(s.nextRiskAt) <= now)))) return
  const sequence = loadSequence
  refreshingRisk = true
  try {
    const result = await workspace({ ...params.value, page: 1 })
    if (sequence === loadSequence) data.value = {...data.value, projects:result.projects}
  } catch { riskRetryAt = now + 10000 }
  finally { refreshingRisk = false }
}
onMounted(() => { phaseTimer = setInterval(tickPhase, 1000) })
onBeforeUnmount(() => { clearInterval(phaseTimer); loadSequence++; detailSequence++; exportSequence++ })
const projectSummaries = computed(() => data.value.projects.map(project => {
  const phase = project.current_phase_info
  const currentPhaseInfo = phase && {...phase, deadlineAt:phase.deadline_at, nodeName:phase.node_name, riskLevel:phase.risk_level}
  return {project, summary:selectProjectBrief(project.brief || {...project,currentPhaseInfo,stages:[]})}
}).sort((a,b) => b.summary.rank - a.summary.rank || a.summary.deadline - b.summary.deadline))
// Reuse the order and scope of the project list, including stage visibility.
const firstRisk = computed(() => projectSummaries.value.find(({ project, summary }) => !project.archived && summary.risk))
function summaryTime(node) {
  const end = node.deadlineAt || node.end
  if (!end) return node.completed ? '已完成' : '截止待设置'
  const stamp = new Date(end.length === 10 ? end + 'T23:59:59+08:00' : end)
  const absolute = stamp.toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})
  return absolute + ' · ' + phaseCountdown(node, phaseNow.value)
}
function summarySource(project, risk) {
  const dest = projectRoute(project.id)
  if (risk.kind === 'phase') return {...dest, hash:'#project-phases'}
  const tab = {issue:'checks', defect:'defects', impact:'changes'}[risk.kind] || 'overview'
  return {...dest, query:{...dest.query, stage:risk.stage, tab, ...(risk.id ? {qualityKind:risk.kind,qualityId:risk.id} : {})}}
}

function open(value, entry = null, date = '') {
  if (['natural', 'create', 'recognize'].includes(value) && !canRecord.value) return
  if (['correct', 'void'].includes(value) && !entry?.can_edit) return
  detailSequence++
  related.value = null
  modal.value = { value, entry, date }
  dialogKey.value++
}
function close() {
  detailSequence++
  modal.value = null
}
async function detail(row) {
  const tag = ++detailSequence
  info.value = ''
  try {
    const entry = await workLog(row.project_id, row.id)
    if (tag === detailSequence) open('detail', entry)
  } catch (e) {
    if (tag === detailSequence) info.value = e.response?.data?.message || '无法打开工作记录，请重试。'
  }
}
function dismissRecord() {
  close()
  if (tab.value === 'records' && route.query.record) {
    const {record, ...query} = route.query
    router.replace({query})
  }
}
watch([tab, projectId, () => route.query.record, () => user.user?.id, () => user.user?.role],
  ([page, project, record, accountId], previous) => {
    if (previous?.[0] === 'records' && previous[2]) close()
    if (page !== 'records' || !record || !accountId) return
    if (![project, record].every(value => typeof value === 'string' && /^[1-9]\d{0,9}$/.test(value))) {
      info.value = '工作记录链接中的项目或记录编号无效。'
      return
    }
    detail({project_id:Number(project), id:Number(record)})
  }, {immediate:true})
async function taskDetail(row) {
  if (row.pm_task_id) return router.push(linkedTaskLocation(row))
  const id = row.task_id ?? row.id
  const project = row.project_id
  close()
  related.value = null
  info.value = '正在加载关联任务…'
  const tag = ++detailSequence
  try {
    const result = await taskWorkLogs(project, id)
    if (tag !== detailSequence) return
    info.value = ''
    related.value = { type: 'task', ...result.task, rows: result.rows, total: result.total, page: 1 }
  } catch (e) {
    if (tag === detailSequence) info.value = e.response?.data?.message || '无法打开关联任务，请重试。'
  }
}
function openAssigned(task) {
  const destination = linkedTaskLocation(task)
  router.push({ ...destination, state:{ workbenchTask:router.resolve(destination).fullPath } })
}
function canRecordTask(task) {
  return canRecord.value && task.can_record && writableProjects.value.some(p => p.id === task.project_id)
}
function recordProgress(task) {
  if (!canRecordTask(task)) return
  open('create')
  if (modal.value) modal.value.prefill = { projectId: String(task.project_id), stage: task.stage, taskId: String(task.id), pmTask:!!task.pm }
}
async function moreTaskLogs(task) {
  if (loadingTaskLogs.value) return
  loadingTaskLogs.value = true
  task.error = ''
  try {
    const result = await taskWorkLogs(task.project_id, task.id, task.page + 1)
    const known = new Set(task.rows.map(row => row.id))
    task.rows = [...task.rows, ...result.rows.filter(row => !known.has(row.id))]
    task.total = result.rows.length ? result.total : task.rows.length
    task.page++
  } catch (e) {
    task.error = e.response?.data?.message || '无法加载更多记录，请重试。'
  } finally {
    loadingTaskLogs.value = false
  }
}
function openStage(project, stage) {
  const person = selectedPerson.value
  const tasks = (data.value.pm_tasks || []).filter(item => item.project_id === project.id && item.stage === stage.key
    && (person === 'all' || String(item.person_id) === person))
  related.value = { type: 'stage', title: stages[stage.key], project, stage, tasks }
}
function visitEvent(item) {
  if (item.kind === 'record') detail(item)
  else if (item.kind === 'milestone') router.push({ ...projectRoute(item.project_id), query: { project: String(item.project_id), tab: 'plans', record: String(item.id) } })
  else taskDetail(item)
}
function jump(value) {
  const entry = modal.value.entry
  if (value === 'task') { taskDetail(entry); return }
  close()
  filters.value = {
    person: entry.person_id ? String(entry.person_id) : 'all',
    stage: entry.stage, start: entry.work_date, end: entry.work_date,
  }
  if (value === 'calendar') {
    calendarDay.value = entry.work_date
    calendarMode.value = 'day'
    if (entry.voided_at) info.value = '这条记录已作废，不再显示在日历中。'
  }
  router.push({ query: { project: String(entry.project_id), stage: entry.stage, tab: value } })
}
function saved(row, action) {
  dismissRecord()
  if (action === 'create') draft.value = ''
  const matches = matchesWorkLogFilters(row, { ...params.value, person: selectedPerson.value }, user.user?.id)
  info.value = ''
  ElMessage.success(action === 'void' ? '工作记录已作废，原文与历史已保留。' : matches
    ? '工作记录已保存，日历与统计已同步。' : '工作记录已保存，当前筛选范围未包含这条记录。')
  load()
}
watch([() => route.query.intent, () => props.loading, loadingData], ([intent]) => {
  if (props.loading || loadingData.value || !['record', 'export'].includes(intent)) return
  const { intent: _old, ...query } = route.query
  router.replace({ query })
  if (props.loadError || error.value) return
  if (intent === 'record' && !canRecord.value) info.value = '当前范围只读，请选择可登记工作的项目。'
  else if (intent === 'record') open('natural')
  else exportRecords()
}, { immediate: true })

async function exportRecords() {
  if (exporting.value || props.loading || props.loadError) return
  const tag = ++exportSequence
  exporting.value = true
  info.value = ''
  const snapshot = { ...params.value, person: selectedPerson.value }
  try {
    const { rows, total } = await workspace({ ...snapshot, export: '1' })
    if (tag !== exportSequence) return
    if (!Array.isArray(rows) || rows.length !== total || total > 3000
      || rows.some(row => !Number.isSafeInteger(row?.id) || row.id < 1
        || !matchesWorkLogFilters(row, snapshot, user.user?.id) || (snapshot.voided !== '1' && row.voided_at))
      || new Set(rows.map(row => row.id)).size !== total) {
      info.value = '导出数据不完整，请重新导出。'
      return
    }
    const file = new Blob([JSON.stringify({ exported_at: new Date().toISOString(), filters: snapshot, work_logs: rows }, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(file), link = document.createElement('a')
    link.href = url
    link.download = `work-logs-${today}.json`
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    ElMessage.success(`已导出 ${rows.length} 条工作记录。`)
  } catch (e) {
    if (tag === exportSequence) info.value = e.response?.data?.message || '导出失败，请重试。'
  } finally { if (tag === exportSequence) exporting.value = false }
}
</script>

<template>
  <div ref="workbench" class="wb" :class="{ 'wb-business':tab !== 'workspace' && tab !== 'todos', 'wb-dense':['calendar','records'].includes(tab) }" :data-view="tab">
    <header v-if="tab !== 'todos'" class="wb-heading" :class="{ 'compact-hero': compact && tab === 'workspace' }">
      <div v-if="tab === 'workspace'" class="workspace-wave" aria-hidden="true" />
      <div class="wb-intro">
        <h1>{{ tab === 'workspace' ? '项目工作台' : activeTab[1] }}</h1>
        <p>{{ overviewCaption }}</p>
      </div>
      <div class="wb-heading-actions">
        <button class="wb-button wb-primary" :disabled="!canRecord" @click="open('create')"><Plus />新增工作记录</button>
        <button class="wb-button" :disabled="!canRecord" @click="open('natural')"><EditPen />自然语言记录</button>
        <button v-if="tab === 'workspace'" type="button" class="wb-button today-link" @click="openDay(dayKey(new Date()))"><Calendar />今日日历</button>
      </div>
      <button v-if="tab === 'workspace'" class="resize-hero" type="button"
        :aria-label="compact ? '展开工作台封面' : '收起工作台封面'" :title="compact ? '展开工作台封面' : '收起工作台封面'"
        :aria-expanded="!compact" @click="compact = !compact">
        <component :is="compact ? Bottom : Top" />
      </button>
    </header>

    <div class="wb-tab-strip">
      <div role="tablist" aria-label="项目工作台功能">
        <button v-for="([id, label, icon], index) in tabs" :id="`workbench-tab-${id}`" :key="id" role="tab"
          :aria-selected="tab === id" :tabindex="tab === id ? 0 : -1" :aria-controls="`workbench-panel-${id}`"
          @keydown="tabKey($event, index)" @click="pickTab(id)"><component :is="icon" />{{ label }}</button>
      </div>
    </div>
    <section v-if="tab === 'todos'" id="workbench-panel-todos" role="tabpanel" aria-labelledby="workbench-tab-todos">
      <ProjectWorkspace />
    </section>
    <div v-else-if="loadError" class="wb-panel wb-feedback" role="alert">
      <span>项目列表加载失败</span>
      <button class="wb-button" @click="emit('retry-projects')">重试</button>
    </div>
    <template v-else>
      <div class="wb-tools">
        <details class="wb-scope" :open="tab === 'analytics'">
          <summary><strong>筛选</strong><span>{{ filterSummary }}</span></summary>
          <div class="wb-filters wb-panel" role="group" aria-label="工作台统一筛选">
            <label>项目<select aria-label="项目" :value="projectId" :disabled="loading" @change="setProject($event.target.value)">
              <option value="">全部可查看项目</option><option v-for="item in data.project_options" :key="item.id" :value="String(item.id)">{{ item.name }}</option>
            </select></label>
            <label>人员<select aria-label="人员" v-model="selectedPerson" :disabled="!data.team"><option :value="String(user.user?.id || '')">我的工作 · {{ account }}</option>
              <template v-if="data.team"><option value="all">全部可查看人员</option>
                <option v-for="person in personOptions" :key="person.id" :value="String(person.id)">{{ person.label }}</option>
              </template>
            </select></label>
            <label>测试阶段<select aria-label="测试阶段" :value="filters.stage" @change="setStage($event.target.value)"><option value="">全部阶段</option>
              <option v-for="(label, id) in stages" :key="id" :value="id">{{ label }}</option>
            </select></label>
            <label>起始日期<input :value="filters.start" type="date" @change="changeDate('start', $event.target.value)" /></label>
            <label>结束日期<input :value="filters.end" type="date" @change="changeDate('end', $event.target.value)" /></label>
            <button class="wb-button" @click="resetFilters"><Refresh />重置</button>
          </div>
        </details>
        <div v-if="tab === 'records'" class="wb-segmented record-dates" role="group" aria-label="工作记录日期快捷筛选">
          <button v-for="[label, range] in dateShortcuts" :key="label" type="button"
            :aria-pressed="filters.start === range.start && filters.end === range.end" @click="applyDates(range)">{{ label }}</button>
        </div>
        <div v-if="tab === 'workspace'" class="wb-mode"><span>视图</span>
          <div class="wb-segmented" role="group" aria-label="总览视图">
            <button v-for="[id, label, icon] in modes" :key="id" :aria-pressed="mode === id" @click="mode = id"><component :is="icon" />{{ label }}</button>
          </div>
        </div>
      </div>
      <div v-if="taskFilter" class="wb-callout">当前仅显示关联任务 #{{ taskFilter }} 的工作记录。
        <button class="wb-text" @click="setProject(projectId)">清除任务条件</button>
      </div>
      <p v-if="info" class="wb-callout" role="status">{{ info }}</p>
      <div v-if="error" class="wb-panel wb-feedback" role="alert"><span>{{ error }}</span><button class="wb-button" @click="load(retryMore)">重试</button>
        <button v-if="projectId" class="wb-button" @click="setProject('')">清除项目选择</button></div>
      <section :id="`workbench-panel-${tab}`" :aria-labelledby="`workbench-tab-${tab}`" :aria-busy="loading || loadingData" role="tabpanel" class="wb-content">
        <p v-if="loading || (loadingData && !loadingMore)" class="wb-empty" role="status">正在加载工作台…</p>
        <template v-else-if="!error || retryMore">
          <template v-if="tab === 'workspace' && mode === 'quick'">
            <div class="wb-main-grid">
              <form class="wb-panel wb-quick" @submit.prevent="open('recognize')">
                <EditPen /><span class="wb-eyebrow">一次记录，多处同步</span><h2>把今天的工作，记在这里</h2>
                <p class="wb-muted">写下项目、做了什么和成果，确认关联后同步到任务、日历与统计。</p>
                <textarea v-model="draft" aria-label="工作记录原文" required maxlength="4000" rows="4" placeholder="例如：今天在某项目完成系统测试，登记测试结果，花了 2 小时。" />
                <div class="wb-quick-actions"><small class="wb-muted">本地识别 · 确认后保存</small>
                  <button class="wb-button wb-primary" type="submit" :disabled="!canRecord"><EditPen />识别并预填</button></div>
                <p v-if="example" class="wb-example"><small class="wb-muted">试试：</small> <button class="wb-text" type="button" @click="draft = example">{{ example }}</button></p>
              </form>
              <section class="wb-panel"><header class="wb-panel-head"><h2>录入后会去哪里</h2></header><ol class="wb-flow">
                <li>工作记录<small>保存唯一记录，保留来源原文</small></li><li>关联任务<small>显示过程记录，任务状态按原流程办理</small></li>
                <li>工作日历<small>按日期与人员展示实际工作</small></li><li>分析与项目概览<small>按有效记录与实际工时汇总</small></li>
              </ol></section>
            </div>
          </template>
          <router-link v-if="tab === 'workspace' && mode === 'progress' && firstRisk" class="priority-link"
            :to="summarySource(firstRisk.project, firstRisk.summary.risk)" :class="firstRisk.summary.risk.tone">
            <span><Warning />{{ firstRisk.summary.risk.label }}</span>
            <strong>{{ firstRisk.project.name }}</strong>
            <span>{{ firstRisk.summary.risk.title }} · 影响{{ firstRisk.summary.risk.scope }}</span>
            <b>查看来源 <ArrowRight /></b>
          </router-link>
          <div v-if="tab === 'workspace' && mode === 'progress'" class="wb-focus desk-grid">
            <AssignedTasks v-if="!taskFilter && ['all', String(user.user?.id)].includes(selectedPerson)" :rows="myTasks"
              @open="openAssigned" @record="recordProgress" />
            <DeliveryPulse :projects="data.projects" :project-id="projectId" @select="setProject" />
          </div>
          <details v-if="tab === 'records' && days.length" class="wb-rhythm-details">
            <summary>查看工作节奏与工时</summary>
            <RecordRhythm :days="days" with-hours @select="openDay" />
          </details>
          <div class="wb-insights" :class="{ paired:tab === 'workspace' && mode === 'progress' }">
            <div class="wb-stats">
              <button v-for="[key, label, value, caption, icon, unit] in stats" :key="key" type="button" class="wb-panel wb-stat" :aria-label="`查看${label}相关明细`" @click="openStat(key)">
                <span>{{ label }}</span><component :is="icon" class="wb-stat-icon" aria-hidden="true" /><div><strong :key="value">{{ value }}</strong> <span v-if="unit">{{ unit }}</span></div><small>{{ caption }}</small>
              </button>
            </div>
            <template v-if="tab === 'workspace' && mode === 'progress'">
              <RecordRhythm v-if="days.length" :days="days" with-hours @select="openDay" />
              <div v-else class="desk-empty">所选日期暂无工作节奏数据</div>
            </template>
          </div>
          <template v-if="tab === 'calendar' || (tab === 'workspace' && mode === 'team')">
            <WorkbenchCalendar :day="calendarDay" :today="today" :mode="calendarMode" :events="data.events" :limited="data.calendar_limited" :can-create="canRecord" :is-team="!!filters.person"
              @navigate="navigateCalendar" @mode="navigateCalendar(calendarDay, $event)" @create="open('create', null, $event)" @event="visitEvent" />
            <WorkLogTable v-if="tab === 'workspace'" title="日历关联记录" :rows="data.calendar_rows" :total="data.calendar_total"
              @all="pickTab('records')" @detail="detail" @project="router.push(projectRoute($event))" @task="taskDetail" />
          </template>
          <div v-if="tab === 'workspace' && mode === 'progress' || tab === 'analytics'" class="wb-main-grid" :class="{ 'wb-analytics-grid': tab === 'analytics' }">
            <section class="wb-panel wb-progress">
              <header class="wb-panel-head"><div><h2>交付任务完成率</h2><p>已独立验证 / 适用交付任务 · 按所选人员和阶段统计</p></div><router-link class="wb-text" to="/project-management">项目列表 <ArrowRight /></router-link></header>
              <p v-if="!data.projects.length" class="wb-empty">暂无可查看项目 <router-link to="/project-management">前往项目管理</router-link></p>
              <article v-for="{project:p,summary} in projectSummaries" :key="p.id" class="wb-project-row">
                <div><router-link class="wb-text" :to="projectRoute(p.id)">{{ p.name }}</router-link><strong>{{ summary.state }}</strong></div>
                <small v-if="summary.node" class="wb-muted">关键节点 · {{ summary.node.nodeName || summary.node.name }} · {{ summaryTime(summary.node) }}</small>
                <small v-if="summary.risk" class="wb-summary-risk"><strong>{{ summary.risk.label }}</strong>
                  <router-link :to="summarySource(p,summary.risk)">{{ summary.risk.title }}</router-link>
                  <span>影响 · {{ summary.risk.scope }}</span></small>
                <small v-else class="wb-muted">{{ p.archived ? '已归档' : '暂无已识别风险' }}</small>
                <small class="wb-muted">交付任务完成率 {{ deliveryPercent(p.delivery) }} · {{ p.delivery?.done ?? 0 }} / {{ p.delivery?.total ?? 0 }} 项已验证</small>
                <small v-if="p.todo_total" class="wb-muted">个人待办已验证 {{ p.todo_done }} / {{ p.todo_total }} · {{ p.percent }}%（项目和阶段范围）</small>
                <progress v-if="p.delivery?.percent != null" :value="p.delivery.percent" max="100" :aria-label="`${p.name}交付任务完成率`" />
                <div class="wb-stages"><button v-for="stage in p.delivery_stages" :key="stage.key" class="wb-button" @click="openStage(p, stage)">{{ stages[stage.key] }} <strong>{{ !stage.applicable ? '已裁剪' : deliveryPercent(stage) }}</strong></button></div>
              </article>
            </section>
            <section v-if="tab === 'workspace'" id="workbench-reviews" class="wb-panel">
              <header class="wb-panel-head"><div><h2>待复核交付任务</h2><p>查看已提交成果及独立复核进展</p></div><span class="wb-pill">{{ pmReviews.length }} 项</span></header>
              <p v-if="!pmReviews.length" class="wb-empty">当前筛选范围内没有待复核交付任务</p>
              <ul v-else class="wb-blockers"><li v-for="item in showAllReviews ? pmReviews : pmReviews.slice(0, 5)" :key="`${item.project_id}:${item.id}`"><div><strong>{{ item.title }}</strong><small>{{ item.project_name }} · {{ stages[item.stage] }}</small></div><button class="wb-text" @click="taskDetail(item)">{{ item.can_review ? '复核' : '查看' }} <ArrowRight /></button></li></ul>
              <button v-if="pmReviews.length > 5" class="wb-text" @click="showAllReviews = !showAllReviews">{{ showAllReviews ? '收起' : '查看全部交付任务' }}</button>
              <template v-if="data.blockers.length"><h3>待核对个人待办 · {{ data.metrics.blockers }}</h3>
                <ul class="wb-blockers"><li v-for="item in data.blockers" :key="item.id"><div><strong>{{ item.title }}</strong><small>{{ item.project_name }} · {{ stages[item.stage] }}</small></div><button class="wb-text" @click="taskDetail(item)">查看待办 <ArrowRight /></button></li></ul>
              </template>
              <footer v-if="projectId" class="wb-panel-foot"><router-link class="wb-text" :to="{ path: '/my-todos', query: { project: projectId, scope: 'team' } }">查看本项目待办 <ArrowRight /></router-link></footer>
            </section>
            <section class="wb-panel wb-task-chart">
              <header class="wb-panel-head"><div><h2>任务状态分布</h2><p>所选日期内计划到期或已验证的交付任务及个人待办</p></div></header>
              <ul class="wb-bars"><li v-for="[label, n] in taskLabels" :key="label"><span>{{ label }}</span><progress :aria-label="label" :value="n" :max="Math.max(1, data.metrics.tasks || 0)" /><strong>{{ n }} 项</strong></li></ul>
            </section>
            <section v-if="tab === 'analytics'" class="wb-panel wb-people-chart">
              <header class="wb-panel-head"><div><h2>人员工作记录分布</h2><p>只根据有效工作记录统计，不推算工作量</p></div></header>
              <p v-if="!data.people_counts.length" class="wb-empty">暂无记录</p>
              <ul v-else class="wb-bars"><li v-for="item in data.people_counts" :key="item.id"><span>{{ item.name }}</span><progress :aria-label="item.name" :value="item.count" :max="Math.max(1, data.metrics.count)" /><strong>{{ item.count }} 条</strong></li></ul>
            </section>
            <section class="wb-panel wb-trend-chart">
              <header class="wb-panel-head"><div><h2>每日工作记录</h2><p>最近 {{ days.length }} 天 · 记录条数，不等于任务完成数</p></div></header>
              <div class="wb-trend" :style="{ '--days': Math.max(1, days.length) }" role="img" :aria-label="days.map(({ date, count }) => `${date} ${count} 条`).join('，')">
                <div v-for="({ date, count }, index) in days" :key="date" :title="`${date} · ${count} 条`"><span>{{ count }}</span><i :style="{ '--level': `${Math.max(3, 100 * count / trendMax)}%` }" /><small v-if="index % 3 === 0 || index === days.length - 1">{{ date.slice(5) }}</small></div>
              </div>
            </section>
          </div>
          <details v-if="tab === 'analytics'" id="workbench-analysis-tables" class="wb-panel wb-definition">
            <summary>查看图表明细与统计口径</summary>
            <div class="wb-analysis-tables">
              <div class="wb-table-scroll" tabindex="0" aria-label="任务状态明细"><table class="wb-table">
                <thead><tr><th scope="col">任务状态</th><th scope="col">任务数</th></tr></thead>
                <tbody><tr v-for="[label, count] in taskLabels" :key="label"><td>{{ label }}</td><td>{{ count }}</td></tr></tbody>
              </table></div>
              <div class="wb-table-scroll" tabindex="0" aria-label="人员记录明细"><table class="wb-table">
                <thead><tr><th scope="col">记录人员</th><th scope="col">有效工作记录数</th></tr></thead>
                <tbody><tr v-for="item in data.people_counts" :key="item.id"><td>{{ item.name }}</td><td>{{ item.count }}</td></tr>
                  <tr v-if="!data.people_counts.length"><td colspan="2">暂无有效记录</td></tr></tbody>
              </table></div>
              <div id="workbench-analysis-hours" class="wb-table-scroll" tabindex="0" aria-label="每日记录明细"><table class="wb-table">
                <thead><tr><th scope="col">日期</th><th scope="col">有效记录数</th><th scope="col">已填工时（小时）</th></tr></thead>
                <tbody><tr v-for="item in periodDays" :key="item.date"><td>{{ item.date }}</td><td>{{ item.count }}</td><td>{{ item.hours === null ? '—' : Number(item.hours) }}</td></tr></tbody>
              </table></div>
              <div class="wb-table-scroll" tabindex="0" aria-label="阶段进度明细"><table class="wb-table">
                <thead><tr><th scope="col">项目</th><th scope="col">测试阶段</th><th scope="col">交付任务完成率</th><th scope="col">已验证 / 有效交付任务</th></tr></thead>
                <tbody><template v-for="project in data.projects" :key="project.id"><tr v-for="stage in project.delivery_stages" :key="stage.key">
                  <td>{{ project.name }}</td><td>{{ stages[stage.key] }}</td><td>{{ !stage.applicable ? '已裁剪' : deliveryPercent(stage) }}</td><td>{{ stage.done }} / {{ stage.total }}</td>
                </tr></template><tr v-if="!data.projects.length"><td colspan="4">暂无可查看项目</td></tr></tbody>
              </table></div>
            </div>
            <p class="wb-muted">交付完成率按所选人员、项目和阶段计算，项目收尾任务计入项目总数。日期用于工作记录、工时和任务状态分布。阶段准入及准出依据请进入项目流程查看。</p>
          </details>
          <div v-if="tab === 'records' || tab === 'workspace' && mode !== 'team'" id="workbench-record-list">
            <WorkLogTable :title="tab === 'records' ? '全部工作记录' : mode === 'quick' ? '最近录入' : '最近工作记录'"
              :rows="tab === 'records' ? data.rows : data.rows.slice(0, 5)" :total="totalRows" :full="tab === 'records'" :show-voided="showVoided"
              :load-more="tab === 'records' && data.rows.length < totalRows" :busy="loadingData"
              @all="pickTab('records')" @detail="detail" @project="router.push(projectRoute($event))" @task="taskDetail" @voided="showVoided = $event" @more="load(true)" />
          </div>
        </template>
      </section>
    </template>
    <footer class="wb-footer">项目管理 · 统一项目工作台</footer>

    <WorkLogDialog v-if="modal" :key="dialogKey" :mode="modal.value" :entry="modal.entry" :day="modal.date" :draft="draft"
      :projects="writableProjects" :tasks="recordTasks" :loading-tasks="loadingData && !data.people.length"
      :person="account" :prefill="modal.prefill" :project-id="projectId" :stage="filters.stage" :today="today"
      @close="dismissRecord" @saved="saved" @draft="draft = $event" @change-mode="open($event, modal.entry)" @jump="jump" />
    <el-dialog v-if="related" :model-value="true" :title="related.title" class="wb-dialog" width="min(560px, 94vw)" @close="related = null">
      <template v-if="related.type === 'stage'"><p>{{ related.project.name }} · 已独立验证 {{ related.stage.done }} / {{ related.stage.total }} 项交付任务</p>
        <p v-if="!related.tasks.length" class="wb-muted">当前范围内没有有效交付任务。</p>
        <ul v-else class="wb-list"><li v-for="task in related.tasks" :key="task.id"><button class="wb-text" @click="taskDetail(task)">{{ task.title }}</button> · {{ taskStates[task.status] }}</li></ul>
        <router-link class="wb-text" :to="stageLocation(related.project.id, related.stage.key)">{{ related.project.can_view_stages === false || related.stage.key === 'project' ? '查看项目进度' : '查看阶段流程与准入条件' }} <ArrowRight /></router-link>
      </template>
      <template v-else>
        <p class="wb-dialog-lede">{{ related.project_name }} · {{ stages[related.stage] }}</p>
        <dl class="wb-detail">
          <div><dt>任务状态</dt><dd>{{ taskStates[related.status] }}</dd></div>
          <div><dt>责任人</dt><dd>{{ related.owner }}</dd></div>
          <div><dt>计划完成</dt><dd>{{ related.due_at?.slice(0, 10) || '未设置' }}</dd></div>
          <div><dt>实际完成</dt><dd>{{ related.completed_at?.slice(0, 10) || '尚未完成' }}</dd></div>
        </dl>
        <div class="wb-task-log-head"><h3>关联工作记录 {{ related.total }}</h3>
          <button class="wb-button" :disabled="!canRecordTask(related)" @click="recordProgress(related)"><EditPen />记录进展</button>
        </div>
        <p v-if="!related.rows.length" class="wb-muted">还没有关联的有效工作记录。</p>
        <ul v-else class="wb-task-logs"><li v-for="row in related.rows" :key="row.id">
          <button class="wb-text" @click="detail(row)">{{ row.content }}</button>
          <small>{{ row.work_date }} · {{ row.person }} · {{ row.hours == null ? '工时未填写' : `${Number(row.hours)} 小时` }}</small>
          <p>{{ row.outcome }}</p>
        </li></ul>
        <p v-if="related.error" class="wb-error" role="alert">{{ related.error }}</p>
        <div class="wb-dialog-actions">
          <button v-if="related.total > related.rows.length" class="wb-button" :disabled="loadingTaskLogs" @click="moreTaskLogs(related)">{{ loadingTaskLogs ? '加载中…' : '加载更多关联记录' }}</button>
          <router-link v-if="related.can_record && related.person_id === user.user?.id" class="wb-button" :to="{ path: '/my-todos', query: { project: String(related.project_id), record: String(related.id) } }">打开关联待办 <ArrowRight /></router-link>
          <router-link v-else class="wb-button" :to="projectRoute(related.project_id)">打开项目管理 <ArrowRight /></router-link>
          <button class="wb-button wb-primary" @click="related = null">关闭</button>
        </div>
      </template>
    </el-dialog>
  </div>
</template>
