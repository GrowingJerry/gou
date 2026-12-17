<template>
  <!-- US-METRICS-02：大报表页（五区块 + 7/30/90 三档；数据面全部来自 US-METRICS-01） -->
  <div class="metrics-page">
      <el-card class="toolbar-card">
        <div class="toolbar-row">
          <el-radio-group v-model="days" class="range-group">
            <el-radio-button :value="7">近 7 天</el-radio-button>
            <el-radio-button :value="30">近 30 天</el-radio-button>
            <el-radio-button :value="90">近 90 天</el-radio-button>
          </el-radio-group>
          <div class="toolbar-actions">
            <el-button type="primary" :loading="refreshing" @click="handleRefresh">
              {{ refreshing ? '重算中' : '刷新指标' }}
            </el-button>
          </div>
        </div>
      </el-card>

      <!-- 积累期与后端 has_data 空态是两个独立维度：有执行但样本/跨度不足 -->
      <el-alert
        v-if="accumulationWarning && hasData"
        class="notice-alert"
        type="warning"
        :closable="false"
        show-icon
        title="数据积累期（样本/跨度不足，指标仅供参考）"
      />
      <el-alert
        v-if="hasBlockFailure"
        class="notice-alert"
        type="error"
        :closable="false"
        show-icon
        title="部分区块加载失败，可单独重试"
      />

      <el-skeleton v-if="loading" :rows="8" animated class="page-skeleton" />

      <template v-else-if="loadFailed || hasData">
        <!-- 指标卡区（A-2 失败时单独占位，重试=整页重拉） -->
        <el-row v-if="blockFailures.cards" :gutter="16" class="cards-row">
          <el-col :span="24">
            <el-card class="block-card">
              <div class="block-failure">
                <span>指标卡加载失败</span>
                <el-button size="small" @click="retryBlock('cards')">重试</el-button>
              </div>
            </el-card>
          </el-col>
        </el-row>
        <el-row v-else :gutter="16" class="cards-row">
          <el-col v-for="card in cardList" :key="card.key" :xs="24" :sm="12" :md="8" :lg="4" :xl="4">
            <el-card class="metric-card">
              <div class="metric-label">
                {{ card.label }}
                <el-tooltip v-if="card.tip" :content="card.tip" placement="top">
                  <el-icon class="metric-tip-icon"><QuestionFilled /></el-icon>
                </el-tooltip>
              </div>
              <div class="metric-value">{{ card.value }}</div>
            </el-card>
          </el-col>
        </el-row>

        <!-- 趋势 + 矩阵 -->
        <el-row :gutter="16" class="blocks-row">
          <el-col :xs="24" :lg="12">
            <el-card class="block-card">
              <template #header>
                <div class="block-header">
                  <span class="block-title">通过率趋势</span>
                  <el-select
                    v-model="suiteId"
                    class="suite-select"
                    size="small"
                    placeholder="全部测试集"
                    @change="handleSuiteChange"
                  >
                    <el-option :value="null" label="全部测试集" />
                    <el-option
                      v-for="suite in trendSuites"
                      :key="suite.suite_id"
                      :value="suite.suite_id"
                      :label="suite.suite_name"
                    />
                  </el-select>
                </div>
              </template>
              <div v-if="blockFailures.trend" class="block-failure">
                <span>趋势加载失败</span>
                <el-button size="small" @click="retryBlock('trend')">重试</el-button>
              </div>
              <div v-else v-loading="trendLoading" class="chart-wrap">
                <MetricsTrendChart :points="trendPoints" :days="days" />
              </div>
            </el-card>
          </el-col>
          <el-col :xs="24" :lg="12">
            <el-card class="block-card">
              <template #header><span class="block-title">测试集通过率矩阵</span></template>
              <div v-if="blockFailures.matrix" class="block-failure">
                <span>矩阵加载失败</span>
                <el-button size="small" @click="retryBlock('matrix')">重试</el-button>
              </div>
              <el-table
                v-else
                :data="matrix"
                size="small"
                class="matrix-table"
                row-class-name="matrix-row"
                @row-click="goSuite"
              >
                <el-table-column prop="suite_name" label="测试集" min-width="110" show-overflow-tooltip />
                <el-table-column label="通过率" width="84" align="center">
                  <template #default="{ row }">
                    <span v-if="row.pass_rate === null" class="na-text">—</span>
                    <span v-else class="rate-text" :class="rateClass(row.pass_rate)">
                      {{ toPercent(row.pass_rate) }}
                    </span>
                  </template>
                </el-table-column>
                <el-table-column prop="run_count" label="运行数" width="64" align="center" />
                <el-table-column prop="pass" label="通过" width="56" align="center" />
                <el-table-column prop="fail" label="失败" width="56" align="center" />
                <el-table-column prop="blocked" label="阻断" width="56" align="center" />
              </el-table>
            </el-card>
          </el-col>
        </el-row>

        <!-- 健康榜 + 稳定性榜 -->
        <el-row :gutter="16" class="blocks-row">
          <el-col :xs="24" :lg="12">
            <el-card class="block-card">
              <template #header><span class="block-title">元素健康榜 Top10</span></template>
              <div v-if="blockFailures.health" class="block-failure">
                <span>健康榜加载失败</span>
                <el-button size="small" @click="retryBlock('health')">重试</el-button>
              </div>
              <el-empty v-else-if="!health.length" description="暂无失效元素" :image-size="60" />
              <div v-else class="health-list">
                <div v-for="item in health" :key="item.element_id" class="health-row">
                  <span class="health-name" :title="item.element_name">{{ item.element_name }}</span>
                  <span class="health-count">{{ item.fail_count }} 次</span>
                  <el-button
                    v-if="item.suggest_fix"
                    type="primary"
                    link
                    class="fix-link"
                    @click="goFix(item)"
                  >修复</el-button>
                </div>
              </div>
            </el-card>
          </el-col>
          <el-col :xs="24" :lg="12">
            <el-card class="block-card">
              <template #header><span class="block-title">稳定性榜</span></template>
              <div v-if="blockFailures.stability" class="block-failure">
                <span>稳定性榜加载失败</span>
                <el-button size="small" @click="retryBlock('stability')">重试</el-button>
              </div>
              <template v-else>
                <el-alert
                  v-if="stabilityPending"
                  class="accumulate-alert"
                  type="info"
                  :closable="false"
                  show-icon
                  title="数据积累期"
                />
                <div class="stability-grid">
                  <div class="stability-col">
                    <div class="stability-title stable">最稳定 Top3</div>
                    <el-empty v-if="!stableTop3.length" description="暂无样本" :image-size="48" />
                    <div v-for="row in stableTop3" :key="row.case_id" class="stability-row">
                      <span class="case-name" :title="row.case_name">{{ row.case_name }}</span>
                      <span class="case-rate">{{ toPercent(row.pass_rate) }}</span>
                      <span class="case-sample">{{ row.sample_count }} 次</span>
                    </div>
                  </div>
                  <div class="stability-col">
                    <div class="stability-title unstable">最不稳定 Top3</div>
                    <el-empty v-if="!unstableTop3.length" description="暂无样本" :image-size="48" />
                    <div v-for="row in unstableTop3" :key="row.case_id" class="stability-row">
                      <span class="case-name" :title="row.case_name">{{ row.case_name }}</span>
                      <span class="case-rate">{{ toPercent(row.pass_rate) }}</span>
                      <span class="case-sample">{{ row.sample_count }} 次</span>
                    </div>
                  </div>
                </div>
              </template>
            </el-card>
          </el-col>
        </el-row>
      </template>

      <div v-else class="empty-state">
        <el-empty description="该时间范围内暂无执行记录">
          <div class="empty-tip">
            <p v-if="firstReportAt">首次执行时间：{{ formatTime(firstReportAt) }}</p>
            <p>可切换到更大的时间档位查看历史数据。</p>
            <!-- 健康榜/失效数是跨时间范围快照：窗口无执行时仍如实透出，避免信息被空态吞掉 -->
            <p v-if="cards.element_fail_count > 0" class="empty-snapshot">
              当前项目存在 {{ cards.element_fail_count }} 个失效元素（跨时间范围快照，可在元素库失效待处理查看）
            </p>
          </div>
          <el-button type="primary" @click="loadDashboard">重新加载</el-button>
        </el-empty>
      </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { QuestionFilled } from '@element-plus/icons-vue'

import MetricsTrendChart from '@/components/ui-auto/MetricsTrendChart.vue'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import {
  aggregateMetrics, getMetricsDashboard, getMetricsHealth, getMetricsMatrix,
  getMetricsStability, getMetricsTrend,
} from '@/api/uiAuto'

const DAY_OPTIONS = [7, 30, 90]
const DAY_STORAGE_KEY = 'uitest_metrics_days'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))

const life = usePageLifecycle()

// ---- 档位（URL query → localStorage → 30；非法一律归一 30） ----
const normalizeDays = (value) => {
  const parsed = Number(value)
  return DAY_OPTIONS.includes(parsed) ? parsed : 30
}

const readStoredDays = () => {
  try {
    return normalizeDays(localStorage.getItem(DAY_STORAGE_KEY))
  } catch {
    return 30
  }
}

const storeDays = (value) => {
  try {
    localStorage.setItem(DAY_STORAGE_KEY, String(value))
  } catch {
    // 无痕/受限环境静默降级为仅内存
  }
}

const days = ref(normalizeDays(route.query.days ?? readStoredDays()))

// ---- 数据状态 ----
const loading = ref(false)
const loadFailed = ref(false)
const refreshing = ref(false)
const hasData = ref(false)
const firstReportAt = ref('')
const cards = ref({})
const trendPoints = ref([])
const trendSuites = ref([])
const matrix = ref([])
const health = ref([])
const stability = ref({ stable_top3: [], unstable_top3: [] })
const meta = ref({})
const suiteId = ref(null)
const trendLoading = ref(false)
const blockFailures = reactive({
  cards: false, trend: false, matrix: false, health: false, stability: false,
})

const hasBlockFailure = computed(() => Object.values(blockFailures).some(Boolean))
const accumulationWarning = computed(() => (
  meta.value?.min_samples_ok === false || meta.value?.min_days_ok === false
))
const stabilityPending = computed(() => meta.value?.min_samples_ok === false)
const stableTop3 = computed(() => stability.value?.stable_top3 || [])
const unstableTop3 = computed(() => stability.value?.unstable_top3 || [])

const toPercent = (value) => (
  value === null || value === undefined ? '—' : `${(Number(value) * 100).toFixed(1)}%`
)
const toDuration = (value) => {
  if (value === null || value === undefined) return '—'
  const num = Number(value)
  return num < 1000 ? `${Math.round(num)} ms` : `${(num / 1000).toFixed(1)} s`
}
const toCount = (value) => (value === null || value === undefined ? '—' : String(value))
const formatTime = (value) => (value ? String(value).replace('T', ' ').replace('Z', '').slice(0, 19) : '')
const rateClass = (value) => {
  const pct = Number(value) * 100
  if (pct >= 90) return 'rate-good'
  if (pct >= 70) return 'rate-mid'
  return 'rate-low'
}

const cardList = computed(() => [
  { key: 'pass_rate', label: '通过率', value: toPercent(cards.value.pass_rate) },
  {
    key: 'exec_count_7d',
    label: '近 7 天执行次数',
    value: toCount(cards.value.exec_count_7d),
    tip: '恒为近 7 天执行数，与上方档位无关',
  },
  { key: 'avg_duration_ms', label: '平均时长', value: toDuration(cards.value.avg_duration_ms) },
  { key: 'block_rate', label: '阻断率', value: toPercent(cards.value.block_rate) },
  { key: 'element_fail_count', label: '元素失效数', value: toCount(cards.value.element_fail_count) },
])

const resetBlocks = () => {
  Object.keys(blockFailures).forEach((key) => { blockFailures[key] = false })
}

const applyDashboard = (data) => {
  loadFailed.value = false
  hasData.value = Boolean(data.has_data)
  firstReportAt.value = data.meta?.first_report_at || ''
  cards.value = data.cards || {}
  trendPoints.value = data.trend || []
  trendSuites.value = data.trend_suites || []
  matrix.value = data.matrix || []
  health.value = data.health || []
  stability.value = data.stability || { stable_top3: [], unstable_top3: [] }
  meta.value = data.meta || {}
  suiteId.value = null
  resetBlocks()
}

const loadDashboard = async () => {
  const gen = life.begin()
  loading.value = true
  loadFailed.value = false
  try {
    const response = await getMetricsDashboard(projectId.value, days.value)
    if (life.isStale(gen)) return
    applyDashboard(response.data || {})
  } catch (error) {
    if (life.isStale(gen)) return
    loadFailed.value = true
    hasData.value = false
    Object.keys(blockFailures).forEach((key) => { blockFailures[key] = true })
    if (!error?.__handled) ElMessage.error('指标加载失败，请重试')
  } finally {
    if (!life.isDisposed()) loading.value = false
  }
}

const retryBlock = async (key) => {
  const pid = projectId.value
  const currentDays = days.value
  if (key === 'cards') {
    await loadDashboard()
    return
  }
  const gen = life.begin()
  try {
    if (key === 'trend') {
      trendLoading.value = true
      try {
        const response = await getMetricsTrend(pid, currentDays, suiteId.value)
        if (life.isStale(gen)) return
        trendPoints.value = response.data?.trend || []
      } finally {
        if (!life.isDisposed()) trendLoading.value = false
      }
    } else if (key === 'matrix') {
      const response = await getMetricsMatrix(pid, currentDays)
      if (life.isStale(gen)) return
      matrix.value = response.data?.matrix || []
      trendSuites.value = response.data?.trend_suites || trendSuites.value
    } else if (key === 'health') {
      const response = await getMetricsHealth(pid, currentDays)
      if (life.isStale(gen)) return
      health.value = response.data?.health || []
    } else if (key === 'stability') {
      const response = await getMetricsStability(pid, currentDays)
      if (life.isStale(gen)) return
      stability.value = response.data?.stability || { stable_top3: [], unstable_top3: [] }
    }
    if (life.isStale(gen)) return
    blockFailures[key] = false
  } catch {
    if (life.isStale(gen)) return
    blockFailures[key] = true
    ElMessage.error('区块加载失败，请稍后重试')
  }
}

const handleSuiteChange = async () => {
  const pid = projectId.value
  const currentDays = days.value
  const gen = life.begin()
  trendLoading.value = true
  try {
    const response = await getMetricsTrend(pid, currentDays, suiteId.value)
    if (life.isStale(gen)) return
    trendPoints.value = response.data?.trend || []
    blockFailures.trend = false
  } catch {
    if (life.isStale(gen)) return
    blockFailures.trend = true
    ElMessage.error('趋势加载失败，请重试')
  } finally {
    if (!life.isDisposed()) trendLoading.value = false
  }
}

const handleRefresh = async () => {
  const gen = life.begin()
  refreshing.value = true
  try {
    await aggregateMetrics(projectId.value)
    if (life.isStale(gen)) return
    await loadDashboard()
    if (life.isDisposed()) return
    ElMessage.success('指标已重算')
  } catch (error) {
    if (life.isStale(gen)) return
    if (!error?.__handled) ElMessage.error('指标重算失败')
  } finally {
    if (!life.isDisposed()) refreshing.value = false
  }
}

const goFix = (item) => {
  router.push({
    path: `/ui-auto/projects/${projectId.value}/elements`,
    query: { tab: 'stale', element: String(item.element_id) },
  })
}

// 矩阵行点击 → 测试集详情（page-spec V-1）
const goSuite = (row) => {
  if (!row?.suite_id) return
  router.push(`/ui-auto/projects/${projectId.value}/suites/${row.suite_id}`)
}

watch(days, (value) => {
  storeDays(value)
  router.replace({ query: { ...route.query, days: String(value) } })
  loadDashboard()
})

onMounted(() => {
  storeDays(days.value)
  loadDashboard()
})
</script>

<style scoped>
.metrics-page {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.toolbar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.notice-alert {
  margin: 0;
}

.cards-row .el-col {
  margin-bottom: 16px;
}

.metric-card {
  border-radius: 12px;
}

.metric-label {
  display: flex;
  align-items: center;
  gap: 4px;
  color: var(--el-text-color-secondary, #909399);
  font-size: 13px;
}

.metric-tip-icon {
  font-size: 13px;
  cursor: help;
}

.metric-value {
  margin-top: 8px;
  font-size: 26px;
  font-weight: 600;
  color: var(--el-text-color-primary, #303133);
}

.blocks-row {
  margin-bottom: 4px;
}

.block-card {
  border-radius: 12px;
  height: 100%;
}

.block-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.block-title {
  font-weight: 600;
  color: var(--el-text-color-primary, #303133);
}

.suite-select {
  width: 180px;
}

.block-failure {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  padding: 32px 0;
  color: var(--el-color-danger, #f56c6c);
  font-size: 13px;
}

.chart-wrap {
  min-height: 240px;
}

.matrix-table {
  width: 100%;
}

.rate-good {
  color: var(--ui-success);
  font-weight: 600;
}

.rate-mid {
  color: var(--ui-warning);
  font-weight: 600;
}

.rate-low {
  color: var(--ui-danger);
  font-weight: 600;
}

.na-text {
  color: var(--el-text-color-placeholder, #c0c4cc);
}

.health-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.health-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 4px;
  border-bottom: 1px dashed var(--el-border-color-lighter, #ebeef5);
}

.health-row:last-child {
  border-bottom: none;
}

.health-name {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.health-count {
  color: var(--el-color-danger, #f56c6c);
  font-size: 13px;
}

.stability-grid {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
}

.stability-col {
  flex: 1;
  min-width: 220px;
}

.stability-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 8px;
}

.stability-title.stable {
  color: var(--ui-success);
}

.stability-title.unstable {
  color: var(--ui-danger);
}

.stability-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 2px;
  font-size: 13px;
}

.case-name {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.case-rate {
  color: var(--el-color-primary, #409eff);
}

.case-sample {
  color: var(--el-text-color-secondary, #909399);
}

.accumulate-alert {
  margin-bottom: 8px;
}

.empty-state {
  padding: 48px 0;
}

.empty-tip {
  color: var(--el-text-color-secondary, #909399);
  font-size: 13px;
  margin-bottom: 12px;
}

.empty-snapshot {
  color: var(--el-color-warning, #e6a23c);
}

.page-skeleton {
  padding: 16px;
}

/* 深色覆盖（仅追加，浅色零改动） */
html.dark .metric-value,
html.dark .block-title {
  color: var(--el-text-color-primary, #e5eaf3);
}
</style>
