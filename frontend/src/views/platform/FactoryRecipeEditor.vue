<script setup>
import { computed, ref, watch } from 'vue'
import { factoryPayload } from './factory'

const props = defineProps({ presets: Array, source: Object })
const emit = defineEmits(['save', 'cancel'])
const blank = () => ({ name: '', kind: 'create', path: '', verify_path: '', cleanup_path: '', cleanup_verify_path: '',
  output: '', response_field: 'id', expected_status: 201, bindings: [] })
const draft = ref(null), error = ref(''), presetIndex = ref('')
const priorOutputs = index => draft.value.steps.slice(0, index).filter(step => step.kind === 'create' && step.output).map(step => step.output)
const reset = source => {
  draft.value = source ? { ...factoryPayload(source), steps: source.steps.map(step => ({ ...factoryPayload(step),
    expected_status: step.expected_status || (step.kind === 'create' ? 201 : 200), response_field: step.response_field || 'id',
    bindings: Object.entries(step.bindings || {}).map(([name, spec]) => {
      const [type, value] = Object.entries(spec)[0]
      return { name, type, value: type === 'value' ? JSON.stringify(value) : value }
    }),
  })) } : { name: '', expected: '', variant: '', steps: [blank()] }
  error.value = ''
}
watch(() => props.source, source => { presetIndex.value = ''; reset(source) }, { immediate: true })
const canSave = computed(() => draft.value.name.trim() && draft.value.steps.length)
function loadPreset() {
  reset(presetIndex.value === '' ? props.source : props.presets[Number(presetIndex.value)])
}
function move(index, offset) {
  const [step] = draft.value.steps.splice(index, 1)
  draft.value.steps.splice(index + offset, 0, step)
}
function submit() {
  error.value = ''
  try {
    const { name, expected, variant } = draft.value
    const steps = draft.value.steps.map(step => {
      const bindings = {}
      for (const binding of step.bindings) {
        if (!binding.name.trim() || Object.hasOwn(bindings, binding.name)) throw new Error('参数名称不能为空或重复')
        Object.defineProperty(bindings, binding.name, {
          value: { [binding.type]: binding.type === 'value' ? JSON.parse(binding.value) : binding.value }, enumerable: true,
        })
      }
      const common = { name: step.name, kind: step.kind, path: step.path, expected_status: step.expected_status, verify_path: step.verify_path, bindings }
      return step.kind === 'create' ? { ...common, output: step.output, response_field: step.response_field, cleanup_path: step.cleanup_path,
        cleanup_verify_path: step.cleanup_verify_path } : { ...common, object_output: step.object_output }
    })
    emit('save', { name, expected, variant, steps })
  } catch (e) { error.value = e instanceof SyntaxError ? '固定参数必须是有效 JSON 值' : e.message }
}
</script>

<template>
  <form class="factory-compose wb-log-form" @submit.prevent="submit">
    <p v-if="error" class="wb-callout wb-error" role="alert">{{ error }}</p>
    <label>预设<select v-model="presetIndex" @change="loadPreset"><option value="">自定义</option><option v-for="(preset, index) in presets" :key="preset.variant" :value="String(index)">{{ preset.name }}</option></select></label>
    <div class="wb-form-grid">
      <label>配方名称<input v-model="draft.name" maxlength="150" required /></label>
      <label>业务预期<input v-model="draft.expected" maxlength="500" /></label>
    </div>
    <p v-if="draft.variant" class="wb-muted">预设路径需要获准的 QA 适配接口。取消、再次取消和结果断言由 API 用例执行。</p>
    <details>
      <summary>QA 接口契约</summary>
      <ul class="wb-muted">
        <li>写入使用 POST，核对使用 GET。请求携带 <code>factory_operation</code> 和 <code>factory_owner</code>，核对接口按这两个标识查询写入结果。</li>
        <li>应用写入后返回两个标识及 <code>state: applied</code>。创建还须返回 <code>created: true</code> 和指定的业务编号。确认无写入返回 <code>state: not_applied</code>。</li>
        <li>撤销接口必须校验业务编号和对象的归属标识，只删除匹配对象。成功或已确认不存在时返回两个标识、编号及 <code>state: deleted</code> 或 <code>absent</code>。</li>
      </ul>
    </details>
    <section v-for="(step, index) in draft.steps" :key="index" class="factory-step wb-log-form">
      <div class="factory-compose-actions"><strong>步骤 {{ index + 1 }}</strong><button type="button" class="wb-text" :disabled="index === 0" @click="move(index, -1)">上移</button><button type="button" class="wb-text" :disabled="index + 1 === draft.steps.length" @click="move(index, 1)">下移</button><button type="button" class="wb-text wb-error" :disabled="draft.steps.length === 1" @click="draft.steps.splice(index, 1)">删除步骤</button></div>
      <div class="wb-form-grid">
        <label>步骤名称<input v-model="step.name" maxlength="100" required /></label>
        <label>操作类型<select v-model="step.kind" @change="step.expected_status = step.kind === 'create' ? 201 : 200"><option value="create">创建本次对象</option><option value="update">更新本次对象</option></select></label>
        <label>POST 路径<input v-model="step.path" placeholder="/qa/factory/orders" maxlength="240" required /></label>
        <label>核对 GET 路径<input v-model="step.verify_path" placeholder="/qa/factory/orders/operation" maxlength="240" /></label>
        <label>预期 HTTP 状态<input v-model.number="step.expected_status" type="number" min="200" max="299" required /></label>
        <template v-if="step.kind === 'create'">
          <label>输出变量<input v-model="step.output" placeholder="order_id" maxlength="64" required /></label>
          <label>响应编号字段<input v-model="step.response_field" placeholder="id" maxlength="64" required /></label>
          <label>清理 POST 路径<input v-model="step.cleanup_path" placeholder="/qa/factory/orders/cleanup" maxlength="240" required /></label>
          <label>清理核对 GET 路径<input v-model="step.cleanup_verify_path" maxlength="240" /></label>
        </template>
        <label v-else>更新对象<select v-model="step.object_output" required><option v-for="output in priorOutputs(index)" :key="output" :value="output">{{ output }}</option></select></label>
      </div>
      <div v-for="(binding, bindIndex) in step.bindings" :key="bindIndex" class="factory-binding wb-form-grid">
        <label>参数名<input v-model="binding.name" maxlength="64" required /></label>
        <label>参数来源<select v-model="binding.type" @change="binding.value = ''"><option value="sample">样本列</option><option value="output">前置输出</option><option value="value">固定 JSON 值</option></select></label>
        <label v-if="binding.type === 'output'">前置输出<select v-model="binding.value" required><option v-for="output in priorOutputs(index)" :key="output" :value="output">{{ output }}</option></select></label>
        <label v-else>{{ binding.type === 'sample' ? '列名' : 'JSON 值' }}<input v-model="binding.value" :placeholder="binding.type === 'sample' ? 'amount' : '&quot;test&quot;'" required /></label>
        <button type="button" class="wb-text wb-error" @click="step.bindings.splice(bindIndex, 1)">删除参数</button>
      </div>
      <button type="button" class="wb-button factory-start" :disabled="step.bindings.length >= 20" @click="step.bindings.push({ name: '', type: 'sample', value: '' })">添加参数绑定</button>
    </section>
    <div class="factory-compose-actions">
      <button type="button" class="wb-button" :disabled="draft.steps.length >= 8" @click="draft.steps.push(blank())">添加步骤</button>
      <button class="wb-button wb-primary" :disabled="!canSave" type="submit">保存配方</button>
      <button type="button" class="wb-button" @click="emit('cancel')">取消编辑</button>
    </div>
  </form>
</template>

<style scoped>
.factory-compose { margin: 0; }
.factory-step { padding: 12px 0; border-bottom: 1px solid var(--el-border-color-lighter); }
.factory-compose-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.factory-start { justify-self: start; }
</style>
