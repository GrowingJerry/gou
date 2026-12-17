<script setup>
import { computed, onMounted, ref } from 'vue'
import { optionsAll } from '@/api/platform'
import { generateSamples, getVersion, listTemplates, listVersions, saveTemplate } from '@/api/factory'
import { factoryMessage, factoryPayload, parseSampleValue, rowLimit, sampleDefaults, sampleRuleTypes, setSampleFieldState } from './factory'

const props = defineProps({ project: Number, manage: Boolean })
const templates = ref([]), versions = ref([]), datasets = ref([]), serverEditable = ref(false)
const templatePage = ref(1), versionPage = ref(1), templateTotal = ref(0), versionTotal = ref(0)
const source = ref(null), name = ref(''), rules = ref(sampleDefaults()), rows = ref([])
const active = ref(null), templateId = ref(null), head = ref(null), count = ref(10), seed = ref(1), rowPage = ref(1)
const busy = ref(false), error = ref(''), notice = ref('')
const editable = computed(() => props.manage && serverEditable.value && (!active.value || active.value.id === head.value))
const visibleRows = computed(() => rows.value.slice((rowPage.value - 1) * 10, rowPage.value * 10))

async function perform(fn) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await fn() } catch (e) { error.value = factoryMessage(e) }
  finally { busy.value = false }
}
async function refresh(page = templatePage.value) {
  const data = await listTemplates(props.project, page)
  templatePage.value = page; templates.value = data.results; templateTotal.value = data.total; serverEditable.value = data.editable
}
async function history(id, page = 1) {
  const data = await listVersions(props.project, id, page)
  versions.value = data.results; versionTotal.value = data.total; versionPage.value = page
}
onMounted(() => perform(async () => {
  await refresh()
  if (props.manage && serverEditable.value) datasets.value = await optionsAll(props.project, 'datasets')
}))

function loadDetail(detail) {
  active.value = detail; templateId.value = detail.template_id; name.value = detail.name
  rules.value = factoryPayload(detail.rules); rows.value = factoryPayload(detail.rows); rowPage.value = 1
}
function open(template) {
  return perform(async () => {
    const detail = await getVersion(props.project, template.id)
    await history(template.template_id)
    head.value = versions.value[0]?.id || detail.id
    loadDetail(detail)
  })
}
function selectVersion(id) {
  return perform(async () => loadDetail(await getVersion(props.project, id)))
}
function clear() {
  active.value = null; name.value = ''; templateId.value = null; head.value = null
  rules.value = sampleDefaults(); rows.value = []; versions.value = []; versionTotal.value = 0
  source.value = null; rowPage.value = 1; error.value = ''; notice.value = ''
}
function changeRuleName(rule, next) {
  const original = rule.name
  rule.name = next
  if (!next || rules.value.some(item => item !== rule && item.name === next)) return
  for (const row of rows.value) {
    if (Object.hasOwn(row.values, original)) {
      row.values = Object.fromEntries(Object.entries(row.values).map(([key, value]) => [key === original ? next : key, value]))
    }
    row.missing_fields = row.missing_fields.map(field => field === original ? next : field)
    row.invalid_fields = row.invalid_fields.map(field => field === original ? next : field)
  }
  for (const item of rules.value) if (item.source === original) item.source = next
}
function removeRule(index) {
  const [rule] = rules.value.splice(index, 1)
  for (const row of rows.value) {
    delete row.values[rule.name]
    row.missing_fields = row.missing_fields.filter(field => field !== rule.name)
    row.invalid_fields = row.invalid_fields.filter(field => field !== rule.name)
  }
}
function addRule() {
  let index = rules.value.length + 1
  while (rules.value.some(rule => rule.name === `field_${index}`)) index++
  const rule = { name: `field_${index}`, kind: 'constant', value: '', required: false }
  rules.value.push(rule)
  for (const row of rows.value) row.values[rule.name] = ''
}
function changeKind(rule, kind) {
  const defaults = {
    integer: { min: 1, max: 100 }, decimal: { min: '0.01', max: '100.00', scale: 2 }, sequence: { prefix: 'T-' },
    date: { min: '2026-11-01', max: '2026-11-30' }, enum: { options: ['value'] }, constant: { value: '' },
  }
  Object.assign(rule, { kind, ...(defaults[kind] || {}) })
}
function addRow() {
  rows.value.push({ row_id: null, values: Object.fromEntries(rules.value.map(rule => [rule.name, ''])),
    missing_fields: [], invalid_fields: [], intent: '', expected: '' })
  rowPage.value = Math.ceil(rows.value.length / 10)
}
function moveRow(index, offset) {
  const absolute = (rowPage.value - 1) * 10 + index, next = absolute + offset
  if (next < 0 || next >= rows.value.length) return
  const [row] = rows.value.splice(absolute, 1)
  rows.value.splice(next, 0, row)
  rowPage.value = Math.floor(next / 10) + 1
}
function removeRow(index) {
  rows.value.splice((rowPage.value - 1) * 10 + index, 1)
  rowPage.value = Math.min(rowPage.value, Math.max(1, Math.ceil(rows.value.length / 10)))
}
function generate() {
  return perform(async () => {
    const data = await generateSamples(props.project, factoryPayload({ rules: rules.value, count: count.value, seed: seed.value }))
    rows.value = data.rows; rowPage.value = 1
  })
}
function saveVersion(importLegacy = false) {
  return perform(async () => {
    const body = importLegacy
      ? { name: name.value, dataset_id: source.value }
      : { name: name.value, rules: rules.value, rows: rows.value, ...(active.value ? { base_version_id: active.value.id } : {}) }
    const detail = await saveTemplate(props.project, importLegacy ? null : templateId.value, factoryPayload(body))
    loadDetail(detail); head.value = detail.id
    await refresh(1); await history(detail.template_id)
    notice.value = `已保存 v${detail.version}`
  })
}
const rowNumber = index => (rowPage.value - 1) * 10 + index + 1
const display = value => typeof value === 'string' ? value : JSON.stringify(value)
const fieldState = (row, name) => row.missing_fields.includes(name) ? 'missing' : row.invalid_fields.includes(name) ? 'invalid' : 'normal'
</script>

<template>
  <section class="wb-panel">
    <header class="wb-panel-head">
      <div><h2>样本模板</h2><p>按版本保存合成数据、测试意图和预期。字段可保留故意无效的值，或从输入中明确省略。</p></div>
      <button v-if="props.manage && serverEditable" class="wb-button" :disabled="busy" @click="clear">新建模板</button>
    </header>
    <p v-if="error" class="wb-callout wb-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="wb-callout" role="status">{{ notice }}</p>
    <div class="factory-template-picker wb-log-form">
      <label>模板<select :value="templateId" :disabled="busy" aria-label="选择样本模板" @change="open(templates.find(item => item.template_id === Number($event.target.value)))">
        <option value="" disabled>选择已保存模板</option>
        <option v-for="template in templates" :key="template.template_id" :value="template.template_id">{{ template.name }} · v{{ template.version }}</option>
      </select></label>
      <div v-if="templateTotal > 25" class="factory-inline">
        <button class="wb-button" :disabled="busy || templatePage === 1" @click="perform(() => refresh(templatePage - 1))">上一页模板</button>
        <button class="wb-button" :disabled="busy || templatePage * 25 >= templateTotal" @click="perform(() => refresh(templatePage + 1))">下一页模板</button>
      </div>
      <label v-if="versions.length">版本历史<select :value="active?.id" :disabled="busy" aria-label="选择样本版本" @change="selectVersion(Number($event.target.value))">
        <option v-for="version in versions" :key="version.id" :value="version.id">v{{ version.version }} · {{ version.row_count }} 行 · #{{ version.id }}</option>
      </select></label>
      <div v-if="versionTotal > 25" class="factory-inline">
        <button class="wb-button" :disabled="busy || versionPage === 1" @click="perform(() => history(templateId, versionPage - 1))">更新版本</button>
        <button class="wb-button" :disabled="busy || versionPage * 25 >= versionTotal" @click="perform(() => history(templateId, versionPage + 1))">更早版本</button>
      </div>
    </div>
    <p v-if="!editable && active" class="wb-callout">正在查看 v{{ active.version }}。可在最新版本上编辑并另存新版本。</p>
    <p v-if="!active && !editable && !busy" class="wb-empty">请选择已保存的样本模板。</p>
    <fieldset v-if="active || editable" class="factory-template-fields wb-log-form" :disabled="busy || !editable">
      <label>样本模板名称<input v-model="name" aria-label="样本模板名称" maxlength="150" :disabled="!!active" /></label>
      <div v-if="!active && datasets.length" class="factory-inline">
        <label>从旧数据集复制<select v-model="source"><option :value="null">选择旧数据集</option><option v-for="item in datasets" :key="item.id" :value="item.id">{{ item.name }}</option></select></label>
        <button class="wb-button" :disabled="!name.trim() || !source" @click="saveVersion(true)">复制为 v1</button>
      </div>
      <div v-for="(rule, index) in rules" :key="index" class="factory-rule wb-form-grid">
        <label>列名<input :value="rule.name" maxlength="64" @change="changeRuleName(rule, $event.target.value)" /></label>
        <label>规则<select :value="rule.kind" @change="changeKind(rule, $event.target.value)"><option v-for="(label, kind) in sampleRuleTypes" :key="kind" :value="kind">{{ label }}</option></select></label>
        <template v-if="['integer', 'decimal', 'date'].includes(rule.kind)">
          <label>起始值<input v-model="rule.min" :type="rule.kind === 'integer' ? 'number' : rule.kind === 'date' ? 'date' : 'text'" /></label>
          <label>结束值<input v-model="rule.max" :type="rule.kind === 'integer' ? 'number' : rule.kind === 'date' ? 'date' : 'text'" /></label>
          <label v-if="rule.kind === 'decimal'">小数位<input v-model.number="rule.scale" type="number" min="0" max="8" /></label>
        </template>
        <label v-if="rule.kind === 'sequence'">前缀<input v-model="rule.prefix" maxlength="100" /></label>
        <label v-if="rule.kind === 'enum'">枚举（每行一个）<textarea :value="rule.options?.join('\n')" rows="2" @change="rule.options = $event.target.value.split('\n').map(value => value.trim()).filter(Boolean)" /></label>
        <label v-if="rule.kind === 'constant'">固定值<input :value="display(rule.value)" @change="rule.value = $event.target.value" /></label>
        <label v-if="rule.kind === 'reference'">引用列<select v-model="rule.source"><option v-for="item in rules.slice(0, index)" :key="item.name" :value="item.name">{{ item.name }}</option></select></label>
        <div class="factory-inline"><label class="wb-check"><input v-model="rule.required" type="checkbox" /> 必填</label><label class="wb-check"><input v-model="rule.unique" type="checkbox" /> 唯一</label><button class="wb-text wb-error" :disabled="rules.length <= 1" @click="removeRule(index)">删除列</button></div>
      </div>
      <div v-if="editable" class="factory-inline">
        <button class="wb-button" :disabled="rules.length >= 40" @click="addRule">添加列</button>
        <label>生成数量<input v-model.number="count" type="number" min="1" :max="rowLimit" /></label>
        <label>种子<input v-model.number="seed" type="number" min="0" max="4294967295" /></label>
        <button class="wb-button" :disabled="rules.some(rule => rule.kind === 'preserved')" title="替换当前草稿样本行" @click="generate">生成样本行</button>
        <button class="wb-button" :disabled="rows.length >= rowLimit" @click="addRow">添加空白行</button>
        <button class="wb-button wb-primary" :disabled="!name.trim() || !rows.length" @click="saveVersion()">保存模板版本</button>
      </div>
    </fieldset>
    <div v-if="rows.length" class="wb-table-scroll">
      <table class="wb-table factory-samples"><thead><tr><th scope="col">样本行</th><th scope="col" v-for="(rule, index) in rules" :key="index">{{ rule.name }}</th><th scope="col">测试意图和预期</th><th scope="col" v-if="editable">行顺序</th></tr></thead>
        <tbody>
          <tr v-for="(row, index) in visibleRows" :key="row.row_id || rowNumber(index)">
            <td><strong>{{ rowNumber(index) }}</strong><br /><small class="wb-muted" :title="row.row_id">{{ row.row_id?.slice(0, 8) || '未保存' }}</small></td>
            <td v-for="(rule, column) in rules" :key="column">
              <div class="wb-log-form">
                <select :value="fieldState(row, rule.name)" :aria-label="`样本行 ${rowNumber(index)} ${rule.name} 状态`" :disabled="busy || !editable" @change="setSampleFieldState(row, rule.name, $event.target.value)">
                  <option value="normal">有效值</option><option value="invalid">故意无效</option><option value="missing">明确缺失</option>
                </select>
                <input v-if="!row.missing_fields.includes(rule.name)" :value="display(row.values[rule.name])" :disabled="busy || !editable" :aria-label="`样本行 ${rowNumber(index)} ${rule.name} 值`"
                  @input="row.values[rule.name] = parseSampleValue($event.target.value, rule.kind, row.values[rule.name])" />
              </div>
            </td>
            <td><div class="wb-log-form"><input v-model="row.intent" placeholder="测试意图" maxlength="500" :disabled="busy || !editable" :aria-label="`样本行 ${rowNumber(index)} 测试意图`" /><input v-model="row.expected" placeholder="预期结果" maxlength="500" :disabled="busy || !editable" :aria-label="`样本行 ${rowNumber(index)} 预期结果`" /></div></td>
            <td v-if="editable"><button class="wb-text" :disabled="busy || rowNumber(index) === 1" @click="moveRow(index, -1)">上移</button><button class="wb-text" :disabled="busy || rowNumber(index) === rows.length" @click="moveRow(index, 1)">下移</button><button class="wb-text wb-error" :disabled="busy" @click="removeRow(index)">移除</button></td>
          </tr>
        </tbody>
      </table>
    </div>
    <footer v-if="rows.length" class="wb-panel-foot">
      <button class="wb-button" :disabled="rowPage === 1" @click="rowPage--">上一页样本</button>
      <span>第 {{ rowPage }} 页 · {{ rows.length }} 行</span>
      <button class="wb-button" :disabled="rowPage * 10 >= rows.length" @click="rowPage++">下一页样本</button>
    </footer>
  </section>
</template>

<style scoped>
.factory-template-picker, .factory-template-fields { padding: 16px 20px; }
.factory-template-picker { grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); }
.factory-template-fields { border: 0; margin: 0; min-width: 0; }
.factory-rule { padding: 12px 0; border-bottom: 1px solid var(--el-border-color-lighter); }
.factory-inline { display: flex; align-items: end; gap: 10px; flex-wrap: wrap; }
.factory-samples td { min-width: 128px; }
.factory-samples td:first-child, .factory-samples td:last-child { min-width: 86px; }
</style>
