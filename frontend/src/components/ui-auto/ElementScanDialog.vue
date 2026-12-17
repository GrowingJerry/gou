<template>
  <!-- US-ELEM-03：扫描建库——服务端无头扫描 → 暂存勾选/改名 → 确认批量入库 -->
  <el-dialog
    :model-value="modelValue"
    title="扫描建库"
    width="960px"
    :close-on-click-modal="false"
    :before-close="handleBeforeClose"
    @update:model-value="handleVisibleChange"
  >
    <el-steps :active="activeStep" finish-status="success" align-center class="scan-steps">
      <el-step title="填写地址" />
      <el-step title="扫描与筛选" />
      <el-step title="入库结果" />
    </el-steps>

    <!-- 阶段一：页面地址 + 登录态 -->
    <div v-if="stage === 'form'" class="scan-form">
      <el-form label-width="90px" @submit.prevent>
        <el-form-item label="页面地址" required>
          <el-input v-model="url" placeholder="如：https://example.com/login" clearable />
        </el-form-item>
        <el-form-item label="登录态">
          <el-select v-model="authProfileId" placeholder="不使用登录态" clearable class="auth-select">
            <el-option
              v-for="profile in authProfiles"
              :key="profile.id"
              :label="profileLabel(profile)"
              :value="profile.id"
            />
          </el-select>
          <div class="field-hint">需要登录才能访问的页面请选择对应登录态；登录态域名需与页面地址一致</div>
        </el-form-item>
      </el-form>
      <el-alert
        type="info"
        :closable="false"
        show-icon
        title="扫描会以无头浏览器打开该地址，采集当前可见的可交互元素（按钮/输入框/链接等），单页上限 300 条"
        description="不会自动展开折叠区或翻页；扫描结果先进入暂存区，勾选确认后才写入元素库。启用 AI 命名时，页面标题与元素文本会发送到已配置的 AI 服务；AI 不可用时自动规则命名"
      />
    </div>

    <!-- 阶段二：扫描中 / 失败 / 暂存筛选 -->
    <div v-else-if="stage === 'scan'" class="scan-panel">
      <div v-if="scanStatus === 'scanning' && !pollError" class="scan-running">
        <el-icon class="is-loading"><Loading /></el-icon>
        <span>正在扫描页面元素，请稍候…</span>
      </div>
      <el-alert
        v-if="pollError"
        class="scan-alert"
        type="error"
        :closable="false"
        show-icon
        title="扫描状态查询失败"
        :description="pollError"
      />
      <el-alert
        v-else-if="scanStatus === 'failed'"
        class="scan-alert"
        type="error"
        :closable="false"
        show-icon
        title="扫描失败"
        :description="scan?.error || '扫描过程中出现异常，请重试'"
      />
      <el-alert
        v-else-if="scanStatus === 'cancelled'"
        class="scan-alert"
        type="info"
        :closable="false"
        show-icon
        title="扫描已取消"
      />

      <template v-if="scanStatus === 'ready'">
        <div class="scan-head">
          <span class="scan-page">{{ scan?.page_title || scan?.url || url }}</span>
          <el-tag size="small" :type="namingTagType(namingSourceOf())">{{ namingLabel(namingSourceOf()) }}</el-tag>
          <span class="scan-total">共 {{ activeItems.length }} 项</span>
        </div>
        <el-alert
          v-if="scan?.truncated"
          class="scan-alert"
          type="warning"
          :closable="false"
          show-icon
          title="结果已达扫描上限，仅展示部分元素；需完整覆盖请分页面扫描"
        />
        <el-empty v-if="!items.length" description="未扫到可交互元素" />
        <el-empty v-else-if="!activeItems.length" description="已移除全部元素，可关闭弹窗" />
        <template v-else>
          <div class="scan-toolbar">
            <el-checkbox v-model="allSelected" :indeterminate="partSelected">全选</el-checkbox>
            <span class="scan-selected">已选 {{ selectedCount }} / 共 {{ activeItems.length }} 项</span>
          </div>
          <el-table :data="pagedItems" size="small" stripe style="width: 100%">
            <el-table-column width="44">
              <template #default="{ row }">
                <el-checkbox v-model="row.selected" />
              </template>
            </el-table-column>
            <el-table-column label="元素名称" min-width="220">
              <template #default="{ row }">
                <el-input v-model="row.name" size="small" placeholder="元素名称" />
              </template>
            </el-table-column>
            <el-table-column label="类型" width="90">
              <template #default="{ row }">{{ row.role || row.tag || '-' }}</template>
            </el-table-column>
            <el-table-column label="定位" min-width="220" show-overflow-tooltip>
              <template #default="{ row }">
                <code class="locator-text">{{ locatorText(row) }}</code>
              </template>
            </el-table-column>
            <el-table-column label="命名来源" width="100" align="center">
              <template #default="{ row }">
                <el-tag :type="namingTagType(namingSourceOf(row))" size="small">
                  {{ namingLabel(namingSourceOf(row)) }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" width="70" align="center">
              <template #default="{ row }">
                <el-button type="danger" link @click="removeItem(row)">删除</el-button>
              </template>
            </el-table-column>
          </el-table>
          <div class="scan-pagination">
            <el-pagination
              v-model:current-page="page"
              :page-size="PAGE_SIZE"
              :total="activeItems.length"
              layout="total, prev, pager, next"
            />
          </div>
        </template>
      </template>
    </div>

    <!-- 阶段三：确认入库结果 -->
    <div v-else class="result-panel">
      <el-alert
        v-if="confirmResult?.idempotent"
        class="scan-alert"
        type="info"
        :closable="false"
        show-icon
        title="该扫描已确认过，以下为首次确认结果（未重复入库）"
      />
      <el-descriptions :column="3" border size="small" class="result-summary">
        <el-descriptions-item label="新建元素">{{ listCount(confirmResult?.created) }}</el-descriptions-item>
        <el-descriptions-item label="已存在跳过">{{ listCount(confirmResult?.skipped) }}</el-descriptions-item>
        <el-descriptions-item label="写入失败">{{ listCount(confirmResult?.failed) }}</el-descriptions-item>
      </el-descriptions>
      <div v-if="skippedRows.length" class="result-section">
        <div class="section-title">已存在（严格撞库跳过，指向元素库中的既有元素）</div>
        <ul class="result-list">
          <li v-for="(row, idx) in skippedRows" :key="row.key ?? `skip-${idx}`">
            <span class="result-name">{{ rowName(row) }}</span>
            <span class="result-target">已存在元素「{{ rowExistingName(row) }}」</span>
            <el-button
              v-if="row.existing_id"
              class="result-locate"
              link
              type="primary"
              @click="locateExisting(row)"
            >在元素库查看</el-button>
          </li>
        </ul>
      </div>
      <div v-if="failedRows.length" class="result-section">
        <div class="section-title">写入失败</div>
        <ul class="result-list">
          <li v-for="(row, idx) in failedRows" :key="row.key ?? `fail-${idx}`">
            <span class="result-name">{{ rowName(row) }}</span>
            <span class="result-error">{{ row.error || row.reason || '写入失败' }}</span>
          </li>
        </ul>
      </div>
    </div>

    <template #footer>
      <template v-if="stage === 'form'">
        <el-button @click="handleClose">取消</el-button>
        <el-button type="primary" :loading="starting" @click="handleStart">开始扫描</el-button>
      </template>
      <template v-else-if="stage === 'scan'">
        <el-button :loading="cancelling" @click="handleClose">
          {{ scanStatus === 'scanning' && !pollError ? '取消扫描' : '关闭' }}
        </el-button>
        <el-button v-if="canRetry" type="primary" :loading="starting" @click="handleRetry">重试</el-button>
        <el-button
          v-if="scanStatus === 'ready' && activeItems.length"
          type="primary"
          :loading="confirming"
          :disabled="!selectedCount"
          @click="handleConfirm"
        >
          确认入库（{{ selectedCount }}）
        </el-button>
      </template>
      <template v-else>
        <el-button type="primary" @click="handleClose">完成</el-button>
      </template>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Loading } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import {
  cancelElementScan, confirmElementScan, getAuthProfiles, getElementScan,
  startElementScan, updateElementScan,
} from '@/api/uiAuto'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  projectId: { type: [Number, String], default: null },
})

const emit = defineEmits(['update:modelValue', 'confirmed', 'locate'])

const PAGE_SIZE = 20
const POLL_INTERVAL = 1000
const POLL_MAX_FAILURES = 3
// 终态：不再轮询（ready 转暂存表、confirmed 由调用方展示结果）
const TERMINAL_STATUS = ['ready', 'failed', 'cancelled', 'confirmed']
const NAMING_LABEL = { ai: 'AI 命名', rule: '规则命名' }

const url = ref('')
const authProfileId = ref(null)
const authProfiles = ref([])
const starting = ref(false)
const cancelling = ref(false)
const confirming = ref(false)

const scanId = ref(null)
const scan = ref(null)
const items = ref([])
const itemsHydrated = ref(false)
const pollFailures = ref(0)
const pollError = ref('')
const confirmResult = ref(null)
const page = ref(1)
let pollTimer = null
let unmounted = false

const stage = computed(() => {
  if (confirmResult.value) return 'result'
  return scanId.value ? 'scan' : 'form'
})
const activeStep = computed(() => ({ form: 0, scan: 1, result: 2 }[stage.value] || 0))
const scanStatus = computed(() => scan.value?.status || 'scanning')
const canRetry = computed(() => Boolean(pollError.value) || ['failed', 'cancelled'].includes(scanStatus.value))

const profileLabel = (profile) => (profile.host ? `${profile.name} · ${profile.host}` : profile.name)

const namingSourceOf = (row = null) => row?.naming_source || scan.value?.naming_source || ''
const namingLabel = (source) => NAMING_LABEL[source] || '规则命名'
const namingTagType = (source) => (source === 'ai' ? 'success' : 'info')

const locatorText = (row) => {
  const method = row?.method || ''
  const value = row?.value || ''
  return method && value ? `${method}=${value}` : (value || '-')
}

const activeItems = computed(() => items.value.filter((row) => !row.deleted))
const pagedItems = computed(() => {
  const start = (page.value - 1) * PAGE_SIZE
  return activeItems.value.slice(start, start + PAGE_SIZE)
})
const selectedCount = computed(() => activeItems.value.filter((row) => row.selected).length)
const partSelected = computed(() => selectedCount.value > 0 && selectedCount.value < activeItems.value.length)
const allSelected = computed({
  get: () => activeItems.value.length > 0 && selectedCount.value === activeItems.value.length,
  set: (value) => {
    activeItems.value.forEach((row) => { row.selected = value })
  },
})

const skippedRows = computed(() => (Array.isArray(confirmResult.value?.skipped) ? confirmResult.value.skipped : []))
const failedRows = computed(() => (Array.isArray(confirmResult.value?.failed) ? confirmResult.value.failed : []))
const listCount = (value) => (Array.isArray(value) ? value.length : (Number(value) || 0))
const rowName = (row) => row.name || row.element_name || `序号 ${row.key ?? '-'}`
const rowExistingName = (row) => row.existing_name || row.existing_element_name || `#${row.existing_id ?? '-'}`

const hydrateItems = (list) => {
  const rows = Array.isArray(list) ? list : []
  items.value = rows.map((row, idx) => ({
    ...row,
    key: row.key ?? idx,
    name: row.name || '',
    selected: row.selected !== false,
  }))
  page.value = 1
  itemsHydrated.value = true
}

const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const applySnapshot = (data) => {
  if (!data) return
  scan.value = { ...(scan.value || {}), ...data }
  const status = data.status
  if (!TERMINAL_STATUS.includes(status)) return
  stopPolling()
  if (status === 'ready') {
    // 轮询停止后不再回写，避免覆盖用户勾选/改名
    if (!itemsHydrated.value) hydrateItems(data.items)
  } else if (status === 'confirmed') {
    if (!confirmResult.value) confirmResult.value = data.result || {}
  }
}

const pollOnce = async () => {
  if (!scanId.value) return
  try {
    const res = await getElementScan(props.projectId, scanId.value, { silent: true })
    pollFailures.value = 0
    applySnapshot(res.data)
  } catch {
    pollFailures.value += 1
    if (pollFailures.value >= POLL_MAX_FAILURES) {
      stopPolling()
      pollError.value = '连续 3 次查询扫描状态失败，任务可能已中断，请重试'
    }
  }
}

const startPolling = () => {
  stopPolling()
  pollFailures.value = 0
  pollError.value = ''
  pollTimer = setInterval(pollOnce, POLL_INTERVAL)
}

// 轮询中断后继续查同一扫描（重新扫描会撞上项目级扫描锁）
const resumePolling = async () => {
  pollError.value = ''
  pollFailures.value = 0
  await pollOnce()
  if (!pollError.value && !TERMINAL_STATUS.includes(scanStatus.value)) startPolling()
}

const loadAuthProfiles = async () => {
  try {
    const res = await getAuthProfiles(props.projectId, { page_size: 100 })
    authProfiles.value = res.data?.results || []
  } catch {
    // 无登录态时按「不使用登录态」扫描
    authProfiles.value = []
  }
}

const handleStart = async () => {
  if (starting.value) return
  const target = String(url.value || '').trim()
  if (!target) {
    ElMessage.warning('请输入要扫描的页面地址')
    return
  }
  starting.value = true
  try {
    const payload = { url: target }
    if (authProfileId.value) payload.auth_profile_id = authProfileId.value
    const res = await startElementScan(props.projectId, payload)
    const data = res.data || {}
    if (!data.scan_id) {
      ElMessage.error('扫描任务创建失败')
      return
    }
    if (unmounted) {
      // 卸载后才建出的扫描：按返回 id 补一次取消，避免占住项目级扫描锁
      cancelScanOnce(data.scan_id)?.catch(() => {})
      return
    }
    scanId.value = data.scan_id
    scan.value = { ...data, url: data.url || target }
    items.value = []
    itemsHydrated.value = false
    confirmResult.value = null
    page.value = 1
    if (TERMINAL_STATUS.includes(data.status)) applySnapshot(data)
    else startPolling()
  } catch {
    // 400（地址/登录态不匹配）、409（项目内已有扫描）由拦截器统一提示
  } finally {
    starting.value = false
  }
}

// 失败/中断后重试：轮询中断继续查同一扫描，扫描失败/取消才按当前地址重新发起
const handleRetry = async () => {
  if (scanId.value && pollError.value && scanStatus.value === 'scanning') {
    await resumePolling()
    return
  }
  stopPolling()
  scanId.value = null
  scan.value = null
  items.value = []
  itemsHydrated.value = false
  confirmResult.value = null
  pollFailures.value = 0
  pollError.value = ''
  await handleStart()
}

const removeItem = (row) => {
  row.deleted = true
  row.selected = false
  const active = items.value.filter((item) => !item.deleted)
  const maxPage = Math.max(1, Math.ceil(active.length / PAGE_SIZE))
  if (page.value > maxPage) page.value = maxPage
}

// 确认前一次性回写暂存（勾选/改名/删除都在本地累积，避免逐次编辑请求）
const persistEdits = async () => {
  const payload = items.value.map((row) => ({
    key: row.key,
    selected: row.selected !== false,
    name: row.name || '',
    deleted: Boolean(row.deleted),
  }))
  try {
    await updateElementScan(props.projectId, scanId.value, { items: payload })
    return true
  } catch {
    // 拦截器统一提示；回写失败不继续确认，避免入库口径与勾选不一致
    return false
  }
}

const handleConfirm = async () => {
  if (!selectedCount.value || confirming.value) return
  confirming.value = true
  try {
    if (!(await persistEdits())) return
    const res = await confirmElementScan(props.projectId, scanId.value)
    const data = res.data || {}
    stopPolling()
    confirmResult.value = data
    ElMessage.success(`已入库 ${listCount(data.created)} 个元素`)
    emit('confirmed', data)
  } catch {
    // 400（非 ready）/ 逐条失败摘要不在此处拦截，由拦截器提示
  } finally {
    confirming.value = false
  }
}

// 已发过取消的扫描 id：关闭/卸载叠加触发时同一扫描只取消一次
let releasedScanId = null
const cancelScanOnce = (id) => {
  if (!id || releasedScanId === id) return null
  releasedScanId = id
  return cancelElementScan(props.projectId, id)
}

// 关闭前收口扫描（暂存丢弃）；已确认入库则保留结果，不重复取消
const releaseScan = async () => {
  stopPolling()
  if (!scanId.value || confirmResult.value) return
  const pending = cancelScanOnce(scanId.value)
  if (!pending) return
  cancelling.value = true
  try {
    await pending
  } catch {
    // 取消失败不阻断关闭（暂存按 TTL 过期）
  } finally {
    cancelling.value = false
  }
}

const handleClose = async () => {
  await releaseScan()
  emit('update:modelValue', false)
}

// 已存在元素：关闭弹窗并让父级按名称定位到元素库（#96 审核：不只显示文字）
const locateExisting = async (row) => {
  emit('locate', { id: row.existing_id ?? null, name: rowExistingName(row) })
  await handleClose()
}

const handleBeforeClose = async (done) => {
  await releaseScan()
  done()
}

const handleVisibleChange = (visible) => {
  if (!visible) stopPolling()
  emit('update:modelValue', visible)
}

const resetState = () => {
  stopPolling()
  url.value = ''
  authProfileId.value = null
  starting.value = false
  cancelling.value = false
  confirming.value = false
  scanId.value = null
  scan.value = null
  items.value = []
  itemsHydrated.value = false
  pollFailures.value = 0
  pollError.value = ''
  confirmResult.value = null
  page.value = 1
}

watch(
  () => props.modelValue,
  (visible) => {
    if (!visible) {
      stopPolling()
      return
    }
    resetState()
    loadAuthProfiles()
  },
  { immediate: true },
)

// 卸载兜底：扫描未终态时补一次取消（正常关闭/手动取消已发过则不重复）
onBeforeUnmount(() => {
  unmounted = true
  stopPolling()
  if (!scanId.value || confirmResult.value) return
  if (TERMINAL_STATUS.includes(scanStatus.value)) return
  cancelScanOnce(scanId.value)?.catch(() => {})
})
</script>

<style scoped>
.scan-steps {
  margin-bottom: 18px;
}

.scan-form {
  min-height: 160px;
}

.auth-select {
  width: 100%;
}

.field-hint {
  font-size: 12px;
  color: var(--muted);
  line-height: 1.4;
  margin-top: 2px;
}

.scan-panel {
  min-height: 200px;
}

.scan-running {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 24px 0;
  justify-content: center;
  color: var(--fg-2);
}

.scan-alert {
  margin-bottom: 12px;
}

.scan-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 10px;
}

.scan-page {
  font-weight: 600;
  font-size: 14px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.scan-total {
  font-size: 12px;
  color: var(--muted);
}

.scan-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 8px;
}

.scan-selected {
  font-size: 12px;
  color: var(--muted);
}

.locator-text {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--fg-2);
  word-break: break-all;
}

.scan-pagination {
  margin-top: 12px;
  display: flex;
  justify-content: flex-end;
}

.result-panel {
  min-height: 160px;
}

.result-summary {
  margin-bottom: 14px;
}

.result-section {
  margin-bottom: 14px;
}

.section-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 6px;
}

.result-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--fg-2);
}

.result-name {
  margin-right: 8px;
}

.result-target {
  color: var(--muted);
}

.result-error {
  color: var(--el-color-danger);
}
</style>
