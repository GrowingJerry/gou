<script setup>
import { confirmImpact } from '@/utils/confirmImpact'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import * as api from '@/api/delivery'
import DeliveryEditor, { deliveryModes, deliveryRefs } from './DeliveryEditor.vue'
import DeliverySubmission, { deliveryAddress, deliveryStatusLabel } from './DeliverySubmission.vue'
import ExpertRecommendations from './ExpertRecommendations.vue'

const props = defineProps({ project: { type: Number, required: true } })
const route = useRoute()
const router = useRouter()
const board = ref(null)
const environmentId = ref(null)
const submission = ref(null)
const editor = ref(null)
const task = ref('')
const boardLoading = ref(false)
const detailLoading = ref(false)
const busy = ref(false)
const boardError = ref('')
const detailError = ref('')
const mutationError = ref('')
const notice = ref('')
const uncertain = ref(new Set())
let boardRequest = 0
let detailRequest = 0
let active = true

const linkedId = computed(() => route.query.project === String(props.project) && route.query.delivery === 'app' ? route.query.submission : undefined)
const environment = computed(() => {
  const list = board.value?.environments || []
  if (submission.value) return list.find(env => env.id === submission.value.environment_id)
  return list.find(env => env.id === environmentId.value) || list[0]
})
const uses = computed(() => environment.value?.active_uses || [])
const manage = computed(() => board.value?.manage === true)
const canOperate = computed(() => board.value?.can_operate ?? manage.value)
const environmentApproved = computed(() => environment.value?.approved !== false)
const environmentActionDisabled = computed(() => disabled.value || !environmentApproved.value)
const recommendationModule = computed(() => submission.value?.module || board.value?.repositories.find(repo => repo.id === environment.value?.repository_id)?.key)
const deploymentNeedsAttention = computed(() => ['build_failed', 'migration_failed', 'pipeline_failed',
  'pipeline_unconfirmed', 'not_ready', 'version_mismatch'].includes(submission.value?.status))
const disabled = computed(() => !board.value || boardLoading.value || !!boardError.value || busy.value || board.value?.archived)
const page = computed(() => board.value?.page || 1)
const pages = computed(() => Math.max(1, Math.ceil((board.value?.total || 0) / (board.value?.page_size || 25))))
const actionEditor = {
  repository: { save: api.saveRepository, success: '仓库配置已保存' },
  environment: { save: api.saveEnvironment, success: '环境配置已保存' },
  submission: { save: api.createSubmission, success: '送测单已创建' },
}
const actionNotice = {
  trigger: '已提交部署操作，请查看送测状态。', register: '已核对实际版本，请查看送测状态。',
  refresh: '送测状态已更新。', rollback: '已提交回滚操作，请查看送测状态。',
  'start-use': '测试占用已标记。', 'end-use': '已释放测试占用。',
}
const explainError = (error, fallback) => error.response?.data?.message || (typeof error.code === 'number' ? error.message : fallback)

async function loadBoard(nextPage = page.value) {
  const current = ++boardRequest
  boardLoading.value = true
  boardError.value = ''
  try {
    const data = await api.loadDelivery(props.project, nextPage)
    if (!data) throw new Error('Missing delivery board')
    if (active && current === boardRequest) board.value = data
  } catch (error) {
    if (active && current === boardRequest) boardError.value = explainError(error, '应用测试环境加载失败，请重试。')
  } finally {
    if (active && current === boardRequest) boardLoading.value = false
  }
}

async function loadSubmission(id = linkedId.value, keep = false) {
  const current = ++detailRequest
  detailError.value = ''
  detailLoading.value = false
  if (!keep) submission.value = null
  if (id == null) return
  if (typeof id !== 'string' || !/^[1-9]\d{0,18}$/.test(id)) {
    detailError.value = '送测单编号无效。'
    return
  }
  detailLoading.value = true
  try {
    const data = await api.getSubmission(props.project, id)
    if (String(data?.id) !== id) throw new Error('Missing submission')
    if (!active || current !== detailRequest) return
    submission.value = data
    environmentId.value = data.environment_id
    if (data.status !== 'requested') uncertain.value.delete(data.id)
  } catch (error) {
    if (active && current === detailRequest) detailError.value = explainError(error, '送测单加载失败，请重试。')
  } finally {
    if (active && current === detailRequest) detailLoading.value = false
  }
}

watch(linkedId, id => {
  mutationError.value = ''
  loadSubmission(id)
}, { immediate: true })
watch(() => environment.value?.id, () => { task.value = '' })
loadBoard()
onBeforeUnmount(() => { active = false })

function selectSubmission(id) {
  const { submission, ...query } = route.query
  if (id != null) query.submission = String(id)
  return router.push({ query, hash: route.hash })
}
function selectEnvironment(id) {
  environmentId.value = id
  if (linkedId.value != null) selectSubmission(null)
}
function reload() {
  return Promise.all([loadBoard(), loadSubmission(linkedId.value, true)])
}
function openEditor(kind, record) {
  if (disabled.value || (kind !== 'submission' && !manage.value)) return
  mutationError.value = ''
  editor.value = { kind, record }
}
function closeEditor() {
  mutationError.value = ''
  editor.value = null
}

async function mutate(call, success, { follow = false, afterSuccess, afterError } = {}) {
  if (disabled.value) return
  busy.value = true
  mutationError.value = ''
  notice.value = ''
  try {
    const result = await call()
    if (!active) return
    afterSuccess?.()
    notice.value = success
    if (follow && result?.id && linkedId.value !== String(result.id)) {
      await Promise.all([selectSubmission(result.id), loadBoard(1)])
    } else {
      await reload()
    }
  } catch (error) {
    if (!active) return
    afterError?.(error)
    mutationError.value = explainError(error, '操作结果未能确认，请刷新状态后再试。')
    await reload()
  } finally {
    if (active) busy.value = false
  }
}
function save(body) {
  const kind = editor.value?.kind
  if (!kind || (kind !== 'submission' && !manage.value)) return
  const { save: send, success } = actionEditor[kind]
  return mutate(() => send(props.project, body), success, { follow: kind === 'submission', afterSuccess: closeEditor })
}
async function submissionAction(action, body) {
  const { id } = submission.value || {}
  if (!id || !environment.value || detailLoading.value || detailError.value || !canOperate.value) return
  if (['trigger', 'register', 'rollback'].includes(action) && (uses.value.length || !environmentApproved.value)) return
  if (action === 'rollback' && id !== (environment.value.current_submission_id ?? environment.value.changing_submission_id)) return
  if (action === 'trigger' && (!await confirmImpact('触发部署', `送测单 #${id} 将更改环境「${environment.value.name}」的运行版本。恢复需要另行回滚。`) || !active || submission.value?.id !== id || uses.value.length || !environmentApproved.value || !canOperate.value)) return
  return mutate(() => api.actOnSubmission(props.project, id, action, body), actionNotice[action], {
    follow: action === 'rollback',
    afterSuccess: () => { if (action === 'refresh') uncertain.value.delete(id) },
    afterError: (error) => {
      const status = error.response?.status
      if (action === 'trigger' && (status >= 500 || (!status && typeof error.code !== 'number'))) uncertain.value.add(id)
    },
  })
}
function startUse() {
  const name = task.value.trim()
  const use = uses.value[0]
  const id = use?.submission_id || environment.value?.current_submission_id
  if (!name || !id || !environmentApproved.value) return
  return mutate(() => api.actOnSubmission(props.project, id, 'start-use', { task: name }), actionNotice['start-use'], {
    afterSuccess: () => { task.value = '' },
  })
}
async function endUse(use) {
  const id = use.submission_id || environment.value?.current_submission_id
  if (!id || !use.can_release || !environmentApproved.value) return
  if (!await confirmImpact('释放占用', `任务「${use.task}」将释放环境「${environment.value.name}」。如需继续使用，须重新登记占用。`) || !active || !uses.value.some(item => item.id === use.id && item.can_release) || !environmentApproved.value) return
  return mutate(() => api.actOnSubmission(props.project, id, 'end-use', { use_id: use.id }), actionNotice['end-use'])
}
</script>

<template>
  <div class="wb-content" aria-label="应用测试环境">
    <p v-if="notice" class="wb-callout" role="status">{{ notice }}</p>
    <p v-if="mutationError && !editor" class="wb-callout delivery-error" role="alert">{{ mutationError }}</p>
    <div v-if="boardError" class="wb-panel wb-feedback" role="alert">
      {{ boardError }} <button class="wb-button" :disabled="busy" @click="reload">重试</button>
    </div>
    <p v-if="board?.archived" class="wb-callout delivery-error" role="status">项目已归档，仅可浏览已有送测记录。</p>
    <p v-if="environment && !environment.approved" class="wb-callout delivery-error" role="status">接入目标待核对，部署、版本登记、回滚和测试占用已暂停。</p>
    <ExpertRecommendations v-if="board && (!submission || submission.status === 'requested')" :project="project" context="submission" :module="recommendationModule" />
    <ExpertRecommendations v-if="deploymentNeedsAttention" :project="project" context="deployment" :module="recommendationModule" />
    <p v-if="boardLoading && !board" class="wb-empty" role="status">正在加载应用测试环境…</p>
    <template v-if="board">
      <section class="wb-panel">
        <header class="wb-panel-head">
          <div><h2>测试环境</h2><p>查看当前运行版本、访问地址和测试占用。</p></div>
          <div class="delivery-actions">
            <button class="wb-button" :disabled="busy || boardLoading" @click="reload">刷新环境</button>
            <button v-if="manage" class="wb-button" :disabled="disabled || !board.approved_targets.length" @click="openEditor('environment')">添加环境</button>
            <button class="wb-button wb-primary" :disabled="disabled || !board.environments.length || !environmentApproved" @click="openEditor('submission')">创建送测单</button>
          </div>
        </header>
        <div v-if="board.environments.length" class="delivery-environments" role="group" aria-label="选择环境">
          <button v-for="env in board.environments" :key="env.id" type="button" class="wb-button" :aria-pressed="environment?.id === env.id" @click="selectEnvironment(env.id)">
            {{ env.name }}<span v-if="env.active_uses?.length" class="wb-pill">{{ env.active_uses.length }} 项占用</span>
          </button>
        </div>
        <p v-else class="wb-empty">暂无接入的测试环境。{{ manage ? '可从服务端批准的目标中添加。' : '请联系项目维护者接入。' }}</p>
        <div v-if="environment" class="delivery-environment-body">
          <div class="delivery-environment-info">
            <dl class="wb-detail delivery-facts">
              <div><dt>部署方式</dt><dd>{{ deliveryModes[environment.mode] }}</dd></div>
              <div><dt>负责人</dt><dd>{{ environment.responsible_name || '未指定' }}</dd></div>
              <div class="wb-span"><dt>当前版本</dt><dd>
                <button v-if="environment.current_submission_id" class="wb-text" @click="selectSubmission(environment.current_submission_id)">{{ environment.current_version || `送测单 #${environment.current_submission_id}` }}</button>
                <span v-else>{{ environment.current_version || '暂无就绪版本' }}</span>
              </dd></div>
              <div class="wb-span"><dt>访问地址</dt><dd>
                <a v-if="deliveryAddress(environment.access_url)" class="wb-text" :href="deliveryAddress(environment.access_url)" target="_blank" rel="noopener noreferrer">{{ environment.access_url }}</a>
                <span v-else>—</span>
              </dd></div>
            </dl>
            <button v-if="manage" class="wb-button" :disabled="disabled" @click="openEditor('environment', environment)">编辑环境</button>
          </div>
          <div class="delivery-use">
            <h3>测试占用</h3>
            <template v-if="uses.length">
              <p class="wb-callout">占用期间暂停部署、版本登记和回滚。手动占用可由登记人或管理员释放，自动占用在测试运行结束后自动释放。</p>
              <ul class="wb-task-logs">
                <li v-for="use in uses" :key="use.id">
                  <div><strong>{{ use.task }}</strong><small>{{ use.user || '未记录使用人' }} · {{ use.manual ? '手动登记' : '测试运行' }}</small></div>
                  <button v-if="use.can_release" class="wb-button" :disabled="disabled || !environmentApproved" :title="`释放 ${use.task}`" @click="endUse(use)">释放占用</button>
                </li>
              </ul>
            </template>
            <p v-else class="wb-muted">当前无占用。</p>
            <form v-if="environment.current_submission_id" class="wb-log-form delivery-use-form" aria-label="标记测试占用" @submit.prevent="startUse">
              <label>占用任务<input v-model="task" name="task" maxlength="160" placeholder="例如：订单回归测试" :disabled="disabled" required /></label>
              <button class="wb-button" :disabled="disabled || !environmentApproved || !task.trim()">标记测试占用</button>
            </form>
            <p v-else class="wb-muted">环境就绪后可标记测试占用。</p>
          </div>
        </div>
      </section>

      <div class="delivery-history-grid">
        <section class="wb-panel" aria-label="送测记录" :aria-busy="boardLoading">
          <header class="wb-panel-head"><div><h2>送测记录</h2><p>选择记录查看进度。历史就绪版本可用作回滚目标。</p></div><span class="wb-muted">{{ board.total }} 条</span></header>
          <ul v-if="board.submissions.length" class="wb-list delivery-submissions">
            <li v-for="item in board.submissions" :key="item.id">
              <button class="wb-text" :aria-pressed="linkedId === String(item.id)" @click="selectSubmission(item.id)">{{ item.title }}</button>
              <small>{{ board.environments.find(env => env.id === item.environment_id)?.name || `环境 #${item.environment_id}` }} · {{ deliveryRefs[item.ref_type] || '交付来源' }} {{ item.ref }}</small>
              <small>{{ deliveryStatusLabel(item.status) }}</small>
            </li>
          </ul>
          <p v-else class="wb-empty">暂无送测记录。</p>
          <footer v-if="pages > 1" class="wb-panel-foot delivery-pagination">
            <span>第 {{ page }} / {{ pages }} 页</span>
            <div class="delivery-actions">
              <button class="wb-button" :disabled="disabled || page <= 1" @click="loadBoard(page - 1)">上一页</button>
              <button class="wb-button" :disabled="disabled || page >= pages" @click="loadBoard(page + 1)">下一页</button>
            </div>
          </footer>
        </section>
        <div v-if="detailError" class="wb-panel wb-feedback" role="alert">
          {{ detailError }}
          <button class="wb-button" :disabled="busy" @click="selectSubmission(null)">返回送测记录</button>
        </div>
        <DeliverySubmission v-else-if="submission" :key="submission.id" :project="project" :submission="submission" :environment="environment"
          :can-operate="canOperate" :disabled="disabled || detailLoading" :uncertain="uncertain.has(submission.id)" @action="submissionAction" />
        <p v-else-if="detailLoading" class="wb-panel wb-empty" role="status">正在加载送测单…</p>
        <p v-else class="wb-panel wb-empty">选择一条送测记录查看详情。</p>
      </div>

      <details v-if="manage" class="wb-panel delivery-settings">
        <summary>GitLab 仓库设置</summary>
        <div class="delivery-settings-body">
          <div class="delivery-actions"><button class="wb-button" :disabled="disabled || !board.approved_repositories.length" @click="openEditor('repository')">添加仓库</button></div>
          <p v-if="!board.approved_repositories.length" class="wb-muted">服务端尚未提供已批准的仓库别名。</p>
          <ul v-if="board.repositories.length" class="wb-task-logs">
            <li v-for="repo in board.repositories" :key="repo.id">
              <div><strong>{{ repo.key }}</strong><small>GitLab #{{ repo.gitlab_project_id }}{{ repo.pipeline_ref ? ` · ${repo.pipeline_ref}` : '' }}</small>
                <small>Webhook 回调地址 <code>{{ api.repositoryWebhook(project, repo.id) }}</code></small><small>部署回调地址 <code>{{ api.repositoryCallback(project, repo.id) }}</code></small>
              </div>
              <button class="wb-button" :disabled="disabled" @click="openEditor('repository', repo)">编辑仓库</button>
            </li>
          </ul>
          <p v-else class="wb-muted">暂无已接入的仓库。</p>
        </div>
      </details>
      <DeliveryEditor v-if="editor && (editor.kind === 'submission' || manage)" :kind="editor.kind" :record="editor.record" :board="board"
        :environment-id="environment?.id" :busy="busy" :error="mutationError" @save="save" @close="closeEditor" />
    </template>
  </div>
</template>

<style scoped>
.delivery-actions, .delivery-environments { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.delivery-environments { padding: 14px 20px; border-bottom: 1px solid var(--wb-line); }
.delivery-environments button[aria-pressed=true] { border-color: var(--wb-accent); background: var(--wb-soft); color: var(--wb-accent); }
.delivery-environment-body, .delivery-history-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1.4fr); align-items: start; gap: 18px; }
.delivery-history-grid { grid-template-columns: minmax(0, 2fr) minmax(0, 3fr); }
.delivery-environment-body { padding: 16px 20px; }
.delivery-environment-info { display: grid; justify-items: start; gap: 14px; min-width: 0; }
.delivery-facts { width: 100%; margin: 0; }
.delivery-facts dd { margin: 3px 0 0; overflow-wrap: anywhere; }
.delivery-use { min-width: 0; }
.delivery-use h3 { margin: 0 0 8px; font-size: 14px; }
.delivery-use p { margin: 0 0 8px; }
.delivery-use-form { grid-template-columns: minmax(0, 1fr) auto; align-items: end; }
.delivery-use li, .delivery-settings li { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
.delivery-submissions small { display: block; color: var(--wb-muted); margin-top: 4px; overflow-wrap: anywhere; }
.delivery-submissions button[aria-pressed=true] { font-weight: 650; text-decoration: underline; }
.delivery-settings summary { padding: 16px 20px; cursor: pointer; font-weight: 600; }
.delivery-settings-body { padding: 0 20px 16px; }
.delivery-settings code { overflow-wrap: anywhere; }
.delivery-error { color: var(--el-color-danger); background: var(--el-color-danger-light-9); }
@media (max-width: 900px) { .delivery-environment-body, .delivery-history-grid { grid-template-columns: minmax(0, 1fr); } }
@media (max-width: 560px) { .delivery-use-form { grid-template-columns: minmax(0, 1fr); } .delivery-pagination { flex-wrap: wrap; } }
</style>
