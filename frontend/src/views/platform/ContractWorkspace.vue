<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Refresh } from '@element-plus/icons-vue'
import { getSubmission, loadDelivery } from '@/api/delivery'
import { listRecipes, listTemplates } from '@/api/factory'
import { catalog, getRun, listImports, listRuns, listScenarios } from '@/api/contracts'
import ContractExecution from './ContractExecution.vue'
import ContractImport from './ContractImport.vue'
import ContractRunReport from './ContractRunReport.vue'
import ExpertRecommendations from './ExpertRecommendations.vue'
import { contractError, importSources, runStates, toId } from './ContractState'

const props = defineProps({ project: Number, manage: Boolean, initialSubmission: String })
const route = useRoute(), router = useRouter()
const tabs = [['contract', '契约同步'], ['execute', '业务场景与执行'], ['history', '执行报告']]
const tab = ref('contract'), submission = ref(null), delivery = ref(null), deliveryPage = ref(1), listing = ref(false)
const state = ref({}), imports = ref([]), scenarios = ref([]), runs = ref([]), report = ref(null)
const templates = ref([]), recipes = ref([]), loading = ref(false)
const error = ref(''), deliveryError = ref(''), reportError = ref('')
const reportRunId = ref(null), reportLoading = ref(false)
const selection = computed(() => delivery.value?.submissions?.find(row => row.id === submission.value))
const editable = computed(() => props.manage && !!delivery.value && !delivery.value.archived)
const ready = computed(() => {
  if (selection.value?.status !== 'ready') return false
  const environment = delivery.value?.environments?.find(row => row.id === selection.value.environment_id)
  return !environment || environment.current_submission_id === submission.value
})
const revision = computed(() => state.value.revision)
let sequence = 0, deliverySequence = 0, reportSequence = 0, dataSequence = 0

async function readDelivery(page = 1) {
  const n = ++deliverySequence
  listing.value = true
  deliveryError.value = ''
  try {
    const data = await loadDelivery(props.project, page)
    if (n !== deliverySequence) return
    const rows = [...(data.submissions || [])]
    if (submission.value && !rows.some(row => row.id === submission.value)) {
      try { rows.unshift(await getSubmission(props.project, submission.value)) }
      catch (e) { if (n === deliverySequence) deliveryError.value = contractError(e, '未找到指定送测单') }
    }
    if (n !== deliverySequence) return
    delivery.value = { ...data, submissions: rows.filter(Boolean) }
    deliveryPage.value = page
  } catch (e) { if (n === deliverySequence) deliveryError.value = contractError(e, '送测单读取失败') }
  finally { if (n === deliverySequence) listing.value = false }
}

async function readWorkspace(refresh = false) {
  const n = ++sequence
  loading.value = true
  error.value = ''
  if (!refresh) { state.value = {}; imports.value = []; runs.value = []; scenarios.value = [] }
  if (!submission.value) { loading.value = false; return }
  try {
    const [next, imported, saved, history] = await Promise.all([
      catalog(props.project, submission.value), listImports(props.project, submission.value), listScenarios(props.project), listRuns(props.project, submission.value),
    ])
    if (n !== sequence) return
    state.value = next
    imports.value = imported.results || []
    scenarios.value = saved.results || []
    runs.value = history.results || []
  } catch (e) { if (n === sequence) error.value = contractError(e, '无法读取送测契约工作区') }
  finally { if (n === sequence) loading.value = false }
}

async function readData() {
  const n = ++dataSequence
  try {
    const [samples, plans] = await Promise.all([listTemplates(props.project), listRecipes(props.project)])
    if (n !== dataSequence) return
    templates.value = samples.results || []
    recipes.value = plans.results || []
  } catch (e) { if (n === dataSequence) error.value = contractError(e, '读取数据工厂选项失败') }
}
function setTab(key) {
  tab.value = key
  if (key === 'history') readWorkspace(true)
}
function setSubmission(id) {
  submission.value = toId(id)
  const query = { ...route.query, section: 'contracts' }
  delete query.record
  delete query.submission
  if (submission.value) query.submission = submission.value
  router.replace({ query })
}
async function readReport(id) {
  const n = ++reportSequence
  reportRunId.value = id
  reportLoading.value = true
  reportError.value = ''
  report.value = null
  try {
    const result = await getRun(props.project, id)
    if (n !== reportSequence) return
    if (toId(result?.id) !== toId(id) || ((route.query.record != null || result.submission_id != null) && toId(result.submission_id) !== submission.value))
      throw new Error('契约运行与当前送测单不匹配')
    report.value = result
  } catch (e) { if (n === reportSequence) reportError.value = contractError(e, '无法读取执行报告') }
  finally { if (n === reportSequence) reportLoading.value = false }
}
watch(() => props.initialSubmission, value => { submission.value = toId(value) }, { immediate: true })
watch([() => props.project, submission], ([project, id], [previousProject]) => {
  if (project !== previousProject) {
    delivery.value = null; deliveryPage.value = 1; tab.value = 'contract'
  }
  dataSequence++; templates.value = []; recipes.value = []
  readWorkspace()
  if (project !== previousProject || (id && !selection.value)) readDelivery(deliveryPage.value)
}, { immediate: true })
watch([() => props.project, submission, () => route.query.record], ([project, id, record]) => {
  reportSequence++; report.value = null; reportError.value = ''; reportRunId.value = null; reportLoading.value = false
  if (!id || record == null || (route.query.project != null && route.query.project !== String(project))) return
  tab.value = 'history'
  if (toId(record)) readReport(toId(record))
  else reportError.value = '契约运行编号无效'
}, { immediate: true })
watch([tab, editable, () => props.project, submission], ([view, canEdit]) => {
  if (view === 'execute' && canEdit) readData()
})
onBeforeUnmount(() => { sequence++; deliverySequence++; reportSequence++; dataSequence++ })
</script>

<template>
  <div class="contract-workspace wb">
    <header class="contract-heading">
      <div>
        <h2>送测契约与执行</h2>
        <p v-if="revision" class="wb-muted">契约 v{{ revision.version }} · {{ importSources[revision.source] }} · <code>{{ revision.commit_sha }}</code></p>
        <p v-else-if="submission && !loading && !error && !deliveryError && !listing" class="wb-muted">当前送测单尚无已确认契约。<button v-if="editable" class="wb-text" @click="setTab('contract'); $nextTick(() => $refs.importArea?.focus())">前往契约导入</button><span v-else>请联系项目维护者导入契约。</span></p>
      </div>
      <button type="button" class="wb-button" :disabled="listing || loading" @click="readDelivery(deliveryPage); readWorkspace(true)"><Refresh />刷新</button>
    </header>
    <div class="contract-selector">
      <label>送测单<select :value="submission || ''" :disabled="listing" @change="setSubmission($event.target.value)">
        <option value="">选择送测单</option>
        <option v-if="submission && !selection" :value="submission">#{{ submission }}</option>
        <option v-for="row in delivery?.submissions" :key="row.id" :value="row.id">#{{ row.id }} · {{ row.title }}</option>
      </select></label>
      <div v-if="delivery?.total > delivery?.page_size" class="contract-pagination">
        <button type="button" class="wb-button" :disabled="listing || deliveryPage === 1" @click="readDelivery(deliveryPage - 1)">上一页</button>
        <span>{{ deliveryPage }} / {{ Math.ceil(delivery.total / delivery.page_size) }}</span>
        <button type="button" class="wb-button" :disabled="listing || deliveryPage * delivery.page_size >= delivery.total" @click="readDelivery(deliveryPage + 1)">下一页</button>
      </div>
      <span v-if="selection" class="wb-pill">{{ ready ? '已就绪' : '未就绪' }}</span>
      <router-link v-if="!submission" class="wb-text" :to="{ path: '/deployments', query: { project, delivery: 'app' } }">应用测试环境</router-link>
    </div>
    <p v-if="deliveryError" role="alert" class="wb-error">{{ deliveryError }}</p>
    <p v-if="error" role="alert" class="wb-error">{{ error }}</p>
    <p v-if="loading" role="status" class="wb-muted">正在读取契约和执行记录…</p>
    <div v-if="submission" class="wb-segmented" aria-label="送测契约视图">
      <button v-for="[key, label] in tabs" :key="key" type="button" :aria-pressed="tab === key" @click="setTab(key)">{{ label }}</button>
    </div>
    <template v-if="submission && tab === 'contract'">
      <div ref="importArea" tabindex="-1"><ContractImport :key="`${project}:${submission}`" :project="project" :submission="submission" :imports="imports" :manage="editable && !!selection" @refresh="readWorkspace(true)" /></div>
      <div v-if="state.operations?.length" class="wb-table-scroll" aria-label="已同步契约接口">
        <table class="wb-table"><thead><tr><th scope="col">契约接口</th><th scope="col">必填字段</th><th scope="col">默认状态码</th></tr></thead>
          <tbody><tr v-for="row in state.operations" :key="row.id"><td><code>{{ row.key }}</code></td><td>{{ row.required?.join('、') || '—' }}</td><td>{{ row.expected_status }}</td></tr></tbody>
        </table>
      </div>
      <ExpertRecommendations :project="project" context="contract" :module="selection?.module" :version="revision?.commit_sha?.length <= 100 ? revision.commit_sha : undefined" />
    </template>
    <ContractExecution v-else-if="submission && tab === 'execute'" :key="`${project}:${submission}:${revision?.id ?? ''}`" :project="project" :submission="submission"
      :manage="editable" :ready="ready" :revision="revision" :operations="state.operations || []" :cases="state.cases || []"
      :scenarios="scenarios" :templates="templates" :recipes="recipes" @refresh="readWorkspace(true)" />
    <section v-else-if="submission && tab === 'history'" class="contract-history">
      <div v-if="runs.length" class="wb-table-scroll"><table class="wb-table"><thead><tr><th scope="col">执行编号</th><th scope="col">场景版本</th><th scope="col">状态</th><th scope="col">记录时间</th></tr></thead>
        <tbody><tr v-for="run in runs" :key="run.id"><td><button type="button" class="wb-text" @click="readReport(run.id)">#{{ run.id }}</button></td>
          <td>#{{ run.scenario_id }} · v{{ run.scenario_version }}</td><td>{{ runStates[run.status] || run.status }}</td><td>{{ run.created_at }}</td></tr></tbody></table></div>
      <div v-else-if="!loading && !error" class="wb-empty"><p role="status">此送测单暂无契约执行记录。</p><button v-if="editable && ready && revision" type="button" class="wb-text" @click="setTab('execute')">前往业务场景与执行</button><span v-else>送测单就绪并完成契约执行后，可在这里查看报告。</span></div>
      <p v-if="reportLoading" class="wb-muted" role="status">正在读取执行报告…</p>
      <div v-if="reportError" class="contract-selector">
        <p class="wb-error" role="alert">{{ reportError }}</p>
        <button v-if="reportRunId" type="button" class="wb-button" @click="readReport(reportRunId)">重试读取报告</button>
      </div>
      <ContractRunReport :project="project" :manage="editable" :run="report" />
    </section>
  </div>
</template>

<style scoped>
.contract-workspace, .contract-history { display: grid; gap: 16px; min-width: 0; }
.contract-workspace { padding: 18px 20px; }
.contract-heading, .contract-selector, .contract-pagination { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; }
.contract-heading { justify-content: space-between; }
.contract-heading h2, .contract-workspace > p { margin: 0; }
.contract-heading h2 { font-size: 17px; }
.contract-heading p { margin: 4px 0 0; }
.contract-heading code, .contract-workspace td { overflow-wrap: anywhere; }
.contract-selector label { display: inline-flex; align-items: center; gap: 8px; min-width: 0; }
.contract-selector select { min-width: 135px; max-width: min(400px, 75vw); }
</style>
