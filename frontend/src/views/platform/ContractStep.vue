<script setup>
import { ref } from 'vue'
import { ArrowDown, ArrowUp, Delete, Plus } from '@element-plus/icons-vue'
import { operationSamples } from '@/api/contracts'
import { contractError, pretty } from './ContractState'

const props = defineProps({ step: Object, index: Number, total: Number, operations: Array, previous: Array,
  project: Number, submission: Number, disabled: Boolean })
const emit = defineEmits(['move', 'remove'])
const suggestions = ref(null), variant = ref(0), loading = ref(false), error = ref('')
async function suggest() {
  const id = props.step.operation_id
  suggestions.value = null
  error.value = ''
  loading.value = true
  try {
    const result = await operationSamples(props.project, id, props.submission)
    if (props.step.operation_id === id) { suggestions.value = result; variant.value = 0 }
  } catch (e) { error.value = contractError(e, '读取样本失败') }
  finally { loading.value = false }
}
function useSample() {
  const row = suggestions.value?.samples?.[variant.value]
  if (!row) return
  props.step.path = pretty(row.path)
  props.step.query = pretty(row.query)
  props.step.body = Object.hasOwn(row, 'body') ? pretty(row.body) : ''
}
</script>

<template>
  <fieldset class="contract-step" :disabled="disabled">
    <legend>步骤 {{ index + 1 }} · {{ step.key }}</legend>
    <div class="step-tools">
      <button type="button" class="wb-button step-icon" title="上移步骤" aria-label="上移步骤" :disabled="index === 0" @click="emit('move', -1)"><ArrowUp /></button>
      <button type="button" class="wb-button step-icon" title="下移步骤" aria-label="下移步骤" :disabled="index + 1 >= total" @click="emit('move', 1)"><ArrowDown /></button>
      <button type="button" class="wb-button wb-danger step-icon" title="移除步骤" aria-label="移除步骤" @click="emit('remove')"><Delete /></button>
    </div>
    <div class="step-grid">
      <label>步骤标识<input v-model.trim="step.key" required maxlength="64" autocomplete="off" /></label>
      <label>契约接口<select v-model="step.operation_id" required @change="suggestions = null">
        <option value="" disabled>选择方法与路径</option>
        <option v-if="step.operation_id && !operations.some(row => row.id === step.operation_id)" :value="step.operation_id">#{{ step.operation_id }} · 不在当前契约</option>
        <option v-for="item in operations" :key="item.id" :value="item.id">{{ item.key }}</option>
      </select></label>
      <label>预期状态码<input v-model="step.expected_status" type="number" min="200" max="599" placeholder="使用契约默认" /></label>
      <label v-if="previous.length">显式依赖<select v-model="step.depends_on" multiple :size="Math.min(previous.length, 3)"><option v-for="name in previous" :key="name" :value="name">{{ name }}</option></select></label>
    </div>
    <div class="step-tools">
      <button type="button" class="wb-button" :disabled="!step.operation_id || loading" @click="suggest">读取契约样本</button>
      <label v-if="suggestions?.samples.length">样本<select v-model="variant"><option v-for="(_, i) in suggestions.samples" :key="i" :value="i">{{ i === 0 ? '基础值' : `枚举或边界 ${i}` }}</option></select></label>
      <button v-if="suggestions?.samples.length" type="button" class="wb-button" @click="useSample">填入此样本</button>
      <span v-else-if="suggestions" class="wb-muted">样本超过生成限制</span>
    </div>
    <p v-if="error" role="alert" class="wb-error">{{ error }}</p>
    <details v-if="suggestions"><summary>契约参数、请求体与响应结构</summary><pre>{{ pretty(suggestions.operation) }}</pre></details>
    <div class="step-grid">
      <label>路径参数（JSON）<textarea v-model="step.path" rows="3" spellcheck="false" :placeholder="'{ &quot;id&quot;: &quot;{{steps.create.order}}&quot; }'" /></label>
      <label>查询参数（JSON）<textarea v-model="step.query" rows="3" spellcheck="false" /></label>
      <label class="step-body">请求体（JSON）<textarea v-model="step.body" rows="3" spellcheck="false" :placeholder="'{ &quot;amount&quot;: &quot;{{data.amount}}&quot; }'" /></label>
    </div>
    <div class="step-rules">
      <div class="step-tools"><strong>响应提取</strong><button type="button" class="wb-button" :disabled="step.extract.length >= 16" @click="step.extract.push({ alias: '', pointer: '' })"><Plus />添加提取</button></div>
      <div v-for="(row, i) in step.extract" :key="i" class="step-grid step-rule">
        <label>别名<input v-model.trim="row.alias" required placeholder="order" autocomplete="off" /></label>
        <label>JSON Pointer<input v-model.trim="row.pointer" required placeholder="/order/id" autocomplete="off" /></label>
        <button type="button" class="wb-button wb-danger step-icon" title="移除提取" aria-label="移除提取" @click="step.extract.splice(i, 1)"><Delete /></button>
      </div>
      <div class="step-tools"><strong>业务断言</strong><button type="button" class="wb-button" :disabled="step.assertions.length >= 16" @click="step.assertions.push({ pointer: '', op: 'equals', value: '' })"><Plus />添加断言</button></div>
      <div v-for="(row, i) in step.assertions" :key="i" class="step-grid step-rule">
        <label>JSON Pointer<input v-model.trim="row.pointer" placeholder="/state" autocomplete="off" /></label>
        <label>断言<select v-model="row.op"><option value="equals">等于</option><option value="not_equals">不等于</option><option value="exists">存在</option></select></label>
        <label v-if="row.op !== 'exists'">预期（JSON）<input v-model="row.value" placeholder="&quot;CANCELLED&quot;" autocomplete="off" /></label>
        <button type="button" class="wb-button wb-danger step-icon" title="移除断言" aria-label="移除断言" @click="step.assertions.splice(i, 1)"><Delete /></button>
      </div>
    </div>
  </fieldset>
</template>

<style scoped>
.contract-step { display: grid; grid-template-columns: minmax(0,1fr); gap: 12px; min-width: 0; padding: 12px; border: 1px solid var(--wb-line); border-radius: 8px; margin: 0; }
.contract-step legend { padding: 0 5px; font-weight: 600; overflow-wrap: anywhere; }
.step-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.step-tools label { display: inline-flex; align-items: center; gap: 6px; }
.step-icon { width: 36px; padding: 6px; }
.step-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 175px), 1fr)); gap: 7px 10px; align-items: start; }
.step-grid label { display: grid; gap: 5px; min-width: 0; }
.step-grid textarea, .step-grid input, .step-grid select { width: 100%; min-width: 0; }
.step-rules { display: grid; gap: 8px; }
.step-rule { align-items: end; }
.step-rule { grid-template-columns: repeat(auto-fit, minmax(min(100%, 155px), 1fr)); }
.contract-step pre { max-height: 260px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
