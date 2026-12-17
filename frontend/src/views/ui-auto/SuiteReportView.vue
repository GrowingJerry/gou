<template>
  <div v-loading="loading" class="suite-report">
      <!-- 头部摘要：集名/轮次/状态/通过率/耗时/触发来源/触发者/开始时间 -->
      <el-card class="header-card">
        <div class="header-row">
          <div class="header-main">
            <div class="header-title">
              <span class="suite-name">{{ suiteRun.suite_name || '-' }}</span>
              <el-tag type="info" size="small">第 {{ suiteRun.run_no ?? '-' }} 轮</el-tag>
              <el-tag :type="runTagType(suiteRun.status)" size="small">
                {{ suiteRun.status_display || runStatusLabel(suiteRun.status) }}
              </el-tag>
            </div>
            <div class="header-meta">
              <span>通过率：{{ formatRate(summary.pass_rate) }}</span>
              <span>耗时：{{ formatDuration(summary.duration) }}</span>
              <span>触发来源：{{ suiteRun.trigger_source_display || '-' }}</span>
              <span>触发者：{{ suiteRun.triggered_by || '-' }}</span>
              <span>开始时间：{{ formatTime(suiteRun.started_at) }}</span>
            </div>
          </div>
          <div class="header-actions">
            <el-button @click="goBackRuns">
              <el-icon><Back /></el-icon>
              返回运行历史
            </el-button>
          </div>
        </div>
      </el-card>

      <!-- 执行中：本轮聚合不完整，按 3 秒轮询补齐（与集详情页同口径） -->
      <el-alert
        v-if="incomplete"
        class="incomplete-alert"
        type="warning"
        show-icon
        :closable="false"
        title="执行中，暂不完整"
        description="本轮尚未结束，用例矩阵与失败聚合每 3 秒自动刷新"
      />
      <!-- 静默轮询连续失败达上限：停止自动刷新并在页内明示，避免用户误以为数据是最新的 -->
      <el-alert
        v-if="pollStopped"
        class="poll-alert"
        type="error"
        show-icon
        :closable="false"
        title="自动刷新已停止"
        description="连续 3 次查询失败，请刷新页面重试"
      />

      <!-- 用例矩阵：失败/阻断优先排序，分页由服务端完成 -->
      <el-card class="matrix-card">
        <template #header>
          <div class="card-header">
            <span class="card-title">用例矩阵</span>
            <span class="card-hint">共 {{ matrix.total }} 条用例结果，失败/阻断优先展示</span>
          </div>
        </template>
        <el-table
          :data="matrix.results"
          :row-class-name="rowClassName"
          stripe
          style="width: 100%"
        >
          <el-table-column prop="case_name" label="用例名称" min-width="200" show-overflow-tooltip />
          <el-table-column label="状态" width="110" align="center">
            <template #default="{ row }">
              <el-tag v-if="!row.missing" :type="statusTagType(row.status)" size="small">
                {{ statusLabel(row.status) }}
              </el-tag>
              <span v-else class="badge-na">-</span>
            </template>
          </el-table-column>
          <el-table-column label="耗时" width="110" align="center">
            <template #default="{ row }">{{ formatMs(row.duration_ms) }}</template>
          </el-table-column>
          <el-table-column label="失败原因" min-width="220">
            <template #default="{ row }">
              <!-- reason_label 概览 + message 悬浮全文（超长执行错误不撑破表格） -->
              <el-tooltip
                v-if="!row.missing && row.reason_label"
                :content="row.message || row.reason_label"
                placement="top"
              >
                <span class="reason-cell">
                  <span class="reason-label">{{ row.reason_label }}</span>
                  <span class="reason-msg">{{ row.message }}</span>
                </span>
              </el-tooltip>
              <span v-else class="badge-na">-</span>
              <!-- #116：失败行内联首图缩略图（老客户端无 fail_screenshot 不显示）；点开跳报告详情 -->
              <img
                v-if="!row.missing && row.fail_screenshot"
                class="fail-thumb"
                :src="getReportScreenshotUrl(row.run_id, row.fail_screenshot)"
                alt="失败截图"
                @click="goReport(row.run_id)"
              />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90" align="center" fixed="right">
            <template #default="{ row }">
              <el-button
                v-if="!row.missing"
                type="primary"
                link
                size="small"
                @click="goReport(row.run_id)"
              >报告</el-button>
            </template>
          </el-table-column>
          <template #empty>
            <el-empty v-if="!loading" description="本轮暂无用例结果" />
          </template>
        </el-table>
        <div class="pagination-container">
          <el-pagination
            v-model:current-page="pagination.page"
            v-model:page-size="pagination.pageSize"
            :page-sizes="[10, 20, 50, 100]"
            :total="matrix.total"
            layout="total, sizes, prev, pager, next, jumper"
            @size-change="handleSizeChange"
            @current-change="handlePageChange"
          />
        </div>
      </el-card>

      <!-- 失败聚合：服务端对全集聚类，不受矩阵分页影响 -->
      <el-card class="failures-card">
        <template #header>
          <div class="card-header">
            <span class="card-title">失败聚合</span>
            <span class="card-hint">按失败原因聚类，计数覆盖本轮全集</span>
          </div>
        </template>
        <el-empty v-if="allPassed" description="本轮全部通过" />
        <el-collapse v-else v-model="expandedGroups" class="failure-collapse">
          <el-collapse-item
            v-for="group in failureGroups"
            :key="group.reason"
            :name="group.reason"
          >
            <template #title>
              <span class="group-title">
                <span class="group-label">{{ group.label }}</span>
                <span class="group-count" :class="{ 'group-count--zero': !group.count }">
                  {{ group.count }}
                </span>
              </span>
            </template>
            <!-- locator 组额外按元素聚类：同一元素失效的用例并成一簇，便于批量改库 -->
            <div
              v-if="group.reason === 'locator' && group.elements && group.elements.length"
              class="element-clusters"
            >
              <div
                v-for="cluster in group.elements"
                :key="cluster.element_id ?? cluster.element_name"
                class="element-cluster"
                :class="{ 'element-cluster--unbound': cluster.element_name === UNBOUND_ELEMENT }"
              >
                <div class="cluster-head">
                  <span class="cluster-name">{{ cluster.element_name }}</span>
                  <!-- #95：簇级归因来源（heal=自愈留痕 / step=步骤绑定；未绑定簇无 source） -->
                  <el-tag v-if="cluster.source" class="cluster-source" size="small" type="info">
                    {{ clusterSourceLabel(cluster.source) }}
                  </el-tag>
                  <span class="cluster-count">影响 {{ cluster.count }} 条用例</span>
                  <!-- 已绑定元素走一键改库；未绑定簇勾选失败用例后批量拾取 -->
                  <el-button
                    v-if="cluster.element_id"
                    class="cluster-action"
                    type="primary"
                    link
                    size="small"
                    @click="openRepair(cluster)"
                  >一键改库</el-button>
                  <el-button
                    v-else
                    class="cluster-action"
                    type="primary"
                    link
                    size="small"
                    :disabled="!selectedCount(cluster)"
                    @click="openBatchPick(cluster)"
                  >批量拾取（{{ selectedCount(cluster) }}）</el-button>
                </div>
                <div v-if="cluster.element_id" class="cluster-cases">
                  <span v-for="item in cluster.cases" :key="item.run_id" class="cluster-case">
                    {{ item.case_name }}
                  </span>
                </div>
                <div v-else class="cluster-cases cluster-cases--selectable">
                  <el-checkbox
                    v-for="item in cluster.cases"
                    :key="item.run_id"
                    class="cluster-case-check"
                    :model-value="selectedCases.has(item.run_id)"
                    @change="(checked) => toggleCase(item, checked)"
                  >{{ item.case_name }}</el-checkbox>
                </div>
              </div>
            </div>
            <div v-if="group.cases.length" class="group-cases">
              <div v-for="item in group.cases" :key="item.run_id" class="group-case">
                <span class="group-case-name">{{ item.case_name }}</span>
                <!-- AC4 用例-步骤清单：失败步骤（执行端回传的 action/target） -->
                <span v-if="item.failed_step" class="group-case-step">
                  {{ stepLabel(item.failed_step) }}
                </span>
                <span class="group-case-msg">{{ item.message }}</span>
              </div>
            </div>
            <p v-else class="group-empty">本组无失败用例</p>
          </el-collapse-item>
        </el-collapse>
      </el-card>

      <!-- 一键改库（已绑定元素） -->
      <ElementRepairDialog
        v-model="repairVisible"
        :element-id="repairElementId"
        :element-name="repairElementName"
        :run-id="repairRunId"
        :host="reportHost"
        @applied="handleRepairApplied"
        @merge-requested="handleMergeRequested"
      />
      <ElementMergeDialog
        :visible="mergeVisible"
        :project-id="projectId"
        :source="mergeSource"
        :target="mergeTarget"
        @update:visible="mergeVisible = $event"
        @merged="handleRepairApplied"
      />
      <!-- 批量拾取（未绑定元素簇勾选后） -->
      <BatchPickDialog
        v-model="batchPickVisible"
        :project-id="projectId"
        :suite-id="suiteId"
        :suite-run-id="suiteRunId"
        :items="batchPickItems"
        :host="reportHost"
        @done="handleBatchPickDone"
      />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Back } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import dayjs from 'dayjs'

import BatchPickDialog from '@/components/ui-auto/BatchPickDialog.vue'
import ElementMergeDialog from '@/components/ui-auto/ElementMergeDialog.vue'
import ElementRepairDialog from '@/components/ui-auto/ElementRepairDialog.vue'
import { getReportScreenshotUrl, getSuiteReport } from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))
const suiteId = computed(() => parseInt(route.params.suiteId))
const suiteRunId = computed(() => parseInt(route.params.suiteRunId))

const life = usePageLifecycle()
// 页面级 AbortController：轮询与首屏共用，卸载时取消在途请求
const controller = life.newController()

const RUN_STATUS_LABEL = {
  queued: '排队中', running: '执行中', success: '全部通过', failed: '全部失败', partial: '部分通过',
}
const RUN_STATUS_TAG_TYPE = {
  queued: 'info', running: 'warning', success: 'success', failed: 'danger', partial: 'warning',
}
const REPORT_STATUS_LABEL = {
  queued: '排队中', running: '执行中', success: '通过', failed: '失败', timeout: '超时', blocked: '前置失败',
}
const REPORT_STATUS_TAG_TYPE = {
  queued: 'info', running: 'warning', success: 'success', failed: 'danger', timeout: 'danger', blocked: 'info',
}
// 后端 locator 组内无元素绑定的簇统一命名，前端弱化展示
const UNBOUND_ELEMENT = '未绑定元素'
const CLUSTER_SOURCE_LABELS = { heal: '自愈留痕', step: '步骤绑定' }
const POLL_INTERVAL = 3000
const MAX_POLL_FAILS = 3

const clusterSourceLabel = (source) => CLUSTER_SOURCE_LABELS[source] || ''

// AC4：失败步骤展示（action · target；缺一显示另一项，全空返回空串）
const stepLabel = (step) => [step?.action, step?.target].filter(Boolean).join(' · ')

const runStatusLabel = (status) => RUN_STATUS_LABEL[status] || status || '-'
const runTagType = (status) => RUN_STATUS_TAG_TYPE[status] || 'info'
const statusLabel = (status) => REPORT_STATUS_LABEL[status] || status || '-'
const statusTagType = (status) => REPORT_STATUS_TAG_TYPE[status] || 'info'
const formatTime = (t) => (t ? dayjs(t).format('YYYY-MM-DD HH:mm:ss') : '-')

const formatRate = (value) => {
  const rate = Number(value)
  return Number.isFinite(rate) ? `${Math.round(rate)}%` : '-'
}

// 头部耗时口径与集详情「运行历史」一致：秒级取整，0 秒不显示成「-」
const formatDuration = (value) => {
  if (value === null || value === undefined || value === '') return '-'
  const seconds = Math.round(Number(value))
  if (!Number.isFinite(seconds) || seconds < 0) return '-'
  if (seconds === 0) return '不足 1 秒'
  if (seconds < 60) return `${seconds} 秒`
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}

// 矩阵单条耗时（毫秒）：亚秒保留毫秒，避免整列都是「0 秒」
const formatMs = (value) => {
  if (value === null || value === undefined) return '-'
  const ms = Number(value)
  if (!Number.isFinite(ms) || ms < 0) return '-'
  if (ms < 1000) return `${ms} 毫秒`
  const seconds = ms / 1000
  if (seconds < 60) return `${seconds.toFixed(1)} 秒`
  return `${Math.floor(seconds / 60)} 分 ${Math.round(seconds % 60)} 秒`
}

// ============ 聚合数据加载 ============
const report = ref(null)
const loading = ref(false)
const pollStopped = ref(false)
const pagination = reactive({ page: 1, pageSize: 20 })
let pollTimer = null
let pollFails = 0
let groupsInitialized = false

const suiteRun = computed(() => report.value?.suite_run || {})
const summary = computed(() => report.value?.summary || {})
const incomplete = computed(() => report.value?.incomplete === true)
const matrix = computed(() => report.value?.matrix || { results: [], total: 0 })
const failureGroups = computed(() => report.value?.failures?.groups || [])
// 全通过空态：仅终态且无失败/阻断（执行中不提前下结论）
const allPassed = computed(() => Boolean(report.value)
  && !incomplete.value
  && Number(summary.value.fail || 0) === 0
  && Number(summary.value.blocked || 0) === 0)

const expandedGroups = ref([])

// 默认展开有失败的分组，count=0 的组保留但折叠
const initExpandedGroups = () => {
  if (groupsInitialized) return
  groupsInitialized = true
  expandedGroups.value = failureGroups.value.filter((g) => g.count > 0).map((g) => g.reason)
}

const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const syncPolling = () => {
  if (!incomplete.value) {
    stopPolling()
    return
  }
  if (pollTimer) return
  pollFails = 0
  pollTimer = setInterval(() => fetchReport({ silent: true }), POLL_INTERVAL)
}

const fetchReport = async ({ silent = false } = {}) => {
  const gen = life.begin()
  if (!silent) loading.value = true
  try {
    const res = await getSuiteReport(
      suiteRunId.value,
      { page: pagination.page, page_size: pagination.pageSize },
      { ...(silent ? { silent: true } : {}), signal: controller.signal },
    )
    if (life.isStale(gen)) return
    report.value = res.data || null
    if (res.data?.matrix) {
      pagination.page = res.data.matrix.page || pagination.page
      pagination.pageSize = res.data.matrix.page_size || pagination.pageSize
    }
    pollFails = 0
    pollStopped.value = false
    initExpandedGroups()
    syncPolling()
  } catch {
    // 卸载取消（AbortController）不计入轮询失败
    if (life.isStale(gen)) return
    if (silent) {
      // 静默重试：连续失败达上限才停轮询，并在页内提示（拦截器已静默不弹 toast）
      pollFails += 1
      if (pollFails >= MAX_POLL_FAILS) {
        stopPolling()
        pollStopped.value = true
      }
    }
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

const handleSizeChange = () => {
  pagination.page = 1
  fetchReport()
}

const handlePageChange = () => {
  fetchReport()
}

// missing 行（报告被删除/异常）整行灰字，且不提供跳转
const rowClassName = ({ row }) => (row.missing ? 'row-missing' : '')

const goBackRuns = () => {
  router.push(`/ui-auto/projects/${projectId.value}/suites/${suiteId.value}?tab=runs`)
}

const goReport = (runId) => {
  // #116：报告详情路由带 /detail 段（原路径缺段会落到 catch-all 重定向）
  router.push(`/ui-auto/projects/${projectId.value}/reports/${runId}/detail`)
}

// ============ 失败修复闭环（US-SUITE-03） ============
const repairVisible = ref(false)
const repairElementId = ref(null)
const repairElementName = ref('')
const repairRunId = ref(null)
const mergeVisible = ref(false)
const mergeSource = ref(null)
const mergeTarget = ref(null)
const batchPickVisible = ref(false)
const batchPickItems = ref([])
// 未绑定元素簇的勾选（run_id 全局唯一）；切换报告时清空
const selectedCases = reactive(new Set())
const reportHost = computed(() => report.value?.suite_run?.host || '')

const selectedCount = (cluster) =>
  (cluster.cases || []).filter((item) => selectedCases.has(item.run_id)).length

const toggleCase = (item, checked) => {
  if (checked) selectedCases.add(item.run_id)
  else selectedCases.delete(item.run_id)
}

const selectedItems = (cluster) => (cluster.cases || [])
  .filter((item) => selectedCases.has(item.run_id))
  .map((item) => ({
    run_id: item.run_id,
    case_id: item.case_id,
    action: item.failed_step?.action || '',
    target: item.failed_step?.target || '',
    auth_profile_id: item.auth_profile_id ?? null,
    auth_profile_name: item.auth_profile_name || '无登录态',
  }))

const openRepair = (cluster) => {
  repairElementId.value = cluster.element_id
  repairElementName.value = cluster.element_name
  repairRunId.value = cluster.cases?.[0]?.run_id ?? null
  repairVisible.value = true
}

const handleMergeRequested = ({ source, target }) => {
  repairVisible.value = false
  mergeSource.value = source
  mergeTarget.value = target
  mergeVisible.value = true
}

const openBatchPick = (cluster) => {
  const items = selectedItems(cluster)
  if (!items.length) return
  batchPickItems.value = items
  batchPickVisible.value = true
}

const handleRepairApplied = () => {
  fetchReport({ silent: true })
}

const handleBatchPickDone = async (summary = {}) => {
  batchPickVisible.value = false
  selectedCases.clear()
  const updated = Number(summary?.updated_elements || 0)
  ElMessage.success(
    updated ? `批量拾取已回填 ${updated} 个元素定位，报告已刷新` : '批量拾取已完成，报告已刷新',
  )
  await fetchReport({ silent: true })
}

// 路由复用同一组件（ProjectShell 只按项目 bump key）：换运行轮次要重拉报告，不能沿用旧报告
watch([suiteRunId, suiteId], () => {
  selectedCases.clear()
  batchPickVisible.value = false
  stopPolling()
  pollFails = 0
  pollStopped.value = false
  groupsInitialized = false
  report.value = null
  pagination.page = 1
  fetchReport()
}, { immediate: false })

onMounted(() => {
  fetchReport()
})

onBeforeUnmount(stopPolling)
</script>

<style scoped>
.suite-report {
  padding: 0;
}

.header-card,
.matrix-card {
  margin-bottom: 20px;
}

.header-row {
  display: flex;
  align-items: flex-start;
  gap: 16px;
}

.header-main {
  flex: 1;
  min-width: 0;
}

.header-title {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.suite-name {
  font-size: 18px;
  font-weight: 600;
}

.header-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 20px;
  margin-top: 8px;
  font-size: 13px;
  color: var(--fg-2);
}

.header-actions {
  flex-shrink: 0;
}

.incomplete-alert,
.poll-alert {
  margin-bottom: 20px;
}

.card-header {
  display: flex;
  align-items: baseline;
  gap: 12px;
}

.card-title {
  font-weight: 600;
}

.card-hint {
  font-size: 12px;
  color: var(--muted);
}

.reason-cell {
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
  max-width: 100%;
}

.reason-label {
  flex-shrink: 0;
  color: var(--danger);
}

.reason-msg {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 12px;
}

.badge-na {
  color: var(--muted);
  font-size: 12px;
}

/* #116：失败行内联缩略图 */
.fail-thumb {
  display: block;
  margin-top: 4px;
  max-width: 120px;
  max-height: 68px;
  border: 1px solid var(--border);
  border-radius: 4px;
  cursor: pointer;
}

:deep(.el-table .row-missing) {
  color: var(--muted);
}

:deep(.el-table .row-missing .el-table__cell) {
  color: var(--muted);
}

.pagination-container {
  display: flex;
  justify-content: flex-end;
  margin-top: 16px;
}

.failure-collapse {
  border-top: none;
}

.group-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.group-label {
  font-weight: 500;
}

.group-count {
  min-width: 20px;
  padding: 0 7px;
  border-radius: var(--radius-pill);
  font-size: 12px;
  font-weight: 600;
  line-height: 18px;
  text-align: center;
  color: var(--danger);
  background: color-mix(in oklab, var(--danger) 14%, transparent);
}

.group-count--zero {
  color: var(--muted);
  background: transparent;
  border: 1px solid var(--border-soft);
}

.element-clusters {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}

.element-cluster {
  min-width: 220px;
  flex: 1 1 220px;
  padding: 10px 12px;
  border: 1px solid var(--border-soft);
  border-radius: var(--radius-sm);
  background: var(--glass-bg-2);
}

/* 未绑定元素的簇：无定位链可改，弱化展示避免误当可修复项 */
.element-cluster--unbound {
  border-style: dashed;
  opacity: 0.75;
}

.cluster-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
}

.cluster-name {
  font-size: 13px;
  font-weight: 600;
}

.cluster-source {
  margin-left: 6px;
}

.cluster-count {
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
}

.cluster-action {
  flex-shrink: 0;
  margin-left: auto;
}

.cluster-cases {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}

.cluster-cases--selectable {
  flex-direction: column;
  gap: 2px;
}

.cluster-case-check {
  height: 22px;
  margin-right: 0;
}

:deep(.cluster-case-check .el-checkbox__label) {
  font-size: 12px;
  color: var(--fg-2);
}

.cluster-case {
  font-size: 12px;
  color: var(--fg-2);
}

.cluster-case::after {
  content: "、";
  color: var(--muted);
}

.cluster-case:last-child::after {
  content: "";
}

.group-case {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 4px 0;
  font-size: 13px;
}

.group-case-name {
  flex-shrink: 0;
  font-weight: 500;
}

.group-case-step {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--danger, #f56c6c) 10%, transparent);
  color: color-mix(in srgb, var(--danger, #f56c6c) 80%, var(--fg-1, #303133));
  font-size: 12px;
  line-height: 18px;
}

.group-case-msg {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--muted);
  font-size: 12px;
}

.group-empty {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}
</style>
