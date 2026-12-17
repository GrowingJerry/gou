<script>
export const deliveryModes = { ci: 'GitLab CI', shared: '共享环境', package: '交付包' }
export const deliveryRefs = { branch: '分支', tag: '标签', merge_request: '合并请求', delivery: '交付版本' }
</script>

<script setup>
import { computed, reactive, ref, watch } from 'vue'

const props = defineProps({
  kind: String, record: Object, board: { type: Object, required: true }, environmentId: Number, busy: Boolean, error: String,
})
const emit = defineEmits(['save', 'close'])
const record = props.record || {}
const form = reactive({
  key: record.key || '', branch_rules: (record.branch_rules || []).join('\n'), tag_rules: (record.tag_rules || []).join('\n'),
  pipeline_ref: record.pipeline_ref || '', contract_path: record.contract_path || '',
  artifact_job: record.artifact_job || '', artifact_path: record.artifact_path || '',
  name: record.name || '', target: record.target || '', mode: record.mode || 'ci', repository_id: record.repository_id ?? '',
  gitlab_environment: record.gitlab_environment || '', auto_submit: record.auto_submit === true, responsible_id: record.responsible_id ?? '',
  environment_id: props.environmentId || '', title: '', ref_type: '', ref: '', module: '',
})
const title = computed(() => ({ submission: '创建送测单', repository: record.id ? '编辑仓库' : '添加仓库', environment: record.id ? '编辑环境' : '添加环境' })[props.kind])
const error = ref('')
const submissionEnvironment = computed(() => props.board.environments.find(env => env.id === form.environment_id))
const refTypes = computed(() => Object.entries(deliveryRefs).filter(([kind]) => {
  if (kind === 'delivery') return submissionEnvironment.value?.mode !== 'ci'
  return Boolean(submissionEnvironment.value?.repository_id)
}))
const refLabel = computed(() => ({ branch: '分支名', tag: '标签名', merge_request: '合并请求编号（IID）', delivery: '交付版本号' })[form.ref_type] || '版本引用')
const configuredRepository = computed(() => props.board.repositories.find(repo => repo.id === form.repository_id))
watch(() => form.environment_id, () => {
  form.ref_type = refTypes.value[0]?.[0] || ''
  form.ref = ''
}, { immediate: true })
watch(() => form.ref_type, () => { form.ref = '' })
watch(() => form.mode, mode => { if (mode !== 'ci') form.auto_submit = false })
function rules(value) { return value.split('\n').map(rule => rule.trim()).filter(Boolean) }

function save() {
  if (props.busy) return
  error.value = ''
  const id = record.id ? { id: record.id } : {}
  if (props.kind === 'submission') {
    const ref = form.ref.trim(), title = form.title.trim()
    if (!title || !ref || !refTypes.value.some(([kind]) => kind === form.ref_type)) {
      error.value = '请填写标题、送测环境和有效的版本引用。'
      return
    }
    if (form.ref_type === 'merge_request' && !/^[1-9]\d*$/.test(ref)) {
      error.value = '请填写合并请求的项目内编号（IID）。'
      return
    }
    emit('save', { environment_id: form.environment_id, ref_type: form.ref_type, ref, title, ...(form.module.trim() ? { module: form.module.trim() } : {}) })
  } else if (props.kind === 'repository') {
    if (!props.board.approved_repositories.some(repo => repo.key === form.key)) {
      error.value = '请选择服务端已批准的仓库别名。'
      return
    }
    emit('save', {
      ...id, key: form.key, branch_rules: rules(form.branch_rules), tag_rules: rules(form.tag_rules),
      pipeline_ref: form.pipeline_ref.trim(), contract_path: form.contract_path.trim(),
      artifact_job: form.artifact_job.trim(), artifact_path: form.artifact_path.trim(),
    })
  } else {
    if (!form.name.trim() || !props.board.approved_targets.some(target => target.key === form.target) ||
      !props.board.maintainers.some(person => person.id === form.responsible_id)) {
      error.value = '请填写环境名称，并选择批准的目标别名和负责人。'
      return
    }
    if (form.mode === 'ci' && (!configuredRepository.value || !form.gitlab_environment.trim())) {
      error.value = 'GitLab CI 模式需要绑定仓库并指定 GitLab 环境。'
      return
    }
    emit('save', {
      ...id, name: form.name.trim(), target: form.target, mode: form.mode, repository_id: form.repository_id || null,
      gitlab_environment: form.gitlab_environment.trim(), auto_submit: form.mode === 'ci' && form.auto_submit,
      responsible_id: form.responsible_id,
    })
  }
}
</script>

<template>
  <el-dialog :model-value="true" :title="title" width="min(620px, calc(100vw - 32px))" class="wb-dialog wb-log-dialog"
    :show-close="!busy" :close-on-click-modal="false" :close-on-press-escape="!busy" @update:model-value="value => { if (!value && !busy) $emit('close') }">
    <form class="wb-log-form" @submit.prevent="save">
      <template v-if="kind === 'submission'">
        <label>标题<input v-model="form.title" name="title" maxlength="200" required /></label>
        <label>业务模块（可选）<input v-model="form.module" name="module" maxlength="100" placeholder="匹配同模块回归经验；默认使用仓库别名" /></label>
        <label>送测环境
          <select v-model="form.environment_id" name="environment_id" required>
            <option value="" disabled>选择环境</option>
            <option v-for="env in board.environments" :key="env.id" :value="env.id">{{ env.name }}</option>
          </select>
        </label>
        <div class="wb-form-grid">
          <label>引用类型
            <select v-model="form.ref_type" name="ref_type" required>
              <option value="" disabled>选择引用类型</option>
              <option v-for="[key, label] in refTypes" :key="key" :value="key">{{ label }}</option>
            </select>
          </label>
          <label>{{ refLabel }}<input v-model="form.ref" name="ref" :maxlength="form.ref_type === 'delivery' ? 120 : 255" required /></label>
        </div>
      </template>
      <template v-else-if="kind === 'repository'">
        <p class="wb-dialog-lede">仓库地址和凭据由服务端按批准的别名管理。</p>
        <label>仓库别名
          <select v-model="form.key" name="key" required :disabled="!!record.id">
            <option value="" disabled>选择批准的仓库</option>
            <option v-if="record.id && !board.approved_repositories.some(item => item.key === record.key)" :value="record.key">{{ record.key }}（未批准）</option>
            <option v-for="repo in board.approved_repositories" :key="repo.key" :value="repo.key">{{ repo.key }} · GitLab #{{ repo.gitlab_project_id }}</option>
          </select>
        </label>
        <div class="wb-form-grid">
          <label>分支规则（每行一条）<textarea v-model="form.branch_rules" name="branch_rules" rows="2" placeholder="release/*" /></label>
          <label>标签规则（每行一条）<textarea v-model="form.tag_rules" name="tag_rules" rows="2" placeholder="v*" /></label>
          <label>流水线编排分支<input v-model="form.pipeline_ref" name="pipeline_ref" maxlength="255" /></label>
          <label>仓库契约文件路径<input v-model="form.contract_path" name="contract_path" maxlength="400" /></label>
          <label>契约制品作业<input v-model="form.artifact_job" name="artifact_job" maxlength="150" /></label>
          <label>契约制品路径<input v-model="form.artifact_path" name="artifact_path" maxlength="400" /></label>
        </div>
      </template>
      <template v-else>
        <div class="wb-form-grid">
          <label>环境名称<input v-model="form.name" name="name" maxlength="120" required /></label>
          <label>接入目标别名
            <select v-model="form.target" name="target" required>
              <option value="" disabled>选择批准的目标</option>
              <option v-for="target in board.approved_targets" :key="target.key" :value="target.key">{{ target.key }} · {{ target.access_url }}</option>
            </select>
          </label>
          <label>部署方式
            <select v-model="form.mode" name="mode" required><option v-for="(label, key) in deliveryModes" :key="key" :value="key">{{ label }}</option></select>
          </label>
          <label>负责人
            <select v-model="form.responsible_id" name="responsible_id" required>
              <option value="" disabled>选择负责人</option>
              <option v-for="person in board.maintainers" :key="person.id" :value="person.id">{{ person.name }}</option>
            </select>
          </label>
          <label>GitLab 仓库
            <select v-model="form.repository_id" name="repository_id" :required="form.mode === 'ci'">
              <option value="" :disabled="form.mode === 'ci'">不绑定仓库</option>
              <option v-for="repo in board.repositories" :key="repo.id" :value="repo.id">{{ repo.key }}</option>
            </select>
          </label>
          <label>GitLab 环境名称<input v-model="form.gitlab_environment" name="gitlab_environment" maxlength="255" :required="form.mode === 'ci'" /></label>
        </div>
        <label v-if="form.mode === 'ci'" class="delivery-auto-submit"><input v-model="form.auto_submit" name="auto_submit" type="checkbox" /> 接收符合规则的 GitLab 推送，自动创建送测单</label>
      </template>
      <p v-if="error || $props.error" class="wb-error" role="alert">{{ error || $props.error }}</p>
      <div class="wb-dialog-actions">
        <button type="button" class="wb-button" :disabled="busy" @click="$emit('close')">取消</button>
        <button class="wb-button wb-primary" :disabled="busy">{{ busy ? '正在提交…' : kind === 'submission' ? '提交送测' : '保存配置' }}</button>
      </div>
    </form>
  </el-dialog>
</template>

<style scoped>
.wb-log-form .delivery-auto-submit { display: flex; gap: 8px; align-items: center; }
.delivery-auto-submit input { width: auto; min-height: auto; }
@media (max-width: 520px) { .wb-form-grid { grid-template-columns: minmax(0, 1fr); } }
</style>
