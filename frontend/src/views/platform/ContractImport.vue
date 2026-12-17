<script setup>
import { computed, ref } from 'vue'
import { Check, Upload } from '@element-plus/icons-vue'
import { applyImport, getImport, previewImport } from '@/api/contracts'
import { contractError, importSources, pretty } from './ContractState'

const props = defineProps({ project: Number, submission: Number, manage: Boolean, imports: { type: Array, default: () => [] } })
const emit = defineEmits(['refresh'])
const source = ref('repository'), content = ref(''), preview = ref(null), renames = ref({}), confirmed = ref(false)
const busy = ref(false), error = ref('')
const mappings = computed(() => Object.entries(renames.value).filter(([, to]) => !!to).map(([from, to]) => ({ from, to })))
const duplicateMappings = computed(() => new Set(mappings.value.map(row => row.to)).size !== mappings.value.length)
const diff = computed(() => preview.value?.diff)
const changed = computed(() => [...(diff.value?.changed || []), ...(diff.value?.renamed || [])])

function show(draft) {
  preview.value = draft
  renames.value = {}
  confirmed.value = false
}
async function run(operation) {
  error.value = ''
  busy.value = true
  try { show(await operation()) } catch (e) { error.value = contractError(e, '无法处理契约，请重试') }
  finally { busy.value = false }
}
async function importContract() {
  if (!props.submission || busy.value) return
  const body = { submission_id: props.submission, source: source.value }
  if (source.value === 'manual') body.content = content.value
  await run(() => previewImport(props.project, body))
  if (!error.value) { content.value = ''; emit('refresh') }
}
async function apply() {
  if (!confirmed.value || duplicateMappings.value || !preview.value || busy.value) return
  const body = { renames: mappings.value }
  await run(() => applyImport(props.project, preview.value.id, body))
  if (!error.value) emit('refresh')
}
async function pickFile(event) {
  const file = event.target.files?.[0]
  if (!file) return
  error.value = ''
  content.value = ''
  busy.value = true
  try {
    if (file.size > 512 * 1024) throw new Error('JSON 文件不能超过 512 KiB')
    content.value = await file.text()
  } catch (e) { error.value = contractError(e, '无法读取契约文件') }
  finally { busy.value = false; event.target.value = '' }
}
</script>

<template>
  <section class="contract-import">
    <form v-if="manage && submission" class="contract-form" @submit.prevent="importContract">
      <div class="contract-line">
        <label>契约来源<select v-model="source" :disabled="busy"><option v-for="(label, key) in importSources" :key="key" :value="key">{{ label }}</option></select></label>
        <button type="submit" class="wb-button wb-primary" :disabled="busy || (source === 'manual' && !content.trim())"><Upload />预览契约差异</button>
      </div>
      <template v-if="source === 'manual'">
        <label>OpenAPI 3.0 / 3.1 JSON 文件（最大 512 KiB）<input type="file" accept=".json,application/json" :disabled="busy" @change="pickFile" /></label>
        <label>OpenAPI JSON<textarea v-model="content" rows="6" :disabled="busy" spellcheck="false" /></label>
      </template>
    </form>
    <p v-if="error" role="alert" class="wb-error">{{ error }}</p>
    <p v-if="busy" role="status" class="wb-muted">正在处理契约…</p>
    <div class="contract-line" v-if="imports.length">
      <label>已保存的预览与版本<select :value="preview?.id || ''" :disabled="busy" @change="run(() => getImport(project, Number($event.target.value)))">
        <option value="" disabled>选择契约记录</option>
        <option v-for="row in imports" :key="row.id" :value="row.id">#{{ row.id }} · {{ row.version ? `v${row.version}` : '待确认' }} · {{ importSources[row.source] }}</option>
      </select></label>
    </div>
    <div v-if="diff" class="contract-diff">
      <h3>契约差异 #{{ preview.id }} <span class="wb-pill">{{ preview.version ? `已应用 v${preview.version}` : '待确认' }}</span></h3>
      <p class="wb-muted">新增 {{ diff.added.length }} · 删除 {{ diff.removed.length }} · 变更 {{ diff.changed.length }} · 更名 {{ diff.renamed.length }}</p>
      <div class="wb-table-scroll" v-if="diff.added.length || diff.removed.length">
        <table class="wb-table"><thead><tr><th scope="col">变动</th><th scope="col">接口 / 必填参数</th><th scope="col">受影响用例 / 场景</th><th v-if="manage && !preview.version" scope="col">保留旧接口身份</th></tr></thead>
          <tbody>
            <tr v-for="row in diff.added" :key="row.key"><td>新增</td><td><code>{{ row.key }}</code><small v-if="row.required?.length">{{ row.required.join('、') }}</small></td><td>无</td><td v-if="manage && !preview.version">—</td></tr>
            <tr v-for="row in diff.removed" :key="row.key"><td>删除</td><td><code>{{ row.key }}</code><small v-if="row.required?.length">{{ row.required.join('、') }}</small></td>
              <td><div v-for="item in row.affected" :key="item.id">用例 #{{ item.case_id }} · {{ item.name }}</div><span v-if="!row.affected.length">无</span></td>
              <td v-if="manage && !preview.version"><select v-model="renames[row.key]" :aria-label="`更名 ${row.key}`" :disabled="busy" @change="confirmed = false">
                <option value="">不映射</option><option v-for="item in diff.added.filter(item => item.method === row.method)" :key="item.key" :value="item.key">{{ item.key }}</option>
              </select></td>
            </tr>
          </tbody>
        </table>
      </div>
      <details v-for="row in changed" :key="row.key" class="contract-diff-change">
        <summary><code>{{ row.from ? `${row.from} → ${row.to}` : row.key }}</code> · {{ row.affected.length }} 个受影响场景</summary>
        <p>新增必填：{{ row.required_added.join('、') || '无' }} · 移除必填：{{ row.required_removed.join('、') || '无' }}<span v-if="row.request_changed"> · 请求结构变更</span></p>
        <p v-if="row.affected.length">{{ row.affected.map(item => `用例 #${item.case_id} / ${item.name}`).join('；') }}</p>
        <template v-for="item in row.responses_changed" :key="item.status">
          <strong>响应 {{ item.status }} · {{ { added: '新增', removed: '删除', changed: '结构变化' }[item.change] }}</strong>
          <div class="contract-comparison"><div>变更前<pre>{{ pretty(item.before) }}</pre></div><div>变更后<pre>{{ pretty(item.after) }}</pre></div></div>
        </template>
      </details>
      <p v-if="!diff.added.length && !diff.removed.length && !changed.length" class="wb-muted">契约接口结构无差异</p>
      <div v-if="manage && !preview.version" class="contract-line contract-confirm">
        <label class="wb-check"><input v-model="confirmed" type="checkbox" :disabled="busy" />已核对差异及更名映射</label>
        <button type="button" class="wb-button wb-primary" :disabled="busy || !confirmed || duplicateMappings" @click="apply"><Check />确认应用契约</button>
      </div>
      <p v-if="duplicateMappings" role="alert" class="wb-error">新接口不能映射到多个旧接口</p>
    </div>
  </section>
</template>

<style scoped>
.contract-import, .contract-form { display: grid; gap: 14px; }
.contract-line { display: flex; align-items: end; gap: 12px; flex-wrap: wrap; }
.contract-form label, .contract-line > label:not(.wb-check) { display: grid; gap: 6px; max-width: 100%; }
.contract-diff h3, .contract-diff p { margin: 0 0 10px; }
.contract-diff-change { padding: 9px 0; border-bottom: 1px solid var(--wb-line); overflow-wrap: anywhere; }
.contract-diff-change p { margin: 10px 0; }
.contract-confirm { margin-top: 12px; align-items: center; }
.contract-comparison { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 250px), 1fr)); gap: 8px; }
.contract-comparison pre { max-height: 220px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; background: var(--el-fill-color-lighter); padding: 8px; }
.contract-diff code { white-space: normal; overflow-wrap: anywhere; }
.contract-diff select { max-width: 240px; }
</style>
