<template>
  <div v-loading="loading" class="report-detail">
    <el-empty v-if="!loading && detailError === 'not-found' && !reportDetail" description="报告不存在" />
    <el-result
      v-else-if="!loading && detailError === 'load-failed' && !reportDetail"
      icon="error"
      title="报告加载失败"
      subTitle="请检查网络连接或稍后重试"
    >
      <template #extra>
        <el-button type="primary" @click="fetchDetail">重试</el-button>
      </template>
    </el-result>
    <template v-else>
      <!-- 元信息卡：标题行（用例名 + 状态 + 操作）+ 统计条 -->
      <el-card class="meta-card">
        <div class="meta-header">
          <div class="meta-title">
            <span class="case-name">{{ reportDetail?.case_name || '-' }}</span>
            <el-tag :type="statusTagType(reportDetail?.status)" size="small">
              {{ statusLabel(reportDetail?.status) }}
            </el-tag>
            <!-- #50：被用户主动终止的报告（后端 aborted=true）在状态旁透出灰色标签 -->
            <el-tag v-if="reportDetail?.aborted === true" type="info" size="small">用户终止</el-tag>
          </div>
          <div class="meta-actions">
            <router-link v-if="reportDetail?.artifact_id" :to="{ path: '/test-reports', query: { project: projectId, record: reportDetail.artifact_id } }">统一报告详情</router-link>
            <el-button @click="goBack">返回列表</el-button>
            <a
              v-if="reportDetail?.html_url"
              :href="reportDetail.html_url"
              download
            >
              <el-button type="success">
                <el-icon><Download /></el-icon>
                下载 HTML 报告
              </el-button>
            </a>
            <el-button type="warning" :loading="exporting" @click="handleExportWord">
              <el-icon><Download /></el-icon>
              导出 Word 报告
            </el-button>
            <!-- #50：queued/running 报告可主动终止（按失败收口），终态不展示 -->
            <el-button
              v-if="canAbort"
              type="danger"
              :loading="aborting"
              @click="handleAbort"
            >终止执行</el-button>
            <el-button type="primary" @click="refreshDetail">刷新</el-button>
          </div>
        </div>
        <div class="stat-strip">
          <div class="stat-chip">
            <label>执行环境</label><span class="chip-value">{{ reportDetail?.host || '-' }}</span>
          </div>
          <div class="stat-chip">
            <label>总计</label><span class="chip-value">{{ reportDetail?.total ?? 0 }}</span>
          </div>
          <div class="stat-chip">
            <label>通过</label><span class="chip-value pass-count">{{ reportDetail?.passed ?? 0 }}</span>
          </div>
          <div class="stat-chip">
            <label>失败</label><span class="chip-value fail-count">{{ reportDetail?.failed ?? 0 }}</span>
          </div>
          <div class="stat-chip">
            <label>开始时间</label><span class="chip-value">{{ formatDate(reportDetail?.started_at) }}</span>
          </div>
          <div class="stat-chip">
            <label>结束时间</label><span class="chip-value">{{ formatDate(reportDetail?.finished_at) }}</span>
          </div>
        </div>
      </el-card>

      <el-collapse class="diagnostic-card">
        <el-collapse-item title="技术诊断" name="diagnostic">
          <el-descriptions :column="1" border>
            <el-descriptions-item label="执行进程 PID">{{ reportDetail?.run_pid ?? '-' }}</el-descriptions-item>
            <el-descriptions-item label="原始 HTML 路径">
              <a
                v-if="reportDetail?.html_url"
                :href="reportDetail.html_url"
                target="_blank"
                rel="noopener"
              >{{ reportDetail.html_path || '-' }}</a>
              <span v-else>{{ reportDetail?.html_path || '-' }}</span>
            </el-descriptions-item>
          </el-descriptions>
        </el-collapse-item>
      </el-collapse>

      <!-- 失败原因（error_info）：客户端未回传/异常退出时报告可能无 HTML 且统计为空，
           原因只在结构化字段里，必须显式展示，避免页面只剩一个「失败」 -->
      <el-alert
        v-if="failureReason"
        class="failure-alert"
        type="error"
        :closable="false"
        show-icon
        title="失败原因"
        :description="failureReason"
      />

      <!-- 前置执行留痕（US-REUSE-01）：有 pre_runs 才渲染；blocked 报告整块红边并展示失败原因 -->
      <el-card
        v-if="reportDetail?.pre_runs?.length"
        class="pre-card"
        :class="{ 'pre-card--blocked': reportDetail?.status === 'blocked' }"
      >
        <template #header>
          <span class="pre-title">前置执行</span>
        </template>
        <div v-for="pre in reportDetail.pre_runs" :key="pre.run_id ?? pre.case_id" class="pre-item">
          <div class="pre-item-head">
            <span class="pre-name">{{ pre.name || `用例 #${pre.case_id}` }}</span>
            <el-tag :type="preStatusTagType(pre.status)" size="small">{{ statusLabel(pre.status) }}</el-tag>
            <router-link
              v-if="pre.run_id"
              class="pre-link"
              :to="`/ui-auto/projects/${projectId}/reports/${pre.run_id}/detail`"
            >查看报告 #{{ pre.run_id }}</router-link>
          </div>
          <div v-if="pre.error" class="pre-error">{{ pre.error }}</div>
        </div>
      </el-card>

      <!-- 登录态失效引导（US-AUTH-02：报告 HTML 检出 auth_inject 失败标记时展示） -->
      <el-alert
        v-if="authInvalid"
        class="auth-alert"
        type="warning"
        show-icon
        :closable="false"
      >
        <template #title>
          <div class="auth-alert-body">
            <span>
              检测到登录态失效：执行时首次导航被重定向回登录页（步骤 auth_inject 失败）。
              <span v-if="refreshHint" class="refresh-hint">{{ refreshHint }}</span>
            </span>
            <el-tooltip
              :disabled="!!authProfileId"
              content="未获取到该用例绑定的登录态，无法一键刷新"
              placement="top"
            >
              <span>
                <el-button
                  type="warning"
                  size="small"
                  :disabled="!authProfileId"
                  :loading="refreshing"
                  @click="handleRefreshAuth"
                >刷新登录态</el-button>
              </span>
            </el-tooltip>
          </div>
        </template>
      </el-alert>

      <!-- 自愈候选（US-REPAIR-03：执行期自愈失败留痕的相似定位候选，支持一键改库）。
           无留痕/拉取失败不渲染；改库成功后该条标记已采纳灰显禁用（#44：不消失，刷新后由
           后端 applied_at 持久化维持，不再误导重复改库） -->
      <el-card v-if="healCandidates.length" class="heal-card">
        <template #header>
          <span class="heal-title">自愈候选</span>
        </template>
        <div
          v-for="item in healCandidates"
          :key="item.id"
          class="heal-item"
          :class="{ 'heal-item--applied': item.applied_at }"
        >
          <div class="heal-item-head">
            <div class="heal-item-text">
              <span class="heal-element">{{ item.element_name || (item.element_id ? `元素 #${item.element_id}` : '元素已删除') }}</span>
              <el-tag
                v-if="item.applied_at"
                type="info"
                size="small"
                class="heal-applied-tag"
              >已采纳{{ item.applied_by ? `（${item.applied_by}）` : '' }}</el-tag>
              <span class="heal-old">原定位：{{ item.old_method }}={{ item.old_value }}</span>
            </div>
            <el-image
              v-if="item.screenshot_b64"
              class="heal-shot"
              :src="`data:image/png;base64,${item.screenshot_b64}`"
              :preview-src-list="[`data:image/png;base64,${item.screenshot_b64}`]"
              fit="contain"
            />
          </div>
          <!-- 候选顺序为服务端下发序（相似度×历史权重加权降序），前端原样呈现不重排 -->
          <div class="heal-cands">
            <div v-for="(cand, idx) in item.candidates" :key="idx" class="heal-cand">
              <div class="cand-main">
                <div class="cand-line">
                  <span class="cand-locator">{{ cand.method }}={{ cand.value }}</span>
                  <span class="cand-sim">相似度 {{ similarityPct(cand.similarity) }}</span>
                </div>
                <!-- 排序依据（US-REPAIR-04 历史统计透明度）；stats=null 冷启动不显示 -->
                <div v-if="cand.stats" class="cand-stats">
                  成功率 {{ cand.stats.success }}/{{ cand.stats.samples }} · 人工采纳 {{ cand.stats.manual }} 次 · 权重 {{ cand.stats.weight }}
                  <span v-if="isLowSample(cand.stats)" class="cand-low">样本不足</span>
                </div>
              </div>
              <el-button
                type="primary"
                size="small"
                :disabled="!!item.applied_at"
                :loading="applyingKey === `${item.id}-${idx}`"
                @click="handleApplyHeal(item, cand, idx)"
              >一键改库</el-button>
            </div>
          </div>
          <div v-if="!item.applied_at" class="heal-guide">候选都不合适？可到会话页对该步骤「重新拾取」或到元素库编辑</div>
        </div>
      </el-card>

      <!-- 失败步骤快速修复（#77）：失败报告的步骤表（与时间线同源的 steps.jsonl 步骤流）。
           失败行操作列露出「去修链」——复用 VIEW-01 去处理口径，一键跳来源录制会话对应步骤
           （query 携带 goto_step=来源步骤 seq）；成功行不渲染按钮；来源会话或来源映射缺失禁用 + title 说明；
           无步骤流（历史报告未开埋点）/ 拉取失败静默不渲染 -->
      <el-card v-if="fixSteps.length" class="fix-card">
        <template #header>
          <span class="fix-title">步骤修复</span>
        </template>
        <el-table :data="fixSteps" size="small" max-height="280" class="fix-table">
          <el-table-column label="#" width="56">
            <template #default="{ row }">#{{ row.seq }}</template>
          </el-table-column>
          <el-table-column label="动作" width="110">
            <template #default="{ row }">{{ row.action_label || row.action }}</template>
          </el-table-column>
          <el-table-column label="目标" min-width="180" show-overflow-tooltip>
            <!-- US-ELEM-04 审查修复：与时间线同口径消费 locator_desc，title 保留技术定位值 -->
            <template #default="{ row }"><span :title="row.target">{{ fixTargetDisplay(row) }}</span></template>
          </el-table-column>
          <el-table-column label="结果" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">
              <span :class="{ 'fix-result-fail': !row.ok }">{{ row.result }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90" align="center">
            <template #default="{ row }">
              <el-button
                v-if="!row.ok"
                type="primary"
                link
                size="small"
                class="fix-goto-btn"
                :disabled="!fixSourceSessionId || !sourceSeqOf(row)"
                :title="!fixSourceSessionId
                  ? '来源录制会话未找到（无来源会话或超出解析范围），无法定位修复'
                  : !sourceSeqOf(row)
                    ? '报告缺少来源步骤映射，无法定位修复（旧报告降级）'
                    : `跳转来源录制会话 #${fixSourceSessionId} 定位修复该步骤`"
                @click="handleGotoFix(row)"
              >去修链</el-button>
            </template>
          </el-table-column>
        </el-table>
      </el-card>

      <!-- 报告卡：头部右侧 radio 切换「步骤表 / 时间线」（US-REPORT-01）。
           步骤表=现状 HTML 报告（iframe sandbox 隔离，与后端 CSP 对齐：禁脚本），默认视图逐字节不变；
           flex 撑满剩余视口：页面级/包装层滚动条消灭，仅视图自身内滚 -->
      <el-card class="html-card">
        <template #header>
          <div class="html-card-header">
            <span class="html-card-title">报告内容</span>
            <el-radio-group v-model="reportViewMode" size="small" class="report-view-switch">
              <el-radio-button value="steps">步骤表</el-radio-button>
              <el-radio-button value="timeline">时间线</el-radio-button>
            </el-radio-group>
          </div>
        </template>
        <template v-if="reportViewMode === 'steps'">
          <div v-if="reportDetail?.html_url" class="iframe-wrapper">
            <iframe
              :src="reportIframeSrc"
              sandbox="allow-same-origin"
              frameborder="0"
              class="report-iframe"
              @error="onIframeError"
            ></iframe>
          </div>
          <el-empty v-else description="暂无 HTML 报告内容" />
        </template>
        <!-- 时间线视图：切到才拉取；has_trace=false 降级提示（历史报告或未开埋点），可切回步骤表 -->
        <div v-else v-loading="timelineLoading" class="timeline-wrapper">
          <el-alert
            v-if="!timelineHasTrace"
            class="trace-alert"
            type="info"
            show-icon
            :closable="false"
            title="该报告无时间线数据（历史报告或未开埋点）"
          />
          <ReportTimeline v-else :steps="timelineSteps" :report-id="reportId" />
        </div>
      </el-card>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Download } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

import ReportTimeline from '@/components/ui-auto/ReportTimeline.vue'
import { resolvedTheme } from '@/utils/theme'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import {
  abortRun, applyHealCandidate, exportReportWord, getAuthExtractionStatus, getCase, getCases,
  getReportDetail, getReportHealCandidates, getReportHtml, getReportTimeline, refreshAuthProfile,
  runCase,
} from '@/api/uiAuto'

const route = useRoute()
const router = useRouter()
const reportId = computed(() => parseInt(route.params.reportId))
const projectId = computed(() => parseInt(route.params.projectId))

const life = usePageLifecycle()
// 代次按通道拆分：主详情 / 时间线切换 / 候选与修复链各自递增，互不判过期；
// 页面卸载的整体失效由 composable 的 disposed 收口
const DETAIL_CHANNEL = 'detail'
const TIMELINE_CHANNEL = 'timeline'
const AUX_CHANNEL = 'aux'

// 写回双保险：通道代次之外再对齐发起请求时的 reportId——切报告时即使代次尚未换新，
// 旧报告的响应也不得写进新报告
const isWriteStale = (gen, channel, rid) => life.isStale(gen, channel) || rid !== reportId.value

// 报告 iframe 随主题（US-VIEW-05 审核追加）：深色时拼 ?theme=dark，由后端读取层注入深色
// 样式（文件产物/截图图像不变——BR-5）；src 变化 iframe 自动重载，主题切换即时跟随
const reportIframeSrc = computed(() => {
  const url = reportDetail.value?.html_url
  if (!url) return ''
  return resolvedTheme.value === 'dark' ? `${url}?theme=dark` : url
})

const reportDetail = ref(null)
const loading = ref(false)
const detailError = ref('')

const statusTagType = (s) => ({ queued: 'info', running: 'warning', success: 'success', failed: 'danger', timeout: 'danger', blocked: 'danger' }[s] || 'info')
const statusLabel = (s) => ({ queued: '排队中', running: '执行中', success: '通过', failed: '失败', timeout: '超时', blocked: '前置失败' }[s] || s)
// 失败原因：仅终态失败展示；error_info.message 缺失（旧报告/客户端未回传）则不渲染
const failureReason = computed(() => {
  if (!['failed', 'timeout', 'blocked'].includes(reportDetail.value?.status)) return ''
  const info = reportDetail.value?.error_info
  return info && typeof info === 'object' ? (info.message || '') : ''
})
// US-REUSE-01 前置留痕 tag：success 绿 / failed|timeout 红 / blocked 灰
const preStatusTagType = (s) => ({ success: 'success', failed: 'danger', timeout: 'danger', blocked: 'info' }[s] || 'info')
const formatDate = (date) => (date ? dayjs(date).format('YYYY-MM-DD HH:mm:ss') : '-')

const fetchDetail = async () => {
  const gen = life.begin(DETAIL_CHANNEL)
  loading.value = true
  detailError.value = ''
  try {
    const res = await getReportDetail(reportId.value)
    if (life.isStale(gen, DETAIL_CHANNEL)) return
    reportDetail.value = res.data
    await detectAuthInvalid(gen)
    if (life.isStale(gen, DETAIL_CHANNEL)) return
    // 候选与修复链共用一条 aux 代次：同一次详情加载内互不判过期
    const auxGen = life.begin(AUX_CHANNEL)
    fetchHealCandidates(auxGen)  // 独立拉取（内部静默失败），不阻塞报告主流程
    fetchFixSteps(auxGen)  // #77：失败报告独立拉取步骤流（内部静默失败），不阻塞主流程
  } catch (error) {
    if (life.isStale(gen, DETAIL_CHANNEL)) return
    detailError.value = error?.response?.status === 404 ? 'not-found' : 'load-failed'
    if (!error?.__handled) ElMessage.error('获取报告详情失败')
  } finally {
    if (!life.isDisposed()) loading.value = false
  }
}

const refreshDetail = () => fetchDetail()
const goBack = () => router.push(`/ui-auto/projects/${projectId.value}/reports`)
const onIframeError = () => ElMessage.error('加载报告内容失败')

// ============ 终止执行（#50） ============
// 仅 queued/running 可中止：二次确认后调 abortRun，成功提示并刷新报告（后端按 failed 收口）
const aborting = ref(false)
const canAbort = computed(() => ['queued', 'running'].includes(reportDetail.value?.status))

const handleAbort = async () => {
  try {
    await ElMessageBox.confirm(
      '终止后本报告按失败收口，浏览器进程将被强制结束',
      '终止执行',
      { confirmButtonText: '终止执行', cancelButtonText: '取消', type: 'warning' },
    )
  } catch (e) {
    return  // 用户取消
  }
  aborting.value = true
  try {
    await abortRun(reportId.value)
    ElMessage.success('已终止执行')
    await fetchDetail()
  } catch (error) {
    // 错误提示由全局拦截器统一处理（409 已结束等）
  } finally {
    aborting.value = false
  }
}

// 导出本条 Word 报告（A5：按条导出，非项目汇总；汇总按钮在列表页）
const exporting = ref(false)
const handleExportWord = async () => {
  exporting.value = true
  try {
    const blob = await exportReportWord(reportId.value)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `report_${reportId.value}_${dayjs().format('YYYYMMDD_HHmmss')}.docx`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(link.href)
    ElMessage.success('导出成功')
  } catch (error) {
    // 错误提示由全局拦截器统一处理
  } finally {
    exporting.value = false
  }
}

// ============ 登录态失效刷新（US-AUTH-02） ============
// 执行器在登录态失效时写入失败步骤（目标 auth_inject、错误含「登录态失效」）；
// 步骤详情只在 HTML 报告里，故拉取同源报告原文扫描标记
const authInvalid = ref(false)
const authProfileId = ref(null)
const refreshing = ref(false)
const refreshHint = ref('')
let refreshPollTimer = null

const detectAuthInvalid = async (gen) => {
  authInvalid.value = false
  authProfileId.value = null
  refreshHint.value = ''
  const detail = reportDetail.value
  if (!detail?.html_url || !(detail.failed > 0)) return
  let html = ''
  try {
    html = await getReportHtml(reportId.value)
  } catch (e) {
    return  // 探测失败不额外提示（拦截器已统一处理）
  }
  if (life.isStale(gen, DETAIL_CHANNEL)) return
  if (typeof html !== 'string' || !html.includes('登录态失效')) return
  authInvalid.value = true
  // 报告序列化的 case 为用例 id；用例序列化含 auth_profile，拉详情取绑定
  const caseRef = detail.case
  if (caseRef && typeof caseRef === 'object') {
    authProfileId.value = caseRef.auth_profile ?? null
    return
  }
  if (!caseRef) return
  try {
    const res = await getCase(caseRef)
    if (life.isStale(gen, DETAIL_CHANNEL)) return
    authProfileId.value = res.data?.auth_profile ?? null
  } catch (e) {
    if (life.isStale(gen, DETAIL_CHANNEL)) return
    authProfileId.value = null  // 拿不到绑定：按钮禁用 + tooltip 说明
  }
}

const showManualGuide = (message) => {
  ElMessageBox.confirm(
    message || '该登录态无来源会话，请前往登录态管理页手工重新捕获',
    '手工刷新引导',
    { confirmButtonText: '前往登录态管理', cancelButtonText: '知道了', type: 'warning' },
  ).then(() => {
    router.push(`/ui-auto/projects/${projectId.value}/auth-profiles`)
  }).catch(() => {})
}

const handleRefreshAuth = async () => {
  if (!authProfileId.value || refreshing.value) return
  refreshing.value = true
  refreshHint.value = ''
  try {
    const res = await refreshAuthProfile(authProfileId.value)
    if (res.data?.mode === 'replay') {
      refreshHint.value = '一键重放刷新进行中……'
      startRefreshPolling(res.data.extraction_id)  // refreshing 由轮询终态复位
      return
    }
    showManualGuide(res.message)  // manual：无来源会话，引导手工重捕
  } catch (e) {
    const respData = e?.response?.data
    if (e?.response?.status === 400 && respData?.data?.mode === 'manual') {
      // 400 重放不可用：同 manual 分支（后端 message 拦截器已弹，此处作引导正文）
      showManualGuide(respData.message)
    } else if (e?.response?.status === 409) {
      // 拦截器已弹后端 message，inline 补「稍后重试」避免重复 toast
      refreshHint.value = '已有进行中的刷新/提取任务，请稍后重试'
    }
    // 其余错误拦截器已统一提示
  }
  refreshing.value = false
}

const startRefreshPolling = (extractionId) => {
  stopRefreshPolling()
  refreshPollTimer = setInterval(async () => {
    try {
      const res = await getAuthExtractionStatus(extractionId)
      if (life.isDisposed()) return
      const st = res.data.status
      if (st !== 'running') {  // 终态取值与 RecordSessionView 提取轮询一致
        stopRefreshPolling()
        refreshing.value = false
        if (st === 'success') {
          refreshHint.value = ''
          ElMessage.success('登录态已刷新，重新执行即可生效')
        } else {
          refreshHint.value = `刷新失败：${res.data.error || '请稍后重试或手工重新捕获'}`
        }
      }
    } catch (e) {
      stopRefreshPolling()
      if (life.isDisposed()) return
      refreshing.value = false
    }
  }, 2000)
}

const stopRefreshPolling = () => {
  if (refreshPollTimer) {
    clearInterval(refreshPollTimer)
    refreshPollTimer = null
  }
}

life.onDispose(stopRefreshPolling)

// ============ 自愈候选（US-REPAIR-03） ============
// 执行期自愈失败且未救回时客户端上报的相似定位候选；拉取失败静默不展示卡片
const healCandidates = ref([])
const applyingKey = ref('')  // `${item.id}-${候选序号}`，按钮行级 loading

const fetchHealCandidates = async (gen) => {
  const rid = reportId.value
  try {
    const res = await getReportHealCandidates(rid)
    if (isWriteStale(gen, AUX_CHANNEL, rid)) return
    healCandidates.value = res.data?.results || []
  } catch (e) {
    if (isWriteStale(gen, AUX_CHANNEL, rid)) return
    healCandidates.value = []  // 静默：接口异常/无权限不影响报告主流程
  }
}

// 相似度统一渲染为百分比（兼容 0-1 小数与 0-100 分值）
const similarityPct = (s) => `${Math.round(s <= 1 ? s * 100 : s)}%`

// 样本不足：无样本，或样本<3 且从未被人工采纳——历史统计可信度低，排序依据行追加标记
const isLowSample = (stats) => stats.samples === 0 || (stats.samples < 3 && stats.manual === 0)

const handleApplyHeal = async (item, cand, idx) => {
  if (item.applied_at) return  // #44：已采纳卡片禁用兜底（按钮 disabled 之外的编程点击）
  const rid = reportId.value
  applyingKey.value = `${item.id}-${idx}`
  try {
    const res = await applyHealCandidate(item.element_id, {
      new_method: cand.method,
      new_value: cand.value,
      confidence: cand.similarity,
      run_id: rid,  // HealCandidate.run 即本报告（TestReport）
    })
    // 迟到响应：组件已卸载或已切到别的报告，不得改动新页面状态、不弹成功框、不触发重跑
    if (life.isDisposed() || reportId.value !== rid) return
    // 改库成功：该条标记已采纳（灰显禁用不消失；刷新后由后端 applied_at 持久化维持）
    healCandidates.value = healCandidates.value.map((c) =>
      c.id === item.id ? { ...c, applied_at: new Date().toISOString() } : c)
    const name = item.element_name || `元素 #${item.element_id}`
    const affected = res.data?.affected_steps ?? 0
    const caseRef = reportDetail.value?.case
    const caseId = (caseRef && typeof caseRef === 'object') ? caseRef.id : caseRef
    // 幂等（新值=现状）时后端 message 为「已更新为相同定位」，原样展示；否则按契约拼影响摘要
    const summary = res.message === '已更新为相同定位'
      ? res.message
      : `已更新元素「${name}」主定位，该元素被 ${affected} 个步骤引用`
    ElMessageBox.confirm(
      summary,
      '改库成功',
      { confirmButtonText: '重跑该用例', cancelButtonText: '知道了', type: 'success' },
    ).then(async () => {
      if (!caseId) return
      // 弹窗停留期间可能又切了报告或离开页面：重跑用的是「当初点改库那次」的用例与 host
      if (life.isDisposed() || reportId.value !== rid) return
      try {
        await runCase(caseId, reportDetail.value?.host)
        ElMessage.success('已提交重跑，可到报告列表查看新报告')
      } catch (e) {
        // 错误提示由全局拦截器统一处理
      }
    }).catch(() => {})
  } catch (e) {
    // 拦截器统一提示（元素已删除 404 等）；留痕保留可重试
  } finally {
    applyingKey.value = ''
  }
}

// ============ 失败步骤快速修复（#77） ============
// 步骤表数据与时间线同源（getReportTimeline 步骤流）；仅失败报告且步骤流含失败行时露出。
// 「去修链」跳来源录制会话并携带 source_step_seq（会话页按 VIEW-01 去处理口径定位行）。
// 来源会话取值：用例列表行的 source_session_id 注解（详情端点未注解该字段；
// 后端口径=#33 仅 generated 会话为有效来源）——来源会话或映射取不到时按钮禁用 + title 降级
const fixSteps = ref([])
const fixSourceSessionId = ref(0)

const fetchFixSteps = async (gen) => {
  const rid = reportId.value
  fixSteps.value = []
  fixSourceSessionId.value = 0
  const detail = reportDetail.value
  if (!detail || !(detail.failed > 0)) return  // 仅失败报告需要快速修复入口
  let steps = []
  try {
    const res = await getReportTimeline(rid)
    steps = res.data?.has_trace ? (res.data?.steps || []) : []
  } catch (e) {
    return  // 静默：步骤流拉取失败不影响报告主流程（拦截器已统一提示）
  }
  if (isWriteStale(gen, AUX_CHANNEL, rid)) return
  if (!steps.some((s) => !s.ok)) return  // 无失败行：无修复对象，不露出卡片
  fixSteps.value = steps
  const caseRef = detail.case
  const caseId = (caseRef && typeof caseRef === 'object') ? caseRef.id : caseRef
  if (!caseId) return
  try {
    const res = await getCases(projectId.value, { page: 1, page_size: 100 })
    if (isWriteStale(gen, AUX_CHANNEL, rid)) return
    const row = (res.data?.results || []).find((c) => c.id === caseId)
    fixSourceSessionId.value = row?.source_session_id ?? 0
  } catch (e) {
    if (isWriteStale(gen, AUX_CHANNEL, rid)) return
    fixSourceSessionId.value = 0  // 降级：按钮禁用 + title 说明
  }
}

const sourceSeqOf = (step) => {
  const seq = Number(step?.source_step_seq)
  return Number.isInteger(seq) && seq > 0 ? seq : 0
}

const handleGotoFix = (step) => {
  const sourceSeq = sourceSeqOf(step)
  if (!fixSourceSessionId.value || !sourceSeq) return  // 禁用兜底（编程点击）
  router.push({
    path: `/ui-auto/projects/${projectId.value}/record-sessions/${fixSourceSessionId.value}`,
    query: { goto_step: sourceSeq },
  })
}

// US-ELEM-04 审查修复：目标列与 ReportTimeline 同口径——人话描述（locator_desc）优先，
// 规则覆盖不了的「自定义定位」（locator_describe.FALLBACK）/缺省回退原始 target
const LOCATOR_DESC_FALLBACK = '自定义定位'
const fixTargetDisplay = (row) => {
  const desc = String(row?.locator_desc || '').trim()
  return desc && desc !== LOCATOR_DESC_FALLBACK ? desc : row?.target
}

// ============ 时间线回看（US-REPORT-01） ============
// 默认步骤表（现状）；切时间线才拉取 steps.jsonl 步骤流；has_trace=false 降级提示；拉取失败静默回步骤表
const reportViewMode = ref('steps')
const timelineSteps = ref([])
const timelineHasTrace = ref(true)
const timelineLoading = ref(false)
let timelineLoaded = false  // 拉取成功才置位：失败可再次切换重试

const fetchTimeline = async () => {
  const gen = life.begin(TIMELINE_CHANNEL)
  const rid = reportId.value
  timelineLoading.value = true
  try {
    const res = await getReportTimeline(rid)
    if (isWriteStale(gen, TIMELINE_CHANNEL, rid)) return
    timelineHasTrace.value = !!res.data?.has_trace
    timelineSteps.value = res.data?.steps || []
    timelineLoaded = true
  } catch (e) {
    if (isWriteStale(gen, TIMELINE_CHANNEL, rid)) return
    reportViewMode.value = 'steps'  // 静默回步骤表（错误提示由全局拦截器统一处理）
  } finally {
    if (!life.isStale(gen, TIMELINE_CHANNEL)) timelineLoading.value = false
  }
}

watch(reportViewMode, (mode) => {
  if (mode === 'timeline' && !timelineLoaded) fetchTimeline()
})

// 同组件路由参数变化（报告 A 详情 → 报告 B 详情，如前置执行块跳转前置报告）：
// 组件复用不重新挂载，onMounted 不再触发——监听 reportId 重置全部依赖态后重新拉取
watch(reportId, (newId, oldId) => {
  if (!newId || newId === oldId) return
  // 切报告先作废时间线与候选/修复链通道：在途的旧报告响应不得写进新报告
  life.begin(TIMELINE_CHANNEL)
  life.begin(AUX_CHANNEL)
  reportDetail.value = null
  authInvalid.value = false
  healCandidates.value = []
  fixSteps.value = []
  fixSourceSessionId.value = 0
  timelineSteps.value = []
  timelineHasTrace.value = true
  timelineLoading.value = false
  timelineLoaded = false
  reportViewMode.value = 'steps'
  if (refreshPollTimer) {
    clearInterval(refreshPollTimer)
    refreshPollTimer = null
  }
  fetchDetail()
})

onMounted(() => {
  fetchDetail()
})
</script>

<style scoped>
/* 整页 flex 列布局：元信息卡自然高，报告卡撑满剩余视口——只留 iframe 内滚 */
.report-detail {
  display: flex;
  flex-direction: column;
  height: 100%;
  padding: 0;
}

/* 元信息卡（浅色简约科技风） */
.diagnostic-card {
  flex-shrink: 0;
  margin-bottom: 16px;
}

.meta-card {
  flex-shrink: 0;
  margin-bottom: 16px;
  border: 1px solid var(--ui-line);
  box-shadow: 0 4px 16px rgba(15, 35, 80, 0.06);
}

.failure-alert {
  flex-shrink: 0;
  margin-bottom: 16px;
}

.meta-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.meta-title {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.case-name {
  font-size: 18px;
  font-weight: 700;
  color: var(--ui-text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.meta-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}
/* a 包裹的按钮不重复占间距；重置锚点默认下划线/蓝色（BUG-020 细节） */
.meta-actions a {
  display: inline-flex;
  text-decoration: none;
  color: inherit;
}
.meta-actions .el-button {
  margin-left: 0;
}

/* 统计条：一排 chip，自动换行 */
.stat-strip {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-top: 14px;
}

.stat-chip {
  display: flex;
  align-items: baseline;
  gap: 6px;
  background: var(--ui-subtle);
  border: 1px solid var(--ui-line);
  border-radius: 8px;
  padding: 5px 12px;
  font-size: 13px;
}

.stat-chip label {
  color: var(--ui-muted);
  font-weight: 400;
}

.chip-value {
  color: var(--ui-text);
  font-weight: 600;
}

.pass-count {
  color: var(--ui-success);
}

.fail-count {
  color: var(--ui-danger);
}

/* 登录态失效引导条（US-AUTH-02）：与统计条同款浅底蓝边 */
.auth-alert {
  flex-shrink: 0;
  margin-bottom: 16px;
  border: 1px solid color-mix(in srgb, var(--ui-warning) 55%, var(--ui-surface));
}

.auth-alert-body {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.refresh-hint {
  margin-left: 8px;
  font-size: 13px;
}

/* 前置执行留痕卡（US-REUSE-01）：与统计条同款浅底蓝边；blocked 报告整块红边 */
.pre-card {
  flex-shrink: 0;
  margin-bottom: 16px;
  border: 1px solid var(--ui-line);
  box-shadow: 0 4px 16px rgba(15, 35, 80, 0.06);
}

.pre-card--blocked {
  border-color: var(--ui-danger);
}

.pre-card :deep(.el-card__header) {
  padding: 10px 16px;
}

.pre-title {
  font-weight: 700;
  color: var(--ui-text);
}

.pre-item {
  padding: 8px 0;
  border-bottom: 1px dashed var(--ui-line);
}

.pre-item:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.pre-item-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.pre-name {
  font-weight: 600;
  color: var(--ui-text);
}

.pre-link {
  font-size: 13px;
}

.pre-error {
  margin-top: 4px;
  font-size: 13px;
  color: var(--ui-danger);
  word-break: break-all;
}

/* 自愈候选卡（US-REPAIR-03）：与统计条同款浅底蓝边 */
.heal-card {
  flex-shrink: 0;
  margin-bottom: 16px;
  border: 1px solid var(--ui-line);
  box-shadow: 0 4px 16px rgba(15, 35, 80, 0.06);
}

.heal-card :deep(.el-card__header) {
  padding: 10px 16px;
}

.heal-title {
  font-weight: 700;
  color: var(--ui-text);
}

.heal-item {
  padding: 10px 0;
  border-bottom: 1px dashed var(--ui-line);
}

.heal-item:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

/* #44：已采纳留痕整卡灰显（不消失），按钮禁用，刷新后状态持久 */
.heal-item--applied {
  opacity: 0.55;
}

.heal-applied-tag {
  flex-shrink: 0;
}

.heal-item-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.heal-item-text {
  display: flex;
  align-items: baseline;
  gap: 10px;
  flex-wrap: wrap;
  min-width: 0;
}

.heal-element {
  font-weight: 600;
  color: var(--ui-text);
}

.heal-old {
  font-size: 13px;
  color: var(--ui-muted);
  word-break: break-all;
}

.heal-shot {
  width: 96px;
  height: 54px;
  border: 1px solid var(--ui-line);
  border-radius: 4px;
  flex-shrink: 0;
  cursor: zoom-in;
}

.heal-cands {
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.heal-cand {
  display: flex;
  align-items: center;
  gap: 10px;
  background: var(--ui-subtle);
  border: 1px solid var(--ui-line);
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 13px;
}

.cand-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cand-line {
  display: flex;
  align-items: baseline;
  gap: 10px;
}

.cand-locator {
  color: var(--ui-text);
  font-family: monospace;
  word-break: break-all;
  flex: 1;
  min-width: 0;
}

.cand-sim {
  color: var(--ui-success);
  font-weight: 600;
  white-space: nowrap;
}

/* 排序依据小字（US-REPAIR-04）：次要文本 */
.cand-stats {
  font-size: 12px;
  color: var(--ui-muted);
}

.cand-low {
  margin-left: 6px;
  color: var(--ui-warning);
}

.heal-guide {
  margin-top: 8px;
  font-size: 12px;
  color: var(--ui-muted);
}

/* 失败步骤快速修复卡（#77）：与统计条同款浅底蓝边 */
.fix-card {
  flex-shrink: 0;
  margin-bottom: 16px;
  border: 1px solid var(--ui-line);
  box-shadow: 0 4px 16px rgba(15, 35, 80, 0.06);
}

.fix-card :deep(.el-card__header) {
  padding: 10px 16px;
}

.fix-title {
  font-weight: 700;
  color: var(--ui-text);
}

.fix-result-fail {
  color: var(--ui-danger);
}

/* 报告卡：撑满剩余高度，iframe 贴边铺满 */
.html-card {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  border: 1px solid var(--ui-line);
  box-shadow: 0 4px 16px rgba(15, 35, 80, 0.06);
}

.html-card :deep(.el-card__body) {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 0;
}

/* 报告卡头部：左标题 + 右侧视图切换（步骤表/时间线） */
.html-card :deep(.el-card__header) {
  padding: 10px 16px;
  flex-shrink: 0;
}

.html-card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.html-card-title {
  font-weight: 700;
  color: var(--ui-text);
}

.iframe-wrapper {
  flex: 1;
  min-height: 0;
  width: 100%;
  overflow: hidden;  /* 滚动只发生在 iframe 文档内部 */
  border-radius: 0 0 8px 8px;
}

.report-iframe {
  width: 100%;
  height: 100%;
  border: none;
  display: block;
}

/* 时间线视图：卡体内自滚 */
.timeline-wrapper {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 16px;
}

.trace-alert {
  max-width: 560px;
}

/* ══════════════ 深色覆盖（W5 方案 B：仅追加 html.dark 段，浅色现状零改动；
   颜色一律引 glass token；el-card 底/头分隔线由 EP dark css-vars 自翻转） ══════════════ */
/* 卡片浅蓝边+浅投影 → 深色边（投影在深色下不可见，直接去掉） */
html.dark .meta-card,
html.dark .pre-card,
html.dark .heal-card,
html.dark .fix-card,
html.dark .html-card {
  border-color: var(--border);
  box-shadow: none;
}

html.dark .pre-card--blocked {
  border-color: var(--danger);
}

/* 标题/名称类深色文字（#0f2547 系）→ 深色前景 */
html.dark .case-name,
html.dark .pre-title,
html.dark .pre-name,
html.dark .heal-title,
html.dark .heal-element,
html.dark .fix-title,
html.dark .html-card-title,
html.dark .cand-locator {
  color: var(--fg);
}

/* 浅色药丸（统计 chip / 自愈候选条）：浅底浅边 → 深色面 */
html.dark .stat-chip,
html.dark .heal-cand {
  background: var(--surface);
  border-color: var(--border-soft);
}

html.dark .stat-chip label,
html.dark .heal-old,
html.dark .cand-stats,
html.dark .heal-guide {
  color: var(--muted);
}

html.dark .chip-value {
  color: var(--fg);
}

/* 状态辅助色 → 深色 token（--success/--danger/--warn 深色变体已自校 AA） */
html.dark .pass-count,
html.dark .cand-sim {
  color: var(--success);
}

html.dark .fail-count,
html.dark .pre-error,
html.dark .fix-result-fail {
  color: var(--danger);
}

html.dark .cand-low {
  color: var(--warn);
}

/* 登录态失效引导条：浅橙边 → warn 半透明 */
html.dark .auth-alert {
  border-color: color-mix(in oklab, var(--warn), transparent 50%);
}

/* 虚线分隔 / 缩略图浅边 */
html.dark .pre-item,
html.dark .heal-item {
  border-bottom-color: var(--border-soft);
}

html.dark .heal-shot {
  border-color: var(--border-soft);
}
</style>
