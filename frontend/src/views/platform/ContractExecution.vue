<script setup>
import { computed, ref, watch } from 'vue'
import { Check, Plus, Search, VideoPlay } from '@element-plus/icons-vue'
import { getVersion, listVersions } from '@/api/factory'
import { newRequestKey } from '@/api/platform'
import { executeRun, previewRun, saveScenario } from '@/api/contracts'
import ContractRunReport from './ContractRunReport.vue'
import ContractStep from './ContractStep.vue'
import { contractError, editStep, stepPayload, toId } from './ContractState'

const props = defineProps({ project: Number, submission: Number, manage: Boolean, ready: Boolean, revision: Object,
  operations: Array, cases: Array, scenarios: Array, templates: Array, recipes: Array })
const emit = defineEmits(['refresh'])
const scenarioId = ref(''), name = ref(''), caseId = ref(''), steps = ref([]), version = ref(null)
const template = ref(''), templateVersion = ref(''), versions = ref([]), sample = ref(null), rowIds = ref([]), recipe = ref('')
const error = ref(''), dataError = ref(''), busy = ref(false), loadingData = ref(false), preflight = ref(null), report = ref(null)
const notice = ref(''), frozen = ref(null)
const sampleReady = computed(() => !template.value || (!!templateVersion.value && !!sample.value?.rows?.length && !dataError.value))
let sid = 0, loadToken = 0
const saved = computed(() => props.scenarios.find(row => row.id === scenarioId.value))
const authorBody = () => ({ name: name.value, case_id: toId(caseId.value), revision_id: props.revision?.id,
  ...(scenarioId.value ? { version: version.value } : {}),
  steps: steps.value.map(({ entry }, index) => stepPayload(entry, index, steps.value.slice(0, index).map(item => item.entry.key))),
})
const baseline = ref('')
const dirty = computed(() => {
  try { return JSON.stringify(authorBody()) !== baseline.value } catch { return true }
})

function edit(row) {
  scenarioId.value = row?.id || ''
  name.value = row?.name || ''
  caseId.value = row?.case_id || ''
  version.value = row?.version || null
  steps.value = (row?.steps || []).map((step, index) => ({ id: ++sid, entry: editStep(step, index) }))
  preflight.value = null
  error.value = ''
  try { baseline.value = JSON.stringify(authorBody()) } catch { baseline.value = '' }
}
function addStep() {
  const next = ++sid
  steps.value.push({ id: next, entry: editStep({ key: `step${next}` }, steps.value.length) })
}
function move(index, direction) {
  const to = index + direction
  if (to >= 0 && to < steps.value.length) steps.value.splice(to, 0, steps.value.splice(index, 1)[0])
}
function requestInputs() {
  return { submission_id: props.submission, selection: {
    ...(templateVersion.value ? { template_version_id: templateVersion.value } : {}),
    ...(rowIds.value.length ? { row_ids: rowIds.value.slice() } : {}),
    ...(recipe.value ? { recipe_id: recipe.value } : {}),
  } }
}

async function useBusy(action, fallback) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try { await action() } catch (e) { error.value = contractError(e, fallback) }
  finally { busy.value = false }
}
async function save() {
  await useBusy(async () => {
    const out = await saveScenario(props.project, scenarioId.value, authorBody())
    edit(out)
    notice.value = `已保存场景 v${out.version}`
    emit('refresh')
  }, '保存场景失败')
}
async function preview() {
  if (!props.manage || !props.ready || !sampleReady.value || loadingData.value || dirty.value) return
  preflight.value = null
  await useBusy(async () => {
    preflight.value = await previewRun(props.project, scenarioId.value, requestInputs())
  }, '预检失败')
}
function requestKey(signature) {
  if (frozen.value?.signature === signature) return frozen.value.key
  let key
  try { key = sessionStorage.getItem(signature) } catch {}
  key ||= newRequestKey()
  try { sessionStorage.setItem(signature, key) } catch {}
  frozen.value = { signature, key }
  return key
}
function forgetKey(signature) {
  frozen.value = null
  try { sessionStorage.removeItem(signature) } catch {}
}
async function execute() {
  if (!props.manage || !props.ready || !preflight.value || !sampleReady.value || loadingData.value || dirty.value) return
  const body = { ...requestInputs(), revision_id: preflight.value.revision_id, scenario_version: preflight.value.scenario_version }
  const signature = `quality-contract:${JSON.stringify([props.project, scenarioId.value, body])}`
  await useBusy(async () => {
    try {
      report.value = await executeRun(props.project, scenarioId.value, body, requestKey(signature))
      forgetKey(signature)
      preflight.value = null
      emit('refresh')
    } catch (e) {
      const status = e.response?.status
      if (status && status < 500 && !e.response?.data?.data?.state) {
        forgetKey(signature)
        preflight.value = null
      } else {
        notice.value = '执行回执未确认，请优先查看执行报告；再次提交此预检会使用相同执行标识。'
      }
      throw e
    }
  }, '执行失败')
}
async function loadTemplate() {
  const n = ++loadToken, id = template.value
  versions.value = []
  sample.value = null
  templateVersion.value = ''
  rowIds.value = []
  dataError.value = ''
  loadingData.value = !!id
  if (!id) return
  try {
    const result = await listVersions(props.project, id)
    if (n === loadToken) {
      versions.value = result.results || []
      if (versions.value.length) {
        templateVersion.value = versions.value[0].id
        await loadRows()
      } else dataError.value = '当前模板没有可选择的版本'
    }
  } catch (e) { if (n === loadToken) dataError.value = contractError(e, '读取样本版本失败') }
  finally { if (n === loadToken) loadingData.value = false }
}
async function loadRows() {
  const n = ++loadToken
  sample.value = null
  rowIds.value = []
  dataError.value = ''
  loadingData.value = !!templateVersion.value
  if (!templateVersion.value) return
  try {
    const result = await getVersion(props.project, templateVersion.value)
    if (n !== loadToken) return
    sample.value = result
    if (!result?.rows?.length) dataError.value = '当前模板版本没有可用样本行'
  } catch (e) { if (n === loadToken) dataError.value = contractError(e, '读取样本行失败') }
  finally { if (n === loadToken) loadingData.value = false }
}
watch([template, templateVersion, rowIds, recipe, dirty], () => { preflight.value = null }, { deep: true })
edit(null)
</script>

<template>
  <section class="contract-execution">
    <div class="contract-tools">
      <label>已保存场景<select aria-label="已有接口场景" :value="scenarioId" :disabled="busy" @change="edit(scenarios.find(row => row.id === toId($event.target.value)))">
        <option value="">{{ manage ? '新建场景' : '选择场景' }}</option>
        <option v-for="row in scenarios" :key="row.id" :value="row.id">{{ row.name }} · v{{ row.version }}</option>
      </select></label>
    </div>
    <form v-if="manage && revision" class="scenario-form" @submit.prevent="save">
      <div class="contract-tools">
        <label>场景名称<input v-model.trim="name" maxlength="200" required :disabled="busy" /></label>
        <label>关联接口用例<select v-model="caseId" :disabled="busy" required><option value="" disabled>选择接口用例</option>
          <option v-if="caseId && !cases.some(row => row.id === caseId)" :value="caseId">用例 #{{ caseId }}</option>
          <option v-for="row in cases" :key="row.id" :value="row.id">{{ row.case_id }} · {{ row.name }}</option>
        </select></label>
        <button class="wb-button wb-primary" :disabled="busy || !steps.length || !dirty"><Check />保存场景</button>
      </div>
      <p v-if="!cases.length" class="wb-muted">项目暂无接口用例。</p>
      <ContractStep v-for="({ id, entry }, i) in steps" :key="id" :step="entry" :index="i" :total="steps.length" :operations="operations"
        :previous="steps.slice(0, i).map(row => row.entry.key)" :project="project" :submission="submission" :disabled="busy"
        @remove="steps.splice(i, 1)" @move="move(i, $event)" />
      <div><button type="button" class="wb-button" :disabled="busy || steps.length >= 20 || !operations.length" @click="addStep"><Plus />添加接口步骤</button></div>
    </form>
    <div v-else-if="!revision" class="wb-empty">送测单尚无已确认契约。</div>
    <div v-else-if="saved" class="readonly-scenario">
      <h3>{{ saved.name }} · v{{ saved.version }}</h3>
      <ol><li v-for="row in saved.steps" :key="row.key">{{ row.key }} · {{ operations.find(item => item.id === row.operation_id)?.key || `接口 #${row.operation_id}` }}</li></ol>
    </div>
    <div v-if="manage && scenarioId && revision" class="contract-execution-inputs">
      <h3>执行数据</h3>
      <div class="contract-tools">
        <label>样本模板<select v-model="template" :disabled="busy || loadingData" @change="loadTemplate"><option value="">不使用样本</option>
          <option v-for="row in templates" :key="row.template_id" :value="row.template_id">{{ row.name }}</option></select></label>
        <label v-if="versions.length">模板版本<select v-model="templateVersion" :disabled="busy || loadingData" @change="loadRows">
          <option v-for="row in versions" :key="row.id" :value="row.id">v{{ row.version }} · {{ row.row_count }} 行</option></select></label>
        <label>场景配方<select v-model="recipe" :disabled="busy"><option value="">不使用配方</option>
          <option v-for="row in recipes" :key="row.id" :value="row.id">{{ row.name }} · {{ row.step_count }} 步</option></select></label>
      </div>
      <p v-if="dataError" class="wb-error" role="alert">{{ dataError }} <button type="button" class="wb-text" :disabled="loadingData || busy" @click="templateVersion ? loadRows() : loadTemplate()">重新读取样本</button></p>
      <details v-if="sample?.rows?.length"><summary>样本数据行（{{ rowIds.length ? `已选 ${rowIds.length} 行` : `全部 ${sample.rows.length} 行` }}）</summary>
        <div class="contract-sample-rows"><label v-for="row in sample.rows" :key="row.row_id" class="wb-check">
          <input v-model="rowIds" type="checkbox" :value="row.row_id" :disabled="busy" />{{ row.row_id }}<template v-if="row.intent"> · {{ row.intent }}</template>
        </label></div></details>
      <div class="contract-tools">
        <button type="button" class="wb-button" :disabled="!ready || busy || loadingData || !sampleReady || dirty" @click="preview"><Search />预检与调用预算</button>
        <button type="button" class="wb-button wb-primary" :disabled="!ready || !preflight || busy || loadingData || !sampleReady || dirty" @click="execute"><VideoPlay />执行并生成报告</button>
        <span v-if="!ready" class="wb-muted">送测环境未就绪</span><span v-else-if="dirty" class="wb-muted">有未保存的场景编排</span>
      </div>
      <p v-if="preflight" class="wb-callout" role="status">共 {{ preflight.total_calls }} 次 · 配方 {{ preflight.prepare_calls }} 次 · 用例 {{ preflight.case_calls }} 次<template v-if="preflight.health_calls != null"> · 环境就绪检查 {{ preflight.health_calls }} 次</template>
        · {{ preflight.rows.length }} 行 · {{ preflight.environment.name }} · {{ preflight.environment.actual_sha }}
      </p>
    </div>
    <p v-if="error" role="alert" class="wb-error">{{ error }}</p>
    <p v-if="notice" role="status" class="wb-muted">{{ notice }}</p>
    <p v-if="busy" role="status" class="wb-muted">正在处理，请等待服务端回执…</p>
    <ContractRunReport :project="project" :manage="manage" :run="report" />
  </section>
</template>

<style scoped>
.contract-execution, .scenario-form, .contract-execution-inputs { display: grid; gap: 12px; min-width: 0; }
.contract-execution h3, .contract-execution p { margin: 0; overflow-wrap: anywhere; }
.contract-execution-inputs { padding-top: 12px; border-top: 1px solid var(--wb-line); }
.contract-tools { display: flex; align-items: end; flex-wrap: wrap; gap: 8px 12px; }
.contract-tools > label { display: grid; gap: 5px; min-width: 180px; max-width: 100%; }
.contract-tools select { max-width: 100%; }
.contract-sample-rows { display: grid; gap: 7px; max-height: 260px; padding: 10px 0; overflow: auto; }
.contract-sample-rows > label { overflow-wrap: anywhere; min-width: 0; }
</style>
