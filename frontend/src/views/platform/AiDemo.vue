<script setup>
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { ArrowRight, CircleCheck, Document, Download, EditPen, MagicStick, Plus, Tickets } from '@element-plus/icons-vue'
import AnalysisSignal from './AnalysisSignal.vue'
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
const decisionErrorAt = ref(null)
const resultPanel = ref(null)
const sourceInput = ref(null)
const materialInput = ref(null)
const titleInput = ref(null)
const stepsInput = ref(null)
const expectedInput = ref(null)
const inputs = computed(() => {
  if (!review.value) return [
    ['资料版本', source.value.trim() ? '已填写' : '待填写', sourceInput.value],
    ['需求内容', material.value.trim() ? material.value.length + ' 字' : '待填写', materialInput.value],
  ]
  if (selected.value === 'all') return []
  return [
    ['用例标题', form.name.trim() ? '已填写' : '待填写', titleInput.value],
    ['操作步骤', form.steps.trim() ? '已填写' : '待填写', stepsInput.value],
    ['预期结果', form.expected.trim() ? '已填写' : '待填写', expectedInput.value],
  ]
})
const inputSource = computed(() => {
  if (selected.value === 'manual') return '人工输入'
  if (selected.value === 'all') return '项目全部用例'
  return review.value ? '项目用例' : '已发布知识'
})
const filledFields = computed(() => inputs.value.map(([, state]) => state !== '待填写'))
const acknowledged = computed(() => Object.keys(checked.value ? decisions.value : outcomes.value).length)
const issueInputs = computed(() => ({
  name: titleInput.value, duplicate: titleInput.value, steps: stepsInput.value, expected: expectedInput.value,
}))
async function showResults() {
  await nextTick()
  const panel = resultPanel.value
  if (!panel) return
  panel.scrollTop = 0
  if (window.matchMedia?.('(max-width: 1000px)')?.matches) {
    panel.focus({ preventScroll:true })
    panel.scrollIntoView?.({ block:'start' })
  }
}
let analysisRequest = null
let epoch = 0
function clearResult() {
  analysisRequest?.abort(); analysisRequest = null; analyzing.value = false; analysis.value = null
  recording.value = null; reasons.value = {}; outcomes.value = {}; checked.value = false; issues.value = []
  reviewedCount.value = 0; decisions.value = {}; snapshot.value = null; error.value = ''; decisionErrorAt.value = null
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
  showResults()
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
  showResults()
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
  if (!reason) { error.value = '请先填写人工决定理由。'; decisionErrorAt.value = index; return }
  error.value = ''; decisionErrorAt.value = null; recording.value = index
  const result = analysis.value
  try {
    const outcome = await decideSuggestion(props.project, { receipt: result.receipt, index, decision, reason })
    if (result === analysis.value) outcomes.value[index] = outcome
  } catch (e) {
    if (result === analysis.value) {
      error.value = e.response?.data?.message || '决定尚未确认，请使用相同理由重试。'
      decisionErrorAt.value = index
    }
  }
  finally { if (result === analysis.value) recording.value = null }
}
function exportReview() {
  if (!snapshot.value) return
  downloadData('本地用例规则检查.json', JSON.stringify({ ...snapshot.value, decisions: decisions.value }, null, 2), 'application/json;charset=utf-8')
}
</script>
<template>
  <div class="wb assistant">
    <div class="assistant-toolbar">
      <nav aria-label="AI 辅助任务">
        <router-link :to="{path:'/ai-generate',query:$route.query}"><MagicStick aria-hidden="true" />从资料生成候选建议</router-link>
        <router-link :to="{path:'/ai-review',query:$route.query}"><Tickets aria-hidden="true" />校验已有用例</router-link>
      </nav>
      <button class="wb-button" @click="reset"><Plus />新建分析任务</button>
    </div>
    <div v-if="statusError" class="assistant-unavailable" role="alert">无法读取 AI 可用状态 <button class="wb-text" @click="statusAttempt++">重试</button></div>
    <div v-else-if="!availability" class="assistant-unavailable" role="status">正在读取 AI 可用状态…</div>
    <div v-else-if="availability.controlled || availability.archived" class="assistant-unavailable" role="status">{{ availability.controlled ? '受控项目禁止使用 AI 分析' : '已归档项目不可使用 AI 分析' }}</div>
    <div v-else-if="!availability.enabled" class="assistant-unavailable" role="status"><strong>AI 服务未接入</strong><span>{{ review ? '仍可运行本地规则检查，资料不会提交给模型。' : '请联系平台管理员在设置中配置 AI 模型。' }}</span><router-link v-if="!review" :to="{path:'/ai-review',query:$route.query}">转到本地校验 →</router-link></div>
    <div v-if="availability && !availability.controlled && !availability.archived" class="assistant-grid">
      <section class="wb-panel assistant-input">
        <header class="wb-panel-head">
          <h2><EditPen aria-hidden="true" />{{ review ? '待校验用例' : '分析输入' }}</h2>
          <span class="source-type">{{ inputSource }}</span>
        </header>
        <div class="assistant-body wb-log-form">
          <label class="paired">{{ review ? '用例来源' : '资料来源' }}<select v-model="selected" :disabled="loading" @change="choose"><option value="manual">人工输入</option><option v-if="review && records.length" value="all">当前项目全部用例（{{ records.length }} 条）</option><option v-for="row in records" :key="row.id" :value="String(row.id)">{{ row.name || row.title }}</option></select></label>
          <p v-if="loading" class="wb-muted" role="status">正在读取项目来源…</p><p v-if="loadError" class="wb-error" role="alert">{{ loadError }} <button class="wb-text" @click="load">重试加载</button></p>
          <label class="paired">需求 / 资料版本<input ref="sourceInput" v-model="source" maxlength="160" placeholder="填写资料编号、固定版本与章节" /></label>
          <label :class="{paired:review && selected !== 'all'}">分析重点<select v-model="focus"><option>规范、完整性与可观察预期</option><option>覆盖与重复检查</option><option>边界与异常遗漏</option></select></label>
          <template v-if="review && selected !== 'all'">
            <label class="paired">用例标题<input ref="titleInput" v-model="form.name" aria-label="用例标题" placeholder="输入要检查的实际用例标题" /></label>
            <label class="paired">操作步骤<textarea ref="stepsInput" v-model="form.steps" aria-label="操作步骤" rows="4" placeholder="每行填写一个操作步骤" /></label>
            <label class="paired">预期结果<textarea ref="expectedInput" v-model="form.expected" aria-label="预期结果" rows="4" placeholder="输入可观察的预期响应或状态" /></label>
          </template>
          <p v-else-if="review" class="wb-callout">将检查当前项目已加载的 {{ records.length }} 条用例，保留原始内容。</p>
          <label v-else>
            <span class="field-title">需求 / 资料内容<small>{{ material.length }} / 12000</small></span>
            <textarea ref="materialInput" v-model="material" aria-label="需求 / 资料内容" rows="6" maxlength="12000" placeholder="输入经批准的非受控需求内容" /></label>
          <label><span class="field-title">补充说明<small>选填</small></span><textarea v-model="note" aria-label="补充说明" rows="2" maxlength="1000" placeholder="不输入真实个人信息、密钥与受控内容" /></label>
          <p class="wb-muted assistant-hint">{{ review ? '本地只检查标题、重名、步骤和预期，不执行指令，也不改写用例。' : '仅使用获准的非受控资料。候选建议需人工核验后才能采纳到草稿。' }}</p>
          <label v-if="availability.enabled" class="assistant-confirm"><input v-model="confirmed" type="checkbox" />确认以上资料非受控且获准提交给已配置的模型</label>
          <div class="analysis-actions">
            <button v-if="availability.enabled || !review" class="wb-button" :class="{ 'wb-primary':availability.enabled }" :disabled="!availability.enabled || analyzing || recording !== null" :aria-busy="analyzing" @click="runAnalysis"><MagicStick aria-hidden="true" />{{ analyzing ? '正在分析…' : availability.enabled ? '运行 AI 分析' : 'AI 分析暂不可用' }}</button>
            <button v-if="review" class="wb-button" :class="{ 'wb-primary':!availability.enabled }" :disabled="loading && selected === 'all'" @click="runChecks"><Tickets aria-hidden="true" />运行本地规则检查</button>
          </div>
          <p v-if="error && !analysis" class="wb-error" role="alert">{{ error }}</p>
        </div>
      </section>
      <section ref="resultPanel" class="wb-panel assistant-results" tabindex="-1" aria-label="分析结果">
        <header class="wb-panel-head">
          <div>
            <h2><Document aria-hidden="true" />{{ review ? '校对问题与修订建议' : '候选建议与来源' }}</h2>
            <p v-if="analysis">模型 {{ analysis.model }} · 来源 {{ analysis.source }}</p>
            <p v-else-if="checked">本地规则 v1 · 待人工核验</p>
          </div>
          <span class="source-type">非正式结论</span>
        </header>
        <AnalysisSignal :busy="analyzing" :fields="filledFields" :case-count="records.length" :finished="!!analysis || checked"
          :review="review"
          :enabled="availability.enabled" :can-decide="availability.can_decide"
          :local="checked || (review && !availability.enabled)" :reviewed="acknowledged"
          :count="checked ? issues.length : analysis?.items.length" />
        <p v-if="error && !analyzing && !analysis" class="wb-error signal-error">{{ error }}</p>
        <div v-if="analyzing" class="assistant-empty" role="status">正在分析已确认的输入…</div>
        <template v-else-if="analysis">
          <p v-if="!analysis.items.length" class="assistant-empty">模型未返回修改建议，仍需人工核验。</p>
          <div v-for="(item, index) in analysis.items" :key="index" class="assistant-result">
            <div class="assistant-result-heading"><strong>候选 {{ index + 1 }} / {{ analysis.items.length }}</strong><span v-if="!outcomes[index]">{{ availability.can_decide ? '待人工决定' : '仅查看' }}</span></div>
            <h3>{{ item.title }}</h3><p>{{ item.finding }}</p><ol><li v-for="(step, i) in item.steps" :key="i">{{ step }}</li></ol><p>预期：{{ item.expected }}</p>
            <div v-if="outcomes[index]" class="recorded" aria-live="polite"><CircleCheck aria-hidden="true" />{{ outcomes[index].decision === 'accept' ? '已采纳到草稿' : '已驳回' }}
              <router-link v-if="outcomes[index].draft_id" class="wb-text" :to="{ path: '/project-management', query: { project: String(project), tab: 'cases', record: String(outcomes[index].draft_id) } }">查看草稿</router-link>
            </div>
            <div v-else-if="availability.can_decide" class="wb-log-form">
              <label>决定理由<textarea v-model="reasons[index]" :aria-label="`候选 ${index + 1} 决定理由`" rows="2" maxlength="500" :disabled="recording !== null" /></label>
              <p v-if="decisionErrorAt === index" class="wb-error" role="alert">{{ error }}</p>
              <p v-if="recording === index" role="status">正在保存人工决定…</p>
              <div class="assistant-decision"><button class="wb-button wb-primary" :disabled="recording !== null" @click="recordDecision(index, 'accept')">采纳到草稿</button><button class="wb-button" :disabled="recording !== null" @click="recordDecision(index, 'reject')">驳回</button></div>
            </div>
          </div>
        </template>
        <div v-else-if="!checked" class="assistant-empty">
          <h3>{{ review ? '尚未运行规则检查' : '暂无 AI 候选建议' }}</h3>
          <p>{{ review
            ? selected === 'all' ? '已选当前项目全部用例，可以运行本地检查。' : '可选择项目用例，或填写至少一项用例内容。'
            : availability.enabled ? '填写资料版本和内容后，确认提交给模型。' : '可先整理资料，接入服务后再分析。' }}</p>
          <div v-if="inputs.length" class="input-guide" role="group" aria-label="定位到分析输入">
            <button v-for="[name, state, input] in inputs" :key="name" type="button"
              :class="{ filled: state !== '待填写' }" @click="input?.focus()">
              <CircleCheck v-if="state !== '待填写'" aria-hidden="true" /><i v-else aria-hidden="true" />
              <span>{{ name }}</span><span>{{ state }}</span><ArrowRight aria-hidden="true" />
            </button>
          </div>
          <p>覆盖范围与业务正确性需人工核验。</p>
        </div>
        <template v-else><div class="assistant-summary"><strong>已检查 {{ reviewedCount }} 条用例 · {{ issues.length }} 项提示</strong><button class="wb-text" @click="exportReview"><Download aria-hidden="true" />导出检查结果</button><p>本地格式检查不证明业务正确性、需求覆盖率或可执行性。</p></div>
          <div v-if="!issues.length" class="assistant-empty"><h3>未发现所检查的格式问题</h3><p>仍需人工验证来源、覆盖范围、操作准确性与预期结果。</p></div>
          <div v-for="(issue, index) in issues" :key="index" class="assistant-result" :class="{ acknowledged:decisions[index] }">
            <div class="assistant-result-heading">
              <strong>检查项 {{ String(index + 1).padStart(2, '0') }}</strong>
              <span>{{ decisions[index] ? '本次已确认知悉' : '待人工确认' }}</span>
            </div>
            <h3>{{ issue.name }}</h3><p>{{ issue.message }}</p>
            <div class="assistant-source">来源：{{ source || inputSource + ' · 未填写来源版本' }}<br />第 {{ issue.caseIndex + 1 }} 条用例 · 本地确定性规则</div>
            <div class="assistant-decision">
              <button v-if="selected !== 'all' && issueInputs[issue.rule]" class="wb-button" @click="issueInputs[issue.rule].focus()">
                <EditPen aria-hidden="true" />定位到输入项
              </button>
              <button class="wb-button" :disabled="!!decisions[index]" @click="decisions[index] = true">
                <CircleCheck aria-hidden="true" />{{ decisions[index] ? '已知悉' : '确认知悉' }}
              </button>
            </div>
          </div>
          <p class="wb-empty">检查结果和确认状态仅保留在当前页面；编辑输入后需重新检查。</p>
        </template>
      </section>
    </div>
  </div>
</template>
<style scoped>
.assistant-toolbar, .analysis-actions, .assistant-result-heading, .assistant-summary, .field-title {
  display:flex; align-items:center; gap:10px; justify-content:space-between; flex-wrap:wrap;
}
.assistant-toolbar nav { display:flex; gap:2px; background:var(--ui-surface); border:1px solid var(--ui-line); padding:4px; border-radius:14px; }
.assistant-toolbar a { display:flex; gap:7px; align-items:center; min-height:36px; text-decoration:none; padding:0 12px; border-radius:10px; color:var(--ui-muted); }
.assistant-toolbar a:hover { background:var(--ui-subtle); }
.assistant-toolbar a.router-link-active { background:var(--ui-brand); color:var(--ui-on-primary); }
.assistant-unavailable {
  padding:10px 15px; display:flex; flex-wrap:wrap; gap:4px 14px; align-items:center; line-height:1.6;
  font-size:13px; background:var(--ui-warning-bg); border-radius:var(--ui-radius); color:var(--ui-warning);
}
.assistant .assistant-unavailable a { color:var(--ui-primary); margin-left:auto; font-weight:600; }
.assistant-grid { display:grid; grid-template-columns:minmax(0,1.16fr) minmax(340px,1fr); gap:16px; align-items:start; }
.assistant-grid .wb-panel-head { min-height:64px; gap:6px 10px; overflow-wrap:anywhere; border-radius:inherit; border-bottom-left-radius:0; border-bottom-right-radius:0; }
.wb-panel-head > div { flex:1; min-width:min(180px,100%); }
.wb-panel-head h2, .recorded { display:flex; align-items:center; gap:8px; }
.wb-panel-head h2 svg { width:20px; height:20px; color:var(--ui-primary); }
.source-type { color:var(--ui-muted); font-size:13px; }
.assistant-body { padding:18px 20px; grid-template-columns:repeat(2,minmax(0,1fr)); }
.assistant-body > :not(.paired) { grid-column:1/-1; }
.assistant-body :is(select,input,textarea) { scroll-margin-block:100px; }
.assistant-body small, .assistant-hint { color:var(--ui-muted); font-size:13px; line-height:1.6; margin:0; font-variant-numeric:tabular-nums; }
.assistant-body .assistant-confirm { display:flex; align-items:start; gap:8px; line-height:1.55; cursor:pointer; }
.assistant-confirm input { width:auto; margin:4px 0 0; }
.analysis-actions { padding-top:14px; border-top:1px solid var(--ui-line); }
.analysis-actions button { flex:auto; }
.assistant-results { scroll-margin-top:12px; overflow-wrap:anywhere; }
.assistant-empty { padding:15px 20px 22px; text-align:center; color:var(--ui-muted); line-height:1.7; }
.assistant-empty h3 { margin:0; font-size:17px; color:var(--ui-text); }
.assistant-empty p { font-size:14px; margin:6px auto 0; }
.assistant-empty p:last-child { font-size:13px; }
.input-guide { margin:18px auto; max-width:460px; border-block:1px solid var(--ui-line); }
.input-guide button {
  display:grid; grid-template-columns:auto 1fr auto auto; align-items:center; gap:12px; padding:12px 10px;
  background:none; cursor:pointer; font:inherit; font-size:14px; font-variant-numeric:tabular-nums;
  color:var(--ui-muted); text-align:left; border:0; width:100%; min-height:46px;
}
.input-guide i { width:16px; height:16px; border-radius:50%; border:1.5px dashed var(--ui-control-line); }
.input-guide button + button { border-top:1px solid var(--ui-line); }
.input-guide button span:first-of-type { color:var(--ui-text); font-weight:600; }
.input-guide button:hover { background:var(--ui-subtle); color:var(--ui-primary); }
.input-guide .filled :is(svg:first-child,span:last-of-type), .recorded { color:var(--ui-success); font-weight:600; }
.signal-error { margin:12px 20px; }
.assistant-summary, .assistant-result { margin:0 20px; padding:18px 0; border-bottom:1px solid var(--ui-line); }
.assistant-summary p, .assistant-source { width:100%; color:var(--ui-muted); font-size:13px; line-height:1.65; margin:0; }
.assistant-result { line-height:1.65; }
.assistant-result-heading { font-size:13px; color:var(--ui-muted); }
.assistant-result-heading strong { color:var(--ui-primary); font-variant-numeric:tabular-nums; }
.acknowledged .assistant-result-heading strong { color:var(--ui-success); }
.assistant-result h3 { font-size:16px; margin:12px 0 0; }
.assistant-result p { margin:6px 0 12px; }
.assistant-result ol { padding-inline-start:20px; }
.assistant-result li::marker { color:var(--ui-primary); font-weight:600; }
.assistant-source { border-left:2px solid var(--ui-control-line); padding-inline:12px; margin:14px 0; }
.assistant-decision, .recorded { display:flex; gap:8px; flex-wrap:wrap; }
@media(min-width:1001px) {
  .assistant-results { position:sticky; top:0; max-height:calc(100dvh - 110px); overflow:auto; }
  .signal-error { display:none; }
}
@media(max-width:1000px) {
  .assistant-grid { grid-template-columns:minmax(0,1fr); }
}
@media(max-width:600px) {
  .assistant-body { padding:14px; grid-template-columns:minmax(0,1fr); }
  .assistant-result, .assistant-summary { margin-inline:14px; }
  .assistant-toolbar nav { width:100%; }
  .assistant-toolbar a { justify-content:center; flex:auto; font-size:13px; padding-inline:5px; min-height:44px; }
  .assistant-toolbar nav svg { display:none; }
  .assistant-empty { padding:14px; }
}
@media(prefers-reduced-motion:no-preference) {
  .assistant-result { animation:ui-enter .28s var(--ui-ease); }
  .input-guide button svg:last-child { transition:transform .18s var(--ui-ease); }
  .input-guide button:hover svg:last-child { transform:translateX(3px); }
}
</style>
