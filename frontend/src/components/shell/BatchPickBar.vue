<template>
  <!-- US-NAV-01 BR-7：批量拾取任务条（刷新/换页后按 sessionStorage 自恢复） -->
  <div v-if="visible" class="batch-pick-bar" :class="{ 'is-terminal': isTerminal }" role="status">
    <span class="bar-dot" :class="{ 'is-spinning': isActive }" />
    <span class="bar-title" :title="displayName">{{ displayName }}</span>
    <span class="bar-progress">{{ progressText }}</span>
    <div class="bar-actions">
      <el-button v-if="viewPath" text size="small" @click="goTask">查看</el-button>
      <el-button v-if="isActive" text size="small" :loading="cancelling" @click="cancelTask">取消</el-button>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'

import { cancelBatchPick, getBatchPick } from '@/api/uiAuto'
import { useUserStore } from '@/stores/user'

// 存储契约（写入方：发起批量拾取的页面）：{ taskId, name, path }
// path 为「查看」的回跳地址（套件运行详情页）；缺 path 时不给「查看」入口，避免猜错路由。
const STORAGE_PREFIX = 'nav_batchpick:'
const POLL_INTERVAL = 2000
const FADE_DELAY = 3000
const ACTIVE_STATUS = ['queued', 'running', 'paused']
const TERMINAL_STATUS = ['completed', 'partial', 'failed', 'cancelled']

const router = useRouter()
const userStore = useUserStore()

const snapshot = ref(null)
const task = ref(null)
const visible = ref(false)
const cancelling = ref(false)

let pollTimer = null
let fadeTimer = null
let missingNotified = false
let disposed = false

const userId = computed(() => userStore.user?.id ?? null)
const status = computed(() => task.value?.status || '')
const isActive = computed(() => ACTIVE_STATUS.includes(status.value))
const isTerminal = computed(() => TERMINAL_STATUS.includes(status.value))

const storageKey = () => (userId.value ? `${STORAGE_PREFIX}${userId.value}` : '')

const readStored = () => {
  const key = storageKey()
  if (!key) return null
  try {
    const raw = JSON.parse(sessionStorage.getItem(key) || 'null')
    if (!raw || typeof raw !== 'object') return null
    const taskId = Number(raw.taskId ?? raw.task_id)
    if (!Number.isFinite(taskId) || taskId <= 0) return null
    return { ...raw, taskId }
  } catch {
    return null
  }
}

const clearStored = () => {
  if (disposed) return
  const key = storageKey()
  if (!key) return
  try {
    sessionStorage.removeItem(key)
  } catch {
    // 静默降级
  }
}

// BR-7：只清属于期望任务的键，避免旧任务的淡出/迟到响应误删新任务快照
const clearOwnStored = (expectedTaskId) => {
  if (!expectedTaskId) return
  const stored = readStored()
  if (!stored || stored.taskId !== expectedTaskId) return
  clearStored()
}

// 响应身份校验：任务详情与取消响应都带 id（兼容 task_id）
const pickTaskId = (data) => {
  const id = Number(data?.id ?? data?.task_id)
  return Number.isFinite(id) && id > 0 ? id : null
}

// 唯一真源：当前快照的 taskId，且组件仍挂载
const isCurrentTask = (taskId) => !disposed && taskId != null && snapshot.value?.taskId === taskId

const displayName = computed(() => snapshot.value?.name || (task.value ? `批量拾取 #${task.value.id}` : '批量拾取'))

const progressText = computed(() => {
  const current = task.value
  if (!current) return '任务恢复中…'
  const total = Number(current.total) || 0
  const picked = Number(current.picked) || 0
  const failed = Number(current.failed) || 0
  if (TERMINAL_STATUS.includes(current.status)) {
    const tail = failed ? `，失败 ${failed} 项` : ''
    return `已拾取 ${picked} / 共 ${total} 项${tail}`
  }
  return `已拾取 ${picked} / 共 ${total} 项`
})

const viewPath = computed(() => {
  const stored = snapshot.value?.path
  if (typeof stored === 'string' && stored.startsWith('/') && !stored.startsWith('//')) return stored
  const projectId = Number(snapshot.value?.projectId ?? task.value?.project_id)
  const suiteId = Number(snapshot.value?.suiteId)
  const suiteRunId = Number(snapshot.value?.suiteRunId ?? task.value?.suite_run_id)
  if (!projectId || !suiteId || !suiteRunId) return null
  return `/ui-auto/projects/${projectId}/suites/${suiteId}/runs/${suiteRunId}`
})

const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const stopFade = () => {
  if (fadeTimer) {
    clearTimeout(fadeTimer)
    fadeTimer = null
  }
}

const hideAndForget = () => {
  stopPolling()
  stopFade()
  clearOwnStored(snapshot.value?.taskId)
  visible.value = false
  task.value = null
  snapshot.value = null
}

const scheduleFade = () => {
  if (disposed) return
  stopFade()
  fadeTimer = setTimeout(() => {
    fadeTimer = null
    hideAndForget()
  }, FADE_DELAY)
}

const applyTask = (data) => {
  if (disposed || !data) return
  task.value = data
  if (!TERMINAL_STATUS.includes(data.status)) return
  stopPolling()
  scheduleFade()
}

const handleMissing = (taskId) => {
  // 迟到的旧任务 404：按 taskId 比对清理，任务条已切到新任务时不得清掉新键
  if (!isCurrentTask(taskId)) return
  stopPolling()
  clearOwnStored(taskId)
  visible.value = false
  task.value = null
  snapshot.value = null
  if (!missingNotified) {
    missingNotified = true
    ElMessage.info('批量拾取任务已结束')
  }
}

const refresh = async () => {
  const taskId = snapshot.value?.taskId
  if (disposed || !taskId) return
  try {
    const res = await getBatchPick(taskId, { silent: true })
    // 期间已切到新任务或响应不是本任务：旧任务的迟到响应不得覆盖任务条
    if (!isCurrentTask(taskId) || pickTaskId(res?.data) !== taskId) return
    applyTask(res?.data)
  } catch (err) {
    if (!isCurrentTask(taskId)) return
    if (err?.response?.status === 404) {
      handleMissing(taskId)
      return
    }
    // 网络/服务异常：保持任务条，下趟重试
  }
}

const startPolling = () => {
  stopPolling()
  refresh()
  pollTimer = setInterval(refresh, POLL_INTERVAL)
}

const restore = () => {
  stopPolling()
  stopFade()
  missingNotified = false
  const stored = readStored()
  if (!stored) {
    visible.value = false
    task.value = null
    snapshot.value = null
    return
  }
  snapshot.value = stored
  task.value = null
  visible.value = true
  startPolling()
}

// BR-7：同标签页由 nav:batchpick-change 通知（写入方自己收不到 storage 事件），
// 同源其它文档写入走 storage 事件
const handleExternalChange = () => {
  if (userId.value) restore()
}

const handleStorageEvent = (event) => {
  const key = storageKey()
  if (!key) return
  if (event?.key && event.key !== key) return
  restore()
}

const cancelTask = async () => {
  const taskId = snapshot.value?.taskId
  if (!taskId || cancelling.value) return
  cancelling.value = true
  try {
    const res = await cancelBatchPick(taskId)
    // 迟到的取消响应只对当前任务生效，不得覆盖已切走的新任务
    if (!isCurrentTask(taskId) || pickTaskId(res?.data) !== taskId) return
    applyTask(res?.data)
  } catch {
    // 取消失败：任务条保留，轮询继续反映真实状态
  } finally {
    cancelling.value = false
  }
}

const goTask = () => {
  if (!viewPath.value) return
  router.push(viewPath.value)
}

// 离开只停轮询，不取消任务（任务在后端继续跑，回来还能接上）
onMounted(() => {
  window.addEventListener('nav:batchpick-change', handleExternalChange)
  window.addEventListener('storage', handleStorageEvent)
  if (userId.value) restore()
})

watch(userId, (uid) => {
  if (!uid) {
    stopPolling()
    stopFade()
    visible.value = false
    task.value = null
    snapshot.value = null
    return
  }
  restore()
})

onBeforeUnmount(() => {
  disposed = true
  window.removeEventListener('nav:batchpick-change', handleExternalChange)
  window.removeEventListener('storage', handleStorageEvent)
  stopPolling()
  stopFade()
})
</script>

<style scoped>
.batch-pick-bar {
  position: fixed;
  right: 24px;
  bottom: 20px;
  z-index: 2000;
  display: flex;
  align-items: center;
  gap: 10px;
  max-width: min(560px, calc(100vw - 48px));
  padding: 10px 14px;
  border-radius: 14px;
  border: 1px solid var(--glass-border);
  background: var(--ui-chrome-bg);
  backdrop-filter: var(--ui-chrome-filter);
  -webkit-backdrop-filter: var(--ui-chrome-filter);
  box-shadow: var(--ui-overlay-shadow);
  font-size: 13px;
  color: var(--ink-navy-2);
}

.bar-dot {
  width: 8px;
  height: 8px;
  flex: none;
  border-radius: 50%;
  background: var(--success);
}

.bar-dot.is-spinning {
  background: var(--ui-primary);
  box-shadow: 0 0 0 3px var(--ui-tint);
}

.bar-title {
  max-width: 200px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 600;
}

.bar-progress {
  color: var(--ink-navy-3);
  white-space: nowrap;
}

.bar-actions {
  display: flex;
  align-items: center;
  gap: 2px;
}

.batch-pick-bar.is-terminal {
  border-color: var(--ui-success);
}

html.dark .batch-pick-bar {
  color: var(--fg);
}

html.dark .bar-progress {
  color: var(--fg-2);
}
</style>
