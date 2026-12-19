<script setup>
import { confirmImpact } from '@/utils/confirmImpact'
import { computed, inject, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Plus } from '@element-plus/icons-vue'
import { RouterLink, routeLocationKey } from 'vue-router'
import ExpertRecommendations from './ExpertRecommendations.vue'
import FactoryTemplates from './FactoryTemplates.vue'
import FactoryRecipes from './FactoryRecipes.vue'
import { list, getRecord, save, remove } from '@/api/platform'
import { downloadData, encodeCsv, generateRows, rowLimit, ruleTypes, validateDataset } from './factory'
import './workbench.css'
const props = defineProps({ project: Number, manage: Boolean })
const route = inject(routeLocationKey, null)
const scopedQuery = computed(() => {
  const query = route?.query
  return query && (query.project === undefined || query.project === String(props.project)) ? query : {}
})
const routeId = id => typeof id === 'string' && /^[1-9][0-9]*$/.test(id) && Number.isSafeInteger(Number(id)) ? Number(id) : null
const linkedSubmission = computed(() => routeId(scopedQuery.value.submission))
const linkedRun = computed(() => {
  const { run, step, row } = scopedQuery.value
  const id = routeId(run)
  return id ? { id, step: typeof step === 'string' && /^(0|[1-9][0-9]?)$/.test(step) ? Number(step) : null,
    row: typeof row === 'string' && /^[a-zA-Z0-9_-]{1,64}$/.test(row) ? row : '' } : null
})
const mode = ref(linkedSubmission.value || linkedRun.value ? 'recipes' : 'legacy')
const recommendedRecipe = ref(null)
watch([linkedSubmission, linkedRun], ([submission, run]) => { if (submission || run) mode.value = 'recipes' })
function selectRecipe(recipe) { recommendedRecipe.value = { id: recipe.recipe_id }; mode.value = 'recipes' }
const defaults = () => [
  { name: 'order_id', type: 'sequence', value: 'ORDER-', required: true, unique: true },
  { name: 'amount', type: 'integer', min: 1, max: 99999, required: true, unique: false },
  { name: 'status', type: 'enum', value: 'CREATED,PAID,CANCELLED', required: true, unique: false },
]
const fields = ref(defaults()), name = ref(''), count = ref(20), seed = ref(20261112), rows = ref([]), id = ref(null)
const page = ref(1), batches = ref([]), total = ref(0), loading = ref(false), opening = ref(false), saving = ref(false)
const confirmDelete = ref(false)
const cellErrors = ref(new Map()), cellDrafts = ref(new Map())
const error = ref(''), listError = ref(''), notice = ref(''), rowPage = ref(1), checked = ref(false), dirty = ref(false)
let epoch = 0, detailEpoch = 0, projectEpoch = 0
const schema = computed(() => fields.value.map(f => f.name))
const visibleRows = computed(() => rows.value.slice((rowPage.value - 1) * 20, rowPage.value * 20))
const errors = computed(() => [...validateDataset(name.value, fields.value, rows.value), ...cellErrors.value.values()])
const busy = computed(() => saving.value || opening.value)
const message = e => e.response?.data?.message || e.message || '操作失败，请重试'
function reset() {
  confirmDelete.value = false
  cellErrors.value.clear(); cellDrafts.value.clear()
  fields.value = defaults(); name.value = ''; count.value = 20; seed.value = 20261112
  rows.value = []; id.value = null; rowPage.value = 1; checked.value = false; dirty.value = false; error.value = ''; notice.value = ''
}
async function load() {
  const token = ++epoch
  loading.value = true; listError.value = ''
  try {
    const data = await list(props.project, 'datasets', { page: page.value })
    if (token !== epoch) return
    batches.value = data.results; total.value = data.total
  } catch (e) { if (token === epoch) listError.value = message(e) }
  finally { if (token === epoch) loading.value = false }
}
watch(() => props.project, () => {
  epoch++; projectEpoch++; detailEpoch++; saving.value = false; opening.value = false; page.value = 1; batches.value = []; total.value = 0; recommendedRecipe.value = null; reset()
  if (props.project) load()
}, { immediate: true })
onBeforeUnmount(() => { epoch++; detailEpoch++; projectEpoch++ })
watch([fields, count, seed], () => { if (rows.value.length) dirty.value = true; checked.value = false; notice.value = '' }, { deep: true, flush: 'sync' })
const previewPanel = ref(null)
const recipePanel = ref(null)
const validationError = ref(null)
function reveal(panel) {
  if (!panel) return
  panel.focus({ preventScroll: true })
  panel.scrollIntoView?.({ block: 'start' })
}
function preview() {
  error.value = ''; notice.value = ''; checked.value = false
  try { const generated = generateRows(fields.value, Number(count.value), Number(seed.value)); cellErrors.value.clear(); cellDrafts.value.clear(); rows.value = generated; rowPage.value = 1; dirty.value = false }
  catch (e) { error.value = message(e) }
  nextTick(() => reveal(error.value ? validationError.value : previewPanel.value))
}
function check() { checked.value = true; notice.value = !errors.value.length ? `约束预检通过：${rows.value.length} 行数据符合当前规则` : ''; error.value = '' }
function changeCell(row, field, value) {
  const key = JSON.stringify([rows.value.indexOf(row), field.name])
  cellDrafts.value.set(key, value)
  checked.value = false; notice.value = ''
  if (field.type === 'integer') row[field.name] = value === '' ? '' : Number(value)
  else if (field.type === 'preserved' && typeof row[field.name] !== 'string') {
    try { row[field.name] = JSON.parse(value) } catch { const message = '原数据包含结构化值，请输入有效 JSON 值'; cellErrors.value.set(key, message); error.value = message; return }
  } else row[field.name] = value
  cellErrors.value.delete(key)
  checked.value = false; notice.value = ''; error.value = ''
}
function displayCell(row, field) {
  const key = JSON.stringify([rows.value.indexOf(row), field.name])
  if (cellDrafts.value.has(key)) return cellDrafts.value.get(key)
  const value = row[field.name]
  return typeof value === 'string' ? value : JSON.stringify(value)
}
function exportFile(format) {
  checked.value = true
  if (errors.value.length) return
  const content = format === 'csv' ? '\uFEFF' + encodeCsv(schema.value, rows.value) : JSON.stringify({ name: name.value, schema: schema.value, rows: rows.value }, null, 2)
  downloadData(`${name.value}.${format}`, content, format === 'csv' ? 'text/csv;charset=utf-8' : 'application/json;charset=utf-8')
  notice.value = `已生成 ${rows.value.length} 行 ${format.toUpperCase()} 文件`
}
async function persist() {
  checked.value = true; error.value = ''; notice.value = ''
  if (!props.manage || busy.value || errors.value.length) return
  const token = projectEpoch, project = props.project
  const payload = JSON.parse(JSON.stringify({ name: name.value.trim(), schema: schema.value, rows: rows.value }))
  saving.value = true
  try {
    const response = await save(project, 'datasets', id.value, payload)
    if (token !== projectEpoch) return
    id.value = response.data.id; notice.value = '数据集已保存'; page.value = 1
    await load()
  } catch (e) { if (token === projectEpoch) error.value = message(e) }
  finally { if (token === projectEpoch) saving.value = false }
}
async function deleteBatch() {
  if (!props.manage || !id.value || busy.value || !confirmDelete.value) return
  const token = projectEpoch, project = props.project, record = id.value
  saving.value = true; error.value = ''
  try {
    await remove(project, 'datasets', record)
    if (token !== projectEpoch) return
    reset(); notice.value = '数据集已删除'; page.value = 1
    await load()
  } catch (e) { if (token === projectEpoch) error.value = message(e) }
  finally { if (token === projectEpoch) saving.value = false }
}
async function openBatch(batch) {
  const token = ++detailEpoch
  confirmDelete.value = false
  opening.value = true; error.value = ''; notice.value = ''
  try {
    const data = await getRecord(props.project, 'datasets', batch.id)
    if (token !== detailEpoch) return
    cellErrors.value.clear(); cellDrafts.value.clear()
    name.value = data.name; id.value = data.id; rows.value = JSON.parse(JSON.stringify(data.rows)); count.value = data.rows.length
    fields.value = data.schema.map(name => ({ name, type: 'preserved', value: '', required: false, unique: false }))
    rowPage.value = 1; checked.value = false; dirty.value = false
    notice.value = '已加载保存的数据；生成规则与种子未持久化，重新生成前请配置规则。'
  } catch (e) { if (token === detailEpoch) error.value = message(e) }
  finally { if (token === detailEpoch) opening.value = false }
}
function renameField(field, event) {
  const value = event.target.value
  if (!value.trim() || value !== value.trim() || fields.value.some(f => f !== field && f.name === value)) {
    error.value = '字段名称不能为空、重复或包含首尾空格'; event.target.value = field.name; return
  }
  const oldName = field.name
  rows.value = rows.value.map(row => Object.fromEntries(Object.entries(row).map(([key, value]) => [key === oldName ? event.target.value : key, value])))
  for (const cells of [cellErrors, cellDrafts]) cells.value = new Map([...cells.value].map(([key, value]) => { const [index, name] = JSON.parse(key); return [JSON.stringify([index, name === oldName ? event.target.value : name]), value] }))
  field.name = value; error.value = ''
}
async function removeField(index) {
  const field = fields.value[index]
  if (!await confirmImpact('移除字段', `移除「${field.name}」及每一行的该字段值。保存后无法撤销。`) || field !== fields.value[index]) return
  const name = field.name
  fields.value.splice(index, 1)
  for (const cells of [cellErrors, cellDrafts]) cells.value = new Map([...cells.value].filter(([key]) => JSON.parse(key)[1] !== name))
  rows.value = rows.value.map(row => Object.fromEntries(Object.entries(row).filter(([key]) => key !== name)))
}
function addField() {
  let n = fields.value.length + 1
  while (fields.value.some(f => f.name === `field_${n}`)) n++
  const name = `field_${n}`
  fields.value.push({ name, type: 'constant', value: '', required: false, unique: false })
  rows.value = rows.value.map(row => ({ ...row, [name]: '' }))
}
async function removeRow(index) {
  const row = rows.value[index]
  if (!await confirmImpact('删除数据行', `删除当前数据集第 ${index + 1} 行。保存后无法撤销。`) || row !== rows.value[index]) return
  rows.value.splice(index, 1)
  for (const cells of [cellErrors, cellDrafts]) cells.value = new Map([...cells.value].filter(([key]) => JSON.parse(key)[0] !== index).map(([key, error]) => {
    const [row, field] = JSON.parse(key)
    return [JSON.stringify([row > index ? row - 1 : row, field]), error]
  }))
  rowPage.value = Math.min(rowPage.value, Math.max(1, Math.ceil(rows.value.length / 20)))
  checked.value = false; notice.value = ''; error.value = ''
}
function addRow() {
  if (rows.value.length >= rowLimit) return
  rows.value.push(Object.fromEntries(fields.value.map(f => [f.name, ''])))
  rowPage.value = Math.ceil(rows.value.length / 20); checked.value = false; notice.value = ''
}
function changePage(delta) { page.value += delta; load() }
</script>
<template>
  <div class="wb factory">
    <div class="wb-heading-actions factory-toolbar"><div class="factory-tabs" role="tablist"><button class="wb-button" :class="{ 'wb-primary': mode === 'legacy' }" role="tab" :aria-selected="mode === 'legacy'" @click="mode = 'legacy'">旧数据集</button><button class="wb-button" :class="{ 'wb-primary': mode === 'templates' }" role="tab" :aria-selected="mode === 'templates'" @click="mode = 'templates'">样本模板</button><button class="wb-button" :class="{ 'wb-primary': mode === 'recipes' }" role="tab" :aria-selected="mode === 'recipes'" @click="mode = 'recipes'">场景配方</button></div><button v-if="mode === 'legacy'" class="wb-button" :disabled="busy" @click="mode = 'recipes'">前往场景配方</button></div>
    <p v-if="project && route" class="wb-callout">
      <template v-if="mode === 'legacy'">
        <RouterLink :to="{ path: '/api-test', query: { project, section: 'config', tab: 'collections' } }">前往手工接口集合</RouterLink>：在「执行集合」中选择测试环境和已保存的数据集。
      </template>
      <template v-else>
        <RouterLink :to="{ path: '/api-test', query: { project, section: 'contracts', ...(linkedSubmission ? { submission: linkedSubmission } : {}) } }">前往送测契约</RouterLink>：选择送测单，在「业务场景与执行」中打开已保存场景，选择模板版本、样本行或配方。
      </template>
      <span v-if="!manage">当前项目只读。</span>
    </p>
    <ExpertRecommendations v-if="mode !== 'legacy' && props.project" :key="`recommendations:${props.project}`" :project="props.project" context="recipe" selectable @select-recipe="selectRecipe" />
    <FactoryTemplates v-if="mode === 'templates' && props.project" :key="`templates:${props.project}`" :project="props.project" :manage="props.manage" />
    <FactoryRecipes v-else-if="mode === 'recipes' && props.project" :key="`recipes:${props.project}`" :project="props.project" :manage="props.manage" :linked-submission="linkedSubmission" :linked-run="linkedRun" :recommendation="recommendedRecipe" />
    <template v-else>
    <div v-if="confirmDelete" class="wb-panel wb-feedback" role="alert"><span>确认删除数据集「{{ name }}」？此操作将删除保存的全部数据行。</span><button class="wb-button" :disabled="busy" @click="confirmDelete = false">取消</button><button class="wb-button wb-danger" :disabled="busy" @click="deleteBatch">确认删除</button></div>
    <p v-if="error" ref="validationError" tabindex="-1" class="wb-callout wb-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="wb-callout" role="status">{{ notice }}</p>
    <div class="factory-grid">
      <section ref="recipePanel" tabindex="-1" class="wb-panel" aria-label="数据配方">
        <header class="wb-panel-head"><div><h2>数据配方 <span class="wb-pill">{{ id ? `DATA-${id}` : '未保存' }}</span></h2><p>配置字段规则，生成后可逐行修订</p></div>
          <button class="wb-button wb-primary" :disabled="busy" @click="preview">预览数据</button>
        </header>
        <fieldset class="factory-body" :disabled="busy">
          <div class="wb-form-grid wb-log-form">
            <label class="wb-span">数据集名称<input v-model="name" aria-label="数据集名称" maxlength="200" placeholder="例如：订单边界测试数据" /></label>
            <label>生成数量<input v-model.number="count" aria-label="生成数量" type="number" min="1" :max="rowLimit" /><small>每批 1–1000 行</small></label>
            <label>固定随机种子<input v-model.number="seed" type="number" min="0" max="4294967295" /><small>相同配方与种子可复现</small></label>
            <label>生成方式<select><option>文件下载 / 平台数据集</option></select></label>
            <label>目标配置<input value="当前项目 · 合成测试数据" readonly /></label>
          </div>
          <div class="rule-summary">
            <strong>字段规则</strong>
            <span>{{ fields.length }} 个字段</span>
            <span>{{ fields.filter(field => field.required).length }} 个非空</span>
            <span>{{ fields.filter(field => field.unique).length }} 个唯一</span>
          </div>
          <div class="wb-table-scroll factory-rules"><table class="wb-table"><thead><tr><th scope="col">字段</th><th scope="col">生成规则</th><th scope="col">约束</th><th scope="col">操作</th></tr></thead><tbody>
            <tr v-for="(field, index) in fields" :key="index"><td><input :value="field.name" @change="renameField(field, $event)" :aria-label="`字段 ${index + 1} 名称`" /></td><td><select v-model="field.type" :aria-label="`字段 ${index + 1} 规则`"><option v-for="(label, value) in ruleTypes" :key="value" :value="value">{{ label }}</option></select>
              <div v-if="field.type === 'integer'" class="factory-range"><input v-model.number="field.min" type="number" aria-label="最小值" /><span>–</span><input v-model.number="field.max" type="number" aria-label="最大值" /></div>
              <input v-else-if="field.type !== 'preserved'" v-model="field.value" :aria-label="`字段 ${index + 1} 规则值`" :placeholder="field.type === 'enum' ? '枚举值，用英文逗号分隔' : field.type === 'sequence' ? '编号前缀' : '固定值'" />
              <small v-else>保留保存时的值与类型</small>
            </td><td><label class="wb-check"><input v-model="field.required" type="checkbox" />非空</label><label class="wb-check"><input v-model="field.unique" type="checkbox" />唯一</label></td><td><button class="wb-text" :aria-label="`删除字段 ${index + 1}`" @click="removeField(index)">移除</button></td></tr>
          </tbody></table></div>
          <button class="wb-text" @click="addField"><Plus />添加字段</button>
          <div class="factory-actions"><button class="wb-button" @click="preview">按当前规则预览</button><button class="wb-button" :disabled="!rows.length" @click="check">约束预检</button><button class="wb-button wb-primary" :disabled="!rows.length" @click="exportFile('json')">生成 JSON</button><button class="wb-button" :disabled="!rows.length" @click="exportFile('csv')">生成 CSV</button></div>
        </fieldset>
      </section>
      <aside class="wb-content">
        <section class="wb-panel"><header class="wb-panel-head"><h2>交付与数据说明</h2></header><dl class="factory-definition"><div><dt>保存目标</dt><dd>当前项目数据集</dd></div><div><dt>行数上限</dt><dd>1000 行，超限阻止生成与保存</dd></div><div><dt>生成规则</dt><dd>递增编号、随机整数、枚举与固定文本</dd></div><div><dt>当前能力</dt><dd>文件下载、数据集保存与编辑</dd></div><div><dt>范围说明</dt><dd>尚未接入外部 API / 数据库分发、授权清理与配方版本历史</dd></div></dl></section>
        <section class="wb-panel"><header class="wb-panel-head"><h2>最近数据批次</h2><button class="wb-text" :disabled="loading" @click="load">刷新</button></header>
          <p v-if="listError" class="wb-empty wb-error" role="alert">{{ listError }} <button class="wb-text" @click="load">重试</button></p><p v-else-if="loading" class="wb-empty">正在加载数据批次…</p>
          <ul v-else-if="batches.length" class="wb-list"><li v-for="batch in batches" :key="batch.id"><button class="wb-text" :disabled="busy" @click="openBatch(batch)">{{ batch.name }}</button><p class="wb-muted">DATA-{{ batch.id }} · {{ batch.rows?.length || 0 }} 行 · {{ batch.schema?.length || 0 }} 列</p><small class="wb-muted">{{ batch.updated_at?.replace('T', ' ').slice(0, 16) }}</small></li></ul><p v-else class="wb-empty">暂无已保存的数据批次</p>
          <footer v-if="total > 25" class="wb-panel-foot"><button class="wb-button" :disabled="page === 1 || loading" @click="changePage(-1)">上一页</button><span>{{ page }} / {{ Math.ceil(total / 25) }}</span><button class="wb-button" :disabled="page * 25 >= total || loading" @click="changePage(1)">下一页</button></footer>
        </section>
        <p class="wb-callout">旧数据集仍可读取和导出。按列名追加占位数据已停用；新样本请使用「样本模板」或「场景配方」。</p>
      </aside>
    </div>
    <section v-if="rows.length || id" ref="previewPanel" tabindex="-1" class="wb-panel" aria-label="数据预览与编辑"><header class="wb-panel-head"><div><h2>数据预览与编辑</h2><p>共 {{ rows.length }} 行 · 每页 20 行 · 导出和保存包含全部行</p></div><button type="button" class="wb-text" @click="reveal(recipePanel)">返回配方 ↑</button><button v-if="manage" class="wb-button wb-primary" :disabled="busy" @click="persist">{{ saving ? '保存中…' : '保存数据集' }}</button><span v-else class="wb-muted">当前项目只读</span><button v-if="manage && id" class="wb-button wb-danger" :disabled="busy" @click="confirmDelete = true">删除数据集</button></header>
      <p v-if="dirty" class="wb-callout">配方已更改，当前数据仍为原预览。重新生成会替换全部编辑值。</p>
      <div v-if="checked && errors.length" class="factory-validation" role="alert"><strong>请修正后再继续</strong><ul><li v-for="(issue, index) in errors.slice(0, 20)" :key="index">{{ issue }}</li></ul><p v-if="errors.length > 20">另有 {{ errors.length - 20 }} 项问题</p></div>
      <div class="wb-table-scroll"><table class="wb-table factory-data"><thead><tr><th scope="col">行号</th><th scope="col" v-for="(field, index) in fields" :key="index">{{ field.name }}</th><th scope="col">操作</th></tr></thead><tbody><tr v-for="(row, index) in visibleRows" :key="(rowPage - 1) * 20 + index"><td>{{ (rowPage - 1) * 20 + index + 1 }}</td><td v-for="(field, fieldIndex) in fields" :key="fieldIndex"><input :value="displayCell(row, field)" :disabled="busy" :aria-label="`第 ${(rowPage - 1) * 20 + index + 1} 行 ${field.name}`" @input="changeCell(row, field, $event.target.value)" /></td><td><button class="wb-text" :disabled="busy" @click="removeRow((rowPage - 1) * 20 + index)">移除行</button></td></tr></tbody></table></div>
      <footer class="wb-panel-foot"><button class="wb-button" :disabled="rowPage === 1" @click="rowPage--">上一页</button><span>{{ rowPage }} / {{ Math.max(1, Math.ceil(rows.length / 20)) }}</span><button class="wb-button" :disabled="busy || rows.length >= rowLimit" @click="addRow">添加数据行</button><button class="wb-button" :disabled="rowPage * 20 >= rows.length" @click="rowPage++">下一页</button></footer>
    </section>
    </template>
  </div>
</template>
<style scoped>
.factory-toolbar { justify-content: space-between; }
.factory-tabs { display: flex; gap: 8px; flex-wrap: wrap; }
.factory-grid { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(270px, 1fr); gap: 20px; align-items: start; }
.factory-body { border: 0; margin: 0; padding: 20px; min-width: 0; }
.factory-rules { margin: 22px -20px 14px; }
.factory-rules .wb-table { min-width: 570px; }
.factory-rules td:first-child { width: 24%; }
.factory-rules td:nth-child(2) { width: 43%; }
.factory-rules select { margin-bottom: 7px; }
.factory-rules .wb-check { display: flex; white-space: nowrap; margin: 4px 0; }
.factory-range { display: flex; align-items: center; gap: 5px; }
.factory-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 20px; }
.factory-definition { margin: 0; padding: 8px 20px 18px; }
.factory-definition div { display: grid; grid-template-columns: 90px 1fr; gap: 10px; padding-top: 14px; line-height: 1.7; }
.factory-definition dt { color: var(--wb-muted); }
.factory-definition dd { margin: 0; }
.factory-validation { padding: 15px 20px; color: var(--el-color-danger); }
.factory-data td { min-width: 150px; }
.factory-data td:first-child, .factory-data td:last-child { min-width: 70px; }
.factory .wb-list p { margin: 6px 0; font-size: 12px; }
@media(max-width: 1100px) { .factory-grid { grid-template-columns: minmax(0, 1fr); } }
@media(max-width: 560px) { .factory .wb-form-grid { grid-template-columns: minmax(0, 1fr); } .factory-toolbar { flex-wrap: wrap; } }
.factory :is(.wb-panel,.wb-callout)[tabindex="-1"] { scroll-margin-top:16px; }
.rule-summary { display:flex; gap:8px 16px; flex-wrap:wrap; padding:14px 20px; align-items:center; font-size:13px; color:var(--ui-muted); border-top:1px solid var(--ui-line); }
.rule-summary strong { font-size:16px; color:var(--ui-text); margin-right:auto; }
.factory-body .wb-log-form small { font-size:12px; }
</style>
