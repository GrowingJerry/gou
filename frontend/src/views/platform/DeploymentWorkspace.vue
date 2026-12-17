<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessageBox } from 'element-plus'
import { Plus, Refresh, Promotion, RefreshLeft, CircleCheck, Clock, Warning } from '@element-plus/icons-vue'
import * as api from '@/api/platform'
import RecordEditor from './RecordEditor.vue'
import { format } from './catalog'
import { deploymentGate, deploymentStages } from './toolDeployment'
import './workbench.css'

const props = defineProps({ project: Number, manage: Boolean })
const route = useRoute(), router = useRouter()
const rows = ref([]), selectedId = ref(null), selectedDetail = ref(null), total = ref(0), page = ref(1)
const loading = ref(false), error = ref(''), feedback = ref(''), busy = ref(false), editable = ref(false), editor = ref(null)
const history = ref([]), historyTotal = ref(0), historyPage = ref(1), historyError = ref(''), historyLoading = ref(false)
const uncertain = ref(new Set())
let generation = 0, historyGeneration = 0, context = 0, active = true, detailGeneration = 0
const selected = computed(() => selectedDetail.value || rows.value.find(row => row.id === selectedId.value) || null)
const allowed = computed(() => props.manage && editable.value)
const effective = computed(() => selected.value && uncertain.value.has(`${props.project}:${selected.value.id}`)
  ? { ...selected.value, pending_change: Object.keys(selected.value.pending_change || {}).length ? selected.value.pending_change : { unknown: true } } : selected.value)
const pending = computed(() => !!effective.value && Object.keys(effective.value.pending_change || {}).length > 0)
const stages = computed(() => deploymentStages(effective.value))
const recentHistory = computed(() => history.value.filter(row => row.module === 'deployments' && String(row.target) === String(selected.value?.id)))
function gate(action) { return deploymentGate(effective.value, allowed.value, action) }
async function load() {
  const n = ++generation
  loading.value = true
  error.value = ''
  editable.value = false
  try {
    const response = await api.list(props.project, 'deployments', { page: page.value })
    if (!active || n !== generation) return
    rows.value = response.results || []
    total.value = response.total || 0
    editable.value = !!response.editable
    if (selectedDetail.value) {
      const row = rows.value.find(row => row.id === selectedDetail.value.id)
      if (row) selectedDetail.value = row
      else {
        const detail = await api.getRecord(props.project, 'deployments', selectedDetail.value.id)
        if (!active || n !== generation) return
        selectedDetail.value = detail
      }
    }
    if (!selected.value) selectedId.value = rows.value[0]?.id || null
  } catch (e) {
    if (active && n === generation) {
      rows.value = []
      selectedDetail.value = null
      error.value = e.response?.data?.message || '部署计划加载失败，请重试'
    }
  } finally {
    if (active && n === generation) loading.value = false
  }
}
async function loadHistory() {
  const n = ++historyGeneration
  historyLoading.value = true
  historyError.value = ''
  history.value = []
  try {
    const response = await api.list(props.project, 'activity', { page: historyPage.value })
    if (!active || n !== historyGeneration) return
    history.value = response.results || []
    historyTotal.value = response.total || 0
  } catch (e) {
    if (active && n === historyGeneration) historyError.value = e.response?.data?.message || '执行历史加载失败'
  } finally {
    if (active && n === historyGeneration) historyLoading.value = false
  }
}
async function openRecord(record) {
  const n = ++detailGeneration
  if (record == null) return
  if (typeof record !== 'string' || !/^[1-9]\d{0,15}$/.test(record)) { feedback.value = '部署计划编号无效'; return }
  try {
    const result = await api.getRecord(props.project, 'deployments', record)
    if (active && n === detailGeneration) { selectedDetail.value = result; selectedId.value = result.id }
  } catch (e) {
    if (active && n === detailGeneration) feedback.value = e.response?.data?.message || '指定部署计划不存在或无法读取'
  }
}
watch(() => props.project, () => {
  context++; detailGeneration++
  page.value = historyPage.value = 1
  selectedId.value = selectedDetail.value = editor.value = null
  rows.value = []
  feedback.value = ''
  load()
  loadHistory()
  openRecord(route.query.record)
}, { immediate: true })
watch(() => route.query.record, openRecord)
onBeforeUnmount(() => { active = false; context++; generation++; historyGeneration++; detailGeneration++ })
function select(row) {
  selectedDetail.value = null
  selectedId.value = row.id
  feedback.value = ''
  if (route.query.record != null) {
    const { record, ...query } = route.query
    router.replace({ query })
  }
}
function changePage(value) { page.value = value; load() }
function changeHistoryPage(value) { historyPage.value = value; loadHistory() }
async function act(action) {
  if (busy.value || loading.value || gate(action)) return
  const current = context, project = props.project, id = selected.value.id
  const label = { deploy: '发布', 'rollback-deploy': '回滚至上一版本', 'reconcile-deploy': '核查目标并对账' }[action]
  busy.value = true
  try {
    await ElMessageBox.confirm(`${label}「${selected.value.name}」？目标：${format(selected.value.target)}。${action === 'deploy' ? '将使用服务端当前前端构建产物切换发布版本。' : action === 'rollback-deploy' ? `恢复版本：${selected.value.previous_release}。` : '仅根据目标实际版本核对上次发布，不重复执行发布。'}`, '执行前二次确认', { type: 'warning', confirmButtonText: label, cancelButtonText: '取消' })
    if (!active || current !== context || selected.value?.id !== id || gate(action)) return
    feedback.value = ''
    try {
      const result = await api.run(project, action, { id })
      if (!active || current !== context) return
      uncertain.value.delete(`${project}:${id}`)
      feedback.value = result.message === 'ok' ? '已收到服务端回执，请核对发布版本和操作记录。' : result.message
      await load()
      await loadHistory()
    } catch (e) {
      if (!active || current !== context) return
      if (!e.response || e.response.status >= 500 || e.response?.data?.data?.state) uncertain.value.add(`${project}:${id}`)
      feedback.value = e.response?.data?.message || '未收到确定回执，请先核查目标并对账，禁止直接重试。'
      await load()
      await loadHistory()
    }
  } catch {} finally { busy.value = false }
}
async function save(body) {
  if (busy.value || !allowed.value) return
  const current = context, project = props.project
  busy.value = true
  try {
    await api.save(project, 'deployments', editor.value?.id, body)
    if (!active || current !== context) return
    editor.value = null
    feedback.value = '部署计划已保存。'
    await load()
  } catch (e) {
    if (active && current === context) feedback.value = e.response?.data?.message || '保存回执未知，请先刷新核对计划。'
  } finally { busy.value = false }
}
</script>
<template>
  <div class="wb deployment-workspace">
    <div class="deploy-actions"><button class="wb-button" :disabled="loading || busy" @click="load(); loadHistory()"><Refresh />刷新状态</button><button v-if="allowed" class="wb-button wb-primary" :disabled="busy" @click="editor = {}"><Plus />新建部署计划</button></div>
    <p v-if="feedback" class="wb-callout" role="status">{{ feedback }}</p>
    <div v-if="error" class="wb-panel wb-feedback" role="alert">{{ error }} <button class="wb-button" @click="load">重试</button></div>
    <p v-if="loading" class="wb-empty" role="status">正在加载部署计划…</p>
    <template v-else-if="!error">
      <aside v-if="pending" class="wb-callout deploy-warning" role="status"><Warning /><div><strong>上次发布结果未知，待对账</strong><p>禁止直接重试。先核查目标环境实际版本，确认后再决定继续发布或恢复。</p></div><button class="wb-button" :disabled="busy || !!gate('reconcile-deploy')" @click="act('reconcile-deploy')">核查目标并对账</button></aside>
      <section class="wb-panel">
        <header class="wb-panel-head"><div><h2>部署计划</h2><p>新建只需填写计划名称和目标环境，保存不会执行发布。此处只发布服务端已有的前端构建产物；GitLab 送测与流水线请前往「应用测试环境」。</p></div><span class="wb-pill">{{ total }} 项计划</span></header>
        <div class="deploy-plan-list"><button v-for="row in rows" :key="row.id" class="deploy-plan" :aria-pressed="selected?.id === row.id" @click="select(row)"><Promotion /><span><strong>{{ row.name }}</strong><small>#{{ row.id }} · {{ format(row.target) }}</small></span><span class="wb-pill">{{ Object.keys(row.pending_change || {}).length ? '待对账' : format(row.status) }}</span></button><p v-if="!rows.length" class="wb-empty">当前页暂无部署计划。</p></div>
        <footer v-if="total > 25" class="wb-panel-foot"><span>第 {{ page }} 页</span><div class="deploy-actions"><button class="wb-button" :disabled="page === 1" @click="changePage(page - 1)">上一页</button><button class="wb-button" :disabled="page * 25 >= total" @click="changePage(page + 1)">下一页</button></div></footer>
      </section>
      <div v-if="selected" class="deploy-grid">
        <section class="wb-panel">
          <header class="wb-panel-head"><div><span class="wb-eyebrow">计划 #{{ selected.id }}</span><h2>{{ selected.name }}</h2><p>发布状态、版本和切换时间来自服务端运行记录。</p></div><span class="wb-pill">{{ pending ? '待对账' : format(selected.status) }}</span></header>
          <dl class="deploy-facts">
            <div><dt>部署方式</dt><dd>切换服务端已有的前端构建产物，不触发外部流水线</dd></div>
            <div><dt>目标环境</dt><dd>{{ format(selected.target) }}</dd></div>
            <div v-if="pending"><dt>上次服务端状态</dt><dd>{{ format(selected.status) }}</dd></div>
            <div><dt>已记录版本</dt><dd class="deploy-mono">{{ selected.last_message || '尚无已记录的发布版本' }}</dd></div>
            <div><dt>最近切换时间</dt><dd>{{ selected.last_run_at || '尚未记录' }}</dd></div>
            <div><dt>恢复版本</dt><dd class="deploy-mono">{{ selected.previous_release || '未提供可回滚的上一版本' }}</dd></div>
            <div><dt>维护窗口 / 授权</dt><dd>当前接口未提供</dd></div>
            <div v-if="pending"><dt>待对账变更</dt><dd v-if="selected.pending_change?.before || selected.pending_change?.after" class="deploy-mono">{{ selected.pending_change.before || '无已记录的原版本' }} → {{ selected.pending_change.after || '目标版本未提供' }}</dd><dd v-else>服务端尚未返回待对账版本，请先核查目标。</dd></div>
          </dl>
          <p class="deploy-gate" role="status">{{ gate('deploy') || '执行时服务端校验构建产物与当前指针；请先确认目标授权和维护安排。' }}</p>
          <div aria-live="polite"><p v-if="gate('deploy')" id="deploy-disabled" class="wb-muted">部署：{{ gate('deploy') }}</p><p v-if="gate('rollback-deploy')" id="rollback-disabled" class="wb-muted">回滚：{{ gate('rollback-deploy') }}</p></div>
          <footer class="wb-panel-foot deploy-controls"><button class="wb-button" :aria-describedby="gate('rollback-deploy') ? 'rollback-disabled' : undefined" :disabled="busy || !!gate('rollback-deploy')" @click="act('rollback-deploy')"><RefreshLeft />恢复与回滚</button><button class="wb-button wb-primary" :aria-describedby="gate('deploy') ? 'deploy-disabled' : undefined" :disabled="busy || !!gate('deploy')" @click="act('deploy')"><Promotion />执行前二次确认</button></footer>
        </section>
        <section class="wb-panel">
          <header class="wb-panel-head"><div><h2>审批、执行与验证链</h2><p>只依据现有记录展示阶段，不推断未提供的证据。</p></div></header>
          <ol class="deploy-timeline"><li v-for="stage in stages" :key="stage.key"><span class="deploy-stage-icon" :class="{ recorded: stage.key === 'release' && !pending && selected.last_message }"><CircleCheck v-if="stage.key === 'release' && !pending && selected.last_message" /><Clock v-else /></span><div><h3>{{ stage.title }} <span class="wb-pill">{{ stage.state }}</span></h3><p>{{ stage.detail }}</p></div></li></ol>
        </section>
      </div>
      <section v-if="selected" class="wb-panel">
        <header class="wb-panel-head"><div><h2>执行与恢复历史</h2><p>服务端审计：仅显示项目操作流水第 {{ historyPage }} 页中属于计划 #{{ selected.id }} 的记录。创建计划不代表已发布。</p></div><button class="wb-button" :disabled="historyLoading" @click="loadHistory"><Refresh />刷新历史</button></header>
        <div v-if="historyError" class="wb-feedback" role="alert">{{ historyError }} <button class="wb-text" @click="loadHistory">重试</button></div>
        <p v-else-if="historyLoading" class="wb-empty" role="status">正在读取历史…</p>
        <div v-else class="wb-table-scroll" tabindex="0" aria-label="执行与恢复历史"><table class="wb-table"><thead><tr><th scope="col">操作</th><th scope="col">结果</th><th scope="col">版本变化</th><th scope="col">操作人</th><th scope="col">时间</th></tr></thead><tbody><tr v-for="row in recentHistory" :key="row.id"><td>{{ ({ deploy: '发布', 'rollback-deploy': '回滚', 'reconcile-deploy': '对账' })[row.action] || format(row.action) }}</td><td>{{ format(row.result) }}</td><td class="deploy-mono">{{ row.detail?.before || '—' }} → {{ row.detail?.after || '—' }}<small>实际核对：{{ row.detail?.observed || '未提供' }}</small></td><td>{{ row.actor_id ? `用户 #${row.actor_id}` : '—' }}</td><td>{{ row.updated_at || '—' }}</td></tr><tr v-if="!recentHistory.length"><td colspan="5" class="wb-empty">当前流水页没有该计划的执行记录；可翻页核对。</td></tr></tbody></table></div>
        <footer class="wb-panel-foot"><router-link class="wb-text" :to="{ path: '/activity', query: { project } }">查看项目全部操作记录</router-link><div class="deploy-actions"><button class="wb-button" :disabled="historyLoading || historyPage === 1" @click="changeHistoryPage(historyPage - 1)">上一页</button><button class="wb-button" :disabled="historyLoading || historyPage * 25 >= historyTotal" @click="changeHistoryPage(historyPage + 1)">下一页</button></div></footer>
      </section>
      <p class="wb-callout">生产发布与回滚尚未接入独立审批，暂不开放。已发布状态仅表示服务端记录的版本切换结果；健康检查和业务验证须另行确认。</p>
    </template>
    <RecordEditor v-if="editor" :project="project" kind="deployments" :row="editor.id ? editor : null" :busy="busy" @save="save" @close="editor = null" />
  </div>
</template>
<style scoped>
.deploy-actions { display: flex; justify-content: flex-end; align-items: center; gap: 8px; flex-wrap: wrap; }
.deploy-warning { display: flex; align-items: center; gap: 12px; }
.deploy-warning p { margin: 6px 0 0; }
.deploy-warning button { margin-left: auto; }
.deploy-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; align-items: start; }
.deploy-plan-list { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); padding: 16px 20px; gap: 10px; }
.deploy-plan { display: flex; align-items: center; gap: 12px; padding: 15px; border: 1px solid var(--wb-line); border-radius: 9px; background: var(--wb-surface); color: inherit; text-align: left; cursor: pointer; font: inherit; }
.deploy-plan[aria-pressed=true] { background: var(--wb-soft); border-color: var(--wb-accent); }
.deploy-plan > span:nth-child(2) { flex: 1; }
.deploy-plan small, .wb-table small { display: block; margin-top: 5px; color: var(--wb-muted); font-size: 11px; }
.deploy-facts { padding: 6px 20px; margin: 0; }
.deploy-facts > div { display: grid; grid-template-columns: 118px minmax(0, 1fr); gap: 12px; padding: 13px 0; border-bottom: 1px solid var(--wb-line); line-height: 1.65; }
.deploy-facts > div:last-child { border-bottom: 0; }
.deploy-facts dt { color: var(--wb-muted); }
.deploy-facts dd { margin: 0; overflow-wrap: anywhere; }
.deploy-mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; overflow-wrap: anywhere; }
.deploy-gate { padding: 12px 20px; margin: 0; color: var(--wb-muted); line-height: 1.7; font-size: 12px; }
.deploy-controls { border-top: 1px solid var(--wb-line); flex-wrap: wrap; }
.deploy-timeline { list-style: none; padding: 22px; margin: 0; }
.deploy-timeline li { position: relative; display: flex; gap: 14px; padding-bottom: 27px; }
.deploy-timeline li:last-child { padding-bottom: 0; }
.deploy-timeline li:not(:last-child)::before { content: ''; position: absolute; top: 29px; bottom: 0; left: 14px; width: 1px; background: var(--wb-line); }
.deploy-stage-icon { display: grid; place-items: center; flex: none; width: 29px; height: 29px; color: var(--wb-muted); border: 1px solid var(--wb-line); border-radius: 50%; background: var(--wb-surface); }
.deploy-stage-icon.recorded { color: var(--wb-accent); background: var(--wb-soft); }
.deploy-timeline h3 { display: flex; align-items: center; gap: 9px; flex-wrap: wrap; margin: 3px 0 8px; font-size: 13px; }
.deploy-timeline p { margin: 0; color: var(--wb-muted); line-height: 1.7; overflow-wrap: anywhere; }
.wb-feedback { padding: 18px 20px; }
@media (max-width: 980px) { .deploy-grid, .deploy-plan-list { grid-template-columns: 1fr; } .deploy-warning { flex-wrap: wrap; } .deploy-warning button { margin-left: 0; } }
@media (max-width: 500px) { .deploy-facts > div { grid-template-columns: 1fr; gap: 4px; } }
</style>
