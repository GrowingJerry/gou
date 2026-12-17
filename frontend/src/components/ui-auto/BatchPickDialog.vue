<template>
  <!-- US-SUITE-03 A-4/A-5/A-6：勾选失败步骤 → 按登录态分批 → Agent 点选 → 确认回填元素库 -->
  <el-dialog
    v-model="visible"
    title="批量拾取定位"
    width="860px"
    :close-on-click-modal="false"
    :before-close="handleBeforeClose"
  >
    <el-steps :active="step" finish-status="success" align-center class="pick-steps">
      <el-step title="确认清单" />
      <el-step title="执行中" />
      <el-step title="结果确认" />
    </el-steps>

    <!-- 步骤一：确认清单（未开始时前端不知道登录态分组，只给勾选条数 + 自动分批口径） -->
    <div v-if="step === 0" class="confirm-panel">
      <el-alert
        class="confirm-alert"
        type="info"
        :closable="false"
        show-icon
        :title="`已勾选 ${rows.length} 条失败步骤`"
        description="按登录态自动分批：同一登录态（AuthProfile）的步骤合为一批，逐项弹出浏览器等待点选"
      />
      <div class="url-hint">
        入口地址：默认取测试集环境，可按步骤改写；拾取时先打开该地址，再定位目标元素。
      </div>
      <div class="pick-rows">
        <div v-for="group in confirmGroups" :key="group.key" class="auth-group">
          <div class="auth-group-head">
            <span class="auth-group-name">{{ group.label }}</span>
            <span class="auth-group-count">{{ group.rows.length }} 条</span>
          </div>
          <div
            v-for="entry in group.rows"
            :key="entry.item.key"
            class="pick-row"
            :class="{ 'is-invalid': !rowUrl(entry.item) }"
          >
            <div class="row-main">
              <span class="row-seq">{{ entry.seq }}</span>
              <el-tag v-if="entry.item.action" size="small" effect="plain" class="row-action">
                {{ actionText(entry.item.action) }}
              </el-tag>
              <span class="row-name" :title="rowTitle(entry.item)">{{ rowTitle(entry.item) }}</span>
              <span class="row-case">{{ rowCaseLabel(entry.item) }}</span>
            </div>
            <el-input
              v-model="entry.item.url"
              class="row-url"
              size="small"
              placeholder="入口地址，如 https://example.com"
            />
            <div v-if="!rowUrl(entry.item)" class="row-error">请填写入口地址</div>
          </div>
        </div>
        <el-empty
          v-if="!rows.length"
          description="请先在失败聚合里勾选要拾取的步骤"
          :image-size="60"
        />
      </div>
    </div>

    <!-- 步骤二：执行中（2s 轮询；paused 停等续跑，终态停轮询） -->
    <div v-else-if="step === 1" class="running-panel">
      <div class="run-head">
        <el-tag :type="taskTagType(task?.status)" size="small">
          {{ taskStatusLabel(task?.status) }}
        </el-tag>
        <span class="run-progress">
          已拾取 {{ pickedCount }} / 共 {{ totalCount }} 项
        </span>
      </div>

      <el-alert
        v-if="task?.status === 'paused'"
        class="paused-alert"
        type="warning"
        :closable="false"
        show-icon
        title="Agent 断线已暂停"
      >
        <div class="paused-body">
          <span>已拾取结果已保留，Agent 重连后可继续剩余项。</span>
          <el-button type="warning" size="small" :loading="resuming" @click="handleResume">
            续跑
          </el-button>
        </div>
      </el-alert>

      <el-alert
        v-if="taskFailed"
        class="failed-alert"
        type="error"
        :closable="false"
        show-icon
        :title="task?.status === 'cancelled' ? '任务已取消' : '任务执行失败'"
        :description="task?.error || ''"
      />

      <div class="batch-list">
        <div v-for="group in batchGroups" :key="group.key" class="batch-block">
          <div class="batch-head">
            <span class="batch-label">{{ group.label || '无登录态' }}</span>
            <span class="batch-count">
              已拾取 {{ group.picked }} / {{ group.total }}，待拾取 {{ group.pending }}
            </span>
          </div>
          <div class="batch-items">
            <div v-for="(item, i) in group.items" :key="item.key || i" class="pick-item">
              <span class="item-name" :title="itemTitle(item)">{{ itemTitle(item) }}</span>
              <el-tag :type="itemTagType(item.status)" size="small">
                {{ itemStatusLabel(item.status) }}
              </el-tag>
              <span v-if="item.error" class="item-error">{{ item.error }}</span>
            </div>
          </div>
        </div>
        <el-empty v-if="!batchGroups.length" description="正在下发拾取任务…" :image-size="60" />
      </div>
    </div>

    <!-- 步骤三：结果确认（已拾取项 + 未回绑提示 → 确认回填 → 摘要） -->
    <div v-else class="result-panel">
      <template v-if="!summary">
        <div class="section-title">已拾取 {{ pickedItems.length }} 项</div>
        <el-table :data="pickedItems" size="small" style="width: 100%">
          <el-table-column label="步骤" min-width="220">
            <template #default="{ row }">
              <span :title="itemTitle(row)">{{ itemTitle(row) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="拾取到的定位" min-width="220">
            <template #default="{ row }">
              <code class="mono locator-text">{{ locatorText(row) }}</code>
            </template>
          </el-table-column>
          <el-table-column label="页面地址" min-width="220">
            <template #default="{ row }">
              <span class="page-url" :title="pageUrlOf(row)">{{ pageUrlOf(row) }}</span>
            </template>
          </el-table-column>
        </el-table>
        <el-empty v-if="!pickedItems.length" description="本轮没有拾取到定位" :image-size="60" />
        <el-alert
          v-if="notPickedItems.length"
          class="unbound-alert"
          type="warning"
          :closable="false"
          show-icon
          :title="`还有 ${notPickedItems.length} 条步骤未拾取（失败/超时/跳过），确认回填后仍保留原定位`"
        />
      </template>
      <template v-else>
        <div class="section-title">回填结果</div>
        <el-descriptions :column="2" border size="small">
          <el-descriptions-item label="更新元素">
            {{ summaryCount(summary.updated_elements) }}
          </el-descriptions-item>
          <el-descriptions-item label="回填步骤">
            {{ summaryCount(summary.bound_steps) }}
          </el-descriptions-item>
          <el-descriptions-item label="未回绑步骤">
            {{ summaryCount(summary.unbound_steps) }}
          </el-descriptions-item>
          <el-descriptions-item label="跳过项">
            {{ summaryCount(summary.skipped) }}
          </el-descriptions-item>
        </el-descriptions>
      </template>
    </div>

    <template #footer>
      <template v-if="step === 0">
        <el-button @click="handleClose">取消</el-button>
        <el-button type="primary" :loading="starting" @click="handleStart">开始拾取</el-button>
      </template>
      <template v-else-if="step === 1">
        <el-button @click="handleClose">关闭</el-button>
        <el-button type="danger" plain :loading="cancelling" @click="handleCancelTask">
          取消任务
        </el-button>
        <el-button v-if="canViewResult" type="primary" @click="step = 2">查看结果</el-button>
      </template>
      <template v-else>
        <el-button v-if="summary" @click="handleClose">关闭</el-button>
        <el-button v-if="!summary" type="primary" :loading="confirming" @click="handleConfirm">
          确认回填
        </el-button>
        <el-button v-else type="primary" @click="handleFinish">完成</el-button>
      </template>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  cancelBatchPick, confirmBatchPick, createBatchPick, getBatchPick, resumeBatchPick,
} from '@/api/uiAuto'
import { useUserStore } from '@/stores/user'
import { actionText } from './actionText'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  projectId: { type: Number, default: null },
  suiteId: { type: Number, default: null },
  suiteRunId: { type: Number, default: null },
  // 勾选项：{run_id, case_id, action, target, element_id?}
  items: { type: Array, default: () => [] },
  host: { type: String, default: '' },
})

const emit = defineEmits(['update:modelValue', 'done'])

// 存储契约（读取方：ProjectShell 的批量拾取任务条）：{ taskId, name, path }
const STORAGE_PREFIX = 'nav_batchpick:'
const userStore = useUserStore()

const POLL_INTERVAL = 2000
const ACTIVE_STATUS = ['queued', 'running', 'paused']
const TERMINAL_STATUS = ['completed', 'partial', 'failed', 'cancelled']
const ITEM_DONE_STATUS = ['picked', 'failed', 'skipped', 'timeout']

const TASK_STATUS_LABEL = {
  queued: '排队中', running: '执行中', paused: '已暂停',
  completed: '全部完成', partial: '部分完成', failed: '失败', cancelled: '已取消',
}
const TASK_STATUS_TAG_TYPE = {
  queued: 'info', running: 'warning', paused: 'warning',
  completed: 'success', partial: 'warning', failed: 'danger', cancelled: 'info',
}
const ITEM_STATUS = {
  pending: { label: '待拾取', type: 'info' },
  dispatching: { label: '下发中', type: 'info' },
  waiting: { label: '等待点选', type: 'warning' },
  picked: { label: '已拾取', type: 'success' },
  failed: { label: '失败', type: 'danger' },
  skipped: { label: '已跳过', type: 'info' },
  timeout: { label: '超时跳过', type: 'warning' },
}

const visible = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const step = ref(0)            // 0 确认清单 / 1 执行中 / 2 结果确认
const rows = ref([])           // 确认清单行（items 副本 + 可编辑入口地址）
const taskId = ref(null)
const task = ref(null)         // 最新任务快照（getBatchPick 轮询结果）
const summary = ref(null)      // 确认回填摘要 {updated_elements, bound_steps, unbound_steps, skipped}
const starting = ref(false)
const resuming = ref(false)
const cancelling = ref(false)
const confirming = ref(false)
let pollTimer = null
// BR（防孤儿浏览器）：卸载后创建类响应不得再写状态/起轮询，只能按返回 taskId 补发取消
let disposed = false

const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const isActiveTask = computed(() => ACTIVE_STATUS.includes(task.value?.status))

const buildRows = () => props.items.map((item, idx) => ({
  key: `${item.run_id ?? 0}-${item.case_id ?? 0}-${idx}`,
  ...item,
  url: item.url || props.host || '',
}))

// 确认清单按登录态分组（AC6：不同登录态分组提示）；组内保持勾选顺序。
// 存原 row 引用：v-model 改地址必须落到 rows.value，否则校验/提交读到旧值
const confirmGroups = computed(() => {
  const groups = []
  const byKey = new Map()
  rows.value.forEach((row, idx) => {
    const key = row.auth_profile_id ?? 0
    let group = byKey.get(key)
    if (!group) {
      group = { key, label: row.auth_profile_name || '无登录态', rows: [] }
      byKey.set(key, group)
      groups.push(group)
    }
    group.rows.push({ item: row, seq: idx + 1 })
  })
  return groups
})

// 直接以打开态挂载（父组件 v-if）时也要有清单行，不能只依赖 watch 重置
rows.value = buildRows()

const resetState = () => {
  stopPolling()
  step.value = 0
  rows.value = buildRows()
  taskId.value = null
  task.value = null
  summary.value = null
  starting.value = false
  resuming.value = false
  cancelling.value = false
  confirming.value = false
}

// BR-7：写入任务条快照（键名与读取方 ProjectShell/BatchPickBar 一致），会话存储不可用时静默降级
const storageKey = () => {
  const userId = userStore.user?.id
  return userId ? `${STORAGE_PREFIX}${userId}` : ''
}

const writeStoredTask = (task) => {
  const key = storageKey()
  if (!key || !task?.id) return
  const path = props.projectId && props.suiteId && props.suiteRunId
    ? `/ui-auto/projects/${props.projectId}/suites/${props.suiteId}/runs/${props.suiteRunId}`
    : ''
  try {
    sessionStorage.setItem(key, JSON.stringify({
      taskId: task.id,
      name: `批量拾取 ${rows.value.length} 项`,
      path,
    }))
  } catch {
    // 隐私模式/配额受限：不阻断拾取流程
  }
}

// BR-7：同标签页写 sessionStorage 不会触发 storage 事件，改用自定义事件通知任务条重读
const notifyBar = () => {
  window.dispatchEvent(new CustomEvent('nav:batchpick-change'))
}

// ---- 轮询 ----
const applyTask = (data) => {
  if (!data) return
  const prevStatus = task.value?.status || ''
  task.value = data
  if (!TERMINAL_STATUS.includes(data.status)) return
  stopPolling()
  if (data.status === 'completed' || data.status === 'partial') step.value = 2
  if (prevStatus !== data.status) notifyBar()
}

const refreshTask = async () => {
  if (!taskId.value) return
  try {
    const res = await getBatchPick(taskId.value, { silent: true })
    applyTask(res.data)
  } catch {
    // 轮询失败静默，下趟重试
  }
}

const startPolling = () => {
  stopPolling()
  pollTimer = setInterval(refreshTask, POLL_INTERVAL)
}

// 关闭只停轮询并隐藏（不自动取消）；进行中任务保留 taskId，重开可继续看进度
watch(() => props.modelValue, (v) => {
  if (!v) {
    stopPolling()
    return
  }
  if (taskId.value && isActiveTask.value) {
    step.value = 1
    startPolling()
    return
  }
  resetState()
})

// ---- 步骤一：开始拾取 ----
const rowUrl = (row) => String(row.url || '').trim()
const rowTitle = (row) => row.element_name || row.target || `用例 #${row.case_id ?? '-'}`
const rowCaseLabel = (row) => row.case_name || (row.case_id ? `用例 #${row.case_id}` : '')

const itemPayload = (row) => {
  const payload = {
    run_id: row.run_id,
    case_id: row.case_id,
    action: row.action || '',
    target: row.target || '',
    url: rowUrl(row),
  }
  if (row.element_id) payload.element_id = row.element_id
  return payload
}

const handleStart = async () => {
  if (!rows.value.length) {
    ElMessage.warning('请先勾选要拾取的失败步骤')
    return
  }
  const invalid = rows.value.filter((row) => !rowUrl(row))
  if (invalid.length) {
    ElMessage.warning(`有 ${invalid.length} 条步骤未填写入口地址`)
    return
  }
  starting.value = true
  try {
    const res = await createBatchPick(props.suiteRunId, { items: rows.value.map(itemPayload) })
    if (!res.data?.id) {
      ElMessage.error('批量拾取任务创建失败')
      return
    }
    // 卸载/关窗晚于响应：服务端已建任务，按 id 补发取消，不再写存储/推进步骤/起轮询。
    // 终态任务不补取消——cancel 会把已完成改写成已取消，且此时已无等待中的浏览器
    if (disposed || !props.modelValue) {
      if (!TERMINAL_STATUS.includes(res.data.status)) cancelBatchPick(res.data.id).catch(() => {})
      return
    }
    taskId.value = res.data.id
    step.value = 1
    writeStoredTask(res.data)
    applyTask(res.data)
    if (!TERMINAL_STATUS.includes(res.data.status)) {
      startPolling()
      notifyBar()
    }
  } catch {
    // 400/403/409 由拦截器统一提示
  } finally {
    starting.value = false
  }
}

// ---- 步骤二：进度 / 续跑 / 取消 ----
const taskStatusLabel = (status) => TASK_STATUS_LABEL[status] || status || '-'
const taskTagType = (status) => TASK_STATUS_TAG_TYPE[status] || 'info'
const itemStatusLabel = (status) => ITEM_STATUS[status]?.label || status || '待拾取'
const itemTagType = (status) => ITEM_STATUS[status]?.type || 'info'

const itemTitle = (item) => {
  const name = item.element_name || item.target || item.action || `步骤 #${item.record_step_id ?? ''}`
  return item.case_name ? `${item.case_name} · ${name}` : name
}

const normalizeBatch = (group) => {
  const groupItems = group.items || []
  return {
    key: group.key ?? 'all',
    label: group.label || '',
    total: group.total ?? groupItems.length,
    picked: group.picked ?? groupItems.filter((it) => it.status === 'picked').length,
    pending: group.pending ?? groupItems.filter((it) => !ITEM_DONE_STATUS.includes(it.status)).length,
    items: groupItems,
  }
}

// 分批展示：开始后以 task.batches 为准；后端未拆批时退化为单块
const batchGroups = computed(() => {
  const current = task.value
  if (!current) return []
  const items = (current.items || []).map((item, idx) => ({ ...item, key: item.id ?? idx }))
  const batches = current.batches || []
  if (!batches.length) {
    return items.length ? [normalizeBatch({ key: 'all', items })] : []
  }
  return batches.map((batch) => normalizeBatch({
    ...batch,
    items: items.filter((item) => String(item.batch_key ?? 0) === String(batch.key ?? 0)),
  }))
})

const taskItems = computed(() => task.value?.items || [])
const pickedItems = computed(() => taskItems.value.filter((item) => item.status === 'picked'))
const notPickedItems = computed(() => taskItems.value.filter((item) => item.status !== 'picked'))
const pickedCount = computed(() => task.value?.picked ?? pickedItems.value.length)
const totalCount = computed(() => task.value?.total ?? rows.value.length)
const taskFailed = computed(() => ['failed', 'cancelled'].includes(task.value?.status))
const canViewResult = computed(() => taskFailed.value && pickedItems.value.length > 0)

const handleResume = async () => {
  resuming.value = true
  try {
    await resumeBatchPick(taskId.value)
    ElMessage.success('已续跑，剩余项继续等待点选')
    await refreshTask()
    if (isActiveTask.value) startPolling()
  } catch {
    // 拦截器统一提示
  } finally {
    resuming.value = false
  }
}

const handleCancelTask = async () => {
  try {
    await ElMessageBox.confirm(
      '取消后已拾取的结果仍可确认回填，未拾取的步骤将跳过。确定取消任务吗？',
      '取消批量拾取',
      { confirmButtonText: '取消任务', cancelButtonText: '继续拾取', type: 'warning' },
    )
  } catch {
    return
  }
  cancelling.value = true
  try {
    await cancelBatchPick(taskId.value)
    await refreshTask()
    stopPolling()
    // 终态刷新成功时 applyTask 已通知；刷新失败则补一次，任务条无需等下一轮轮询
    if (!TERMINAL_STATUS.includes(task.value?.status)) notifyBar()
    ElMessage.success('已取消批量拾取')
  } catch {
    // 拦截器统一提示
  } finally {
    cancelling.value = false
  }
}

// ---- 步骤三：结果确认 ----
const locatorText = (item) => {
  const picked = item.picked || {}
  return picked.method && picked.value ? `${picked.method}=${picked.value}` : '-'
}
const pageUrlOf = (item) => item.picked?.page_url || item.url || '-'
const summaryCount = (value) => (Array.isArray(value) ? value.length : Number(value) || 0)

const handleConfirm = async () => {
  confirming.value = true
  try {
    const res = await confirmBatchPick(taskId.value)
    summary.value = res.data || {}
    // 摘要同时走 toast：父组件若在 done 里直接关窗，用户仍能看到回填结果
    ElMessage.success(
      `回填完成：更新 ${summaryCount(summary.value.updated_elements)} 个元素，`
      + `回填 ${summaryCount(summary.value.bound_steps)} 个步骤，`
      + `未回绑 ${summaryCount(summary.value.unbound_steps)} 条`,
    )
    emit('done', summary.value)
  } catch {
    // 409/400 由拦截器统一提示
  } finally {
    confirming.value = false
  }
}

const handleFinish = () => {
  stopPolling()
  visible.value = false
}

// ---- 关闭 ----
const confirmAbandon = async () => {
  if (!isActiveTask.value) return true
  try {
    await ElMessageBox.confirm(
      '任务仍在进行，关闭后可在报告页重新进入，是否关闭？',
      '关闭批量拾取',
      { confirmButtonText: '关闭', cancelButtonText: '继续等待', type: 'warning' },
    )
    return true
  } catch {
    return false
  }
}

const handleClose = async () => {
  if (!(await confirmAbandon())) return
  stopPolling()
  visible.value = false
}

// X / ESC 走 EP before-close：确认通过才真正收起
const handleBeforeClose = async (done) => {
  if (!(await confirmAbandon())) return
  stopPolling()
  done()
}

onBeforeUnmount(() => {
  disposed = true
  stopPolling()
})
</script>

<style scoped>
.pick-steps {
  margin-bottom: 18px;
}

.confirm-alert {
  margin-bottom: 10px;
}

.url-hint {
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--ui-muted);
  line-height: 1.5;
}

.pick-rows {
  max-height: 360px;
  overflow-y: auto;
}

.auth-group {
  margin-bottom: 10px;
}

.auth-group-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 4px 0 6px;
  font-size: 12px;
  color: var(--ui-muted);
}

.auth-group-name {
  font-weight: 600;
}

.auth-group-count {
  color: var(--ui-muted);
}

.pick-row {
  padding: 8px 10px;
  margin-bottom: 8px;
  border: 1px solid var(--ui-line);
  border-radius: 6px;
  background: var(--ui-surface);
}

.row-main {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 6px;
  min-width: 0;
}

.row-seq {
  flex-shrink: 0;
  width: 20px;
  text-align: right;
  font-size: 12px;
  color: var(--ui-muted);
}

.row-action {
  flex-shrink: 0;
}

.row-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--ui-text);
}

.row-case {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--ui-muted);
}

.row-error {
  margin-top: 4px;
  font-size: 12px;
  color: var(--ui-danger);
}

.pick-row.is-invalid {
  border-color: var(--ui-danger);
}

.pick-row.is-invalid :deep(.el-input__wrapper) {
  box-shadow: 0 0 0 1px var(--ui-danger) inset;
}

.run-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
  font-size: 13px;
  color: var(--ui-muted);
}

.run-error {
  font-size: 12px;
  color: var(--ui-danger);
}

.paused-alert,
.failed-alert {
  margin-bottom: 12px;
}

.paused-body {
  display: flex;
  align-items: center;
  gap: 12px;
}

.batch-list {
  max-height: 340px;
  overflow-y: auto;
}

.batch-block {
  margin-bottom: 12px;
  padding: 8px 10px;
  border: 1px solid var(--ui-line);
  border-radius: 6px;
  background: var(--ui-surface);
}

.batch-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 6px;
}

.batch-label {
  font-size: 13px;
  font-weight: 600;
  color: var(--ui-text);
}

.batch-count {
  font-size: 12px;
  color: var(--ui-muted);
}

.pick-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 0;
  font-size: 13px;
}

.item-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ui-muted);
}

.item-error {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--ui-danger);
}

.section-title {
  margin: 4px 0 8px;
  font-size: 13px;
  font-weight: 600;
  color: var(--ui-text);
}

.locator-text {
  font-size: 12px;
  color: var(--ui-muted);
  word-break: break-all;
}

.page-url {
  font-size: 12px;
  color: var(--ui-muted);
  word-break: break-all;
}

.unbound-alert {
  margin-top: 12px;
}

.mono {
  font-family: Consolas, Monaco, monospace;
}

/* ── 深色覆盖（html.dark）：只覆盖硬编码面/字/边，走 glass token ── */
html.dark .url-hint,
html.dark .row-seq,
html.dark .row-case,
html.dark .batch-count,
html.dark .page-url {
  color: var(--meta);
}

html.dark .row-name,
html.dark .batch-label,
html.dark .section-title {
  color: var(--fg);
}

html.dark .run-head,
html.dark .item-name,
html.dark .locator-text {
  color: var(--fg-2);
}

html.dark .pick-row,
html.dark .batch-block {
  background: var(--surface);
  border-color: var(--border);
}

html.dark .auth-group-head,
html.dark .auth-group-count {
  color: var(--meta);
}

html.dark .pick-row.is-invalid {
  border-color: var(--danger);
}

html.dark .row-error,
html.dark .item-error,
html.dark .run-error {
  color: var(--danger);
}
</style>
