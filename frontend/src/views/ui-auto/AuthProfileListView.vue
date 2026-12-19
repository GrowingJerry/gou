<template>
  <div class="auth-profile-list">
    <el-card class="toolbar-card">
      <el-row :gutter="20" justify="space-between" align="middle">
        <el-col :span="16">
          <el-input
            v-model="searchKeyword"
            placeholder="按登录态名称搜索"
            clearable
            style="max-width: 360px"
            @input="handleSearch"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
        </el-col>
        <el-col :span="8" style="text-align: right">
          <el-button type="primary" @click="openCaptureDialog()">
            <el-icon><Plus /></el-icon>
            新建捕获
          </el-button>
        </el-col>
      </el-row>
    </el-card>

    <el-card class="list-card">
      <el-table v-loading="loading" :data="profileList" stripe style="width: 100%">
        <el-table-column prop="name" label="登录态名称" min-width="140" />
        <el-table-column prop="host" label="目标环境" min-width="220" show-overflow-tooltip />
        <el-table-column label="默认" width="90" align="center">
          <template #default="{ row }">
            <el-tag v-if="row.is_default" type="success" size="small">环境默认</el-tag>
            <span v-else class="badge-na">—</span>
          </template>
        </el-table-column>
        <el-table-column prop="last_refreshed_at" label="最近刷新时间" width="170">
          <template #default="{ row }">{{ formatTime(row.last_refreshed_at) }}</template>
        </el-table-column>
        <el-table-column prop="created_at" label="创建时间" width="170">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="360" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link @click="openRefreshDialog(row)">刷新</el-button>
            <el-button type="warning" link @click="openCaptureDialog(row)">重新捕获</el-button>
            <el-button v-if="!row.is_default" type="success" link @click="handleSetDefault(row)">设为默认</el-button>
            <el-button v-else type="info" link @click="handleUnsetDefault(row)">取消默认</el-button>
            <el-button type="danger" link @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <!-- 空态引导：loading 期间不闪空态；非搜索 → 新建引导，搜索无结果 → 普通提示 -->
          <template v-if="!loading">
            <el-empty v-if="!searchKeyword" description="登录态保存各环境的登录会话，录制与执行自动复用，无需反复登录">
              <el-button type="primary" @click="openCaptureDialog()">
                <el-icon><Plus /></el-icon>
                新建登录态
              </el-button>
            </el-empty>
            <el-empty v-else description="未找到匹配的登录态" />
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
          @size-change="fetchList"
          @current-change="fetchList"
        />
      </div>
    </el-card>

    <!-- V2 捕获对话框（两阶段；BR-2：凭证不进平台） -->
    <el-dialog
      v-model="captureDialogVisible"
      :title="captureProfile ? '重新捕获登录态' : '新建登录态捕获'"
      width="520px"
      :close-on-click-modal="false"
      @close="handleCaptureDialogClose"
    >
      <!-- 阶段①：环境 + 名称 -->
      <template v-if="capturePhase === 'form'">
        <el-form label-width="90px">
          <el-form-item label="目标环境" required>
            <el-select v-model="captureForm.host" placeholder="选择环境" style="width: 100%"
                       :disabled="!!captureProfile">
              <el-option
                v-for="env in projectEnvironments"
                :key="env"
                :label="env"
                :value="env"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="名称" required>
            <el-input v-model="captureForm.name" placeholder="如：admin" :disabled="!!captureProfile" />
          </el-form-item>
          <!-- 执行设备（默认服务器本地；在线 Agent 可选，浏览器在对应设备打开） -->
          <el-form-item label="执行设备">
            <el-select
              v-model="captureForm.agent"
              clearable
              :placeholder="captureAgents.length ? '服务器本地（默认）' : '暂无在线 Agent'"
              :disabled="!captureAgents.length"
              style="width: 100%"
            >
              <el-option
                v-for="agent in captureAgents"
                :key="agent.id"
                :label="captureAgentLabel(agent)"
                :value="agent.id"
              />
            </el-select>
            <span class="form-hint">{{ captureDeviceHint }}</span>
          </el-form-item>
        </el-form>
        <p class="suggest-hint">
          {{ captureOpenedHint }}，请在其中完成登录（支持验证码/多步登录）；
          账号密码直接敲在被测系统登录页，不经过本平台。
        </p>
      </template>

      <!-- 阶段②：等待手工登录 -->
      <template v-else>
        <el-alert type="info" :closable="false" show-icon>
          <template #title>
            {{ captureDeviceName }}已打开并导航至 {{ captureForm.host }}，请在其中完成登录。
            完成后回到本窗口点「完成并导出」。
          </template>
        </el-alert>
        <p class="wait-tip">
          等待中（{{ countdownText }}）……浏览器意外关闭或超时将自动取消
        </p>
      </template>

      <template #footer>
        <template v-if="capturePhase === 'form'">
          <el-button @click="captureDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="captureStarting" @click="handleStartCapture">开始捕获</el-button>
        </template>
        <template v-else>
          <el-button @click="handleCancelCapture">取消捕获</el-button>
          <el-button type="success" :loading="captureCompleting" @click="handleCompleteCapture">完成并导出</el-button>
        </template>
      </template>
    </el-dialog>
    <!-- 刷新登录态弹窗（US-AUTH-02 B6：有来源会话→一键重放；无来源→引导手工重捕） -->
    <el-dialog
      v-model="refreshDialogVisible"
      title="刷新登录态"
      width="480px"
      :close-on-click-modal="false"
      @close="stopRefreshPolling"
    >
      <template v-if="refreshPhase === 'requesting'">
        <el-alert type="info" :closable="false" show-icon title="正在发起刷新请求……" />
      </template>
      <template v-else-if="refreshPhase === 'replay'">
        <el-alert v-if="refreshRunning" type="info" :closable="false" show-icon
                  title="一键重放刷新进行中……" description="服务端正按来源会话重放登录流程，请稍候" />
        <el-alert v-else-if="refreshError" type="error" :closable="false" show-icon
                  title="刷新失败" :description="refreshError" />
        <el-alert v-else type="success" :closable="false" show-icon
                  title="登录态已刷新" description="新登录态已覆盖保存，后续录制/执行直接生效" />
      </template>
      <template v-else-if="refreshPhase === 'manual'">
        <el-alert type="warning" :closable="false" show-icon
                  title="该登录态无来源会话，无法一键重放"
                  :description="refreshMessage || '请使用「重新捕获」手工登录一次完成覆盖'" />
      </template>
      <template v-else>
        <el-alert type="error" :closable="false" show-icon title="刷新请求失败" :description="refreshError" />
      </template>
      <template #footer>
        <el-button @click="refreshDialogVisible = false">关闭</el-button>
        <el-button v-if="refreshPhase === 'manual'" type="primary"
                   @click="refreshDialogVisible = false; openCaptureDialog(refreshProfile)">前往重新捕获</el-button>
        <el-button v-if="(refreshPhase === 'replay' && !refreshRunning && refreshError) || refreshPhase === 'failed'"
                   type="primary" @click="requestRefresh">重试</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Search } from '@element-plus/icons-vue'

import { getProjectMeta } from '@/api/project'
import {
  cancelAuthCapture, completeAuthCapture, createAuthCapture, deleteAuthProfile,
  getAuthCaptureStatus, getAuthExtractionStatus, getAuthProfiles, refreshAuthProfile,
  setAuthProfileDefault, unsetAuthProfileDefault,
} from '@/api/uiAuto'
import { listAgents } from '@/api/agent'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { useShellStore } from '@/stores/shell'

const route = useRoute()
const projectId = computed(() => parseInt(route.params.projectId))
const shellStore = useShellStore()

const life = usePageLifecycle()

// ============ 列表 ============
const loading = ref(false)
const profileList = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const searchKeyword = ref('')

const fetchList = async () => {
  const gen = life.begin()
  const { signal } = life.newController()
  loading.value = true
  try {
    const res = await getAuthProfiles(projectId.value, {
      page: page.value, page_size: pageSize.value, keyword: searchKeyword.value || undefined,
    }, { signal })
    if (life.isStale(gen)) return
    profileList.value = res.data.results || []
    total.value = res.data.total || 0
  } catch (error) {
    // 路由离开/新请求主动取消不算加载失败（拦截器已静默 ERR_CANCELED）
    if (life.isStale(gen)) return
    throw error
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

const handleSearch = () => {
  page.value = 1
  fetchList()
}

const formatTime = (t) => (t ? new Date(t).toLocaleString('zh-CN', { hour12: false }) : '-')

// ============ 删除/默认标记 ============
const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(`确定删除登录态「${row.name}」吗？`, '警告',
      { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' })
  } catch {
    return
  }
  await deleteAuthProfile(row.id)
  ElMessage.success('已删除')
  fetchList()
}

const handleSetDefault = async (row) => {
  await setAuthProfileDefault(row.id)
  ElMessage.success('已设为环境默认')
  fetchList()
}
const handleUnsetDefault = async (row) => {
  await unsetAuthProfileDefault(row.id)
  ElMessage.success('已取消默认')
  fetchList()
}

// ============ V2 捕获对话框（两阶段） ============
const projectEnvironments = ref([])
const captureDialogVisible = ref(false)
const captureProfile = ref(null)  // 非空=重新捕获（覆盖）
const capturePhase = ref('form')  // form | waiting
const captureForm = reactive({ host: '', name: '', agent: null })
const captureStarting = ref(false)
const captureCompleting = ref(false)
const captureId = ref(null)
const countdownText = ref('')
let capturePollTimer = null

// 项目内在线 Agent（执行设备候选；无可用时仍可服务器本地捕获）
const captureAgents = ref([])
const captureAgentLabel = (agent) => (
  agent.host_info?.device_name ? `${agent.name}（${agent.host_info.device_name}）` : agent.name
)
const captureDeviceHint = computed(() => {
  if (captureForm.agent) return '浏览器将在所选设备上打开'
  return captureAgents.value.length ? '默认使用服务器本地浏览器' : '暂无在线 Agent，仍可使用服务器本地捕获'
})
// 捕获文案按执行位置区分：选了 Agent 是执行设备本地浏览器，否则是服务端浏览器
const captureDeviceName = computed(() => (captureForm.agent ? '所选设备的浏览器' : '服务端浏览器'))
const captureOpenedHint = computed(() => (
  captureForm.agent ? '提交后将在所选设备上打开一个干净的浏览器窗口' : '提交后服务端将打开一个干净的浏览器窗口'
))
const fetchCaptureAgents = async () => {
  try {
    const res = await listAgents(projectId.value, { page_size: 100 }, { silent: true })
    if (life.isDisposed()) return
    captureAgents.value = (res.data?.results || []).filter((agent) => agent.status === 'online')
  } catch {
    if (life.isDisposed()) return
    captureAgents.value = []  // 拉取失败按无 Agent 处理，不阻塞本地捕获
  }
}

const openCaptureDialog = (row) => {
  captureProfile.value = row || null
  captureForm.host = row ? row.host : (projectEnvironments.value[0] || '')
  captureForm.name = row ? row.name : ''
  captureForm.agent = null
  capturePhase.value = 'form'
  captureId.value = null
  captureDialogVisible.value = true
  fetchCaptureAgents()
}

const handleStartCapture = async () => {
  if (!captureForm.host || !captureForm.name) {
    ElMessage.warning('目标环境与名称必填')
    return
  }
  captureStarting.value = true
  try {
    const res = await createAuthCapture(projectId.value, {
      host: captureForm.host,
      name: captureForm.name,
      ...(captureProfile.value ? { profile_id: captureProfile.value.id } : {}),
      ...(captureForm.agent ? { agent: captureForm.agent } : {}),
    })
    if (life.isDisposed()) {
      // 卸载后才返回的创建响应：按返回 id 兜底取消一次，避免留下无人收口的捕获会话
      cancelCaptureOnce(res.data.capture_id)
      return
    }
    captureId.value = res.data.capture_id
    capturePhase.value = 'waiting'
    startCapturePolling()
  } catch (e) {
    // 拦截器统一提示（撞维度 400 等）
  } finally {
    captureStarting.value = false
  }
}

// 取消捕获按 capture_id 去重：关窗/卸载/手动取消可能并发触发，同一会话只发一次 cancel
const cancelledCaptures = new Set()
const cancelCaptureOnce = (id) => {
  if (!id || cancelledCaptures.has(id)) return
  cancelledCaptures.add(id)
  cancelAuthCapture(id).catch(() => {})  // 会话已结束/回收按幂等处理
}

const startCapturePolling = () => {
  stopCapturePolling()
  countdownText.value = '05:00'
  const deadline = Date.now() + 5 * 60 * 1000
  capturePollTimer = setInterval(async () => {
    if (life.isDisposed()) {
      stopCapturePolling()
      return
    }
    const left = Math.max(0, deadline - Date.now())
    const mm = String(Math.floor(left / 60000)).padStart(2, '0')
    const ss = String(Math.floor((left % 60000) / 1000)).padStart(2, '0')
    countdownText.value = `${mm}:${ss}`
    try {
      const res = await getAuthCaptureStatus(captureId.value)
      if (life.isDisposed()) return
      const st = res.data.status
      if (['completed', 'failed', 'cancelled', 'timeout'].includes(st)) {
        if (st === 'failed' || st === 'timeout') {
          ElMessage.warning(st === 'timeout' ? '等待超时，捕获已自动取消' : '捕获失败')
          resetCaptureDialog()
        }
        stopCapturePolling()
      }
    } catch (e) {
      if (life.isDisposed()) return
      // 会话消失（超时/异常回收）→ 结束等待态
      if (e?.response?.status === 404) {
        ElMessage.warning('捕获会话已结束')
        resetCaptureDialog()
      }
      stopCapturePolling()
    }
  }, 2000)
}

const stopCapturePolling = () => {
  if (capturePollTimer) {
    clearInterval(capturePollTimer)
    capturePollTimer = null
  }
}

const handleCompleteCapture = async () => {
  captureCompleting.value = true
  try {
    const res = await completeAuthCapture(captureId.value)
    ElMessage.success('登录态已保存')
    stopCapturePolling()
    resetCaptureDialog()
    fetchList()
  } catch (e) {
    // 拦截器统一提示
  } finally {
    captureCompleting.value = false
  }
}

const handleCancelCapture = () => {
  cancelCaptureOnce(captureId.value)
  stopCapturePolling()
  resetCaptureDialog()
}

const resetCaptureDialog = () => {
  captureDialogVisible.value = false
  capturePhase.value = 'form'
  captureId.value = null
  captureProfile.value = null
  captureForm.agent = null
}

const handleCaptureDialogClose = () => {
  if (capturePhase.value === 'waiting') {
    // 等待态直接关窗=取消捕获（关浏览器，不留孤儿）
    cancelCaptureOnce(captureId.value)
  }
  stopCapturePolling()
  resetCaptureDialog()
}

// ============ 刷新登录态（US-AUTH-02 B6） ============
const refreshDialogVisible = ref(false)
const refreshProfile = ref(null)
const refreshPhase = ref('requesting')  // requesting | replay | manual | failed
const refreshRunning = ref(false)
const refreshError = ref('')
const refreshMessage = ref('')
let refreshPollTimer = null

const openRefreshDialog = (row) => {
  refreshProfile.value = row
  refreshDialogVisible.value = true
  requestRefresh()
}

const requestRefresh = async () => {
  refreshPhase.value = 'requesting'
  refreshError.value = ''
  refreshMessage.value = ''
  try {
    const res = await refreshAuthProfile(refreshProfile.value.id)
    const data = res.data || {}
    if (data.mode === 'replay') {
      refreshPhase.value = 'replay'
      refreshRunning.value = true
      startRefreshPolling(data.extraction_id)
    } else {
      refreshPhase.value = 'manual'
      refreshMessage.value = res.message || ''
    }
  } catch (e) {
    // 400 且 data.mode='manual' → 按 manual 引导；409 及其他 → 失败态可重试
    const resp = e?.response
    if (resp?.status === 400 && resp?.data?.data?.mode === 'manual') {
      refreshPhase.value = 'manual'
      refreshMessage.value = resp.data.message || ''
    } else {
      refreshPhase.value = 'failed'
      refreshError.value = resp?.data?.message || '刷新请求失败，请稍后重试'
    }
  }
}

const startRefreshPolling = (extractionId) => {
  stopRefreshPolling()
  refreshPollTimer = setInterval(async () => {
    if (life.isDisposed()) {
      stopRefreshPolling()
      return
    }
    try {
      const res = await getAuthExtractionStatus(extractionId)
      if (life.isDisposed()) return
      const st = res.data?.status
      if (st && st !== 'running') {
        stopRefreshPolling()
        refreshRunning.value = false
        if (st === 'success') {
          ElMessage.success('登录态已刷新')
          fetchList()
        } else {
          refreshError.value = res.data?.error || '重放提取失败，可重试或改用「重新捕获」'
        }
      }
    } catch (e) {
      if (life.isDisposed()) return
      stopRefreshPolling()
      refreshRunning.value = false
      refreshError.value = '状态查询失败，请稍后到列表确认最近刷新时间'
    }
  }, 2000)
}

const stopRefreshPolling = () => {
  if (refreshPollTimer) {
    clearInterval(refreshPollTimer)
    refreshPollTimer = null
  }
}

// 登录态捕获的元数据（环境下拉）：壳已缓存项目 meta 时直接复用，避免绕过壳的 403/404 分流
const loadProjectEnvironments = async () => {
  const cachedMeta = shellStore.metaOf(projectId.value)
  if (cachedMeta) {
    projectEnvironments.value = cachedMeta.environments || []
    return
  }
  try {
    const res = await getProjectMeta(projectId.value)
    if (life.isDisposed()) return
    projectEnvironments.value = res.data?.environments || []
  } catch (e) { /* 环境列表为空也可手填（后续可扩展） */ }
}

onMounted(async () => {
  await fetchList()
  loadProjectEnvironments()
})

// 卸载即收口：轮询停表 + 未终态捕获取消（与关窗同一去重口径，只发一次）
life.onDispose(() => {
  stopCapturePolling()
  stopRefreshPolling()
  if (capturePhase.value === 'waiting') cancelCaptureOnce(captureId.value)
})
</script>

<style scoped>
.auth-profile-list { display: flex; flex-direction: column; gap: 12px; }
.toolbar-card { padding: 12px 16px; }
.pagination-container { display: flex; justify-content: flex-end; margin-top: 12px; }
.badge-na { color: var(--ui-muted); font-size: 12px; }
.suggest-hint { font-size: 12px; color: var(--ui-muted); margin: 0; }
.wait-tip { font-size: 12px; color: var(--ui-warning); margin: 10px 0 0; }
.form-hint { margin-left: 10px; font-size: 12px; color: var(--ui-muted); }

/* ══ 深色覆盖（html.dark，方案 B：仅追加覆盖段，浅色零改动） ══ */
html.dark .badge-na { color: var(--muted); }
html.dark .suggest-hint { color: var(--muted); }
html.dark .wait-tip { color: var(--warn); }
html.dark .form-hint { color: var(--muted); }
</style>
