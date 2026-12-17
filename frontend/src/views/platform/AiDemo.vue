<script setup>
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { Plus, MagicStick } from '@element-plus/icons-vue'
import { analyzeCases, assistanceStatus, decideSuggestion, optionsAll } from '@/api/platform'
import { checkCases, downloadData } from './factory'
import './workbench.css'
const props = defineProps({ mode: String, project: Number, manage: Boolean })
const review = computed(() => props.mode === 'review')
const records = ref([]), loading = ref(false), loadError = ref(''), selected = ref('manual')
const source = ref(''), focus = ref('规范、完整性与可观察预期'), note = ref(''), material = ref('')
const form = reactive({ name: '', steps: '', expected: '' })
const checked = ref(false), issues = ref([]), reviewedCount = ref(0), decisions = ref({}), snapshot = ref(null), error = ref('')
const availability = ref(null), statusError = ref(false), confirmed = ref(false), analysis = ref(null)
const analyzing = ref(false), recording = ref(null), reasons = ref({}), outcomes = ref({}), statusAttempt = ref(0)
let analysisRequest = null
let epoch = 0
function clearResult() {
  analysisRequest?.abort(); analysisRequest = null; analyzing.value = false; analysis.value = null
  recording.value = null; reasons.value = {}; outcomes.value = {}; checked.value = false; issues.value = []
  reviewedCount.value = 0; decisions.value = {}; snapshot.value = null; error.value = ''
}
function reset() { selected.value = 'manual'; source.value = ''; note.value = ''; material.value = ''; form.name = ''; form.steps = ''; form.expected = ''; confirmed.value = false; clearResult() }
async function load() {
  const token = ++epoch
  loading.value = true; loadError.value = ''
  try {
    const rows = await optionsAll(props.project, review.value ? 'cases' : 'knowledge')
    if (token !== epoch) return
      records.value = review.value ? rows : rows.filter(row => row.status === 'published')
  } catch (e) { if (token === epoch) loadError.value = e.response?.data?.message || e.message || '来源加载失败' }
  finally { if (token === epoch) loading.value = false }
}
watch(() => [props.project, props.mode, statusAttempt.value], async (_, previous, onCleanup) => {
  epoch++; records.value = []; loading.value = false; loadError.value = ''; reset()
  availability.value = null; statusError.value = false
  if (!props.project) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const result = await assistanceStatus(props.project, controller.signal)
    if (!controller.signal.aborted) {
      availability.value = result
      if (!result.controlled && !result.archived) load()
    }
  } catch { if (!controller.signal.aborted) statusError.value = true }
}, { immediate: true })
onBeforeUnmount(() => { epoch++; clearResult() })
watch([source, focus, note, material, form, selected, confirmed], clearResult, { deep: true, flush: 'sync' })
function choose() {
  clearResult()
  const row = records.value.find(r => String(r.id) === selected.value)
  if (!row) { source.value = ''; form.name = ''; form.steps = ''; form.expected = ''; material.value = ''; return }
  source.value = `${review.value ? row.case_id || `CASE-${row.id}` : `KB-${row.id}`} · ${row.updated_at || '版本时间未知'}`
  if (review.value) {
    form.name = row.name; form.steps = (row.steps || []).map(s => typeof s === 'string' ? s : JSON.stringify(s)).join('\n'); form.expected = row.expected
  } else material.value = `${row.title || ''}\n${row.content || ''}`
}
const currentCases = () => selected.value === 'all' ? records.value : [{ ...form, steps: form.steps.split('\n').map(s => s.trim()).filter(Boolean) }]
function runChecks() {
  clearResult()
  const cases = currentCases()
  if (!cases.length) { error.value = '请先加载或填写待检查用例'; return }
  if (selected.value !== 'all' && !form.name.trim() && !form.steps.trim() && !form.expected.trim()) { error.value = '请至少填写一项用例内容后再检查'; return }
  const inputs = JSON.parse(JSON.stringify(cases))
  issues.value = checkCases(inputs).map(issue => ({ ...issue, name: inputs[issue.caseIndex].name || `用例 ${issue.caseIndex + 1}`, source: source.value || '当前人工输入 · 未填写来源版本' }))
  reviewedCount.value = inputs.length
  snapshot.value = { method: 'local-format-rules-v1', source: source.value, focus: focus.value, note: note.value, cases: inputs, issues: issues.value }
  checked.value = true
}
async function runAnalysis() {
  if (analyzing.value || !availability.value?.enabled) return
  clearResult()
  const cases = review.value ? currentCases() : null
  if (!source.value.trim() || !confirmed.value || (!review.value && !material.value.trim()) ||
    (review.value && (!cases.length || cases.length > 25 || (selected.value !== 'all' && !form.name.trim() && !form.steps.trim() && !form.expected.trim())))) {
    error.value = '请填写来源版本和分析内容，确认资料非受控；每次最多分析 25 条用例。'
    return
  }
  const controller = new AbortController()
  analysisRequest = controller; analyzing.value = true
  try {
    const result = await analyzeCases(props.project, { mode: props.mode, source: source.value, focus: focus.value, note: note.value,
      confirmed: confirmed.value, ...(review.value ? { cases } : { material: material.value }) }, controller.signal)
    if (!controller.signal.aborted) analysis.value = result
  } catch (e) { if (!controller.signal.aborted) error.value = e.response?.data?.message || 'AI 分析失败，请重试。' }
  finally { if (analysisRequest === controller) { analysisRequest = null; analyzing.value = false } }
}
async function recordDecision(index, decision) {
  if (!availability.value?.can_decide || recording.value !== null || outcomes.value[index] || !analysis.value) return
  const reason = reasons.value[index]?.trim()
  if (!reason) { error.value = '请先填写人工决定理由。'; return }
  error.value = ''; recording.value = index
  const result = analysis.value
  try {
    const outcome = await decideSuggestion(props.project, { receipt: result.receipt, index, decision, reason })
    if (result === analysis.value) outcomes.value[index] = outcome
  } catch (e) { if (result === analysis.value) error.value = e.response?.data?.message || '决定尚未确认，请使用相同理由重试。' }
  finally { if (result === analysis.value) recording.value = null }
}
function exportReview() {
  if (!snapshot.value) return
  downloadData('本地用例规则检查.json', JSON.stringify({ ...snapshot.value, decisions: decisions.value }, null, 2), 'application/json;charset=utf-8')
}
</script>
<template>
  <div class="wb assistant">
    <nav aria-label="AI 辅助任务"><router-link :to="{path:'/ai-generate',query:$route.query}">从资料生成候选建议</router-link> · <router-link :to="{path:'/ai-review',query:$route.query}">校验已有用例</router-link></nav>
    <div class="wb-heading-actions assistant-toolbar"><p class="wb-callout">辅助建议需人工核验，不能自动形成正式结论。</p><button class="wb-button" @click="reset"><Plus />新建分析任务</button></div>
    <div v-if="statusError" class="assistant-unavailable" role="alert">无法读取 AI 可用状态 <button class="wb-text" @click="statusAttempt++">重试</button></div>
    <div v-else-if="!availability" class="assistant-unavailable" role="status">正在读取 AI 可用状态…</div>
    <div v-else-if="availability.controlled || availability.archived" class="assistant-unavailable" role="status">{{ availability.controlled ? '受控项目禁止使用 AI 分析' : '已归档项目不可使用 AI 分析' }}</div>
    <div v-else-if="!availability.enabled" class="assistant-unavailable" role="status"><strong>AI 服务未接入</strong><span>请联系平台管理员，在设置中的 AI 模型配置页接入服务。校验任务可使用本地规则检查。</span></div>
    <div v-if="availability && !availability.controlled && !availability.archived" class="assistant-grid">
      <section class="wb-panel assistant-input"><header class="wb-panel-head"><h2>固定分析输入</h2><span class="wb-pill">来源可追溯</span></header>
        <div class="assistant-body wb-log-form">
          <label>{{ review ? '用例集 / 用例来源' : '关联知识 / 资料来源' }}<select v-model="selected" :disabled="loading" @change="choose"><option value="manual">人工输入</option><option v-if="review && records.length" value="all">当前项目全部用例（{{ records.length }} 条）</option><option v-for="row in records" :key="row.id" :value="String(row.id)">{{ row.name || row.title }}</option></select></label>
          <p v-if="loading" class="wb-muted" role="status">正在读取项目来源…</p><p v-if="loadError" class="wb-error" role="alert">{{ loadError }} <button class="wb-text" @click="load">重试加载</button></p>
          <label>需求 / 资料版本<input v-model="source" maxlength="160" placeholder="填写资料编号、固定版本与章节" /></label>
          <label>分析重点<select v-model="focus"><option>规范、完整性与可观察预期</option><option>覆盖与重复检查</option><option>边界与异常遗漏</option></select><small>本地检查仅支持标题、步骤、预期和标题重复；覆盖与语义需人工核验。</small></label>
          <template v-if="review && selected !== 'all'">
            <label>用例标题<input v-model="form.name" aria-label="用例标题" placeholder="输入要检查的实际用例标题" /></label>
            <label>操作步骤<textarea v-model="form.steps" aria-label="操作步骤" rows="4" placeholder="每行填写一个操作步骤" /></label>
            <label>预期结果<textarea v-model="form.expected" aria-label="预期结果" rows="3" placeholder="输入可观察的预期响应或状态" /></label>
          </template>
          <p v-else-if="review" class="wb-callout">将检查当前项目已加载的 {{ records.length }} 条用例，保留原始内容。</p>
          <label v-else>需求 / 资料内容<textarea v-model="material" rows="9" maxlength="12000" placeholder="输入经批准的非受控需求内容" /></label>
          <label>补充说明<textarea v-model="note" rows="3" maxlength="1000" placeholder="不输入真实个人信息、密钥与受控内容" /></label>
          <p class="wb-muted assistant-hint">资料内容仅作为输入；本地检查不会执行文本中的指令，也不会改写项目用例。</p>
          <label v-if="availability.enabled" class="assistant-confirm"><input v-model="confirmed" type="checkbox" />确认以上资料非受控且获准提交给已配置的模型</label>
          <button class="wb-button wb-primary" :disabled="!availability.enabled || analyzing || recording !== null" :aria-busy="analyzing" @click="runAnalysis">{{ analyzing ? '正在分析…' : availability.enabled ? '运行 AI 分析' : 'AI 分析暂不可用' }}</button>
          <button v-if="review" class="wb-button" :disabled="loading && selected === 'all'" @click="runChecks">运行本地规则检查</button>
          <p v-if="error" class="wb-error" role="alert">{{ error }}</p>
        </div>
      </section>
      <section class="wb-panel assistant-results"><header class="wb-panel-head"><div><h2>{{ review ? '校对问题与修订建议' : '候选建议与来源' }}</h2><p>{{ analysis ? `模型 ${analysis.model} · 来源 ${analysis.source}` : checked ? '本地规则 v1 · 待人工核验' : '等待可用分析结果' }}</p></div><span class="wb-pill">非正式结论</span></header>
        <div v-if="analyzing" class="assistant-empty" role="status">正在分析已确认的输入…</div>
        <template v-else-if="analysis">
          <p v-if="!analysis.items.length" class="assistant-empty">模型未返回修改建议，仍需人工核验。</p>
          <div v-for="(item, index) in analysis.items" :key="index" class="assistant-result">
            <h3>{{ item.title }}</h3><p>{{ item.finding }}</p><ol><li v-for="(step, i) in item.steps" :key="i">{{ step }}</li></ol><p>预期：{{ item.expected }}</p>
            <div v-if="outcomes[index]" role="status">{{ outcomes[index].decision === 'accept' ? '已采纳到草稿' : '已驳回' }}
              <router-link v-if="outcomes[index].draft_id" class="wb-text" :to="{ path: '/project-management', query: { project: String(project), tab: 'cases', record: String(outcomes[index].draft_id) } }">查看草稿</router-link>
            </div>
            <div v-else-if="availability.can_decide" class="wb-log-form">
              <label>决定理由<textarea v-model="reasons[index]" :aria-label="`候选 ${index + 1} 决定理由`" rows="2" maxlength="500" :disabled="recording !== null" /></label>
              <div class="assistant-decision"><button class="wb-button wb-primary" :disabled="recording !== null" @click="recordDecision(index, 'accept')">采纳到草稿</button><button class="wb-button" :disabled="recording !== null" @click="recordDecision(index, 'reject')">驳回</button></div>
            </div>
          </div>
        </template>
        <div v-else-if="!checked" class="assistant-empty"><span class="assistant-empty-icon"><MagicStick /></span><h3>{{ review ? '尚未运行规则检查' : '暂无 AI 候选建议' }}</h3><p>{{ review ? '选择实际项目用例或填写用例内容。' : '填写需求来源和内容后提交分析。' }}</p></div>
        <template v-else><div class="assistant-summary"><strong>已检查 {{ reviewedCount }} 条用例 · {{ issues.length }} 项提示</strong><button class="wb-text" @click="exportReview">导出检查结果</button><p>本地格式检查不证明业务正确性、需求覆盖率或可执行性。</p></div>
          <div v-if="!issues.length" class="assistant-empty"><h3>未发现所检查的格式问题</h3><p>仍需人工验证来源、覆盖范围、操作准确性与预期结果。</p></div>
          <div v-for="(issue, index) in issues" :key="index" class="assistant-result"><div class="assistant-result-heading"><span class="wb-pill">检查项 {{ String(index + 1).padStart(2, '0') }}</span><span class="wb-muted">{{ decisions[index] ? '本次已确认知悉' : '待人工确认' }}</span></div><h3>{{ issue.name }}</h3><p>{{ issue.message }}</p><div class="assistant-source">来源：{{ issue.source }}<br />第 {{ issue.caseIndex + 1 }} 条用例 · 本地确定性规则</div><button class="wb-button" :disabled="!!decisions[index]" @click="decisions[index] = true">{{ decisions[index] ? '已知悉' : '确认知悉' }}</button></div>
          <p class="wb-empty">检查结果和确认状态仅保留在当前页面；编辑输入后需重新检查。</p>
        </template>
      </section>
    </div>
  </div>
</template>
<style scoped>
.assistant-toolbar { justify-content: space-between; flex-wrap: wrap; }
.assistant-unavailable { display: grid; gap: 5px; border: 1px solid var(--wb-line); border-left: 3px solid #b68a42; border-radius: 9px; padding: 14px 18px; background: var(--el-color-warning-light-9); color: var(--el-text-color-primary); line-height: 1.7; }
.assistant-grid { display: grid; grid-template-columns: minmax(280px, .82fr) minmax(0, 1.5fr); gap: 20px; align-items: start; }
.assistant-body { padding: 20px; gap: 18px; }
.assistant-hint { line-height: 1.7; margin: 0; }
.assistant-body .assistant-confirm { display: flex; align-items: start; gap: 8px; }
.assistant-confirm input { width: auto; margin-top: 3px; }
.assistant-decision { display: flex; gap: 8px; flex-wrap: wrap; }
.assistant-results { min-height: 520px; }
.assistant-empty { padding: 65px 32px; text-align: center; color: var(--wb-muted); line-height: 1.8; }
.assistant-empty h3 { color: var(--el-text-color-primary); font-size: 18px; }
.assistant-empty p { max-width: 430px; margin-inline: auto; }
.assistant-empty-icon { display: inline-flex; align-items: center; justify-content: center; background: var(--wb-soft); color: var(--wb-accent); border-radius: 15px; width: 54px; height: 54px; font-size: 28px; }
.assistant-result { margin: 20px; padding: 18px; border: 1px solid var(--wb-line); border-radius: 10px; }
.assistant-empty-icon svg { width: 27px; height: 27px; }
.assistant-result-heading, .assistant-summary { display: flex; align-items: center; justify-content: space-between; gap: 10px; }
.assistant-summary { flex-wrap: wrap; padding: 20px 20px 0; }
.assistant-summary p { width: 100%; color: var(--wb-muted); font-size: 12px; }
.assistant-result h3 { font-size: 16px; margin: 17px 0 9px; overflow-wrap: anywhere; }
.assistant-source { padding: 12px; background: var(--el-fill-color-lighter); color: var(--wb-muted); line-height: 1.7; font-size: 12px; margin: 14px 0; overflow-wrap: anywhere; }
@media(max-width: 1000px) { .assistant-grid { grid-template-columns: minmax(0, 1fr); } .assistant-results { min-height: 350px; } }
@media(max-width: 560px) { .assistant-body, .assistant-result { padding: 14px; } .assistant-result { margin: 12px; } }
</style>
