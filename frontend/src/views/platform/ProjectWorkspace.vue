<script setup>
import { computed, nextTick, onMounted, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { backupWorkflow, loadWorkflow, restoreWorkflow, sendWorkflow, workflowFile } from '@/api/projectWorkflow'
import { workspace, workLog } from '@/api/platform'
import WorkLogDialog from './WorkLogDialog.vue'
import Records from './Records.vue'
import ProjectMembersView from '../settings/ProjectMembersView.vue'
import { mountPm } from './pm/runtime'
import { canWrite, manages, ownsRecord, ownsTask, participates } from './pm/access'
import { inboxItemQuery, inboxListQuery, linkedTaskLocation, platformLocation, workflowRoute, workStage } from './pmRoutes'
import { inboxControlId, inboxRows } from './pm/inbox'
import { dayKey, recordTaskOptions } from './workbench'

const emit = defineEmits(['pm-shell', 'refresh-projects'])
const route = useRoute(), router = useRouter()
const target = computed(() => workflowRoute(route)), kind = computed(() => target.value.resource)
const root = ref(null), snapshot = shallowRef(null), error = ref(''), loading = ref(true)
const logDialog = ref(null), modal = shallowRef(null), sourceTasks = shallowRef([]), loadingTasks = ref(false)
const project = computed(() => snapshot.value?.model.projects.find(p => String(p.id) === target.value.projectId))
const stage = computed(() => project.value?.stages.find(s => s.key === target.value.stageKey) || project.value?.stages.find(s => s.applicable && s.status !== 'COMPLETED') || project.value?.stages.filter(s => s.applicable).at(-1))
const missing = computed(() => (target.value.page === 'project' || kind.value) && !project.value)
const trail = computed(() => target.value.page === 'tasks' ? '我的待办' : project.value ? [project.value.name, stage.value?.name].filter(Boolean).join(' / ') : '项目总览')
const identity = computed(() => snapshot.value?.actor)
const writable = computed(() => (snapshot.value?.model.projects || []).filter(p => canWrite(identity.value, p)))
const recordDisabled = computed(() => route.query.project != null ? !writable.value.includes(project.value) : !writable.value.length)
const personalRows = computed(() => inboxRows(snapshot.value?.model, identity.value))
const inboxCount = computed(() => personalRows.value.length)
const inboxDetail = computed(() => target.value.page === 'tasks' && !kind.value ? route.query.detail : null)
const inboxRow = computed(() => !inboxDetail.value ? null : personalRows.value.find(row =>
  String(row.project.id) === route.query.itemProject && row.type === route.query.taskType &&
  row.task === (route.query.task || '') && row.record === (route.query.worklog || '') &&
  (target.value.projectId == null || target.value.projectId === String(row.project.id))))
const ordinaryDetail = computed(() => inboxDetail.value === 'task' && inboxRow.value?.type === 'todo' && !!inboxRow.value.task)
const invalidDetail = computed(() => inboxDetail.value && (!inboxRow.value ||
  !(inboxDetail.value === 'source' ? inboxRow.value.record : inboxDetail.value === 'task' && inboxRow.value.task)))
const team = computed(() => kind.value === 'todos' && (route.query.scope === 'team' || route.query.tab === 'todos' && route.path !== '/workspace'))
const progressOnly = computed(() => team.value || !canWrite(identity.value,project.value))
watch(invalidDetail, invalid => { if (invalid) { ++logGeneration; modal.value = null } })
const itemError = ref(''), itemFeedback = ref(null)
watch(itemFeedback, element => element?.focus({preventScroll:false}), {flush:'post'})
let returnPoint, pushedDetail = ''
const membersOpen = ref(false)
let renderer, generation = 0, live = true, logGeneration = 0
watch([trail, inboxCount, recordDisabled, identity, loading, error, () => route.path], () => emit('pm-shell', { trail:trail.value, reviewCount:inboxCount.value, busy:loading.value || !!error.value, supervisor:identity.value?.role === 'SUPERVISOR', recordDisabled:recordDisabled.value }), { immediate:true, flush:'post' })
function accept(result) {
  if (!Array.isArray(result?.model?.projects) || !result.actor?.id) throw new Error('项目数据未完整返回，请重试。')
  if (live) snapshot.value = result
  return result
}
async function reload() {
  const seq = ++generation
  try {
    const result = await loadWorkflow()
    if (seq === generation && live) { accept(result); error.value = '' }
    return result
  } catch (e) { if (seq === generation && live && !snapshot.value) error.value = e.message || '项目数据加载失败'; throw e }
  finally { if (seq === generation && live) loading.value = false }
}
function refreshMembers() { emit('refresh-projects'); reload().catch(() => ElMessage.warning('项目成员已保存，刷新项目数据失败。')) }
function boot() { loading.value = true; error.value = ''; reload().catch(() => {}) }
async function change(fn, refreshProjects = false) {
  try {
    const result = accept(await fn())
    if (refreshProjects && live) emit('refresh-projects')
    return result
  } catch (e) {
    if ([403,404,409].includes(e.response?.status)) {
      try { await reload() } catch { /* The original error describes the uncommitted action. */ }
    }
    throw e
  }
}
function filterInbox(changes) {
  const query = inboxListQuery(route.query)
  for (const [key,value] of Object.entries(changes)) {
    if (!value || value === 'all') delete query[key]
    else query[key] = value
  }
  return router.push({path:route.path, query})
}
function openTodo(row, detail) {
  const dest = {path:route.path,query:inboxItemQuery(route.query,row,detail)}
  if (!inboxDetail.value) {
    returnPoint = {focus:inboxControlId(row,detail), scroll:root.value?.closest('main')?.scrollTop}
    pushedDetail = router.resolve(dest).fullPath
    return router.push(dest)
  }
  if (pushedDetail) pushedDetail = router.resolve(dest).fullPath
  return router.replace(dest)
}
function closeInboxItem() {
  if (!inboxDetail.value) return
  const pushed = pushedDetail === route.fullPath
  pushedDetail = ''
  if (pushed) return router.back()
  return router.replace({path:route.path,query:inboxListQuery(route.query)})
}
function closeLog() {
  modal.value = null
  if (inboxDetail.value) return closeInboxItem()
}
function closeLegacyTodo() {
  const {record,...query} = route.query
  if (progressOnly.value) query.scope = 'team'
  return router.replace({path:route.path,query})
}
function refreshTodo() {
  if (ordinaryDetail.value) closeInboxItem()
  reload().catch(() => ElMessage.warning('待办已保存，刷新项目数据失败。'))
}
const pmTasks = computed(() => writable.value.flatMap(p => p.tasks.filter(t => ownsTask(identity.value, t)).map(t => ({ id:t.id, project_id:p.id, title:t.title, stage:workStage(p.stages.find(s => s.id === t.stageId)?.key), pm:true }))))
function recordOptions(result, entry = null) {
  const rows = [...result.tasks, ...(result.pm_tasks ?? pmTasks.value)]
  const writableRows = rows.filter(t => writable.value.some(p => p.id === String(t.project_id)))
  const otherAuthor = entry && !ownsRecord(identity.value, entry) ? entry : null
  return recordTaskOptions(writableRows, otherAuthor, t => t.can_record ?? (t.pm || ownsRecord(identity.value, t)))
}
async function record(query = {}, natural = false) {
  const seq = ++logGeneration
  const pid = query.project || ''
  if (!writable.value.length || pid && !writable.value.some(p => p.id === pid)) return
  loadingTasks.value = true
  try {
    const result = await workspace({})
    if (!live || seq !== logGeneration) return
    sourceTasks.value = recordOptions(result)
    const task = sourceTasks.value.find(t => t.pm && String(t.project_id) === pid && t.id === query.task)
    if (query.task && !task) { ElMessage.warning('该交付任务当前不可关联。'); return }
    modal.value = {mode:natural ? 'natural' : 'create', pid, stage:task?.stage || query.stage || 'project', prefill:task ? {taskId:task.id, pmTask:true} : undefined}
  } catch (e) { if (live) ElMessage.error(e.response?.data?.message || '无法读取关联任务，请重试。') }
  finally { if (live && seq === logGeneration) loadingTasks.value = false }
}
let stageNavigation
async function navigate(hash, preserveStageScroll = false) {
  const dest = platformLocation(hash, target.value)
  if (!dest) return
  if (dest.path === '/workspace') {
    if (dest.query.compose) return record(dest.query)
    if (dest.query.record) {
      const seq = ++logGeneration
      try {
        const entry = await workLog(dest.query.project,dest.query.record)
        if (live && seq === logGeneration) modal.value = {mode:'detail',entry:{...entry, can_edit:entry.can_edit && writable.value.some(p => p.id === String(entry.project_id))}}
      }
      catch (e) { if (live) ElMessage.error(e.response?.data?.message || '工作记录无法读取。') }
      return
    }
  }
  if (!preserveStageScroll || target.value.projectId !== dest.query?.project || route.path !== dest.path) return router.push(dest)
  const request = {from:route.fullPath, to:router.resolve(dest).fullPath}
  stageNavigation = request
  try { return await router.push(dest) }
  finally { if (stageNavigation === request) stageNavigation = null }
}
function returnToWorkbench() {
  const state = window.history.state
  if (state?.workbenchTask === route.fullPath && state.back?.split('?')[0] === '/workspace') router.back()
}
const options = () => ({...snapshot.value, route:target.value, navigate, returnToWorkbench, navigateStage:hash => navigate(hash, true), openTodo, filterInbox, closeInboxItem, openMembers:() => { membersOpen.value = true }, reload, fetchRiskSnapshot:loadWorkflow, onRiskSnapshot:accept, hasOpenDialog:() => !!modal.value || !!inboxDetail.value || membersOpen.value,
  command:async (cmd,files) => {
    const result = await change(() => sendWorkflow(cmd,files), ['PROJECT_CREATE','PROJECT_EDIT'].includes(cmd.type))
    if (cmd.type === 'TASK_ACTION') {
      if (inboxDetail.value === 'task') closeInboxItem()
      else returnToWorkbench()
    }
    return result
  },
  repository:{backup:backupWorkflow,restore:(file,model) => change(() => restoreWorkflow(file,model),true),getFile:workflowFile}})
let openedTask = ''
async function showLinkedTask() {
  if (!renderer) return
  const key = route.fullPath
  if (openedTask === key) return
  if (inboxDetail.value) {
    const row = inboxRow.value
    if (!row || invalidDetail.value) return
    openedTask = key
    if (inboxDetail.value === 'source') {
      const seq = ++logGeneration
      try {
        const entry = await workLog(String(row.project.id),row.record)
        if (live && seq === logGeneration && key === route.fullPath) modal.value = {mode:'detail',entry:{...entry,can_edit:!!entry.can_edit && canWrite(identity.value,row.project)}}
      } catch (e) {
        if (live && seq === logGeneration) itemError.value = e.response?.data?.message || '工作记录无法读取。'
      }
    } else if (row.type === 'pm') {
      if (row.project.tasks.some(t => String(t.id) === row.task)) renderer.action('task-detail',{dataset:{id:row.task,project:String(row.project.id)}})
      else itemError.value = '关联任务不存在或已不可见。'
    }
    return
  }
  const {qualityKind,qualityId,stage} = route.query
  if (project.value && target.value.page === 'project' && ['issue','defect','impact'].includes(qualityKind) && typeof qualityId === 'string' && typeof stage === 'string') {
    openedTask = key
    renderer.action('quality-source',{dataset:{project:project.value.id,stage,kind:qualityKind,id:qualityId}})
    return
  }
  if (!project.value || target.value.tab !== 'tasks' || typeof route.query.item !== 'string') return
  openedTask = key
  if (project.value.tasks.some(t => t.id === route.query.item)) renderer.action('task-detail',{dataset:{id:route.query.item,project:project.value.id}})
  else ElMessage.warning('关联任务不存在或已不可见。')
}
function retryItem() { itemError.value = ''; openedTask = ''; showLinkedTask() }
let taskLanding = ''
watch([root,snapshot,target,kind,missing], () => {
  if (target.value.tab !== 'tasks' || kind.value) taskLanding = ''
  if (!root.value || !snapshot.value || kind.value) { renderer?.destroy(); renderer = null; return }
  if (renderer) renderer.update({...snapshot.value, route:target.value})
  else renderer = mountPm(root.value, options())
  if (route.hash === '#project-phases' || route.query.focus === 'nodes') {
    const fold = root.value.querySelector('.node-fold')
    if (fold) fold.open = true
    const nodes = root.value.querySelector('#project-phases')
    nodes?.setAttribute('tabindex','-1')
    nodes?.focus({preventScroll:true})
    nodes?.scrollIntoView?.({block:'start'})
  } else if (target.value.page === 'project' && target.value.tab === 'tasks' &&
    !route.query.item && !route.query.qualityId && taskLanding !== route.fullPath) {
    const tabs = root.value.querySelector('.stage-tabs')
    if (tabs) {
      // 仅首次进入定位，办理完成后的数据刷新不打断用户滚动。
      taskLanding = route.fullPath
      tabs.scrollIntoView?.({ block:'start' })
    }
  }
  showLinkedTask()
}, { flush:'post' })
async function jumpFromRecord(name) {
  const entry = modal.value?.entry
  if (!entry) return
  if (name === 'task' && inboxDetail.value && inboxRow.value?.task) return openTodo(inboxRow.value,'task')
  modal.value = null
  if (name === 'task') {
    const dest = linkedTaskLocation(entry)
    if (router.resolve(dest).fullPath === route.fullPath) { openedTask = ''; showLinkedTask(); return }
    return router.push(dest)
  }
  if (['calendar','analytics'].includes(name)) return router.push({path:'/workspace',query:{project:String(entry.project_id),tab:name}})
}
async function changeMode(mode) {
  const dialog = modal.value
  if (!dialog || !dialog.entry?.can_edit) return
  if (mode === 'correct') {
    const seq = ++logGeneration
    loadingTasks.value = true
    try {
      const data = await workspace({})
      if (!live || seq !== logGeneration || modal.value !== dialog) return
      sourceTasks.value = recordOptions(data, dialog.entry)
    } catch (e) { if (live && seq === logGeneration) ElMessage.error(e.response?.data?.message || '无法读取关联任务，请重试。'); return }
    finally { if (live && seq === logGeneration) loadingTasks.value = false }
  }
  modal.value = {...dialog,mode}
}
async function pmAction(name) {
  if (name === 'record') return record({project:target.value.projectId || ''},true)
  if (name === 'backup' && !(snapshot.value?.model.projects || []).some(p => manages(identity.value, p) && (!project.value || p === project.value))) return
  if (name === 'backup' && renderer) return renderer.action(name)
  if (name === 'backup') {
    try { const json = await backupWorkflow(); const url = URL.createObjectURL(new Blob([JSON.stringify(json)], { type:'application/json' })); const a = document.createElement('a'); a.href=url; a.download='项目管理备份.json'; a.click(); setTimeout(() => URL.revokeObjectURL(url),30000) }
    catch(e) { ElMessage.error(e.message) }
  }
}
function saved() { closeLog(); ElMessage.success('工作记录已保存'); reload().catch(() => ElMessage.warning('记录已保存，页面数据刷新失败。')) }
function guard() { return renderer?.canLeave() !== false && logDialog.value?.canLeave() !== false }
onBeforeRouteLeave(guard); onBeforeRouteUpdate(guard)
watch(() => route.fullPath, async (path, previousPath) => {
  openedTask = ''; membersOpen.value = false; ++logGeneration; loadingTasks.value = false; modal.value = null; itemError.value = ''
  if (target.value.page !== 'tasks' || kind.value) {
    returnPoint = null
    if (stageNavigation?.from !== previousPath || stageNavigation?.to !== path) root.value?.closest('main')?.scrollTo?.({top:0})
    return
  }
  if (returnPoint && !inboxDetail.value) {
    const point = returnPoint
    returnPoint = null
    pushedDetail = ''
    await nextTick()
    const main = root.value?.closest('main')
    if (main && point.scroll != null) main.scrollTop = point.scroll
    const control = root.value?.ownerDocument.getElementById(point.focus) || root.value?.querySelector('#todo-list')
    control?.focus({preventScroll:true})
  }
})
onMounted(boot)
onBeforeUnmount(() => {live=false; generation++; logGeneration++; renderer?.destroy()})
defineExpose({pmAction})
</script>
<template>
  <div class="pm-frame">
    <div v-if="loading" class="pm-loading" role="status" aria-busy="true"><p>正在读取项目和待办…</p><el-skeleton :rows="4" /></div>
    <section v-else-if="error" role="alert" class="wb-panel pm-message"><h2>项目数据加载失败</h2><p>{{ error }}</p><button class="wb-button" @click="boot">重试</button></section>
    <section v-else-if="missing && kind" role="alert" class="wb-panel pm-message"><h2>项目不存在或你无权访问</h2><router-link to="/project-management">返回项目列表</router-link></section>
    <section v-else-if="kind && project.classification === 'CONTROLLED'" role="alert" class="wb-panel pm-message"><h2>受控项目仅展示目录</h2><router-link :to="{path:'/project-management', query:{project:project.id}}">查看项目目录</router-link></section>
    <section v-else-if="kind && kind !== 'todos' && !participates(identity, project)" class="wb-panel pm-message"><h2>进度只读</h2><p>当前账号未参加此项目，可查看任务和工作记录，不能打开项目业务资料。</p><router-link :to="{path:'/project-management',query:{project:project.id}}">查看项目进度</router-link></section>
    <section v-else-if="kind" class="wb module-page"><router-link v-if="kind !== 'todos'" :to="{path:route.path}">返回项目列表</router-link><h1>{{ project.name }} · {{ {plans:'测试计划',cases:'测试用例',todos:team ? '团队待办进度' : '待办详情',activity:'操作记录'}[kind] }}</h1><Records :key="`${project.id}:${kind}:${team}`" :project="Number(project.id)" :kind="kind" :manage="canWrite(identity, project)" :progress="kind === 'todos' && progressOnly" :record="route.query.record" :detail-only="kind === 'todos' && !team && route.query.record != null" @closed="closeLegacyTodo" @changed="refreshTodo" /></section>
    <div v-else ref="root"></div>
    <section v-if="!loading && (invalidDetail || itemError)" ref="itemFeedback" tabindex="-1" role="alert" class="wb-panel pm-message"><p>{{ itemError || '这项待办已退出当前范围或不可访问。' }}</p><button v-if="itemError" class="wb-button" @click="retryItem">重试</button><button class="wb-button" @click="closeInboxItem">返回待办</button></section>
    <div v-else-if="inboxDetail === 'source' && inboxRow && !modal" role="status" class="pm-message">正在读取来源记录…</div>
    <Records v-if="ordinaryDetail" :key="route.fullPath" kind="todos" :project="Number(inboxRow.project.id)" :record="inboxRow.task" detail-only @closed="closeInboxItem" @changed="refreshTodo" />
    <el-dialog v-if="membersOpen" v-model="membersOpen" title="项目成员" width="min(900px, 94vw)" destroy-on-close>
      <ProjectMembersView v-if="project" :key="project.id" :current="project" embedded @changed="refreshMembers" @close="membersOpen=false" />
    </el-dialog>
    <WorkLogDialog v-if="modal" ref="logDialog" :key="modal.mode" :mode="modal.mode" :projects="writable" :tasks="sourceTasks" :loading-tasks="loadingTasks" :entry="modal.entry" :today="dayKey(new Date())" :person="snapshot.actor.name" :prefill="modal.prefill" :project-id="modal.pid" :stage="modal.stage" @close="closeLog" @saved="saved" @change-mode="changeMode" @jump="jumpFromRecord" />
  </div>
</template>
<style scoped>
.pm-frame { box-sizing:border-box; max-width:1540px; margin:0 auto; padding:28px 32px 40px; min-width:0; }
.pm-loading { min-height:260px; }
.pm-message { padding:20px; }
@media (max-width:1200px) { .pm-frame { padding-inline:22px; } }
@media (max-width:720px) { .pm-frame { padding:18px 14px 30px; } }
</style>
