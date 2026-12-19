<template>
  <div class="global-overview" :data-state="viewState">
    <!-- US-NAV-02 B2：跨项目汇总大屏（accessible 权威 + overview 指标按 id 合并） -->
    <header class="dash-head">
      <div class="head-text">
        <h1 class="dash-title">汇总</h1>
        <span class="dash-sub">近 7 个自然日 · 跨项目汇总</span>
      </div>
      <div class="head-actions">
        <el-select v-model="sortMode" class="dash-sort" aria-label="项目排序">
          <el-option value="recent" label="最近执行" />
          <el-option value="updated" label="最近更新" />
          <el-option value="name-asc" label="名称升序" />
          <el-option value="name-desc" label="名称降序" />
        </el-select>
        <el-input
          v-model="keyword"
          class="dash-search"
          placeholder="搜索项目名称"
          clearable
          @input="onKeywordInput"
        >
          <template #prefix>
            <el-icon><Search /></el-icon>
          </template>
        </el-input>
        <el-button v-if="canCreateProject" type="primary" class="create-btn" @click="openCreate">
          <el-icon><Plus /></el-icon>
          新建项目
        </el-button>
      </div>
    </header>

    <div v-if="partial && !loadError" class="degrade-bar" role="status">
      <el-icon class="degrade-icon"><WarningFilled /></el-icon>
      <span class="degrade-text">{{ degradeText }}</span>
      <el-button size="small" text class="degrade-retry" @click="reload">重试</el-button>
    </div>

    <section v-if="!loading && !loadError" class="kpi-bar" aria-label="跨项目关键指标">
      <ModuleArt kind="test-reports" />
      <div class="kpi-item" data-kpi="projects">
        <span class="kpi-label">项目总数</span>
        <span class="kpi-value">{{ projectCountText }}</span>
      </div>
      <div class="kpi-item" data-kpi="rate">
        <span class="kpi-label">整体通过率</span>
        <span class="kpi-value">{{ rateText }}</span>
      </div>
      <div class="kpi-item" data-kpi="failing">
        <span class="kpi-label">失败项目数</span>
        <span class="kpi-value">{{ failingText }}</span>
      </div>
      <div class="kpi-item" data-kpi="today">
        <span class="kpi-label">
          今日执行数
          <el-tooltip content="今日执行数按活动口径统计，含排队中与执行中的运行" placement="top">
            <el-icon class="kpi-help" tabindex="0"><QuestionFilled /></el-icon>
          </el-tooltip>
        </span>
        <span class="kpi-value">{{ todayText }}</span>
      </div>
      <div class="kpi-meta">
        <el-tooltip :content="scopeTooltip" placement="top">
          <span class="kpi-scope" tabindex="0">统计口径</span>
        </el-tooltip>
        <span v-if="asOfText" class="kpi-asof">数据截至 {{ asOfText }}</span>
      </div>
    </section>

    <div v-if="loading" class="dash-skeleton" aria-busy="true">
      <div class="skeleton-bar" />
      <div class="skeleton-bar" />
      <div class="skeleton-bar is-short" />
    </div>

    <div v-else-if="loadError" class="dash-error">
      <el-icon :size="26" class="error-icon"><WarningFilled /></el-icon>
      <p class="error-text">{{ errorText }}</p>
      <el-button type="primary" plain class="error-retry" @click="reload">重试</el-button>
    </div>

    <div v-else-if="viewState === 'empty-projects'" class="state-empty-projects">
      <el-empty description="你还没有可访问的项目">
        <el-button v-if="canCreateProject" type="primary" class="empty-create" @click="openCreate">
          <el-icon><Plus /></el-icon>
          新建项目
        </el-button>
      </el-empty>
    </div>

    <div v-else-if="viewState === 'empty-search'" class="state-empty-search">
      <el-empty description="未找到匹配的项目" />
    </div>

    <template v-else>
      <div v-if="viewState === 'empty-runs'" class="grid-hint">
        近 7 天暂无终态运行结果，卡片显示为灰环
      </div>
      <div
        ref="gridRef"
        class="project-grid"
        :class="{ 'is-windowed': windowed }"
        :style="{ '--project-columns': columns }"
        tabindex="0"
        aria-label="项目列表，使用 Tab 浏览项目操作"
        @keydown="handleGridKeydown"
      >
        <template v-if="windowed">
          <div class="window-spacer" :style="{ height: `${topSpacer}px` }" aria-hidden="true" />
          <div v-for="row in visibleRows" :key="row.key" class="project-row">
            <ProjectCard
              v-for="card in row.cards"
              :key="card.id"
              :project="card"
              :downloading="downloadingIds.includes(card.id)"
              :metrics-pending="awaitingMetrics"
              @open="openProject(card)"
              @edit="openEdit(card)"
              @delete="handleDelete(card)"
              @download="downloadClientFor(card.id)"
            />
          </div>
          <div class="window-spacer" :style="{ height: `${bottomSpacer}px` }" aria-hidden="true" />
        </template>
        <ProjectCard
          v-else
          v-for="card in cards"
          :key="card.id"
          :project="card"
          :downloading="downloadingIds.includes(card.id)"
          :metrics-pending="awaitingMetrics"
          @open="openProject(card)"
          @edit="openEdit(card)"
          @delete="handleDelete(card)"
          @download="downloadClientFor(card.id)"
        />
      </div>
    </template>

    <ProjectFormDialog ref="formDialogRef" :can-manage-access-config="canManageAccessConfig" @saved="handleSaved" />
  </div>
</template>

<script setup>
import ModuleArt from '@/components/ModuleArt.vue'
import { computed, nextTick, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, QuestionFilled, Search, WarningFilled } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

import { deleteProject } from '@/api/project'
import { downloadClient } from '@/api/uiAuto'
import ProjectCard from '@/components/project/ProjectCard.vue'
import ProjectFormDialog from '@/components/project/ProjectFormDialog.vue'
import { useGlobalOverviewData } from '@/composables/useGlobalOverviewData'
import { useWindowedProjectRows } from '@/composables/useWindowedProjectRows'
import { useUserStore } from '@/stores/user'
import { mergeProjects, overallPassRate, sortProjects } from '@/utils/dashboardMerge'
import { pushRecent } from '@/utils/navRecent'

const router = useRouter()
const userStore = useUserStore()
const canCreateProject = computed(() => Boolean(userStore.user?.id))
const canManageAccessConfig = computed(() => userStore.user?.role === 'supervisor')
const paintFrame = () => new Promise((resolve) => {
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(resolve)
  else setTimeout(resolve, 0)
})
const markOverviewReady = async (name, { generation, partial: isPartial = false } = {}) => {
  if (name === 'global-overview:full-available' && isPartial) return
  await nextTick()
  await paintFrame()
  await paintFrame()
  if (life.isStale(generation)) return
  const grid = gridRef.value
  const scroll = grid?.closest('.shell-main')
  const card = grid?.querySelector('.project-card')
  if (!grid || !scroll || !card) return
  const rect = card.getBoundingClientRect()
  const scrollRect = scroll.getBoundingClientRect()
  const hasLayout = rect.width > 0 && rect.height > 0
  const visible = !hasLayout || (
    rect.bottom > scrollRect.top && rect.top < scrollRect.bottom
    && rect.right > scrollRect.left && rect.left < scrollRect.right
  )
  const interactive = card.tabIndex >= 0 && card.getAttribute('aria-disabled') !== 'true'
  if (!visible || !interactive) return
  if (name === 'global-overview:full-available' && (
    partial.value || loadError.value || snapshot.value?.generation !== generation
  )) return
  if (typeof performance?.mark === 'function') performance.mark(name)
}
const {
  keyword, projects, metrics, kpi, asOf, partial, kpiPartial, loading, awaitingMetrics,
  loadError, accessibleLoaded, snapshot, degradeText, errorText, load, reload, onKeywordInput, life,
} = useGlobalOverviewData({
  onAccessible: (context) => markOverviewReady('global-overview:first-interactive', context),
  onComplete: (context) => markOverviewReady('global-overview:full-available', context),
})

const formDialogRef = ref(null)
const downloadingIds = ref([])
const sortMode = ref('recent')

const cards = computed(() => sortProjects(
  mergeProjects(projects.value, metrics.value), sortMode.value,
))
const gridRef = ref(null)
const {
  windowed, columns, visibleRows, topSpacer, bottomSpacer, handleGridKeydown,
} = useWindowedProjectRows({ cards, gridRef, life })

// 项目总数回退仅限「无 keyword 且权威列表已成功返回」：有 keyword 时命中数≠全量（KPI 恒全量），空项目集应显示 0
const projectCountText = computed(() => {
  if (kpi.value && Number.isFinite(kpi.value.projectCount)) return String(kpi.value.projectCount)
  if (!keyword.value.trim() && accessibleLoaded.value) return String(projects.value.length)
  return '—'
})
const overallRate = computed(() => overallPassRate(kpi.value))
// tooltip 与 KPI 同口径：有 keyword 且无 kpi 时不把命中数当全量
const scopeTooltip = computed(() => (
  projectCountText.value === '—'
    ? '仅展示你可访问的项目（当前统计范围暂不可知）'
    : `基于你可访问的 ${projectCountText.value} 个项目`
))
// partial 时后端只保证 project_count 可读，其余 KPI 未知：显示 — 而不是 0 / 暂无运行
const kpiKnown = computed(() => Boolean(kpi.value) && !kpiPartial.value)
const rateText = computed(() => {
  if (!kpiKnown.value) return '—'
  return overallRate.value === null ? '暂无运行' : `${overallRate.value}%`
})
const failingText = computed(() => (kpiKnown.value ? kpi.value.failingProjects : '—'))
const todayText = computed(() => (kpiKnown.value ? kpi.value.todayActivityCount : '—'))
const asOfText = computed(() => (
  asOf.value && dayjs(asOf.value).isValid() ? dayjs(asOf.value).format('YYYY-MM-DD HH:mm') : ''
))

const viewState = computed(() => {
  if (loading.value) return 'loading'
  if (loadError.value) return 'error'
  if (!projects.value.length) return keyword.value.trim() ? 'empty-search' : 'empty-projects'
  if (partial.value) return 'partial'
  if (!awaitingMetrics.value && cards.value.every((card) => card.totalCount === 0)) return 'empty-runs'
  return 'ready'
})

const openCreate = () => {
  if (canCreateProject.value) formDialogRef.value?.openCreate()
}

const openProject = (project) => {
  const id = Number(project?.id)
  if (!Number.isFinite(id) || id <= 0) return
  pushRecent(userStore.user?.id, { id, name: project?.name || '' })
  router.push(`/ui-auto/projects/${id}/overview`)
}

const openEdit = (card) => {
  const id = Number(card?.id)
  if (!Number.isFinite(id) || id <= 0) return
  // B3：项目管理动作唯一入口在项目信息页（B2 过渡对话框撤下）
  pushRecent(userStore.user?.id, { id, name: card?.name || '' })
  router.push(`/ui-auto/projects/${id}/settings`)
}

// 删除沿用列表页二次确认语义：成功后重新拉取（指标与基础卡一起刷新）
const handleDelete = (card) => {
  ElMessageBox.confirm(
    `确定要删除项目「${card.name}」吗？此操作将同时删除该项目下的所有用例、元素和报告，且不可恢复！`,
    '警告',
    { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' }
  )
    .then(async () => {
      try {
        await deleteProject(card.id)
        ElMessage.success('删除成功')
        load()
      } catch (error) {
        if (!error?.__handled) ElMessage.error(error.message || '删除失败')
      }
    })
    .catch(() => {})
}

// 下载客户端：blob 直落本地；拦截器只透出 Blob，响应头文件名不可达，按后端同口径回退
const downloadClientFor = async (projectId) => {
  if (downloadingIds.value.includes(projectId)) return
  downloadingIds.value.push(projectId)
  try {
    const blob = await downloadClient(projectId)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `client_${projectId}.zip`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(link.href)
    ElMessage.success('客户端下载成功')
  } catch (error) {
    // 错误提示由全局拦截器统一处理
  } finally {
    downloadingIds.value = downloadingIds.value.filter((id) => id !== projectId)
  }
}

const handleSaved = (payload) => {
  const id = Number(payload?.id)
  if (payload?.mode === 'create' && Number.isFinite(id) && id > 0) {
    // 新建成功直达新项目概览（同时写入最近访问）
    openProject({ id, name: payload.name })
    return
  }
  load()
}

const onVisibilityChange = () => {
  if (!document.hidden) load({ silent: true })
}

onMounted(() => {
  load()
  document.addEventListener('visibilitychange', onVisibilityChange)
})
life.onDispose(() => document.removeEventListener('visibilitychange', onVisibilityChange))
</script>

<style scoped>
.global-overview {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 4px 2px 24px;
}

.dash-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-wrap: wrap;
}

.head-text {
  display: flex;
  align-items: baseline;
  gap: 10px;
}

.dash-title {
  margin: 0;
  font-family: var(--font-display, inherit);
  font-size: 22px;
  font-weight: 600;
  color: var(--fg);
}

.dash-sub {
  font-size: 12px;
  color: var(--muted);
}

.head-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}

.dash-sort {
  width: 128px;
  flex: none;
}

.dash-search {
  width: 240px;
}

.degrade-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--radius-md);
  border: 1px solid color-mix(in srgb, var(--warn) 40%, transparent);
  background: color-mix(in srgb, var(--warn) 12%, transparent);
  color: var(--fg-2);
  font-size: 13px;
}

.degrade-icon {
  color: var(--warn);
}

.degrade-text {
  flex: 1;
}

.degrade-retry {
  color: var(--accent);
}

.kpi-bar {
  display: flex;
  align-items: center;
  gap: 26px;
  flex-wrap: wrap;
  padding: 14px 20px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: linear-gradient(152deg, var(--glass-bg) 0%, var(--glass-bg-2) 100%);
}

.kpi-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.kpi-label {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  color: var(--muted);
}

.kpi-help {
  color: var(--muted);
  cursor: help;
}

.kpi-value {
  font-family: var(--font-display, inherit);
  font-size: 22px;
  font-weight: 600;
  color: var(--fg);
}

.kpi-meta {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 12px;
  color: var(--muted);
}

.kpi-scope {
  cursor: help;
  border-bottom: 1px dashed var(--border);
}

.dash-skeleton {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.skeleton-bar {
  height: 96px;
  border-radius: var(--radius-lg);
  background: linear-gradient(90deg, var(--glass-bg-2), var(--glass-bg), var(--glass-bg-2));
  background-size: 200% 100%;
  animation: skeleton-shimmer 1.4s ease-in-out infinite;
}

.skeleton-bar.is-short {
  height: 56px;
  width: 60%;
}

@keyframes skeleton-shimmer {
  0% { background-position: 130% 0; }
  100% { background-position: -30% 0; }
}

.dash-error {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 56px 0;
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: var(--glass-bg-2);
}

.error-icon {
  color: var(--warn);
}

.error-text {
  margin: 0;
  font-size: 14px;
  color: var(--fg-2);
}

.state-empty-projects,
.state-empty-search {
  padding: 24px 0;
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: var(--glass-bg-2);
}

.grid-hint {
  padding: 10px 14px;
  border-radius: var(--radius-md);
  background: var(--surface);
  color: var(--muted);
  font-size: 12px;
}

.project-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 16px;
  border-radius: var(--radius-md);
}

.project-grid:focus-visible {
  outline: none;
  box-shadow: var(--focus-ring);
}

.project-grid.is-windowed {
  display: block;
}

.project-row {
  display: grid;
  grid-template-columns: repeat(var(--project-columns), minmax(0, 1fr));
  gap: 16px;
  height: 236px;
  margin-bottom: 16px;
}

.project-grid.is-windowed :deep(.project-card) {
  box-sizing: border-box;
  height: 236px;
  min-height: 0;
}

.window-spacer {
  pointer-events: none;
}
.global-overview .kpi-bar {
  position:relative; isolation:isolate; overflow:hidden; padding:22px 26% 22px 26px;
  background:var(--module-wash); border:none; border-radius:18px;
  gap:18px clamp(24px,4vw,80px);
}
.kpi-bar .module-art { position:absolute; right:-1%; top:-4%; height:108%; width:33%; z-index:-1; }
.global-overview .kpi-meta { flex-basis:100%; flex-direction:row; margin-left:0; justify-content:flex-start; gap:14px; }
.global-overview .kpi-label { font-size:14px; color:var(--ui-muted); }
.global-overview .kpi-value { font-size:30px; font-weight:650; letter-spacing:-.03em; }
.global-overview [data-kpi=rate] .kpi-value { color:var(--ui-primary); }
@media(max-width:900px) {
  .global-overview .kpi-bar { padding:16px; display:grid; grid-template-columns:repeat(2,1fr); }
  .kpi-bar .module-art { display:none; }
  .global-overview .kpi-meta { grid-column:1/-1; flex-wrap:wrap; }
}
</style>
