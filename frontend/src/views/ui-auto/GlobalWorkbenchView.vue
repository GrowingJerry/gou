<template>
  <div class="workbench-page">
    <section class="workbench-card">
      <header class="card-head">
        <span class="card-title">我的最近执行</span>
        <span class="card-sub">最近 20 条</span>
      </header>

      <div v-if="loading" class="workbench-skeleton" aria-busy="true">
        <el-skeleton :rows="6" animated />
      </div>

      <div v-else-if="failed" class="workbench-error">
        <span class="error-text">最近执行记录加载失败，请重试</span>
        <el-button size="small" @click="loadRecent">重试</el-button>
      </div>

      <div v-else-if="!rows.length" class="workbench-empty">
        <p class="empty-title">还没有执行记录</p>
        <el-button type="primary" plain size="small" class="empty-action" @click="goOverview">去汇总</el-button>
      </div>

      <div v-else class="run-list">
        <button
          v-for="(row, index) in rows"
          :key="`${row.type}-${index}`"
          type="button"
          class="run-row"
          :data-type="row.type"
          @click="openRow(row)"
        >
          <span class="row-type" :title="typeLabel(row.type)">
            <el-icon><component :is="typeIcon(row.type)" /></el-icon>
          </span>
          <span class="row-title">{{ row.title }}</span>
          <span class="row-tags">
            <el-tag v-if="row.batch" size="small" type="warning" class="batch-tag">批量</el-tag>
            <el-tag size="small" :type="statusTagType(row.status)">{{ statusLabel(row.status, row.type) }}</el-tag>
          </span>
          <span class="row-time">{{ formatTime(row.occurred_at) }}</span>
          <span class="row-project">{{ row.project?.name || '-' }}</span>
        </button>
      </div>

      <footer class="workbench-foot">
        <span class="foot-note">仅显示你可访问项目的记录</span>
        <el-tooltip v-if="noteHint" :content="noteHint" placement="top">
          <el-icon class="foot-hint" tabindex="0" aria-label="记录口径说明"><QuestionFilled /></el-icon>
        </el-tooltip>
      </footer>
    </section>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import dayjs from 'dayjs'
import { Collection, Document, QuestionFilled, Tickets } from '@element-plus/icons-vue'

import { getMyRecentRuns } from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { RETURN_TARGET } from '@/router/nav'

const router = useRouter()
const life = usePageLifecycle()

const rows = ref([])
const noteHint = ref('')
const loading = ref(false)
const failed = ref(false)

const TYPE_META = {
  plan: { label: '测试计划', icon: Tickets },
  suite: { label: '测试集', icon: Collection },
  case: { label: '用例执行', icon: Document },
}
const typeMeta = (type) => TYPE_META[type] || { label: type || '执行', icon: Document }
const typeLabel = (type) => typeMeta(type).label
const typeIcon = (type) => typeMeta(type).icon

// 状态文案沿用既有页面口径；后端新增值原样透出，不猜译
const STATUS_LABEL = {
  queued: '排队中', running: '执行中', paused: '已暂停', success: '通过', failed: '失败',
  timeout: '超时', blocked: '前置失败', partial: '部分通过', passed: '已通过',
  conditional: '有条件通过', aborted: '已终止',
}
// plan/suite/case 状态集不同，同一 status 在类型间含义不同，按类型覆盖文案
const TYPE_STATUS_LABEL = {
  plan: { failed: '未通过' },
  suite: { success: '全部通过', failed: '全部失败' },
}
const STATUS_TAG_TYPE = {
  queued: 'info', running: 'warning', paused: 'warning', success: 'success', failed: 'danger',
  timeout: 'danger', blocked: 'warning', partial: 'warning', passed: 'success',
  conditional: 'warning', aborted: 'info',
}
const statusLabel = (status, type) => (
  (TYPE_STATUS_LABEL[type] || {})[status] || STATUS_LABEL[status] || status || '-'
)
const statusTagType = (status) => STATUS_TAG_TYPE[status] || 'info'

const formatTime = (value) => (value ? dayjs(value).format('MM-DD HH:mm') : '-')

const loadRecent = async () => {
  const gen = life.begin()
  const { signal } = life.newController()
  loading.value = true
  failed.value = false
  try {
    const res = await getMyRecentRuns({ signal })
    if (life.isStale(gen)) return
    rows.value = res?.data?.results || []
    noteHint.value = res?.data?.note_hint || ''
  } catch {
    if (life.isStale(gen)) return
    rows.value = []
    failed.value = true
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

// 行目标一律用后端生成的 url，前端不拼项目内路径
const openRow = (row) => {
  if (!row?.url) return
  router.push(row.url)
}

const goOverview = () => {
  router.push(RETURN_TARGET)
}

loadRecent()
</script>

<style scoped>
.workbench-page {
  width: 100%;
}

.workbench-card {
  padding: 16px 20px 10px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: linear-gradient(152deg, var(--glass-bg) 0%, var(--glass-bg-2) 100%);
  backdrop-filter: blur(var(--glass-blur)) saturate(170%);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(170%);
  box-shadow: 0 18px 44px -28px rgba(23, 74, 178, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.9);
}

.card-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--glass-border);
}

.card-title {
  font-family: var(--font-display, inherit);
  font-size: 16px;
  font-weight: 600;
  color: var(--fg);
}

.card-sub {
  font-size: 12px;
  color: var(--muted);
}

.workbench-skeleton {
  padding: 16px 4px;
}

.workbench-error,
.workbench-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 40px 12px;
}

.error-text,
.empty-title {
  margin: 0;
  font-size: 14px;
  color: var(--ink-navy-3);
}

.run-list {
  display: flex;
  flex-direction: column;
}

.run-row {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr) auto 96px 132px;
  align-items: center;
  gap: 12px;
  width: 100%;
  padding: 11px 8px;
  border: none;
  border-bottom: 1px solid rgba(120, 165, 255, 0.16);
  border-radius: 10px;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s;
}

.run-row:hover {
  background: var(--ui-tint);
}

.run-row:focus-visible {
  outline: none;
  box-shadow: var(--focus-ring);
}

.row-type {
  display: inline-flex;
  color: var(--accent);
}

.row-title {
  font-size: 14px;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row-tags {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.row-time {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--muted);
}

.row-project {
  font-size: 12px;
  color: var(--ink-navy-3);
  text-align: right;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.workbench-foot {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 2px 4px;
  font-size: 12px;
  color: var(--muted);
}

.foot-hint {
  color: var(--ink-navy-3);
  cursor: help;
}

html.dark .workbench-card {
  box-shadow: 0 18px 44px -28px rgba(0, 0, 0, 0.6), inset 0 1px 0 rgba(255, 255, 255, 0.08);
}

html.dark .card-title {
  color: var(--fg);
}

html.dark .run-row:hover {
  background: var(--glass-bg);
}

html.dark .row-project,
html.dark .foot-hint,
html.dark .error-text,
html.dark .empty-title {
  color: var(--fg-2);
}

@media (max-width: 900px) {
  .run-row {
    grid-template-columns: 28px minmax(0, 1fr) auto 96px;
  }

  .row-project {
    display: none;
  }
}
</style>
