<template>
  <div class="overview-page">
    <!-- ① 健康快照：接口失败只灰化本卡片，不影响引导与快捷操作 -->
    <el-card class="snapshot-card" :class="{ 'is-failed': failed }" shadow="never">
      <template #header>
        <div class="card-head">
          <span class="card-title">健康快照</span>
          <span class="card-sub">近 7 个自然日</span>
          <el-tooltip v-if="asOfText" :content="asOfTip" placement="top">
            <span class="card-asof" tabindex="0">数据截至 {{ asOfText }}</span>
          </el-tooltip>
        </div>
      </template>

      <el-skeleton v-if="loading" :rows="2" animated class="snapshot-loading" />

      <div v-else-if="failed" class="snapshot-failure">
        <span class="failure-text">健康快照加载失败，可稍后重试；引导与快捷操作不受影响。</span>
        <el-button size="small" @click="loadOverview">重试</el-button>
      </div>

      <div v-else class="snapshot-body">
        <div class="snapshot-ring">
          <PassRateRing
            :pass-count="snapshot.passCount"
            :total-count="snapshot.totalCount"
            :activity-count="snapshot.activityCount"
          />
          <span class="ring-caption">近 7 天通过率</span>
        </div>

        <div class="snapshot-stats">
          <div class="stat">
            <span class="stat-value">{{ snapshot.activityCount }}</span>
            <span class="stat-label">近 7 天活动</span>
          </div>
          <div class="stat">
            <span class="stat-value">{{ snapshot.passCount }}</span>
            <span class="stat-label">通过</span>
          </div>
          <div class="stat">
            <span class="stat-value">{{ snapshot.failCount }}</span>
            <span class="stat-label">失败</span>
          </div>
          <div class="stat">
            <span class="stat-value">{{ snapshot.blockedCount }}</span>
            <span class="stat-label">阻断</span>
          </div>
          <div class="last-activity">
            <span class="stat-label">最近活动</span>
            <template v-if="snapshot.lastActivityAt">
              <el-tag :type="lastStatusTag" size="small">{{ lastStatusLabel }}</el-tag>
              <span class="last-time">{{ lastActivityText }}</span>
            </template>
            <span v-else class="last-none">暂无活动</span>
          </div>
        </div>

        <div class="snapshot-trend">
          <span class="trend-title">近 7 天趋势</span>
          <TrendSparkline :points="snapshot.trend" />
        </div>
      </div>
    </el-card>

    <!-- ② 四步引导（US-GUIDE-01）：未手动收起且四步未全完成时显示 -->
    <GuideCard
      v-if="guideVisible"
      :progress="progress"
      :project-id="projectId"
      @dismiss="handleDismiss"
    />
    <div v-else class="help-entry">
      <span class="help-entry-text">快速上手已收起，可随时在帮助中心查阅完整引导。</span>
      <el-button type="primary" plain size="small" @click="help.open()">查看帮助</el-button>
    </div>

    <!-- ③ 快捷操作：纯导航，不发请求 -->
    <el-card class="quick-card" shadow="never">
      <template #header><span class="card-title">快捷操作</span></template>
      <div class="quick-grid">
        <button type="button" class="quick-tile" data-action="cases" @click="goCases">新建用例</button>
        <button type="button" class="quick-tile" data-action="suites" @click="goSuites">运行测试集</button>
        <button type="button" class="quick-tile" data-action="plans" @click="goPlans">运行计划</button>
        <button type="button" class="quick-tile" data-action="reports" @click="goReports">查看报告</button>
      </div>
      <div class="domain-grid">
        <button type="button" class="domain-tile" data-action="overview" @click="goOverview">概览</button>
        <button type="button" class="domain-tile" data-action="cases" @click="goCases">用例</button>
        <button type="button" class="domain-tile" data-action="suites" @click="goSuites">执行</button>
        <button type="button" class="domain-tile" data-action="reports" @click="goReports">报告</button>
        <button type="button" class="domain-tile" data-action="auth-profiles" @click="goAuthProfiles">
          登录态
        </button>
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import dayjs from 'dayjs'

import GuideCard from '@/components/GuideCard.vue'
import PassRateRing from '@/components/shell/PassRateRing.vue'
import TrendSparkline from '@/components/shell/TrendSparkline.vue'
import { getProjectOverview } from '@/api/project'
import { useHelpStore } from '@/stores/help'
import { dismissGuide, isGuideDismissed } from '@/utils/guidePrefs'
import { useGuideProgress } from '@/utils/guideProgress'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => Number.parseInt(route.params.projectId, 10))

const help = useHelpStore()
const progress = useGuideProgress(projectId)
const dismissed = ref(isGuideDismissed())

const guideVisible = computed(() => !dismissed.value && !progress.allDone.value)

const overview = ref(null)
const loading = ref(true)
const failed = ref(false)
let loadToken = 0

const num = (value) => {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : 0
}

const normalize = (data = {}) => ({
  passCount: num(data.pass_count),
  failCount: num(data.fail_count),
  blockedCount: num(data.blocked_count),
  totalCount: num(data.total_count),
  activityCount: num(data.activity_count),
  lastActivityAt: data.last_activity_at || null,
  lastActivityStatus: data.last_activity_status || '',
  asOf: data.as_of || null,
  trend: (Array.isArray(data.trend) ? data.trend : []).map((row) => ({
    date: row.date || '',
    pass_count: num(row.pass_count),
    total_count: num(row.total_count),
    activity_count: num(row.activity_count),
  })),
})

const snapshot = computed(() => overview.value || normalize())

const loadOverview = async () => {
  const pid = projectId.value
  if (!Number.isFinite(pid)) {
    loading.value = false
    return
  }
  const token = ++loadToken
  loading.value = true
  failed.value = false
  try {
    const res = await getProjectOverview(pid)
    if (token !== loadToken) return
    overview.value = normalize(res?.data)
  } catch {
    if (token !== loadToken) return
    overview.value = null
    failed.value = true
  } finally {
    if (token === loadToken) loading.value = false
  }
}

watch(projectId, (pid) => {
  if (!Number.isFinite(pid)) return
  loadOverview()
}, { immediate: true })

const formatTime = (value, pattern) => (
  value && dayjs(value).isValid() ? dayjs(value).format(pattern) : ''
)

const asOfText = computed(() => formatTime(snapshot.value.asOf, 'YYYY-MM-DD HH:mm'))
const asOfTip = computed(() => {
  const exact = formatTime(snapshot.value.asOf, 'YYYY-MM-DD HH:mm:ss')
  return exact ? `快照时间 ${exact}，统计窗口为近 7 个自然日` : '快照时间未知'
})
const lastActivityText = computed(() => formatTime(snapshot.value.lastActivityAt, 'MM-DD HH:mm'))

const STATUS_LABEL = {
  queued: '排队中',
  running: '执行中',
  success: '成功',
  failed: '失败',
  timeout: '超时',
  blocked: '前置失败',
}
const STATUS_TAG = {
  queued: 'primary',
  running: 'primary',
  success: 'success',
  failed: 'danger',
  timeout: 'danger',
  blocked: 'warning',
}
const lastStatusLabel = computed(() => (
  STATUS_LABEL[snapshot.value.lastActivityStatus] || snapshot.value.lastActivityStatus || '未知'
))
const lastStatusTag = computed(() => STATUS_TAG[snapshot.value.lastActivityStatus] || 'info')

const projectParams = () => ({ projectId: projectId.value })
const goOverview = () => router.push({ name: 'UiAutoProjectOverview', params: projectParams() })
const goCases = () => router.push({ name: 'UiAutoCases', params: projectParams() })
const goSuites = () => router.push({ name: 'UiAutoSuites', params: projectParams() })
const goPlans = () => router.push({ name: 'UiAutoPlans', params: projectParams() })
const goReports = () => router.push({ name: 'UiAutoReports', params: projectParams() })
const goAuthProfiles = () => router.push({ name: 'UiAutoAuthProfiles', params: projectParams() })

const handleDismiss = () => {
  dismissGuide()
  dismissed.value = true
}
</script>

<style scoped>
.overview-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
  width: 100%;
}

.snapshot-card,
.quick-card {
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: linear-gradient(152deg, var(--glass-bg) 0%, var(--glass-bg-2) 100%);
}

.snapshot-card.is-failed {
  border-color: var(--border);
}

.card-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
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

.card-asof {
  margin-left: auto;
  font-size: 12px;
  color: var(--muted);
  cursor: help;
}

.snapshot-body {
  display: flex;
  align-items: center;
  gap: 24px;
  flex-wrap: wrap;
}

.snapshot-ring {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
}

.ring-caption,
.trend-title {
  font-size: 12px;
  color: var(--muted);
}

.snapshot-stats {
  display: flex;
  align-items: center;
  gap: 20px;
  flex-wrap: wrap;
}

.stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.stat-value {
  font-family: var(--font-display, inherit);
  font-size: 22px;
  font-weight: 600;
  color: var(--fg);
}

.stat-label {
  font-size: 12px;
  color: var(--muted);
}

.last-activity {
  display: flex;
  align-items: center;
  gap: 6px;
}

.last-time,
.last-none {
  font-size: 12px;
  color: var(--muted);
}

.snapshot-trend {
  margin-left: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.snapshot-failure {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 18px;
  border-radius: var(--radius-md);
  background: var(--glass-bg-2);
}

.failure-text {
  font-size: 13px;
  color: var(--muted);
}

.help-entry {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 16px 18px;
  border-radius: var(--radius-lg);
  border: 1px solid var(--glass-border);
  background: linear-gradient(152deg, var(--glass-bg) 0%, var(--glass-bg-2) 100%);
}

.help-entry-text {
  font-size: 13px;
  color: var(--muted);
}

.quick-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
  gap: 12px;
}

.quick-tile {
  padding: 14px 16px;
  border-radius: var(--radius-md);
  border: 1px solid var(--glass-border);
  background: var(--glass-bg-2);
  color: var(--fg);
  font-family: var(--font-body, inherit);
  font-size: 14px;
  font-weight: 600;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--motion-fast) var(--ease-standard),
    transform var(--motion-fast) var(--ease-standard);
}

.quick-tile:hover {
  border-color: var(--accent);
  transform: translateY(-1px);
}

.quick-tile:focus-visible,
.domain-tile:focus-visible {
  outline: none;
  box-shadow: var(--focus-ring);
}

.domain-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}

.domain-tile {
  padding: 6px 12px;
  border-radius: var(--radius-pill);
  border: 1px solid var(--glass-border);
  background: transparent;
  color: var(--muted);
  font-family: var(--font-body, inherit);
  font-size: 12px;
  cursor: pointer;
  transition: color var(--motion-fast) var(--ease-standard),
    border-color var(--motion-fast) var(--ease-standard);
}

.domain-tile:hover {
  color: var(--accent);
  border-color: var(--accent);
}
</style>
