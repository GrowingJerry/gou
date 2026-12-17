<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { changeRun, getRun, listRuns } from '@/api/factory'
import { factoryMessage, factoryRunStatus } from './factory'

const props = defineProps({ project: Number, editable: Boolean, latest: Object, linkedRun: Object })
const runs = ref([]), selected = ref(null), page = ref(1), total = ref(0)
const busy = ref(false), detailBusy = ref(false), error = ref(''), detailError = ref(''), confirming = ref(false), panel = ref(null)
let detailEpoch = 0
const status = value => factoryRunStatus[value] || value
const canResume = computed(() => ['pending', 'preparing', 'failed', 'unconfirmed'].includes(selected.value?.status))
const canClean = computed(() => !selected.value?.hold && ['ready', 'failed', 'cleaning', 'cleanup_failed', 'cleanup_unconfirmed'].includes(selected.value?.status))
const canHold = computed(() => ['ready', 'failed', 'unconfirmed', 'cleanup_failed', 'cleanup_unconfirmed'].includes(selected.value?.status))
const stepProgress = computed(() => Object.entries(selected.value?.progress || {}).flatMap(([row, steps]) =>
  Object.entries(steps).map(([index, result]) => ({ row, index: Number(index), name: selected.value.steps?.[Number(index)] || `步骤 ${Number(index) + 1}`, ...result }))))
const linkedStep = computed(() => {
  const link = props.linkedRun
  if (!link || selected.value?.id !== link.id || (link.step == null && !link.row)) return null
  const matches = stepProgress.value.filter(step => (link.step == null || step.index === link.step) && (!link.row || step.row === link.row))
  return matches.find(step => step.state !== 'done') || matches[0] || null
})
const stepStatus = { done: '已完成', sending: '等待确认', failed: '未应用', unconfirmed: '待核对' }
const cleanupStatus = { cleaned: '已清理', sending: '等待确认', failed: '未清理', unconfirmed: '待核对', pending: '未清理' }

async function perform(fn) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await fn() } catch (e) { error.value = factoryMessage(e) }
  finally { busy.value = false }
}
async function refresh(next = page.value) {
  const data = await listRuns(props.project, next)
  page.value = next; runs.value = data.results; total.value = data.total
}
onMounted(() => perform(refresh))
watch(() => props.latest, run => {
  if (run) {
    confirming.value = false; selected.value = run
    perform(() => refresh(1))
  }
})
function open(id) {
  const token = ++detailEpoch
  confirming.value = false; detailError.value = ''; detailBusy.value = true; selected.value = null
  return getRun(props.project, id).then(run => {
    if (token === detailEpoch) selected.value = run
  }).catch(e => {
    if (token === detailEpoch) detailError.value = factoryMessage(e)
  }).finally(() => {
    if (token === detailEpoch) detailBusy.value = false
  })
}
watch(() => props.linkedRun?.id, id => { if (id) open(id) }, { immediate: true })
watch([linkedStep, () => selected.value?.id], async () => {
  if (selected.value?.id !== props.linkedRun?.id) return
  await nextTick()
  const element = panel.value?.querySelector('[data-linked-step="true"]') || panel.value
  element?.scrollIntoView?.({ block: 'nearest' })
}, { flush: 'post' })
onBeforeUnmount(() => { detailEpoch++ })
function action(kind, body) {
  return perform(async () => {
    confirming.value = false
    selected.value = await changeRun(props.project, selected.value.id, kind, body)
    await refresh()
  })
}
</script>

<template>
  <section class="wb-panel">
    <header class="wb-panel-head"><div><h2>配方运行</h2><p>按送测环境核对前置步骤、归属对象和清理状态。</p></div><button class="wb-button" :disabled="busy" @click="perform(refresh)">刷新运行</button></header>
    <p v-if="error" class="wb-callout wb-error" role="alert">{{ error }}</p>
    <p v-if="detailError" class="wb-callout wb-error" role="alert">{{ detailError }}</p>
    <p v-else-if="detailBusy" class="wb-empty" role="status">正在读取运行详情…</p>
    <ul v-if="runs.length" class="wb-list">
      <li v-for="run in runs" :key="run.id"><button class="wb-text" :disabled="busy || detailBusy" @click="open(run.id)">#{{ run.id }} {{ run.recipe_name }}</button><span class="wb-muted"> · {{ run.environment_name }} · {{ status(run.status) }}{{ run.hold ? ' · 保留现场' : '' }}</span></li>
    </ul>
    <p v-else-if="!busy && !detailBusy && !selected && !detailError" class="wb-empty">当前项目暂无配方运行。</p>
    <footer v-if="total > 25" class="wb-panel-foot">
      <button class="wb-button" :disabled="busy || page <= 1" @click="perform(() => refresh(page - 1))">上一页运行</button>
      <button class="wb-button" :disabled="busy || page * 25 >= total" @click="perform(() => refresh(page + 1))">下一页运行</button>
    </footer>
    <div v-if="selected" ref="panel" class="factory-run-detail">
      <h3>#{{ selected.id }} {{ selected.recipe_name }} · {{ status(selected.status) }}</h3>
      <p class="wb-muted">{{ selected.environment_name }} · 送测单 #{{ selected.submission_id }} · {{ selected.actual_sha }}<span v-if="selected.evidence?.template_version_id"> · 样本版本 #{{ selected.evidence.template_version_id }}</span></p>
      <p v-if="selected.hold" class="wb-callout">此运行已保留。核对结果后可解除保留。</p>
      <div v-if="editable" class="factory-run-actions">
        <button v-if="canResume" class="wb-button" :disabled="busy" @click="action('resume')">恢复或核对准备</button>
        <button v-if="canHold" class="wb-button" :disabled="busy" @click="action('hold', { hold: !selected.hold })">{{ selected.hold ? '解除现场保留' : '保留现场' }}</button>
        <button v-if="canClean" class="wb-button wb-danger" :disabled="busy" @click="confirming = true">清理已归属对象</button>
      </div>
      <p v-if="confirming && canClean && editable" class="wb-callout">按记录的业务编号和归属清理本次对象。
        <button class="wb-button wb-danger" :disabled="busy" @click="action('cleanup')">确认清理</button>
        <button class="wb-button" :disabled="busy" @click="confirming = false">取消清理</button>
      </p>
      <div v-if="stepProgress.length" class="wb-table-scroll"><table class="wb-table"><thead><tr><th scope="col">样本行 ID</th><th scope="col">步骤</th><th scope="col">结果</th><th scope="col">首次失败</th></tr></thead>
        <tbody><tr v-for="step in stepProgress" :key="`${step.row}:${step.index}`" :data-linked-step="step === linkedStep ? 'true' : undefined" :aria-current="step === linkedStep ? 'location' : undefined"><td :title="step.row">{{ step.row.slice(0, 12) }}</td><td>{{ step.name }}</td><td>{{ stepStatus[step.state] }} {{ step.http_status ?? '' }}</td><td>{{ step.first_failure ? `${stepStatus[step.first_failure.state]} ${step.first_failure.http_status ?? ''}` : '—' }}</td></tr></tbody>
      </table></div>
      <div v-if="selected.objects?.length" class="wb-table-scroll"><table class="wb-table"><thead><tr><th scope="col">样本行 ID</th><th scope="col">输出</th><th scope="col">业务编号</th><th scope="col">清理状态</th></tr></thead>
        <tbody><tr v-for="obj in selected.objects" :key="`${obj.row_id}:${obj.output}`"><td :title="obj.row_id">{{ obj.row_id.slice(0, 12) }}</td><td>{{ obj.output }}</td><td>{{ obj.business_id }}</td><td>{{ cleanupStatus[obj.cleanup_state] }}</td></tr></tbody>
      </table></div>
    </div>
  </section>
</template>

<style scoped>
.factory-run-detail { padding: 12px 20px 20px; overflow-wrap: anywhere; }
.factory-run-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
.factory-run-detail [data-linked-step="true"] td { background: var(--el-color-warning-light-9); }
</style>
