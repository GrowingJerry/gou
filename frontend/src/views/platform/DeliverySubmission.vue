<script>
const statuses = {
  requested: { label: '待部署', stage: 'deploy' },
  triggering: { label: '正在触发流水线', stage: 'deploy', tone: 'pending' },
  pipeline_unconfirmed: { label: '流水线触发结果待核对', stage: 'deploy', tone: 'pending' },
  queued: { label: '流水线排队中', stage: 'deploy', tone: 'pending' },
  running: { label: '流水线运行中', stage: 'deploy', tone: 'pending' },
  checking: { label: '正在核对实际版本', stage: 'readiness', tone: 'pending' },
  build_failed: { label: '构建失败', stage: 'build', tone: 'error' },
  pipeline_failed: { label: '部署流水线失败或取消', stage: 'deploy', tone: 'error' },
  migration_failed: { label: '数据库迁移失败', stage: 'migration', tone: 'error' },
  not_ready: { label: '就绪检查失败', stage: 'readiness', tone: 'error' },
  version_mismatch: { label: '版本不匹配', stage: 'version', tone: 'error' },
  ready: { label: '已就绪', tone: 'success' },
}
export const deliveryStatusLabel = status => Object.hasOwn(statuses, status) ? statuses[status].label : '待确认'
export function deliveryAddress(value) {
  if (!value) return ''
  try {
    const url = new URL(value)
    return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : ''
  } catch { return '' }
}
</script>

<script setup>
import { computed, ref, watch } from 'vue'
import { deliveryRefs } from './DeliveryEditor.vue'

const props = defineProps({
  project: Number,
  submission: { type: Object, required: true },
  environment: Object,
  canOperate: Boolean,
  disabled: Boolean,
  uncertain: Boolean,
})
const emit = defineEmits(['action'])
const form = ref('')
const actualVersion = ref('')
const pipelineId = ref('')
const acknowledge = ref(false)
const ci = computed(() => props.environment?.mode === 'ci')
const status = computed(() => props.uncertain ? 'pipeline_unconfirmed' : props.submission.status)
const phase = computed(() => Object.hasOwn(statuses, status.value) ? statuses[status.value] : {})
const occupied = computed(() => Boolean(props.environment?.active_uses?.length))
const approved = computed(() => props.environment?.approved !== false)
const blocked = computed(() => props.disabled || !approved.value || occupied.value)
const isCurrent = computed(() => props.environment?.current_submission_id === props.submission.id)
const ready = computed(() => approved.value && status.value === 'ready' && isCurrent.value && !!props.submission.requested_sha && !!props.submission.actual_sha && props.submission.actual_sha === props.submission.requested_sha && !!deliveryAddress(props.submission.access_url))
const awaitingDeployment = computed(() => status.value === 'requested')
const rollbackTargets = computed(() => props.submission.rollback_targets || [])
const rollbackTarget = ref('')
const latestFailed = computed(() => !props.environment?.current_submission_id &&
  props.environment?.changing_submission_id === props.submission.id && phase.value.tone === 'error')
const canRollback = computed(() => props.canOperate && (isCurrent.value || latestFailed.value) && rollbackTargets.value.length > 0)
const recoverPipeline = computed(() => props.canOperate && ci.value && !props.submission.pipeline_id &&
  ['pipeline_unconfirmed', 'triggering'].includes(status.value))
const canRefresh = computed(() => {
  if (!props.canOperate || !props.environment || awaitingDeployment.value || recoverPipeline.value) return false
  if (props.environment.current_submission_id && !isCurrent.value) return false
  return ci.value ? !!props.submission.pipeline_id : ['checking', 'not_ready', 'version_mismatch', 'ready'].includes(status.value)
})
const validPipeline = computed(() => /^[1-9]\d*$/.test(pipelineId.value.trim()) && Number.isSafeInteger(Number(pipelineId.value)))
const stages = computed(() => [
  ...(ci.value ? [{ key: 'build', title: '构建' }, { key: 'deploy', title: '部署流水线' }, { key: 'migration', title: '数据库迁移' }]
    : [{ key: 'deploy', title: '版本登记' }]),
  { key: 'readiness', title: '就绪检查' },
  { key: 'version', title: '版本核对' },
].map((stage) => {
  if (stage.key === phase.value.stage) return { ...stage, label: phase.value.label, tone: phase.value.tone }
  if (status.value === 'ready' && ['readiness', 'version'].includes(stage.key)) return { ...stage, label: '已通过', tone: 'success' }
  if (status.value === 'ready' && stage.key === 'deploy') return { ...stage, label: ci.value ? '已完成' : '已登记', tone: 'success' }
  return { ...stage, label: awaitingDeployment.value ? '等待执行' : '未单独报告' }
}))
const changes = computed(() => Array.isArray(props.submission.changes) ? props.submission.changes : [])
watch(status, () => { form.value = '' })

function toggleForm(action) {
  form.value = form.value === action ? '' : action
  acknowledge.value = false
}
function register() {
  const value = actualVersion.value.trim()
  if (value && !blocked.value) emit('action', 'register', { actual_version: value })
}
function recover() {
  if (validPipeline.value && !props.disabled && approved.value) emit('action', 'refresh', { pipeline_id: Number(pipelineId.value) })
}
function rollback() {
  if (acknowledge.value && rollbackTarget.value && !blocked.value) emit('action', 'rollback', { target_submission_id: Number(rollbackTarget.value), confirm_data_limit: true })
}
</script>

<template>
  <section class="wb-panel" aria-label="送测详情">
    <header class="wb-panel-head">
      <div>
        <h2>{{ submission.title }}</h2>
        <p>{{ deliveryRefs[submission.ref_type] || '交付来源' }} · {{ submission.ref || '未提供' }}</p>
      </div>
      <span class="wb-pill" :data-tone="phase.tone">{{ deliveryStatusLabel(status) }}</span>
    </header>
    <div class="delivery-detail-body">
      <dl class="wb-detail delivery-facts">
        <div v-if="submission.module"><dt>业务模块</dt><dd>{{ submission.module }}</dd></div>
        <div><dt>申请版本</dt><dd>{{ submission.requested_sha || '—' }}</dd></div>
        <div><dt>实际版本</dt><dd>{{ submission.actual_sha || '待核对' }}</dd></div>
        <div class="wb-span"><dt>送测地址</dt><dd>
          <a v-if="deliveryAddress(submission.access_url)" class="wb-text" :href="deliveryAddress(submission.access_url)" target="_blank" rel="noopener noreferrer">{{ submission.access_url }}</a>
          <span v-else>—</span>
        </dd></div>
      </dl>
      <div v-if="deliveryAddress(submission.pipeline_url) || deliveryAddress(submission.deploy_job_url)" class="delivery-actions">
        <a v-if="deliveryAddress(submission.pipeline_url)" class="wb-text" :href="deliveryAddress(submission.pipeline_url)" target="_blank" rel="noopener noreferrer">流水线{{ submission.pipeline_id ? ` #${submission.pipeline_id}` : '' }}</a>
        <a v-if="deliveryAddress(submission.deploy_job_url)" class="wb-text" :href="deliveryAddress(submission.deploy_job_url)" target="_blank" rel="noopener noreferrer">部署日志</a>
      </div>
      <ol class="delivery-stages" aria-label="部署步骤">
        <li v-for="stage in stages" :key="stage.key" :data-stage="stage.key" :data-tone="stage.tone">
          <strong>{{ stage.title }}</strong><span>{{ stage.label }}</span>
        </li>
      </ol>
      <p v-if="submission.message" class="wb-callout" role="status">{{ submission.message }}</p>
      <details v-if="changes.length" class="delivery-changes" open>
        <summary>版本变更（{{ changes.length }}）</summary>
        <ul class="wb-task-logs">
          <li v-for="(change, index) in changes" :key="index">
            {{ change.title || change.path || change }}
            <small v-if="change.sha || change.id">{{ change.sha || change.id }}</small>
          </li>
        </ul>
      </details>
      <p v-if="status === 'ready' && !isCurrent" class="wb-muted">此送测单已不对应环境当前版本。</p>
      <div class="delivery-actions">
        <router-link v-if="ready && !disabled" class="wb-button wb-primary" :to="{ path: '/api-test', query: { project, submission: submission.id } }">前往接口测试</router-link>
        <button v-if="canOperate && ci && awaitingDeployment" class="wb-button wb-primary" :disabled="blocked" @click="$emit('action', 'trigger', {})">触发部署</button>
        <button v-if="canOperate && environment && !ci && awaitingDeployment" class="wb-button wb-primary" :disabled="blocked" @click="toggleForm('register')">登记版本</button>
        <button v-if="canRefresh" class="wb-button" :disabled="disabled || !approved" @click="$emit('action', 'refresh', {})">刷新送测状态</button>
        <button v-if="canRollback" class="wb-button wb-danger" :disabled="blocked" @click="toggleForm('rollback')">回滚应用版本</button>
      </div>
      <form v-if="recoverPipeline" class="wb-log-form delivery-action-form" aria-label="恢复流水线状态" @submit.prevent="recover">
        <p class="wb-callout">请先在 GitLab 核对流水线，填入这次部署对应的编号。确认前请勿再次触发部署。</p>
        <label>流水线编号<input v-model="pipelineId" name="pipeline_id" inputmode="numeric" pattern="[1-9][0-9]*" required :disabled="disabled || !approved" /></label>
        <button class="wb-button" :disabled="disabled || !approved || !validPipeline">核对流水线</button>
      </form>
      <form v-if="form === 'register' && canOperate && awaitingDeployment && !ci" class="wb-log-form delivery-action-form" aria-label="登记实际版本" @submit.prevent="register">
        <label>环境实际版本<input v-model="actualVersion" name="actual_version" maxlength="120" required :disabled="blocked" /></label>
        <button class="wb-button wb-primary" :disabled="blocked || !actualVersion.trim()">核对并登记</button>
      </form>
      <form v-if="form === 'rollback' && canRollback" class="wb-log-form delivery-action-form" aria-label="回滚确认" @submit.prevent="rollback">
        <p class="wb-callout">将 {{ environment.name }} 的应用版本从 {{ environment.current_version || submission.actual_sha || '未确认版本' }} 回滚到选中的版本。数据库结构和数据不会随应用版本回滚，请先确认迁移兼容性和数据恢复安排。</p>
        <label>回滚目标<select v-model="rollbackTarget" name="target_submission_id" :disabled="blocked" required><option value="" disabled>选择已就绪版本</option><option v-for="target in rollbackTargets" :key="target.id" :value="String(target.id)">{{ target.title }} · {{ target.requested_sha }}</option></select></label>
        <p v-if="!ci" class="wb-muted">请先在目标环境恢复对应的应用版本。确认后平台会核对实际运行版本。</p>
        <label class="delivery-confirm"><input v-model="acknowledge" type="checkbox" name="confirm_data_limit" :disabled="blocked" /> 我已确认数据库结构和数据的回滚限制</label>
        <button class="wb-button wb-danger" :disabled="blocked || !acknowledge || !rollbackTarget">确认回滚</button>
      </form>
    </div>
  </section>
</template>

<style scoped>
.delivery-detail-body { display: grid; gap: 14px; padding: 16px 20px; }
.delivery-facts { margin: 0; }
.delivery-facts dd { margin: 3px 0 0; overflow-wrap: anywhere; }
.delivery-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.delivery-actions:empty { display: none; }
.delivery-stages { display: grid; grid-template-columns: repeat(auto-fit, minmax(106px, 1fr)); gap: 7px; margin: 0; padding: 0; list-style: none; }
.delivery-stages li { display: grid; gap: 4px; padding: 9px; background: var(--el-fill-color-lighter); border: 1px solid var(--wb-line); border-radius: 7px; font-size: 12px; }
.delivery-stages li span { font-size: 11px; }
[data-tone=error] { color: var(--el-color-danger); background: var(--el-color-danger-light-9); }
[data-tone=success] { color: var(--el-color-success-dark-2); background: var(--el-color-success-light-9); }
[data-tone=pending] { color: var(--el-color-warning-dark-2); background: var(--el-color-warning-light-9); }
.delivery-stages li[data-tone] { background: inherit; }
.delivery-changes summary { cursor: pointer; color: var(--wb-accent); }
.delivery-action-form { padding: 12px; border: 1px solid var(--wb-line); border-radius: 8px; }
.delivery-action-form p { margin: 0; overflow-wrap: anywhere; }
.delivery-action-form button { justify-self: start; }
.delivery-action-form .delivery-confirm { display: flex; align-items: center; }
</style>
