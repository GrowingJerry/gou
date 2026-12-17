<template>
  <div v-loading="loading" class="plan-report">
      <!-- 头部：计划名/轮次/终态/耗时/已知问题 + 导出与返回 -->
      <el-card class="header-card">
        <div class="header-row">
          <div class="header-main">
            <div class="header-title">
              <span class="plan-name">{{ plan.name || '-' }}</span>
              <el-tag type="info" size="small">第 {{ planRun.run_no ?? '-' }} 轮</el-tag>
              <el-tag :type="runTagType(planRun.status)" size="small">
                {{ planRun.status_display || runStatusLabel(planRun.status) }}
              </el-tag>
            </div>
            <div class="header-meta">
              <span>耗时：{{ formatDuration(planRun.duration_seconds) }}</span>
              <span>已知问题：{{ knownIssues.length }} 条</span>
              <span>触发者：{{ planRun.trigger_by_name || '-' }}</span>
              <span>开始时间：{{ formatTime(planRun.started_at) }}</span>
              <span>结束时间：{{ formatTime(planRun.finished_at) }}</span>
            </div>
          </div>
          <div class="header-actions">
            <el-button
              class="export-word"
              :disabled="exportDisabled"
              :loading="exporting === 'word'"
              @click="handleExport('word')"
            >
              <el-icon><Download /></el-icon>
              导出 Word
            </el-button>
            <el-button
              class="export-pdf"
              :disabled="exportDisabled"
              :loading="exporting === 'pdf'"
              @click="handleExport('pdf')"
            >
              <el-icon><Download /></el-icon>
              导出 PDF
            </el-button>
            <el-button @click="goPlanRun">
              <el-icon><Back /></el-icon>
              返回进度页
            </el-button>
          </div>
        </div>
      </el-card>

      <!-- 非终态：本轮仍在执行，结论与计数会变，导出由后端 409 兜底 -->
      <el-alert
        v-if="incomplete"
        class="incomplete-alert"
        type="warning"
        show-icon
        :closable="false"
        title="执行中，非最终结论"
        description="本轮计划尚未结束，报告数据会随执行推进变化，暂不能导出验收报告"
      />

      <!-- 阶段概览：按用例合并重跑轮次后的最终结果 -->
      <el-card class="stages-card">
        <template #header>
          <div class="card-header">
            <span class="card-title">阶段概览</span>
            <span class="card-hint">共 {{ stages.length }} 个阶段，按用例取最后一轮结果合并</span>
          </div>
        </template>
        <div class="stage-track">
          <div v-for="stage in stages" :key="stage.stage_no" class="stage-card">
            <div class="stage-card-head">
              <span class="stage-no">{{ stage.stage_no }}</span>
              <span class="stage-name">{{ stage.name || stage.suite_name || '未命名阶段' }}</span>
              <el-tag :type="stageTagType(stage.status)" size="small" class="stage-status">
                {{ stageStatusLabel(stage.status) }}
              </el-tag>
            </div>
            <div class="stage-suite" :class="{ 'stage-suite--missing': !stage.suite }">
              {{ stage.suite_name || '测试集已删除' }}
            </div>
            <div class="stage-meta">
              <el-tag class="stage-gate" size="small" type="info" effect="plain">
                {{ stage.gate_rule_display || gateLabel(stage.gate_rule) }}
              </el-tag>
              <span>通过率：{{ formatRate(stage.pass_rate) }}</span>
            </div>
            <div class="stage-meta">
              <span>用例数：{{ stage.total ?? 0 }}</span>
              <span>通过 {{ stage.pass_count ?? 0 }}</span>
              <span>失败 {{ stage.fail_count ?? 0 }}</span>
              <span>阻断 {{ stage.blocked_count ?? 0 }}</span>
            </div>
            <div class="stage-meta">
              <span>重跑轮次：{{ stage.retry_rounds ?? 0 }}</span>
              <span>已知问题：{{ stage.known_issue_count ?? 0 }}</span>
            </div>
          </div>
          <div v-if="!stages.length" class="stage-empty">
            <el-empty description="该计划暂无阶段" />
          </div>
        </div>
      </el-card>

      <!-- 用例明细：分页由服务端完成，失败原因与已知问题标记逐条可见 -->
      <el-card class="cases-card">
        <template #header>
          <div class="card-header">
            <span class="card-title">用例明细</span>
            <span class="card-hint">共 {{ cases.total }} 条用例结果，取每个用例最后一轮执行结果</span>
          </div>
        </template>
        <el-table :data="cases.results" stripe style="width: 100%">
          <el-table-column prop="stage_no" label="阶段" width="80" align="center" />
          <el-table-column prop="case_name" label="用例名称" min-width="200" show-overflow-tooltip />
          <el-table-column label="状态" width="110" align="center">
            <template #default="{ row }">
              <el-tag :type="caseTagType(row.status)" size="small">
                {{ row.status_display || caseStatusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="触发来源" width="120" align="center">
            <template #default="{ row }">
              {{ row.trigger_source_display || row.trigger_source || '-' }}
            </template>
          </el-table-column>
          <el-table-column label="耗时" width="110" align="center">
            <template #default="{ row }">{{ formatMs(row.duration_ms) }}</template>
          </el-table-column>
          <el-table-column label="已知问题" width="110" align="center">
            <template #default="{ row }">
              <el-tag v-if="row.known_issue" type="warning" size="small">已知问题</el-tag>
              <span v-else class="badge-na">-</span>
            </template>
          </el-table-column>
          <el-table-column label="失败原因" min-width="220">
            <template #default="{ row }">
              <!-- 超长执行错误不撑破表格：概览一行 + 悬浮全文 -->
              <el-tooltip v-if="row.error_message" :content="row.error_message" placement="top">
                <span class="reason-msg">{{ row.error_message }}</span>
              </el-tooltip>
              <span v-else class="badge-na">-</span>
              <!-- #116：失败行内联首图缩略图（老客户端无 fail_screenshot 不显示）；点开跳报告详情 -->
              <img
                v-if="row.fail_screenshot && row.report_id"
                class="fail-thumb"
                :src="getReportScreenshotUrl(row.report_id, row.fail_screenshot)"
                alt="失败截图"
                @click="goCaseReport(row)"
              />
            </template>
          </el-table-column>
          <el-table-column label="操作" width="120" align="center" fixed="right">
            <template #default="{ row }">
              <el-button
                v-if="reportLink(row)"
                class="case-report-link"
                type="primary"
                link
                size="small"
                @click="goSuiteReport(row)"
              >集报告</el-button>
              <!-- #116：用例报告明细直达 -->
              <el-button
                v-if="row.report_id"
                type="primary"
                link
                size="small"
                @click="goCaseReport(row)"
              >查看报告</el-button>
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
            :total="cases.total"
            layout="total, sizes, prev, pager, next, jumper"
            @size-change="handleSizeChange"
            @current-change="handlePageChange"
          />
        </div>
      </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Back, Download } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

import { exportPlanReport, getPlanReport, getReportScreenshotUrl } from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))
const planId = computed(() => parseInt(route.params.planId))
const planRunId = computed(() => parseInt(route.params.planRunId))

const life = usePageLifecycle()

const RUN_STATUS_LABEL = {
  running: '执行中', paused: '已暂停', passed: '已通过',
  failed: '未通过', conditional: '有条件通过', aborted: '已终止',
}
const RUN_STATUS_TAG_TYPE = {
  running: 'warning', paused: 'warning', passed: 'success',
  failed: 'danger', conditional: 'warning', aborted: 'info',
}
const STAGE_STATUS_LABEL = {
  pending: '待执行', running: '执行中', passed: '已通过',
  partial: '部分通过', failed: '未通过', skipped: '已跳过',
}
const STAGE_STATUS_TAG_TYPE = {
  pending: 'info', running: 'warning', passed: 'success',
  partial: 'warning', failed: 'danger', skipped: 'info',
}
// 合并结果里的单条用例状态来自 TestReport
const CASE_STATUS_LABEL = {
  queued: '排队中', running: '执行中', success: '通过',
  failed: '失败', timeout: '超时', blocked: '前置失败',
}
const CASE_STATUS_TAG_TYPE = {
  queued: 'info', running: 'warning', success: 'success',
  failed: 'danger', timeout: 'danger', blocked: 'info',
}
const GATE_LABEL = { strict: '严格阻断', manual: '人工确认', auto: '自动放行' }

const runStatusLabel = (status) => RUN_STATUS_LABEL[status] || status || '-'
const runTagType = (status) => RUN_STATUS_TAG_TYPE[status] || 'info'
const stageStatusLabel = (status) => STAGE_STATUS_LABEL[status] || status || '-'
const stageTagType = (status) => STAGE_STATUS_TAG_TYPE[status] || 'info'
const caseStatusLabel = (status) => CASE_STATUS_LABEL[status] || status || '-'
const caseTagType = (status) => CASE_STATUS_TAG_TYPE[status] || 'info'
const gateLabel = (gate) => GATE_LABEL[gate] || gate || '-'
const formatTime = (t) => (t ? dayjs(t).format('YYYY-MM-DD HH:mm:ss') : '-')

const formatRate = (value) => {
  if (value === null || value === undefined || value === '') return '-'
  const rate = Number(value)
  return Number.isFinite(rate) ? `${Math.round(rate)}%` : '-'
}

// 头部/阶段耗时按秒取整，0 秒不显示成「-」
const formatDuration = (value) => {
  if (value === null || value === undefined || value === '') return '-'
  const seconds = Math.round(Number(value))
  if (!Number.isFinite(seconds) || seconds < 0) return '-'
  if (seconds === 0) return '不足 1 秒'
  if (seconds < 60) return `${seconds} 秒`
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}

// 用例单条耗时（毫秒）：亚秒保留毫秒，避免整列都是「0 秒」
const formatMs = (value) => {
  if (value === null || value === undefined) return '-'
  const ms = Number(value)
  if (!Number.isFinite(ms) || ms < 0) return '-'
  if (ms < 1000) return `${ms} 毫秒`
  const seconds = ms / 1000
  if (seconds < 60) return `${seconds.toFixed(1)} 秒`
  return `${Math.floor(seconds / 60)} 分 ${Math.round(seconds % 60)} 秒`
}

// ============ 报告数据 ============
const report = ref(null)
const loading = ref(false)
const exporting = ref('')
const pagination = reactive({ page: 1, pageSize: 20 })

const planRun = computed(() => report.value?.plan_run || {})
const plan = computed(() => report.value?.plan || {})
const stages = computed(() => report.value?.stages || [])
const knownIssues = computed(() => report.value?.known_issues || [])
const cases = computed(() => report.value?.cases || { results: [], total: 0 })
// 非终态：本轮未结束，页面提示「非最终结论」且禁用导出（后端 409 兜底）
const incomplete = computed(() => report.value?.incomplete === true)
const exportDisabled = computed(() => incomplete.value || !report.value || Boolean(exporting.value))

// 用例按阶段取集 id：报告明细只带 last_suite_run_id，跳转需阶段集
const stageByNo = computed(() => new Map(stages.value.map((stage) => [stage.stage_no, stage])))

const reportLink = (row) => {
  const stage = stageByNo.value.get(row.stage_no)
  if (!stage?.suite || !row.last_suite_run_id) return ''
  return `/ui-auto/projects/${projectId.value}/suites/${stage.suite}/runs/${row.last_suite_run_id}`
}

const fetchReport = async () => {
  const gen = life.begin()
  loading.value = true
  try {
    const res = await getPlanReport(planRunId.value, {
      page: pagination.page,
      page_size: pagination.pageSize,
    })
    if (life.isStale(gen)) return
    report.value = res.data || null
    if (res.data?.cases) {
      pagination.page = res.data.cases.page || pagination.page
      pagination.pageSize = res.data.cases.page_size || pagination.pageSize
    }
  } catch {
    // 接口错误由全局拦截器统一提示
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

// ============ 导出（blob 下载，与报告中心导出同范式） ============
const handleExport = async (format) => {
  if (!format || exportDisabled.value) return
  exporting.value = format
  try {
    const blob = await exportPlanReport(planRunId.value, format)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `plan_run_${planRunId.value}_${dayjs().format('YYYYMMDD_HHmmss')}.${format === 'pdf' ? 'pdf' : 'docx'}`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(link.href)
    ElMessage.success('导出成功')
  } catch {
    // 错误提示由全局拦截器统一处理
  } finally {
    exporting.value = ''
  }
}

// ============ 跳转 ============
const goPlanRun = () => {
  router.push(`/ui-auto/projects/${projectId.value}/plans/${planId.value}/runs/${planRunId.value}`)
}

const goSuiteReport = (row) => {
  const target = reportLink(row)
  if (target) router.push(target)
}

// #116：用例报告明细直达
const goCaseReport = (row) => {
  if (row.report_id) {
    router.push(`/ui-auto/projects/${projectId.value}/reports/${row.report_id}/detail`)
  }
}

onMounted(() => {
  fetchReport()
})
</script>

<style scoped>
.plan-report {
  padding: 0;
}

.header-card,
.stages-card,
.cases-card {
  margin-bottom: 20px;
}

.incomplete-alert {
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

.plan-name {
  font-size: 20px;
  font-weight: 600;
}

.header-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 20px;
  margin-top: 10px;
  font-size: 13px;
  color: var(--fg-2);
}

.header-actions {
  flex-shrink: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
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

.stage-track {
  display: flex;
  flex-wrap: wrap;
  align-items: stretch;
  gap: 14px;
}

.stage-card {
  flex: 1 1 220px;
  min-width: 220px;
  max-width: 320px;
  padding: 14px 16px;
  border-radius: 14px;
  background: linear-gradient(152deg, var(--glass-bg) 0%, var(--glass-bg-2) 100%);
  border: 1px solid var(--glass-border);
  backdrop-filter: blur(var(--glass-blur)) saturate(175%);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(175%);
  box-shadow: var(--glass-shadow);
}

.stage-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.stage-no {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  flex: none;
  border-radius: 50%;
  font-size: 12px;
  font-weight: 600;
  color: var(--accent-on);
  background: var(--accent);
}

.stage-name {
  flex: 1;
  min-width: 0;
  font-size: 14px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage-status {
  flex: none;
}

.stage-suite {
  margin-top: 10px;
  font-size: 13px;
  color: var(--fg-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage-suite--missing {
  color: var(--danger);
  font-weight: 600;
}

.stage-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin-top: 6px;
  font-size: 12px;
  color: var(--muted);
}

.stage-gate {
  flex: none;
}

.stage-empty {
  flex: 1;
  min-width: 320px;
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

.reason-msg {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--danger);
}

.pagination-container {
  display: flex;
  justify-content: flex-end;
  margin-top: 16px;
}

/* ══ 深色覆盖（html.dark：仅追加覆盖段，浅色零改动；颜色走 glass token） ══ */
html.dark .header-meta,
html.dark .stage-meta {
  color: var(--muted);
}

html.dark .stage-suite {
  color: var(--fg-2);
}
</style>
