<template>
  <div v-loading="loading" class="plan-run-detail">
      <!-- 静默轮询连续失败达上限：停止自动刷新并在页内明示，避免把旧数据当最新 -->
      <el-alert
        v-if="pollStopped"
        class="poll-alert"
        type="error"
        show-icon
        :closable="false"
        title="自动刷新已停止"
        description="连续 3 次查询失败，请刷新页面重试"
      />

      <!-- 头部：计划名/轮次/状态/阶段进度/耗时/触发者 + 终止/验收报告 -->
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
              <span>阶段：{{ planRun.current_stage_no ?? '-' }} / {{ totalStages }}</span>
              <span>耗时：{{ formatDuration(planRun.duration_seconds) }}</span>
              <span>触发者：{{ planRun.trigger_by_name || '-' }}</span>
              <span>开始时间：{{ formatTime(planRun.started_at) }}</span>
            </div>
          </div>
          <div class="header-actions">
            <!-- 终态才出验收报告；执行中/暂停可终止（终止≠失败，见终止确认弹窗） -->
            <el-button v-if="isTerminal" type="primary" class="report-entry" @click="goPlanReport">
              <el-icon><Document /></el-icon>
              验收报告
            </el-button>
            <el-button v-if="canAbort" type="danger" plain @click="openAbortDialog">
              终止
            </el-button>
            <el-button @click="goPlan">
              <el-icon><Back /></el-icon>
              返回计划
            </el-button>
          </div>
        </div>
        <!-- 失败原因留痕：后端在阶段集被删/门禁阻断/派发异常时写入 error -->
        <el-alert
          v-if="showError"
          class="error-alert"
          type="error"
          show-icon
          :closable="false"
          title="本轮执行未通过"
          :description="planRun.error"
        />
      </el-card>

      <!-- 阶段进度：flex 自动换行，当前阶段高亮 -->
      <el-card class="stages-card">
        <template #header>
          <div class="card-header">
            <span class="card-title">阶段进度</span>
            <span class="card-hint">共 {{ stages.length }} 个阶段，按顺序串行执行</span>
          </div>
        </template>
        <div class="stage-track">
          <div
            v-for="stage in stages"
            :key="stage.stage_no"
            class="stage-card"
            :class="{ 'stage-card--current': isCurrentStage(stage) }"
          >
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
              <span>通过率：{{ stageRate(stage) }}</span>
            </div>
            <div class="stage-meta">
              <span>用例数：{{ stage.total ?? 0 }}</span>
              <span>耗时：{{ stageDuration(stage) }}</span>
            </div>
          </div>
          <div v-if="!stages.length" class="stage-empty">
            <el-empty description="该计划暂无阶段" />
          </div>
        </div>
      </el-card>

      <!-- 当前阶段计数：总/通过/失败/阻断 + 通过率 + 耗时 +（有重跑时）轮次与进度 -->
      <el-card v-if="currentStage" class="current-card">
        <template #header>
          <div class="card-header">
            <span class="card-title">
              当前阶段：{{ currentStage.name || currentStage.suite_name || `第 ${currentStage.stage_no} 阶段` }}
            </span>
            <span class="card-hint">{{ currentStage.gate_rule_display || gateLabel(currentStage.gate_rule) }}</span>
          </div>
        </template>
        <div class="metric-row">
          <div class="metric">
            <span class="metric-value">{{ currentStage.total ?? 0 }}</span>
            <span class="metric-label">总用例</span>
          </div>
          <div class="metric metric--pass">
            <span class="metric-value">{{ currentStage.pass_count ?? 0 }}</span>
            <span class="metric-label">通过</span>
          </div>
          <div class="metric metric--fail">
            <span class="metric-value">{{ currentStage.fail_count ?? 0 }}</span>
            <span class="metric-label">失败</span>
          </div>
          <div class="metric">
            <span class="metric-value">{{ currentStage.blocked_count ?? 0 }}</span>
            <span class="metric-label">阻断</span>
          </div>
          <div class="metric">
            <span class="metric-value">{{ formatRate(currentStage.pass_rate) }}</span>
            <span class="metric-label">通过率</span>
          </div>
          <div class="metric">
            <span class="metric-value">{{ formatDuration(currentStage.duration) }}</span>
            <span class="metric-label">耗时</span>
          </div>
          <div v-if="currentRetryRounds" class="metric">
            <span class="metric-value">{{ currentRetryRounds }}</span>
            <span class="metric-label">重跑轮次</span>
          </div>
        </div>
        <!-- 重跑进行中：状态与计数（retry_active 期间保持轮询，结束后自动刷新合并结果） -->
        <div v-if="retryActive" class="retry-progress">
          <span class="retry-progress-title">重跑进行中</span>
          <el-tag :type="retryTagType(retryActive.status)" size="small">
            {{ retryActive.status_display || retryStatusLabel(retryActive.status) }}
          </el-tag>
          <span>第 {{ retryActive.run_no ?? '-' }} 轮</span>
          <span>通过 {{ retryActive.pass_count ?? 0 }} / {{ retryActive.total ?? 0 }}</span>
          <span>失败 {{ retryActive.fail_count ?? 0 }}</span>
          <span>阻断 {{ retryActive.blocked_count ?? 0 }}</span>
          <span v-if="retryActive.trigger_source_display">
            触发来源：{{ retryActive.trigger_source_display }}
          </span>
        </div>
        <div class="current-actions">
          <el-button
            v-if="currentStage.suite_run_id"
            type="primary"
            @click="goReport"
          >查看完整报告</el-button>
          <span v-else class="card-hint">该阶段暂无执行记录</span>
        </div>
      </el-card>

      <!-- 人工门禁待办：paused 时等待放行（可重跑失败项或带条件继续） -->
      <el-card v-if="gatePending" class="gate-card">
        <template #header>
          <div class="card-header">
            <span class="card-title">等待人工确认</span>
            <el-tag type="warning" size="small">阶段 {{ gatePending.stage_no }} 已完成</el-tag>
          </div>
        </template>
        <p class="gate-summary">
          阶段「{{ gatePending.name || `第 ${gatePending.stage_no} 阶段` }}」本轮结果：通过
          {{ gatePending.pass_count ?? 0 }} / {{ gatePending.total ?? 0 }} 条用例，{{
            gatePending.passed ? '已达到门禁要求' : '未全部通过'
          }}。
        </p>
        <!-- 失败/阻断清单：重跑与带条件继续的逐条依据 -->
        <div v-if="failedCases.length" class="gate-failures">
          <div class="gate-failures-head">
            <span class="gate-failures-title">未通过用例（{{ failedCases.length }}）</span>
            <span class="card-hint">
              {{ retryableFailures.length
                ? '可重跑失败项，或逐条标记为已知问题后带条件继续'
                : '失败用例已删除，无法重跑或登记已知问题' }}
            </span>
          </div>
          <ul class="gate-failure-list">
            <li v-for="(item, index) in failedCases" :key="index" class="gate-failure-item">
              <span class="failure-name">{{ item.case_name || `用例 ${item.case_id}` }}</span>
              <el-tag :type="caseTagType(item.status)" size="small">
                {{ item.status_display || caseStatusLabel(item.status) }}
              </el-tag>
              <el-tag v-if="item.case_id == null" type="info" size="small">已删除用例</el-tag>
            </li>
          </ul>
        </div>
        <p v-if="hasUnmarkableFailures" class="gate-deleted-hint">
          存在已删除用例的失败项，无法登记已知问题；请重跑或终止本轮。
        </p>
        <p class="gate-hint">
          确认后{{ hasNextStage ? '进入下一阶段' : '结束本轮并结算计划结果' }}。
        </p>
        <div class="gate-actions">
          <el-button
            type="primary"
            :loading="continuing"
            :disabled="retryBusy"
            @click="handleContinue"
          >
            继续
          </el-button>
          <el-button
            v-if="retryableFailures.length"
            :disabled="retryBusy || hasUnmarkableFailures"
            @click="openConditionalDialog"
          >
            带条件继续
          </el-button>
          <el-button
            v-if="retryableFailures.length"
            type="warning"
            plain
            :disabled="retryBusy"
            @click="openRetryDialog"
          >
            重跑失败项
          </el-button>
          <el-button type="danger" plain @click="openAbortDialog">终止</el-button>
          <span v-if="retryBusy" class="retry-busy">重跑进行中，门禁动作暂不可用</span>
        </div>
      </el-card>

      <!-- P-2 重跑确认：列失败/阻断用例，说明只重跑子集且门禁仍停留 -->
      <el-dialog
        v-model="retryDialogVisible"
        title="重跑失败项"
        width="560px"
        :close-on-click-modal="false"
      >
        <p class="dialog-tip">
          仅重跑当前阶段的 {{ retryableFailures.length }} 条未通过用例，其余用例结果保持不变；
          重跑结束后阶段仍停留在门禁，需再次确认放行。
        </p>
        <ul class="dialog-case-list">
          <li v-for="(item, index) in retryableFailures" :key="index" class="dialog-case-item">
            <span class="failure-name">{{ item.case_name || `用例 ${item.case_id}` }}</span>
            <el-tag :type="caseTagType(item.status)" size="small">
              {{ item.status_display || caseStatusLabel(item.status) }}
            </el-tag>
          </li>
        </ul>
        <p v-if="hasUnmarkableFailures" class="dialog-hint">
          已删除用例的失败项无法重跑，请通过终止结束本轮。
        </p>
        <template #footer>
          <el-button @click="retryDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="retrying" @click="handleRetryFailed">
            开始重跑
          </el-button>
        </template>
      </el-dialog>

      <!-- P-3 带条件继续：逐条勾选「已知问题」，未全勾禁用提交 -->
      <el-dialog
        v-model="conditionalDialogVisible"
        title="带条件继续"
        width="560px"
        :close-on-click-modal="false"
      >
        <p class="dialog-tip">
          逐条勾选确认后，这些用例会记为「已知问题」，本轮按有条件通过结算；
          未勾选的失败项仍会导致计划未通过。
        </p>
        <div class="dialog-case-list">
          <div v-for="(item, index) in retryableFailures" :key="index" class="dialog-case-item">
            <span class="failure-name">{{ item.case_name || `用例 ${item.case_id}` }}</span>
            <el-tag :type="caseTagType(item.status)" size="small">
              {{ item.status_display || caseStatusLabel(item.status) }}
            </el-tag>
            <el-checkbox
              class="known-check"
              :model-value="conditionalChecked.includes(item.case_id)"
              @change="(checked) => toggleKnown(item.case_id, checked)"
            >
              已知问题
            </el-checkbox>
          </div>
        </div>
        <p v-if="hasUnmarkableFailures" class="dialog-hint">
          存在已删除用例的失败项，无法登记已知问题；请改用重跑或终止。
        </p>
        <p v-else-if="!allKnownChecked" class="dialog-hint">需逐条勾选全部失败用例后才能提交</p>
        <template #footer>
          <el-button @click="conditionalDialogVisible = false">取消</el-button>
          <el-button
            type="primary"
            :disabled="!allKnownChecked || hasUnmarkableFailures"
            :loading="conditionalSubmitting"
            @click="handleContinueConditional"
          >
            提交
          </el-button>
        </template>
      </el-dialog>

      <!-- P-4 终止确认：语义说明（终止≠失败、已在跑用例仅留历史） -->
      <el-dialog
        v-model="abortDialogVisible"
        title="终止本轮执行"
        width="520px"
        :close-on-click-modal="false"
      >
        <p class="dialog-tip">
          终止会立即结束本轮计划并记为「已终止」，与「未通过」的结算口径不同，也不会触发下一阶段。
        </p>
        <p class="dialog-tip">
          已在执行的用例不会被中断，其结果仅作为历史留存，不影响本轮结论。
        </p>
        <template #footer>
          <el-button @click="abortDialogVisible = false">取消</el-button>
          <el-button type="danger" :loading="aborting" @click="handleAbort">确认终止</el-button>
        </template>
      </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Back, Document } from '@element-plus/icons-vue'

import {
  abortPlanRun, continueConditionalPlanRun, continuePlanRun, getPlanRun, retryFailedPlanRun,
} from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))
const planId = computed(() => parseInt(route.params.planId))
const planRunId = computed(() => parseInt(route.params.planRunId))

const life = usePageLifecycle()
// 页面级 AbortController：轮询与首屏共用，卸载时取消在途请求
let controller = life.newController()

const RUN_STATUS_LABEL = {
  running: '执行中', paused: '已暂停', passed: '已通过',
  failed: '未通过', conditional: '有条件通过', aborted: '已终止',
}
const RUN_STATUS_TAG_TYPE = {
  running: 'warning', paused: 'warning', passed: 'success',
  failed: 'danger', conditional: 'warning', aborted: 'info',
}
// 阶段状态与后端 build_plan_run_payload 映射一致（queued/running 的集运行统一为 running）
const STAGE_STATUS_LABEL = {
  pending: '待执行', running: '执行中', passed: '已通过',
  partial: '部分通过', failed: '未通过', skipped: '已跳过',
}
const STAGE_STATUS_TAG_TYPE = {
  pending: 'info', running: 'warning', passed: 'success',
  partial: 'warning', failed: 'danger', skipped: 'info',
}
// 重跑轮次是独立 SuiteRun（trigger_source=retry），状态口径同单轮集运行
const RETRY_STATUS_LABEL = {
  queued: '排队中', running: '执行中', success: '已通过', failed: '未通过', partial: '部分通过',
}
const RETRY_STATUS_TAG_TYPE = {
  queued: 'info', running: 'warning', success: 'success', failed: 'danger', partial: 'warning',
}
// 门禁失败清单的用例状态来自 TestReport（failed/timeout/blocked）
const CASE_STATUS_LABEL = {
  success: '通过', failed: '失败', timeout: '超时', blocked: '阻断',
}
const CASE_STATUS_TAG_TYPE = {
  success: 'success', failed: 'danger', timeout: 'danger', blocked: 'warning',
}
const GATE_LABEL = { strict: '严格阻断', manual: '人工确认', auto: '自动放行' }
// 终态不可再终止、可出验收报告；running/paused 是唯一可终止态（与后端 CAS 一致）
const TERMINAL_STATUSES = ['passed', 'failed', 'conditional', 'aborted']
const ABORTABLE_STATUSES = ['running', 'paused']
const POLL_INTERVAL = 3000
const MAX_POLL_FAILS = 3

const runStatusLabel = (status) => RUN_STATUS_LABEL[status] || status || '-'
const runTagType = (status) => RUN_STATUS_TAG_TYPE[status] || 'info'
const stageStatusLabel = (status) => STAGE_STATUS_LABEL[status] || status || '-'
const stageTagType = (status) => STAGE_STATUS_TAG_TYPE[status] || 'info'
const retryStatusLabel = (status) => RETRY_STATUS_LABEL[status] || status || '-'
const retryTagType = (status) => RETRY_STATUS_TAG_TYPE[status] || 'info'
const caseStatusLabel = (status) => CASE_STATUS_LABEL[status] || status || '-'
const caseTagType = (status) => CASE_STATUS_TAG_TYPE[status] || 'info'
const gateLabel = (gate) => GATE_LABEL[gate] || gate || '-'
const formatTime = (t) => (t ? new Date(t).toLocaleString('zh-CN', { hour12: false }) : '-')

const formatRate = (value) => {
  if (value === null || value === undefined || value === '') return '-'
  const rate = Number(value)
  return Number.isFinite(rate) ? `${Math.round(rate)}%` : '-'
}

// 耗时为秒；0 秒不显示成「-」，进行中且后端未给耗时也显示「-」
const formatDuration = (value) => {
  if (value === null || value === undefined || value === '') return '-'
  const seconds = Math.round(Number(value))
  if (!Number.isFinite(seconds) || seconds < 0) return '-'
  if (seconds === 0) return '不足 1 秒'
  if (seconds < 60) return `${seconds} 秒`
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}

// 未派发的阶段后端给 0/0.0 默认值，展示成「-」避免被读成「0 秒 / 0%」
const stageRate = (stage) => (stage.suite_run_id ? formatRate(stage.pass_rate) : '-')
const stageDuration = (stage) => (stage.suite_run_id ? formatDuration(stage.duration) : '-')

// ============ 进度数据（A-2 快照） ============
const payload = ref(null)
const loading = ref(false)
const pollStopped = ref(false)
const continuing = ref(false)
let pollTimer = null
let pollFails = 0

const planRun = computed(() => payload.value?.plan_run || {})
const plan = computed(() => payload.value?.plan || {})
const stages = computed(() => payload.value?.stages || [])
const gatePending = computed(() => payload.value?.gate_pending || null)
const retryActive = computed(() => payload.value?.retry_active || null)
const failedCases = computed(() => gatePending.value?.failed_cases || [])
// 用例已删除（case_id 为空）的失败项不可重跑/登记已知问题：单列提示，动作只针对可操作项
const retryableFailures = computed(() => failedCases.value.filter(
  (item) => item.case_id !== null && item.case_id !== undefined))
const hasUnmarkableFailures = computed(() => failedCases.value.some(
  (item) => item.case_id === null || item.case_id === undefined))
const retryBusy = computed(() => Boolean(retryActive.value))
const totalStages = computed(() => plan.value.stage_count ?? stages.value.length)
const currentStageNo = computed(() => planRun.value.current_stage_no ?? null)
const currentStage = computed(() =>
  stages.value.find((stage) => stage.stage_no === currentStageNo.value) || null)
const currentRetryRounds = computed(() => Number(currentStage.value?.retry_rounds || 0))
const hasNextStage = computed(() =>
  stages.value.some((stage) => stage.stage_no > (currentStageNo.value ?? 0)))
const isTerminal = computed(() => TERMINAL_STATUSES.includes(planRun.value.status))
const canAbort = computed(() => ABORTABLE_STATUSES.includes(planRun.value.status))
const showError = computed(() =>
  planRun.value.status === 'failed' && Boolean(planRun.value.error))
// 执行中，或暂停但有重跑在跑 → 需要轮询；人工门禁本身靠用户操作推进，不轮询
const shouldPoll = computed(() => planRun.value.status === 'running' || retryBusy.value)

// 当前阶段高亮：暂停/执行中以及终态都指向本轮停住的阶段
const isCurrentStage = (stage) =>
  currentStageNo.value !== null && stage.stage_no === currentStageNo.value

const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const syncPolling = () => {
  if (!shouldPoll.value) {
    stopPolling()
    return
  }
  if (pollTimer) return
  pollFails = 0
  pollTimer = setInterval(() => fetchRun({ silent: true }), POLL_INTERVAL)
}

const fetchRun = async ({ silent = false } = {}) => {
  const gen = life.begin()
  if (!silent) loading.value = true
  try {
    const res = await getPlanRun(planRunId.value,
      { ...(silent ? { silent: true } : {}), signal: controller.signal })
    if (life.isStale(gen)) return
    payload.value = res.data || null
    pollFails = 0
    pollStopped.value = false
    syncPolling()
  } catch {
    // 卸载/换轮次取消（AbortController）不计入轮询失败
    if (life.isStale(gen)) return
    if (silent) {
      // 静默重试：连续失败达上限才停轮询并页内提示（拦截器已静默不弹 toast）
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

// 人工门禁放行：成功后重新拉快照（下一阶段可能已派发）；409 等错误由拦截器提示
const handleContinue = async () => {
  if (continuing.value) return
  continuing.value = true
  try {
    await continuePlanRun(planRunId.value)
  } catch {
    return
  } finally {
    continuing.value = false
  }
  ElMessage.success('已继续执行')
  await fetchRun()
}

// ============ 门禁动作（US-PLAN-03） ============
const retryDialogVisible = ref(false)
const retrying = ref(false)
const conditionalDialogVisible = ref(false)
const conditionalSubmitting = ref(false)
const conditionalChecked = ref([])
const abortDialogVisible = ref(false)
const aborting = ref(false)

// 带条件继续要求逐条确认，全部可操作失败项勾选后才允许提交
const allKnownChecked = computed(() => retryableFailures.value.length > 0
  && retryableFailures.value.every((item) => conditionalChecked.value.includes(item.case_id)))

const openRetryDialog = () => {
  retryDialogVisible.value = true
}

const openConditionalDialog = () => {
  conditionalChecked.value = []
  conditionalDialogVisible.value = true
}

const openAbortDialog = () => {
  abortDialogVisible.value = true
}

const toggleKnown = (caseId, checked) => {
  conditionalChecked.value = checked
    ? [...new Set([...conditionalChecked.value, caseId])]
    : conditionalChecked.value.filter((id) => id !== caseId)
}

// 重跑失败项：仅重跑当前阶段失败/blocked 子集；成功后重拉快照（retry_active 期间继续轮询）
const handleRetryFailed = async () => {
  if (retrying.value) return
  retrying.value = true
  try {
    await retryFailedPlanRun(planRunId.value)
    retryDialogVisible.value = false
  } catch {
    return
  } finally {
    retrying.value = false
  }
  ElMessage.success('已开始重跑失败项')
  await fetchRun()
}

// 带条件继续：提交勾选的全部失败用例为已知问题；缺项/多项由后端 400 拦下
const handleContinueConditional = async () => {
  if (!allKnownChecked.value || conditionalSubmitting.value) return
  conditionalSubmitting.value = true
  try {
    await continueConditionalPlanRun(planRunId.value, [...conditionalChecked.value])
    conditionalDialogVisible.value = false
  } catch {
    return
  } finally {
    conditionalSubmitting.value = false
  }
  ElMessage.success('已带条件继续')
  await fetchRun()
}

// 终止：本轮立即收口为 aborted，在跑的用例结果只作历史
const handleAbort = async () => {
  if (aborting.value) return
  aborting.value = true
  try {
    await abortPlanRun(planRunId.value)
    abortDialogVisible.value = false
  } catch {
    return
  } finally {
    aborting.value = false
  }
  ElMessage.success('已终止本轮执行')
  await fetchRun()
}

// ============ 跳转 ============
const goPlan = () => {
  router.push(`/ui-auto/projects/${projectId.value}/plans/${planId.value}`)
}

const goReport = () => {
  const stage = currentStage.value
  if (!stage?.suite_run_id || !stage?.suite) return
  router.push(`/ui-auto/projects/${projectId.value}/suites/${stage.suite}/runs/${stage.suite_run_id}`)
}

const goPlanReport = () => {
  router.push(`/ui-auto/projects/${projectId.value}/plans/${planId.value}/runs/${planRunId.value}/report`)
}

onMounted(() => {
  fetchRun()
})

// 同一路由换 runId（例如从运行历史连点不同轮次）需重拉并重置轮询计数与弹窗
watch(planRunId, () => {
  controller = life.newController()
  stopPolling()
  payload.value = null
  pollStopped.value = false
  pollFails = 0
  retryDialogVisible.value = false
  conditionalDialogVisible.value = false
  abortDialogVisible.value = false
  fetchRun()
})

onBeforeUnmount(stopPolling)
</script>

<style scoped>
.plan-run-detail {
  padding: 0;
}

.header-card,
.stages-card,
.current-card,
.gate-card {
  margin-bottom: 20px;
}

.poll-alert {
  margin-bottom: 20px;
}

.error-alert {
  margin-top: 16px;
  margin-bottom: 0;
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

/* 阶段卡：flex 自动换行（阶段数通常 ≤8，换行不丢信息） */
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
  transition: border-color var(--motion-base) var(--ease-standard),
              box-shadow var(--motion-base) var(--ease-standard);
}

/* 当前阶段：主色描边 + 外发光，深浅色都由 token 决定 */
.stage-card--current {
  border-color: var(--accent);
  box-shadow:
    0 0 0 2px color-mix(in oklab, var(--accent) 26%, transparent),
    var(--glass-shadow);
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

.metric-row {
  display: flex;
  flex-wrap: wrap;
  gap: 12px;
}

.metric {
  flex: 1 1 100px;
  min-width: 100px;
  padding: 12px 14px;
  border-radius: var(--radius-md);
  background: var(--glass-bg-2);
  border: 1px solid var(--border-soft);
}

.metric-value {
  display: block;
  font-size: 20px;
  font-weight: 600;
  color: var(--fg);
}

.metric-label {
  display: block;
  margin-top: 4px;
  font-size: 12px;
  color: var(--muted);
}

.metric--pass .metric-value {
  color: var(--success);
}

.metric--fail .metric-value {
  color: var(--danger);
}

.retry-progress {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
  margin-top: 14px;
  padding: 10px 12px;
  border-radius: var(--radius-sm);
  border: 1px dashed color-mix(in oklab, var(--accent) 45%, transparent);
  background: var(--glass-bg-2);
  font-size: 12px;
  color: var(--fg-2);
}

.retry-progress-title {
  font-weight: 600;
  color: var(--accent);
}

.current-actions {
  margin-top: 16px;
}

.gate-summary {
  margin: 0;
  font-size: 14px;
  color: var(--fg-2);
}

.gate-failures {
  margin-top: 14px;
  padding: 12px 14px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-soft);
  background: var(--glass-bg-2);
}

.gate-failures-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 10px;
}

.gate-failures-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--danger);
}

.gate-failure-list,
.dialog-case-list {
  margin: 10px 0 0;
  padding: 0;
  list-style: none;
}

.gate-failure-item,
.dialog-case-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 4px 0;
  font-size: 13px;
}

.failure-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gate-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.gate-deleted-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--danger);
}

.gate-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-top: 16px;
}

.retry-busy {
  font-size: 12px;
  color: var(--warn);
}

.dialog-tip {
  margin: 0 0 8px;
  font-size: 13px;
  color: var(--fg-2);
}

.dialog-hint {
  margin: 10px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.known-check {
  flex-shrink: 0;
  height: 22px;
  margin-right: 0;
}

/* ══ 深色覆盖（html.dark：仅追加覆盖段，浅色零改动；颜色走 glass token） ══ */
html.dark .header-meta,
html.dark .stage-meta {
  color: var(--muted);
}

html.dark .stage-suite,
html.dark .gate-summary,
html.dark .dialog-tip,
html.dark .retry-progress {
  color: var(--fg-2);
}
</style>
