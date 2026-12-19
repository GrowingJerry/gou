<template>
  <div v-loading="loading" class="suite-detail">
      <el-card class="header-card">
        <div class="header-row">
          <div class="header-main">
            <div class="header-title">
              <span class="suite-name">{{ suite.name || '-' }}</span>
              <el-tag v-if="suite.purpose_tag" :type="purposeTagType(suite.purpose_tag)" size="small">
                {{ suite.purpose_tag_display }}
              </el-tag>
            </div>
            <div class="header-meta">
              <span>环境：{{ suite.environment || '沿用运行时选择的环境' }}</span>
              <span>登录态：{{ suite.auth_profile_name || '按用例/环境默认' }}</span>
              <span>用例数：{{ memberCases.length }}</span>
            </div>
          </div>
          <div class="header-actions">
            <el-button @click="goList">
              <el-icon><Back /></el-icon>
              返回列表
            </el-button>
            <!-- 空集不可运行：disabled 按钮需外包 span 才能触发 tooltip -->
            <el-tooltip :disabled="hasCases" content="请先添加用例" placement="top">
              <span>
                <el-button type="warning" :disabled="!hasCases" @click="handleRun">
                  <el-icon><VideoPlay /></el-icon>
                  运行
                </el-button>
              </span>
            </el-tooltip>
          </div>
        </div>
      </el-card>

      <el-card class="content-card">
        <el-tabs v-model="activeTab" @tab-change="handleTabChange">
          <!-- Tab 1：用例成员（US-SUITE-02 AC1：默认落在运行历史，此处由 ?tab=cases 进入） -->
          <el-tab-pane label="用例" name="cases">
            <div class="pane-toolbar">
              <span class="pane-hint">集内用例无序，运行时并发执行</span>
              <el-button type="primary" @click="openAddDialog">
                <el-icon><Plus /></el-icon>
                添加用例
              </el-button>
            </div>
            <el-table :data="memberCases" stripe style="width: 100%">
              <el-table-column prop="name" label="用例名称" min-width="200" show-overflow-tooltip />
              <el-table-column label="登录态" width="180">
                <template #default="{ row }">
                  <span v-if="row.auth_profile_name">{{ row.auth_profile_name }}</span>
                  <span v-else class="badge-na">按环境默认</span>
                </template>
              </el-table-column>
              <el-table-column label="操作" width="100" fixed="right">
                <template #default="{ row }">
                  <el-button type="danger" link @click="handleRemoveCase(row)">移除</el-button>
                </template>
              </el-table-column>
              <template #empty>
                <el-empty description="测试集还没有用例，添加后即可一键并发运行">
                  <el-button type="primary" @click="openAddDialog">
                    <el-icon><Plus /></el-icon>
                    添加用例
                  </el-button>
                </el-empty>
              </template>
            </el-table>
          </el-tab-pane>

          <!-- Tab 2：运行历史（US-SUITE-02：每行挂相邻轮次 diff 角标 + 单轮报告入口） -->
          <el-tab-pane label="运行历史" name="runs">
            <div class="pane-toolbar">
              <span class="pane-hint">
                共 {{ runTotal }} 轮，最新轮次在前{{ hasPendingRun ? '；本轮进行中，每 3 秒自动刷新' : '' }}
              </span>
            </div>
            <el-table v-loading="runsLoading" :data="runs" stripe style="width: 100%">
              <el-table-column label="轮次" width="90" align="center">
                <template #default="{ row }">第 {{ row.run_no }} 轮</template>
              </el-table-column>
              <el-table-column label="触发来源" width="110" align="center">
                <template #default="{ row }">{{ row.trigger_source_display || '单次运行' }}</template>
              </el-table-column>
              <el-table-column label="状态" width="160" align="center">
                <template #default="{ row }">
                  <div class="status-cell">
                    <el-tag :type="runTagType(row.status)" size="small">{{ runStatusLabel(row) }}</el-tag>
                    <!-- US-SUITE-02 BR-2：与上一轮比对的用例维度 diff（0 不显示；running/首轮无 diff） -->
                    <span v-if="visibleDiff(row)" class="diff-badges">
                      <span v-if="row.diff.new_fail" class="diff-badge diff-badge--up">
                        ↑{{ row.diff.new_fail }}
                      </span>
                      <span v-if="row.diff.fixed" class="diff-badge diff-badge--down">
                        ↓{{ row.diff.fixed }}
                      </span>
                      <span v-if="row.diff.persist_fail" class="diff-badge diff-badge--same">
                        ={{ row.diff.persist_fail }}
                      </span>
                    </span>
                  </div>
                </template>
              </el-table-column>
              <el-table-column label="通过率" width="100" align="center">
                <template #default="{ row }">{{ formatRate(row) }}</template>
              </el-table-column>
              <el-table-column label="通过 / 失败 / 阻断" width="170" align="center">
                <template #default="{ row }">
                  {{ row.pass_count }} / {{ row.fail_count }} / {{ row.blocked_count }}
                </template>
              </el-table-column>
              <el-table-column label="耗时" width="120" align="center">
                <template #default="{ row }">{{ formatDuration(row) }}</template>
              </el-table-column>
              <el-table-column label="开始时间" width="180">
                <template #default="{ row }">{{ formatTime(row.started_at) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="90" align="center" fixed="right">
                <template #default="{ row }">
                  <el-button type="primary" link size="small" @click="goRunReport(row)">报告</el-button>
                </template>
              </el-table-column>
              <template #empty>
                <el-empty v-if="!runsLoading" description="还没有运行记录，点右上角「运行」发起第一轮" />
              </template>
            </el-table>
          </el-tab-pane>
        </el-tabs>
      </el-card>

      <!-- 添加用例弹窗：分页接口一次取足量（上限 100），前端过滤已加入与试跑临时用例 -->
      <el-dialog v-model="addDialogVisible" title="添加用例" width="640px" :close-on-click-modal="false">
        <el-input
          v-model="caseKeyword"
          placeholder="搜索用例名称"
          clearable
          class="case-search"
          @input="onCaseSearchInput"
        >
          <template #prefix>
            <el-icon><Search /></el-icon>
          </template>
        </el-input>
        <el-table
          v-loading="addLoading"
          :data="addableCases"
          row-key="id"
          max-height="360"
          style="width: 100%"
          @selection-change="handleCaseSelection"
        >
          <el-table-column type="selection" width="48" reserve-selection />
          <el-table-column prop="name" label="用例名称" min-width="240" show-overflow-tooltip />
          <el-table-column label="登录态" width="160">
            <template #default="{ row }">
              <span v-if="row.auth_profile">{{ authProfileName(row.auth_profile) }}</span>
              <span v-else class="badge-na">按集/环境默认</span>
            </template>
          </el-table-column>
          <template #empty>
            <el-empty v-if="!addLoading" description="没有可添加的用例（已加入的用例不重复显示）" />
          </template>
        </el-table>
        <template #footer>
          <el-button @click="addDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="addSaving" @click="handleAddCases">
            添加选中（{{ selectedCases.length }}）
          </el-button>
        </template>
      </el-dialog>

      <!-- 集未设置环境时，运行前选环境（BR-3：空=沿用运行时选择） -->
      <el-dialog
        v-model="runDialogVisible"
        :title="`运行测试集：${suite.name || ''}`"
        width="480px"
        :close-on-click-modal="false"
      >
        <el-form label-width="90px">
          <el-form-item label="执行环境" required
                        :error="runHost && !runHostValid ? '环境地址格式不正确（需 http(s):// 完整 URL，如 https://example.com）' : ''">
            <el-select
              v-model="runHost"
              filterable
              allow-create
              default-first-option
              placeholder="选择或输入环境地址"
              style="width: 100%"
            >
              <el-option v-for="env in projectEnvs" :key="env" :label="env" :value="env" />
            </el-select>
          </el-form-item>
        </el-form>
        <p class="run-summary">{{ runConfirmText }}</p>
        <p v-if="estimateText" class="run-estimate">{{ estimateText }}</p>
        <template #footer>
          <el-button @click="runDialogVisible = false">取消</el-button>
          <el-button type="warning" :loading="runLoading" :disabled="!runHostValid"
                     @click="handleRunConfirm">确认运行</el-button>
        </template>
      </el-dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Back, Plus, Search, VideoPlay } from '@element-plus/icons-vue'

import { getProjectMeta } from '@/api/project'
import {
  addSuiteCases, getAuthProfiles, getCases, getSuite, getSuiteEstimate, getSuiteRuns,
  removeSuiteCase, runSuite,
} from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { useShellStore } from '@/stores/shell'
import { isValidHost } from '@/utils/validators'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))
const suiteId = computed(() => parseInt(route.params.suiteId))
const shellStore = useShellStore()

const life = usePageLifecycle()

const PURPOSE_TAG_TYPE = { smoke: 'success', regression: 'primary', acceptance: 'warning', custom: 'info' }
const RUN_STATUS_LABEL = {
  queued: '排队中', running: '执行中', success: '全部通过', failed: '全部失败', partial: '部分通过',
}
const RUN_STATUS_TAG_TYPE = {
  queued: 'info', running: 'warning', success: 'success', failed: 'danger', partial: 'warning',
}
const PENDING_STATUS = ['queued', 'running']
const POLL_INTERVAL = 3000
const MAX_POLL_FAILS = 3

const purposeTagType = (tag) => PURPOSE_TAG_TYPE[tag] || 'info'
// 状态中文以 status_display 为准（后端 choices），缺失时本地兜底映射
const runStatusLabel = (row) => {
  // 全 blocked 与「全部失败」区分（P3-5）
  if (row.status === 'failed' && row.blocked_count > 0
      && !row.fail_count && !row.pass_count) {
    return '全部阻断'
  }
  return row.status_display || RUN_STATUS_LABEL[row.status] || row.status
}
const runTagType = (status) => RUN_STATUS_TAG_TYPE[status] || 'info'
const formatTime = (t) => (t ? new Date(t).toLocaleString('zh-CN', { hour12: false }) : '-')
const isPending = (status) => PENDING_STATUS.includes(status)

const formatRate = (row) => {
  if (isPending(row.status)) return '进行中'
  const rate = Number(row.pass_rate)
  return Number.isFinite(rate) ? `${Math.round(rate)}%` : '-'
}

const formatDuration = (row) => {
  if (isPending(row.status)) return '进行中'
  const seconds = Number(row.duration)
  if (!Number.isFinite(seconds) || seconds < 0) return '-'
  // 秒级完成的轮次不显示成「-」
  if (seconds === 0) return '不足 1 秒'
  if (seconds < 60) return `${seconds} 秒`
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}

// US-SUITE-02 BR-2：diff 角标只在终态且有相邻轮次数据时展示（首轮/进行中为 null）
const visibleDiff = (row) => !isPending(row.status) && Boolean(row.diff)

// ============ 详情/成员 ============
const loading = ref(false)
const suite = ref({})
const memberCases = ref([])
const hasCases = computed(() => memberCases.value.length > 0)

const fetchDetail = async ({ signal } = {}) => {
  const gen = life.begin()
  loading.value = true
  try {
    const res = await getSuite(suiteId.value, signal ? { signal } : {})
    if (life.isStale(gen)) return
    suite.value = res.data || {}
    memberCases.value = res.data?.cases || []
  } catch (error) {
    // 卸载取消（AbortController）不算失败；真实错误维持原有抛出语义
    if (life.isStale(gen)) return
    throw error
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

const goList = () => {
  router.push(`/ui-auto/projects/${projectId.value}/suites`)
}

// US-SUITE-02：进入该轮集报告（用例矩阵 + 失败聚合）
const goRunReport = (row) => {
  router.push(`/ui-auto/projects/${projectId.value}/suites/${suiteId.value}/runs/${row.id}`)
}

// ============ 添加/移除用例 ============
const projectEnvs = ref([])
const authProfiles = ref([])
const addDialogVisible = ref(false)
const addLoading = ref(false)
const addSaving = ref(false)
const candidateCases = ref([])
const selectedCases = ref([])
const caseKeyword = ref('')

const authProfileName = (profileId) =>
  authProfiles.value.find((p) => p.id === profileId)?.name || `#${profileId}`

const memberCaseIds = computed(() => new Set(memberCases.value.map((c) => c.id)))
const addableCases = computed(() => candidateCases.value.filter(
  (c) => !c.is_temp && !memberCaseIds.value.has(c.id),
))

const loadCandidates = async () => {
  addLoading.value = true
  try {
    // 分页接口单页上限 100：一次取足量，剩余靠关键词搜索收窄
    const res = await getCases(projectId.value, {
      page: 1, page_size: 100, keyword: caseKeyword.value.trim() || undefined,
    })
    candidateCases.value = res.data.results || []
  } finally {
    addLoading.value = false
  }
}

const openAddDialog = () => {
  selectedCases.value = []
  caseKeyword.value = ''
  addDialogVisible.value = true
  loadCandidates()
}

// 关键词搜索防抖：每键一次请求会把 100 条候选反复拉取（P3-8）
let caseSearchTimer = null
const onCaseSearchInput = () => {
  if (caseSearchTimer) clearTimeout(caseSearchTimer)
  caseSearchTimer = setTimeout(() => {
    loadCandidates()
  }, 300)
}

const handleCaseSelection = (rows) => {
  selectedCases.value = rows
}

const handleAddCases = async () => {
  if (!selectedCases.value.length) {
    ElMessage.warning('请先勾选要添加的用例')
    return
  }
  addSaving.value = true
  try {
    const res = await addSuiteCases(suiteId.value, selectedCases.value.map((c) => c.id))
    const { added = 0, skipped = 0 } = res.data || {}
    ElMessage.success(skipped ? `已添加 ${added} 条用例，${skipped} 条已在集中` : `已添加 ${added} 条用例`)
    addDialogVisible.value = false
    fetchDetail()
  } catch {
    // 跨项目/试跑临时用例等 400 由拦截器统一提示
  } finally {
    addSaving.value = false
  }
}

const handleRemoveCase = async (row) => {
  try {
    await ElMessageBox.confirm(`确定从测试集中移除用例「${row.name}」吗？`, '移除用例',
      { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定移除', cancelButtonText: '取消', type: 'warning' })
  } catch {
    return
  }
  try {
    await removeSuiteCase(suiteId.value, row.id)
  } catch {
    return  // 拦截器统一提示
  }
  ElMessage.success('已移除')
  fetchDetail()
}

// ============ 运行历史（queued/running 轮询，静默失败容错） ============
// US-SUITE-02 AC1：默认 Tab 为运行历史；显式 ?tab=cases 才落到用例成员
const activeTab = ref(route.query.tab === 'cases' ? 'cases' : 'runs')
const runs = ref([])
const runTotal = ref(0)
const runsLoading = ref(false)
let pollTimer = null
let pollFails = 0

const hasPendingRun = computed(() => runs.value.some((row) => isPending(row.status)))

const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const syncPolling = () => {
  if (!hasPendingRun.value) {
    stopPolling()
    return
  }
  if (pollTimer) return
  pollFails = 0
  pollTimer = setInterval(() => fetchRuns({ silent: true }), POLL_INTERVAL)
}

const fetchRuns = async ({ silent = false, signal } = {}) => {
  if (!silent) runsLoading.value = true
  try {
    const res = await getSuiteRuns(suiteId.value, { page: 1, page_size: 20 },
      { ...(silent ? { silent: true } : {}), ...(signal ? { signal } : {}) })
    if (life.isDisposed()) return
    runs.value = res.data.results || []
    runTotal.value = res.data.total ?? runs.value.length
    pollFails = 0
    syncPolling()
  } catch {
    if (life.isDisposed()) return
    if (silent) {
      // 静默重试：连续失败达上限才停轮询并提示，避免抖动打断观察
      pollFails += 1
      if (pollFails >= MAX_POLL_FAILS) {
        stopPolling()
        ElMessage.warning('运行状态查询失败，已停止自动刷新')
      }
    }
  } finally {
    if (!silent && !life.isDisposed()) runsLoading.value = false
  }
}

const handleTabChange = (name) => {
  if (name === 'runs') fetchRuns()
}

// ============ 运行 ============
const runDialogVisible = ref(false)
const runHost = ref('')
const runLoading = ref(false)
const runEstimate = ref(null)

const runHostValid = computed(() => !runHost.value || isValidHost(runHost.value))

const estimateText = computed(() => {
  const e = runEstimate.value
  if (!e) return ''
  if (e.estimated_seconds == null) return '预计耗时：暂无历史执行数据，无法预估'
  const secs = Number(e.estimated_seconds)
  const human = secs >= 60 ? `${Math.floor(secs / 60)} 分 ${secs % 60} 秒` : `${secs} 秒`
  return `预计耗时约 ${human}（基于 ${e.sampled}/${e.total} 条用例历史，未计并发，仅供参考）`
})

// 确认文案：用例数 + 并发口径 +（有历史时）预估耗时；无历史不编造
const runConfirmText = computed(() => `将运行「${suite.value.name || ''}」共 `
  + `${memberCases.value.length} 条用例，将并发执行（受项目并发上限约束）。`)

const fetchEstimate = async () => {
  runEstimate.value = null
  try {
    const res = await getSuiteEstimate(suiteId.value)
    runEstimate.value = res.data
  } catch {
    // 预估是辅助信息，失败不阻断运行
  }
}

const submitRun = async (host = '') => {
  runLoading.value = true
  try {
    const res = await runSuite(suiteId.value, host)
    ElMessage.success(`第 ${res.data.run_no} 轮已提交，共 ${res.data.total} 条用例`)
    runDialogVisible.value = false
    activeTab.value = 'runs'
    fetchRuns()
  } catch {
    // 空集/环境非法 400 等由拦截器统一提示
  } finally {
    runLoading.value = false
  }
}

const handleRun = async () => {
  if (!hasCases.value) return
  await fetchEstimate()
  if (suite.value.environment) {
    const text = estimateText.value
      ? `${runConfirmText.value}\n${estimateText.value}` : runConfirmText.value
    try {
      await ElMessageBox.confirm(text, `运行测试集：${suite.value.name}`,
        { confirmButtonText: '确认运行', cancelButtonText: '取消', type: 'warning' })
    } catch {
      return
    }
    await submitRun()
    return
  }
  runHost.value = projectEnvs.value[0] || ''
  runDialogVisible.value = true
}

const handleRunConfirm = async () => {
  if (!runHost.value) {
    ElMessage.warning('请选择或输入执行环境')
    return
  }
  if (!runHostValid.value) {
    ElMessage.warning('环境地址格式不正确（需 http(s):// 完整 URL）')
    return
  }
  await submitRun(runHost.value)
}

// ============ 项目上下文（环境候选 / 登录态候选） ============
const loadProjectContext = async () => {
  // 壳已缓存项目 meta 时直接复用（业务页不再各自请求，避免绕过壳的 403/404 分流）
  const cachedMeta = shellStore.metaOf(projectId.value)
  if (cachedMeta) {
    projectEnvs.value = cachedMeta.environments || []
  } else {
    try {
      const res = await getProjectMeta(projectId.value)
      if (life.isDisposed()) return
      projectEnvs.value = res.data.environments || []
    } catch {
      // 环境为空时仍可在运行对话框手填
    }
  }
  try {
    const res = await getAuthProfiles(projectId.value, { page_size: 100 })
    if (life.isDisposed()) return
    authProfiles.value = res.data.results || []
  } catch {
    // 无登录态时仅显示 id 占位
  }
}

onMounted(async () => {
  // 挂载拉取共用同一 AbortController：路由离开即取消在途请求
  const { signal } = life.newController()
  await fetchDetail({ signal })
  await fetchRuns({ signal })
  loadProjectContext()
})

onBeforeUnmount(() => {
  stopPolling()
  if (caseSearchTimer) clearTimeout(caseSearchTimer)
})
</script>

<style scoped>
.suite-detail {
  padding: 0;
}

.header-card {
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
  color: var(--ui-muted);
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.header-actions .el-button {
  margin-left: 0;
}

.pane-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}

.pane-hint {
  font-size: 12px;
  color: var(--ui-muted);
}

.pane-toolbar .el-button {
  margin-left: auto;
}

.badge-na {
  color: var(--ui-muted);
  font-size: 12px;
}

.status-cell {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-wrap: wrap;
  gap: 6px;
}

.diff-badges {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

/* 与上一轮对比：↑ 新增失败（红）/ ↓ 修复（绿）/ = 持续失败（灰） */
.diff-badge {
  padding: 0 6px;
  border-radius: var(--radius-pill);
  font-size: 12px;
  font-weight: 600;
  line-height: 18px;
}

.diff-badge--up {
  color: var(--danger);
  background: color-mix(in oklab, var(--danger) 14%, transparent);
}

.diff-badge--down {
  color: var(--success);
  background: color-mix(in oklab, var(--success) 14%, transparent);
}

.diff-badge--same {
  color: var(--muted);
  background: color-mix(in oklab, var(--muted) 14%, transparent);
}

.case-search {
  margin-bottom: 12px;
}

.run-summary {
  margin: 0;
  font-size: 13px;
  color: var(--ui-muted);
  line-height: 1.5;
}

.run-estimate {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--muted, #909399);
  line-height: 1.5;
}

/* ══ 深色覆盖（html.dark，方案 B：仅追加覆盖段，浅色零改动；颜色一律走 glass token） ══ */
html.dark .header-meta,
html.dark .run-summary {
  color: var(--fg-2);
}

html.dark .pane-hint,
html.dark .badge-na {
  color: var(--muted);
}
</style>
