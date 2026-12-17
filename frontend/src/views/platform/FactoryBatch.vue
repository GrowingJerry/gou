<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { getSubmission, loadDelivery } from '@/api/delivery'
import { createRun, listTemplates, listVersions, previewInputs } from '@/api/factory'
import { newRequestKey, optionsAll } from '@/api/platform'
import { factoryMessage } from './factory'

const props = defineProps({ project: Number, recipe: Object, editable: Boolean, linkedSubmission: Number })
const emit = defineEmits(['prepared'])
const targets = ref([]), datasets = ref([]), templates = ref([]), versions = ref([])
const submission = ref(''), source = ref(''), dataset = ref(null), template = ref(null), version = ref(null), requestCount = ref(0)
const available = ref([]), selected = ref([]), plan = ref(null), rowPage = ref(1), rowError = ref('')
const busy = ref(false), error = ref(''), ready = ref(false)
let pendingKey = null, lastSignature = ''
const visibleRows = computed(() => available.value.slice((rowPage.value - 1) * 20, rowPage.value * 20))
const currentTarget = computed(() => targets.value.find(target => target.id === submission.value))
const selection = computed(() => ({ recipe_id: props.recipe?.id, request_count: requestCount.value,
  ...(source.value === 'dataset' ? { dataset_id: dataset.value } : {}),
  ...(source.value === 'template' ? { template_version_id: version.value } : {}),
  ...(available.value.length && selected.value.length ? { row_ids: selected.value } : {}),
}))
const validSource = computed(() => source.value === '' || (source.value === 'template' ? !!version.value : !!dataset.value))
const canPreview = computed(() => !!props.recipe && validSource.value && Number.isInteger(requestCount.value) &&
  requestCount.value >= 0 && requestCount.value <= 20 && (!available.value.length || selected.value.length))
const canPrepare = computed(() => props.editable && !!currentTarget.value && plan.value?.within_budget && !busy.value)
const valueText = value => value === undefined ? '' : JSON.stringify(value)

async function perform(fn) {
  if (busy.value) return
  busy.value = true; error.value = ''
  try { await fn() } catch (e) { error.value = factoryMessage(e) }
  finally { busy.value = false }
}
async function loadSources() {
  const [board, oldDatasets, templatePage] = await Promise.all([
    loadDelivery(props.project), optionsAll(props.project, 'datasets'), listTemplates(props.project, 1),
  ])
  const allTemplates = [...templatePage.results]
  for (let page = 2; allTemplates.length < templatePage.total; page++) {
    const data = await listTemplates(props.project, page)
    if (!data.results.length) break
    allTemplates.push(...data.results)
  }
  const current = board.environments.filter(env => env.current_submission_id && env.approved !== false)
  const missing = current.filter(env => !board.submissions.some(row => row.id === env.current_submission_id))
  const extra = await Promise.all(missing.map(env => getSubmission(props.project, env.current_submission_id).catch(() => null)))
  targets.value = [...board.submissions, ...extra.filter(Boolean)].flatMap(row => {
    const env = current.find(item => item.id === row.environment_id && item.current_submission_id === row.id)
    return env && row.status === 'ready' && row.requested_sha && row.actual_sha === row.requested_sha
      ? [{ ...row, environment: env.name }] : []
  })
  datasets.value = oldDatasets; templates.value = allTemplates; ready.value = true
  if (!targets.value.some(target => target.id === submission.value)) submission.value = ''
  if (targets.value.some(target => target.id === props.linkedSubmission)) submission.value = props.linkedSubmission
}
onMounted(() => perform(loadSources))
watch(() => props.linkedSubmission, id => {
  if (targets.value.some(target => target.id === id)) submission.value = id
})
function resetRows() {
  available.value = []; selected.value = []; rowPage.value = 1; plan.value = null; rowError.value = ''
}
watch([source, dataset, version, () => props.recipe?.id], resetRows, { flush: 'sync' })
watch([requestCount, submission, selected], () => { plan.value = null }, { flush: 'sync', deep: true })
async function changeTemplate() {
  version.value = null; versions.value = []
  if (!template.value) return
  await perform(async () => {
    const all = []
    for (let page = 1; ; page++) {
      const data = await listVersions(props.project, template.value, page)
      all.push(...data.results)
      if (!data.results.length || all.length >= data.total) break
    }
    versions.value = all; version.value = all[0]?.id || null
  })
}
function preview() {
  return perform(async () => {
    rowError.value = ''
    try {
      const data = await previewInputs(props.project, selection.value)
      if (!available.value.length) {
        available.value = data.rows; selected.value = data.rows.map(row => row.row_id)
      }
      plan.value = data
    } catch (e) {
      plan.value = null
      rowError.value = factoryMessage(e)
    }
  })
}
function fit() {
  if (!plan.value) return
  const perRow = plan.value.total_calls / plan.value.rows.length
  if (perRow > 0) selected.value = selected.value.slice(0, Math.floor(plan.value.call_limit / perRow))
}
function prepare() {
  if (!canPrepare.value) return
  return perform(async () => {
    const keySelection = plan.value.selection
    const signature = `quality-factory:${JSON.stringify([props.project, submission.value, keySelection])}`
    if (signature !== lastSignature || !pendingKey) {
      lastSignature = signature
      try { pendingKey = sessionStorage.getItem(signature) } catch { pendingKey = null }
      pendingKey ||= newRequestKey()
      try { sessionStorage.setItem(signature, pendingKey) } catch {}
    }
    const run = await createRun(props.project, { submission_id: submission.value, selection: { ...keySelection, run_key: pendingKey } })
    try { sessionStorage.removeItem(signature) } catch {}
    pendingKey = null; plan.value = null
    emit('prepared', run)
  })
}
</script>

<template>
  <section class="wb-panel">
    <header class="wb-panel-head"><h2>准备执行批次</h2><button class="wb-button" :disabled="busy" @click="perform(loadSources)">刷新送测单和样本</button></header>
    <p v-if="error" class="wb-callout wb-error" role="alert">{{ error }}</p>
    <div class="factory-batch wb-log-form">
      <div class="wb-form-grid">
        <label>送测单<select v-model="submission" :disabled="busy || !ready" aria-label="送测单">
          <option value="">请选择已就绪送测单</option><option v-for="target in targets" :key="target.id" :value="target.id">{{ target.environment }} · #{{ target.id }} {{ target.title }}</option>
        </select></label>
        <label>样本来源<select v-model="source" :disabled="busy || !ready"><option value="">不绑定输入样本</option><option value="template">样本模板版本</option><option value="dataset">旧数据集</option></select></label>
        <label v-if="source === 'dataset'">旧数据集<select v-model="dataset" :disabled="busy"><option :value="null">选择数据集</option><option v-for="item in datasets" :key="item.id" :value="item.id">{{ item.name }}</option></select></label>
        <template v-if="source === 'template'">
          <label>样本模板<select v-model="template" :disabled="busy" @change="changeTemplate"><option :value="null">选择模板</option><option v-for="item in templates" :key="item.template_id" :value="item.template_id">{{ item.name }}</option></select></label>
          <label>版本<select v-model="version" :disabled="busy || !template"><option :value="null">选择模板版本</option><option v-for="item in versions" :key="item.id" :value="item.id">v{{ item.version }} · {{ item.row_count }} 行</option></select></label>
        </template>
        <label>每行预计 API 请求数<input v-model.number="requestCount" type="number" :disabled="busy" aria-label="每行预计 API 请求数" min="0" max="20" /></label>
      </div>
      <p v-if="linkedSubmission && ready && !targets.some(target => target.id === linkedSubmission)" class="wb-callout">送测单 #{{ linkedSubmission }} 未就绪、已换版或不在当前项目。</p>
      <p v-else-if="currentTarget" class="wb-muted factory-wrap">运行版本：{{ currentTarget.actual_sha }}</p>
      <p v-if="!recipe" class="wb-muted">尚未选择场景配方。</p>
      <div class="factory-batch-actions">
        <button class="wb-button" :disabled="!canPreview || busy" @click="preview">预览所选行</button>
        <button v-if="editable" class="wb-button wb-primary" :disabled="!canPrepare" @click="prepare">准备所选样本</button>
      </div>
      <p v-if="rowError" class="wb-callout wb-error" role="alert">{{ rowError }} <button v-if="available.length" class="wb-text" @click="resetRows">重选样本</button></p>
      <div v-if="plan" class="wb-callout" role="status">
        <strong>{{ plan.total_calls }} / {{ plan.call_limit }} 次调用</strong> · 准备 {{ plan.prepare_calls }} · API {{ plan.case_calls }}。<template v-if="!plan.within_budget">超过上限，请选行或分批。<button class="wb-text" :disabled="busy" @click="fit">选取本批上限内的行</button></template>
      </div>
    </div>
    <template v-if="available.length">
      <div class="wb-table-scroll"><table class="wb-table factory-preview"><thead><tr><th scope="col">选择</th><th scope="col">稳定行 ID</th><th scope="col">样本</th><th scope="col">意图与预期</th></tr></thead>
        <tbody><tr v-for="row in visibleRows" :key="row.row_id">
          <td><input v-model="selected" type="checkbox" :value="row.row_id" :disabled="busy" :aria-label="`选择样本行 ${row.row_id}`" /></td>
          <td :title="row.row_id">{{ row.row_id.slice(0, 12) }}</td>
          <td><details><summary>{{ Object.keys(row.values).length }} 个输入字段</summary><code>{{ valueText(row.values) }}</code></details>
            <p v-if="row.missing_fields?.length" class="wb-muted">缺失：{{ row.missing_fields.join('、') }}</p><p v-if="row.invalid_fields?.length" class="wb-muted">故意无效：{{ row.invalid_fields.join('、') }}</p>
          </td><td>{{ row.intent || '—' }}<br v-if="row.expected" />{{ row.expected }}</td>
        </tr></tbody>
      </table></div>
      <footer class="wb-panel-foot"><button class="wb-button" :disabled="busy || rowPage === 1" @click="rowPage--">上一页选行</button><span>已选 {{ selected.length }} / {{ available.length }} 行</span><button class="wb-button" :disabled="busy || rowPage * 20 >= available.length" @click="rowPage++">下一页选行</button></footer>
    </template>
  </section>
</template>

<style scoped>
.factory-batch { padding: 12px 20px 18px; }
.factory-batch-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.factory-preview { min-width: 450px; }
.factory-preview td { max-width: 270px; overflow-wrap: anywhere; }
.factory-preview code { white-space: pre-wrap; }
.factory-wrap { overflow-wrap: anywhere; }
</style>
