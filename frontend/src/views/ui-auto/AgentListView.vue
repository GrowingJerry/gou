<template>
  <div class="agent-list">
    <el-card class="toolbar-card">
      <el-row :gutter="20" justify="space-between" align="middle">
        <el-col :span="14">
          <span class="toolbar-hint">
            Agent 部署在目标设备上，绑定后该设备即可用于录制与回放
          </span>
        </el-col>
        <el-col :span="10" style="text-align: right">
          <el-button :icon="Download" @click="openDownloadDialog">Agent 下载</el-button>
          <el-button type="primary" @click="openBindDialog">
            <el-icon><Plus /></el-icon>
            添加 Agent
          </el-button>
        </el-col>
      </el-row>
    </el-card>

    <el-card class="list-card">
      <el-alert
        v-if="wsDenied"
        type="error"
        :closable="false"
        show-icon
        title="实时状态订阅被拒绝（无权限），列表为最近一次快照"
        style="margin-bottom: 12px"
      />
      <el-table v-loading="loading" :data="agentList" stripe style="width: 100%">
        <el-table-column prop="name" label="名称" min-width="150" show-overflow-tooltip />
        <el-table-column label="状态" width="100">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">{{ statusText(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="设备" min-width="140" show-overflow-tooltip>
          <template #default="{ row }">{{ row.host_info?.device_name || '-' }}</template>
        </el-table-column>
        <el-table-column label="版本" width="110">
          <template #default="{ row }">{{ row.host_info?.version || '-' }}</template>
        </el-table-column>
        <el-table-column label="最近心跳" width="140">
          <template #default="{ row }">{{ relativeTime(row.last_heartbeat_at) }}</template>
        </el-table-column>
        <el-table-column label="令牌到期" width="120">
          <template #default="{ row }">{{ formatDate(row.token_expires_at) }}</template>
        </el-table-column>
        <el-table-column prop="user_name" label="绑定人" width="120" show-overflow-tooltip />
        <el-table-column label="操作" width="90" fixed="right">
          <template #default="{ row }">
            <el-button type="danger" link @click="handleRevoke(row)">吊销</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <template v-if="!loading">
            <el-empty description="该项目还没有绑定 Agent；添加后可在目标设备上录制与回放">
              <el-button type="primary" @click="openBindDialog">
                <el-icon><Plus /></el-icon>
                添加 Agent
              </el-button>
            </el-empty>
          </template>
        </template>
      </el-table>

      <div class="pagination-container">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :total="total"
          :page-sizes="[10, 20, 50]"
          layout="total, sizes, prev, pager, next, jumper"
          @size-change="reload"
          @current-change="reload"
        />
      </div>
    </el-card>

    <el-dialog v-model="downloadDialogVisible" title="Agent 下载" width="560px">
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="免 Python、pip 依赖和 Chromium 安装。完整包不含项目 Token，启动时使用一次性绑定码。"
        style="margin-bottom: 16px"
      />
      <el-form label-width="90px" @submit.prevent>
        <el-form-item label="系统 / 架构">
          <el-select v-model="selectedPlatform" style="width: 100%" :loading="packageLoading">
            <el-option
              v-for="option in packageOptions"
              :key="option.platform"
              :value="option.platform"
              :label="option.available ? option.label : `${option.label}（待发布）`"
              :disabled="!option.available"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template v-if="selectedPackage">
        <p class="package-description">{{ selectedPackage.description }}</p>
        <p v-if="selectedPackage.available" class="package-meta">
          版本 {{ selectedPackage.agent_version || '-' }} · {{ formatPackageSize(selectedPackage.size) }}
        </p>
      </template>
      <el-alert v-if="packageError" type="error" :closable="false" show-icon :title="packageError" />
      <template #footer>
        <el-button @click="downloadDialogVisible = false">取消</el-button>
        <el-button
          type="primary"
          :loading="downloading"
          :disabled="!selectedPackage?.available"
          @click="downloadPackage"
        >
          下载 Agent
        </el-button>
      </template>
    </el-dialog>

    <!-- 添加 Agent 弹窗：打开即生成绑定码，命令仅本弹窗可见 -->
    <el-dialog
      v-model="bindDialogVisible"
      title="添加 Agent"
      width="560px"
      :close-on-click-modal="false"
      @close="resetBindDialog"
    >
      <el-alert type="info" :closable="false" show-icon style="margin-bottom: 16px">
        <template #title>
          在目标设备上执行下方命令完成绑定；绑定码 30 分钟内有效且仅本次可见，关闭弹窗后无法再次查看。
        </template>
      </el-alert>
      <el-form label-width="90px" @submit.prevent>
        <el-form-item label="启动平台">
          <el-select v-model="bindPlatform" style="width: 100%" @change="generateBindCode">
            <el-option value="windows-x64" label="Windows x64（start_agent.cmd）" />
            <el-option value="kylin-v10-arm64" label="麒麟 V10 ARM64（start_agent.sh）" />
          </el-select>
        </el-form-item>
        <el-form-item label="名称提示">
          <el-input
            v-model="nameHint"
            maxlength="100"
            placeholder="可选，如：录制机-A（会拼进启动命令）"
          />
        </el-form-item>
      </el-form>

      <el-alert v-if="bindError" type="error" :closable="false" show-icon :title="bindError" />
      <div v-else-if="!bindData" class="bind-placeholder">正在生成绑定码…</div>
      <template v-else>
        <div class="command-head">
          <span>启动命令（在 Agent 设备上执行）</span>
          <span class="countdown" :class="{ 'is-expired': bindExpired }">
            {{ bindExpired ? '已过期' : `剩余 ${countdownText}` }}
          </span>
        </div>
        <pre class="command-text">{{ bindData.command }}</pre>
        <p class="bind-tip">
          {{ bindExpired
            ? '绑定码已过期，请重新生成后再执行命令。'
            : '绑定码仅本次有效；命令含明文绑定码，请勿转发给无关人员。' }}
        </p>
      </template>

      <template #footer>
        <el-button v-if="bindData && !bindExpired" @click="copyCommand">复制命令</el-button>
        <el-button
          v-if="bindData"
          :type="bindExpired ? 'primary' : 'default'"
          :loading="bindLoading"
          @click="generateBindCode"
        >
          重新生成
        </el-button>
        <el-button @click="bindDialogVisible = false">关闭</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Download, Plus } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

import { createBindCode, listAgents, revokeAgent } from '@/api/agent'
import { downloadAgentPackage, listAgentPackages } from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { createWsClient, WS_CLOSE_FORBIDDEN, WS_FAIL_THRESHOLD } from '@/utils/wsClient'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))

const life = usePageLifecycle()

// ---- 列表（WS 状态优先，连续失败 3 次降级 10s 轮询） ----
const HTTP_POLL_INTERVAL = 10000

const agentList = ref([])
const loading = ref(false)
const page = ref(1)
const pageSize = ref(10)
const total = ref(0)
// WS 鉴权被拒（4403）：HTTP 兜底同样无权限，停轮询并在列表上方提示
const wsDenied = ref(false)

let wsClient = null
let pollTimer = null
let countdownTimer = null
let activeLoadingGen = null

const statusText = (s) => ({ online: '在线', busy: '忙碌', offline: '离线' }[s] || s || '-')
const statusTagType = (s) => ({ online: 'success', busy: 'warning', offline: 'info' }[s] || 'info')

const formatDate = (t) => (t ? dayjs(t).format('YYYY-MM-DD') : '-')
const relativeTime = (t) => {
  if (!t) return '从未'
  const diff = Date.now() - new Date(t).getTime()
  if (!Number.isFinite(diff)) return '-'
  if (diff < 60000) return '刚刚'
  if (diff < 3600000) return `${Math.floor(diff / 60000)} 分钟前`
  if (diff < 86400000) return `${Math.floor(diff / 3600000)} 小时前`
  return dayjs(t).format('MM-DD HH:mm')
}

const fetchAgents = async ({ quiet = false } = {}) => {
  const gen = life.begin()
  if (!quiet) {
    activeLoadingGen = gen
    loading.value = true
  }
  try {
    // 轮询/快照对齐一律静默：失败下趟重试，不打扰用户
    const res = await listAgents(
      projectId.value,
      { page: page.value, page_size: pageSize.value },
      { silent: quiet },
    )
    if (life.isStale(gen)) return
    agentList.value = res.data?.results || []
    total.value = res.data?.count || 0
  } catch {
    // 非静默请求由全局拦截器统一提示；静默刷新失败下趟重试。
  } finally {
    if (!quiet && activeLoadingGen === gen) {
      loading.value = false
      activeLoadingGen = null
    }
  }
}

const reload = () => fetchAgents()
const refreshQuietly = () => fetchAgents({ quiet: true })

const stopHttpPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const startHttpPolling = () => {
  if (pollTimer || !projectId.value || life.isDisposed()) return
  refreshQuietly()
  pollTimer = setInterval(refreshQuietly, HTTP_POLL_INTERVAL)
}

// 广播只带增量字段：就地更新状态/心跳，其余列沿用快照
const applyStatus = (payload) => {
  if (!payload || payload.agent_id == null) return
  agentList.value = agentList.value.map((agent) => (
    agent.id === payload.agent_id
      ? {
        ...agent,
        status: payload.status || agent.status,
        last_heartbeat_at: payload.last_heartbeat_at ?? agent.last_heartbeat_at,
      }
      : agent
  ))
}

const stopWs = () => {
  if (wsClient) {
    wsClient.close()
    wsClient = null
  }
}

const startWs = () => {
  if (!projectId.value || wsClient) return
  wsClient = createWsClient({
    // 契约 path 用 project；Consumer 读取 project_id —— 双参数兼容两端口径
    path: `/ws/agents/?project=${projectId.value}&project_id=${projectId.value}`,
    onOpen: () => {
      if (life.isDisposed()) return
      wsDenied.value = false   // 建连成功：清掉鉴权拒绝态
      stopHttpPolling()   // WS 恢复：停降级轮询
      refreshQuietly()    // 断线期间可能漏事件，重连后按快照对齐
    },
    onMessage: (message) => {
      if (life.isDisposed()) return
      if (message?.type === 'agent_status') applyStatus(message.payload)
    },
    onClose: ({ code, failCount }) => {
      // 4403 优先：鉴权拒绝时 HTTP 兜底同样无权限，停掉已跑的轮询且不再启动
      if (code === WS_CLOSE_FORBIDDEN) {
        stopHttpPolling()
        wsDenied.value = true
        return
      }
      if (failCount >= WS_FAIL_THRESHOLD) startHttpPolling()
    },
  })
  wsClient.connect()
}

// ---- 独立离线 Agent 包（#129）：平台发布状态由后端读取 ----
const downloadDialogVisible = ref(false)
const packageOptions = ref([])
const packageLoading = ref(false)
const packageError = ref('')
const selectedPlatform = ref('windows-x64')
const downloading = ref(false)
const selectedPackage = computed(() => packageOptions.value.find(
  option => option.platform === selectedPlatform.value,
))

const formatPackageSize = (size) => {
  if (!Number.isFinite(size)) return '-'
  return `${(size / 1024 / 1024).toFixed(1)} MB`
}

const fetchPackageOptions = async () => {
  packageLoading.value = true
  packageError.value = ''
  try {
    const res = await listAgentPackages(projectId.value)
    packageOptions.value = res.data?.platforms || []
  } catch {
    packageOptions.value = []
    packageError.value = 'Agent 下载信息获取失败，请稍后重试'
  } finally {
    packageLoading.value = false
  }
}

const openDownloadDialog = () => {
  packageError.value = ''
  downloadDialogVisible.value = true
  if (!packageOptions.value.length) fetchPackageOptions()
}

const downloadPackage = async () => {
  if (!selectedPackage.value?.available || downloading.value) return
  downloading.value = true
  packageError.value = ''
  try {
    const blob = await downloadAgentPackage(projectId.value, selectedPlatform.value)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = selectedPackage.value.filename || `agent-${selectedPlatform.value}.zip`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(link.href)
    ElMessage.success('Agent 下载成功')
  } catch (error) {
    packageError.value = error?.message || 'Agent 下载失败，请稍后重试'
  } finally {
    downloading.value = false
  }
}

// ---- 添加 Agent（绑定码 30 分钟倒计时） ----
const bindDialogVisible = ref(false)
const bindLoading = ref(false)
const bindError = ref('')
const bindData = ref(null)
const bindPlatform = ref('windows-x64')
const nameHint = ref('')
const countdownSeconds = ref(0)

const countdownText = computed(() => {
  const s = Math.max(0, countdownSeconds.value)
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
})
const bindExpired = computed(() => !!bindData.value && countdownSeconds.value <= 0)

const stopCountdown = () => {
  if (countdownTimer) {
    clearInterval(countdownTimer)
    countdownTimer = null
  }
}

const startCountdown = (payload) => {
  stopCountdown()
  const expiresAt = payload?.expires_at ? new Date(payload.expires_at).getTime() : NaN
  countdownSeconds.value = Number.isFinite(expiresAt)
    ? Math.max(0, Math.round((expiresAt - Date.now()) / 1000))
    : Math.max(0, Number(payload?.expires_in) || 0)
  countdownTimer = setInterval(() => {
    countdownSeconds.value = Math.max(0, countdownSeconds.value - 1)
    if (countdownSeconds.value <= 0) stopCountdown()
  }, 1000)
}

let bindGeneration = 0
const generateBindCode = async () => {
  const generation = ++bindGeneration
  bindLoading.value = true
  bindError.value = ''
  try {
    const res = await createBindCode(
      projectId.value, nameHint.value.trim() || undefined, bindPlatform.value,
    )
    if (!bindDialogVisible.value || generation !== bindGeneration) return
    bindData.value = res.data || null
    if (bindData.value) startCountdown(bindData.value)
  } catch {
    if (!bindDialogVisible.value || generation !== bindGeneration) return
    bindData.value = null
    bindError.value = '绑定码生成失败，请稍后重试'
  } finally {
    if (generation === bindGeneration) bindLoading.value = false
  }
}

const openBindDialog = () => {
  stopCountdown()
  nameHint.value = ''
  bindData.value = null
  bindError.value = ''
  countdownSeconds.value = 0
  bindDialogVisible.value = true
  generateBindCode()
}

const resetBindDialog = () => {
  stopCountdown()
  bindData.value = null
  bindError.value = ''
  countdownSeconds.value = 0
}

// 剪贴板 API 仅安全上下文可用；HTTP 部署回退 execCommand 临时文本域
const copyText = async (text) => {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text)
    return
  }
  const textarea = document.createElement('textarea')
  textarea.value = text
  textarea.setAttribute('readonly', '')
  textarea.style.position = 'fixed'
  textarea.style.opacity = '0'
  document.body.appendChild(textarea)
  let ok = false
  try {
    textarea.select()
    ok = typeof document.execCommand === 'function' && document.execCommand('copy')
  } finally {
    document.body.removeChild(textarea)
  }
  if (!ok) throw new Error('copy-failed')
}

const copyCommand = async () => {
  const command = bindData.value?.command
  if (!command) return
  try {
    await copyText(command)
    ElMessage.success('启动命令已复制')
  } catch {
    ElMessage.warning('复制失败，请手动选择命令文本复制')
  }
}

// ---- 吊销（确认文案明示后果） ----
const handleRevoke = async (row) => {
  try {
    await ElMessageBox.confirm(
      `吊销后「${row.name}」将立即断开连接并清除令牌，该设备需重新绑定才能继续使用。`,
      '吊销 Agent',
      { confirmButtonText: '确认吊销', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    const res = await revokeAgent(row.id)
    const status = res.data?.status || 'offline'
    agentList.value = agentList.value.map((agent) => (
      agent.id === row.id ? { ...agent, status } : agent
    ))
    ElMessage.success('已吊销，该设备需重新绑定')
  } catch {
    // 拦截器已统一提示
  }
}

onMounted(() => {
  fetchAgents()
  fetchPackageOptions()
  startWs()
  if (route.query.download === '1') openDownloadDialog()
  // US-GUIDE-01 步骤①「复制启动命令」：复用本页添加弹窗生成绑定码并展示命令。
  // 用完即清 add 参数：刷新/回退不会重复生成一次性绑定码（每张码都会被消费或过期）。
  if (route.query.add === '1') {
    openBindDialog()
  }
  if (route.query.add === '1' || route.query.download === '1') {
    const query = { ...route.query }
    delete query.add
    delete query.download
    router.replace({ query })
  }
})

// WS 重连定时器/降级轮询/倒计时都挂在页面上，卸载即收口
life.onDispose(() => {
  stopWs()
  stopHttpPolling()
  stopCountdown()
})
</script>

<style scoped>
.agent-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.toolbar-card {
  padding: 12px 16px;
}

.toolbar-hint {
  font-size: 13px;
  color: var(--ui-muted);
}

.pagination-container {
  display: flex;
  justify-content: flex-end;
  margin-top: 12px;
}

.bind-placeholder {
  padding: 20px 0;
  text-align: center;
  font-size: 13px;
  color: var(--ui-muted);
}

.package-description,
.package-meta {
  margin: 0 0 12px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--ui-muted);
}

.command-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
  font-size: 13px;
  color: var(--ui-muted);
}

.countdown {
  font-variant-numeric: tabular-nums;
  color: var(--ui-warning);
}

.countdown.is-expired {
  color: var(--ui-danger);
}

.command-text {
  margin: 0;
  padding: 12px;
  border-radius: 8px;
  background: var(--ui-subtle);
  color: var(--ui-text);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  word-break: break-all;
}

.bind-tip {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--ui-muted);
}

/* ══ 深色覆盖（html.dark，仅追加覆盖段，浅色零改动） ══ */
html.dark .toolbar-hint,
html.dark .bind-placeholder,
html.dark .bind-tip {
  color: var(--muted);
}

html.dark .command-head {
  color: var(--fg-2);
}

html.dark .command-text {
  background: var(--glass-bg-2);
  color: var(--fg);
}
</style>
