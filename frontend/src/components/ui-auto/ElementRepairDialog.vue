<template>
  <!-- US-SUITE-03：集报告定位失效簇的「一键改库」——影响面预览 + 候选定位 + 手动拾取兜底 -->
  <el-dialog
    :model-value="modelValue"
    title="一键改库"
    width="760px"
    :close-on-click-modal="false"
    @update:model-value="handleVisibleChange"
  >
    <div v-loading="loading" class="repair-dialog">
      <div class="repair-meta">
        <span class="repair-element">{{ elementName || '-' }}</span>
        <!-- 409 冲突时用后端回传的最新快照刷新此处展示 -->
        <span v-if="currentElement" class="repair-current">
          当前主定位
          <code>{{ currentElement.method }}={{ currentElement.value }}</code>
        </span>
        <span v-if="expectedVersion !== undefined && expectedVersion !== null" class="repair-version">
          v{{ expectedVersion }}
        </span>
      </div>

      <el-alert
        v-if="conflictMessage"
        class="conflict-alert"
        type="warning"
        show-icon
        :closable="false"
        :title="conflictMessage"
      />
      <div v-if="locatorConflict" class="locator-conflict">
        <span>
          冲突元素：{{ locatorConflict.name }}
          <code>{{ locatorConflict.method }}={{ locatorConflict.value }}</code>
        </span>
        <el-button type="primary" link @click="requestMerge">明确合并</el-button>
      </div>

      <!-- 影响面：该元素被哪些用例的哪些步骤引用（0 引用仍允许改库/拾取） -->
      <section class="repair-section">
        <div class="section-head">
          <span class="section-title">影响面</span>
          <span v-if="impact" class="section-summary">
            共 {{ impact.total_cases }} 个用例 {{ impact.total_steps }} 个步骤
          </span>
        </div>
        <p v-if="impact && !impact.total_steps" class="section-empty">该元素无引用步骤</p>
        <el-collapse v-else-if="impactCases.length" class="impact-collapse">
          <el-collapse-item
            v-for="item in impactCases"
            :key="item.case_id"
            :name="item.case_id"
          >
            <template #title>
              <span class="impact-case">{{ item.case_name }}</span>
              <span class="impact-case-steps">{{ (item.steps || []).length }} 步</span>
            </template>
            <div v-for="step in item.steps" :key="step.step_id" class="impact-step">
              <span class="impact-step-seq">#{{ step.seq }}</span>
              <span class="impact-step-action">{{ step.action }}</span>
              <code class="impact-step-value">{{ step.value }}</code>
            </div>
          </el-collapse-item>
        </el-collapse>
        <p v-if="scriptRefs.length" class="script-refs">脚本引用：{{ scriptRefs.join('、') }}</p>
      </section>

      <!-- 候选定位：自愈留痕优先，无留痕时服务端实时计算 -->
      <section class="repair-section">
        <div class="section-head">
          <span class="section-title">候选定位</span>
          <el-tag v-if="source === 'trace'" size="small" type="success">自愈留痕</el-tag>
          <el-tag v-else-if="source === 'live'" size="small" type="info">实时计算</el-tag>
          <span v-if="reason" class="section-hint">{{ reasonText }}</span>
        </div>
        <div v-if="candidates.length" class="candidate-list">
          <div
            v-for="(cand, idx) in candidates"
            :key="`${cand.method}|${cand.value}`"
            class="candidate-item"
            :class="{ 'candidate-item--active': selectedIndex === idx }"
            @click="selectedIndex = idx"
          >
            <el-radio v-model="selectedIndex" :value="idx" class="candidate-radio" @click.stop />
            <el-tag size="small" type="info">{{ cand.method }}</el-tag>
            <span class="candidate-value" :title="cand.value">{{ cand.value }}</span>
            <span class="candidate-similarity">{{ formatSimilarity(cand.similarity) }}</span>
            <span v-if="cand.stats" class="candidate-stats">
              成功 {{ cand.stats.success }} · 失败 {{ cand.stats.fail }}
            </span>
          </div>
        </div>
        <p v-else class="section-empty">未找到候选定位</p>

        <!-- 截图对比：新截图来自本次执行留痕，历史截图为元素库上次成功定位 -->
        <div v-if="hasScreenshots" class="screenshot-compare">
          <div class="screenshot-col">
            <div class="screenshot-title">新截图</div>
            <img v-if="screenshots.new" class="screenshot-img" :src="shotSrc(screenshots.new)" alt="新截图">
            <span v-else class="section-empty">无新截图</span>
          </div>
          <div class="screenshot-col">
            <div class="screenshot-title">历史截图</div>
            <img v-if="screenshots.old" class="screenshot-img" :src="shotSrc(screenshots.old)" alt="历史截图">
            <span v-else class="section-empty">无历史截图</span>
          </div>
        </div>
      </section>
    </div>

    <!-- 手动拾取（无候选兜底）：等待点选 / picked 预览 / 确认回填三态 -->
    <el-dialog
      v-model="repickVisible"
      title="手动拾取定位"
      width="520px"
      :close-on-click-modal="false"
      :before-close="handleRepickBeforeClose"
      @close="handleRepickClose"
    >
      <template v-if="repickStatus === 'choose'">
        <el-form label-width="90px">
          <el-form-item label="执行设备">
            <el-select
              v-model="repickAgent"
              clearable
              :placeholder="repickAgents.length ? '服务器本地（默认）' : '暂无在线 Agent'"
              :disabled="!repickAgents.length"
              style="width: 100%"
            >
              <el-option
                v-for="agent in repickAgents"
                :key="agent.id"
                :label="repickAgentLabel(agent)"
                :value="agent.id"
              />
            </el-select>
            <span class="form-hint">{{ repickDeviceHint }}</span>
          </el-form-item>
        </el-form>
        <p class="repick-hint">浏览器打开后请在目标页面点选要重新定位的元素。</p>
      </template>
      <template v-if="repickStatus === 'waiting'">
        <el-alert
          type="info"
          :closable="false"
          show-icon
          title="请在弹出的浏览器中点击目标元素……"
        />
        <p class="repick-hint">拾取模式：悬停高亮目标，点击即捕获；长时间未操作将自动超时取消。</p>
      </template>
      <template v-else-if="repickStatus === 'picked' && repickPicked">
        <el-alert
          type="success"
          :closable="false"
          show-icon
          title="已捕获新元素，确认后更新元素定位"
        />
        <el-descriptions :column="1" border size="small" style="margin-top: 12px">
          <el-descriptions-item label="新定位">
            <code>{{ repickPicked.method }}={{ repickPicked.value }}</code>
          </el-descriptions-item>
          <el-descriptions-item v-if="repickPicked.elem_index" label="容器内序号">
            第 {{ repickPicked.elem_index + 1 }} 个
          </el-descriptions-item>
          <el-descriptions-item v-if="repickPicked.page_url" label="所在页面">
            {{ repickPicked.page_url }}
          </el-descriptions-item>
        </el-descriptions>
        <div v-if="(repickPicked.locators || []).length" class="repick-locators">
          <p class="repick-hint">候选定位链（回填后按序兜底）：</p>
          <div v-for="(loc, i) in repickPicked.locators" :key="i" class="repick-locator-item">
            <el-tag size="small" type="info">{{ loc.method }}</el-tag>
            <span class="repick-locator-value" :title="loc.value">{{ loc.value }}</span>
          </div>
        </div>
      </template>
      <template #footer>
        <template v-if="repickStatus === 'choose'">
          <el-button @click="repickVisible = false">取消</el-button>
          <el-button type="primary" :loading="repickStarting" @click="startRepick">开始拾取</el-button>
        </template>
        <template v-else-if="repickStatus === 'waiting'">
          <el-button @click="cancelRepickFlow">取消</el-button>
        </template>
        <template v-else-if="repickStatus === 'picked'">
          <el-button @click="cancelRepickFlow">取消</el-button>
          <el-button @click="handleRepickAgain">重新拾取</el-button>
          <el-button type="primary" :loading="repickConfirming" @click="handleRepickConfirm">
            确认回填
          </el-button>
        </template>
      </template>
    </el-dialog>

    <template #footer>
      <el-button @click="handleVisibleChange(false)">取消</el-button>
      <el-button @click="openRepick">手动拾取</el-button>
      <el-button
        type="primary"
        :loading="submitting"
        :disabled="selectedIndex === null"
        @click="handleConfirm"
      >确认改库</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import {
  cancelRepick, confirmRepick, getElementCandidates, getElementImpact,
  getRepickStatus, repickElement, updateElementLocator,
} from '@/api/uiAuto'
import { listAgents } from '@/api/agent'
import { useProjectStore } from '@/stores/project'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  elementId: { type: [Number, String], default: null },
  elementName: { type: String, default: '' },
  runId: { type: [Number, String], default: null },
  host: { type: String, default: '' },
})

const emit = defineEmits(['update:modelValue', 'applied', 'merge-requested'])

const loading = ref(false)
const impact = ref(null)
const candidates = ref([])
const source = ref('none')
const reason = ref('')
const screenshots = ref({ new: null, old: null })
const selectedIndex = ref(null)
const submitting = ref(false)
const currentElement = ref(null)
// 并发保护口径（US-SUITE-03）：候选接口回传 element 快照（含 locators_version），
// 拿到即作为 expected_version；缺失时传 undefined（后端视为不做版本校验）。409 时用
// 返回的最新 element 快照刷新展示，并把快照的 locators_version 作为下一次提交的版本。
const expectedVersion = ref(undefined)
const conflictMessage = ref('')
const locatorConflict = ref(null)

const impactCases = computed(() => impact.value?.cases || [])
const scriptRefs = computed(() => impact.value?.script_refs || [])
const hasScreenshots = computed(() => Boolean(screenshots.value.new || screenshots.value.old))

const formatSimilarity = (value) => {
  const num = Number(value)
  if (!Number.isFinite(num)) return '-'
  const pct = num <= 1 ? num * 100 : num
  return `${Math.round(pct)}%`
}

// 后端降级原因码 → 中文提示（未识别时原样展示）
const REASON_LABEL = {
  no_url: '缺少目标环境地址，无法实时计算',
  not_allowed: '目标地址不在项目环境白名单',
  unreachable: '目标页面不可达，实时计算失败',
}
const reasonText = computed(() => REASON_LABEL[reason.value] || reason.value)

const shotSrc = (b64) => (String(b64).startsWith('data:') ? b64 : `data:image/png;base64,${b64}`)

const absorbVersion = (data) => {
  const version = data?.locators_version ?? data?.element?.locators_version
  if (version !== undefined && version !== null) expectedVersion.value = version
  if (data?.element) currentElement.value = data.element
}

const resetState = () => {
  impact.value = null
  candidates.value = []
  source.value = 'none'
  reason.value = ''
  screenshots.value = { new: null, old: null }
  selectedIndex.value = null
  currentElement.value = null
  expectedVersion.value = undefined
  conflictMessage.value = ''
  locatorConflict.value = null
}

// 打开时并联拉取影响面与候选（任一失败不阻断另一块的展示）
const load = async () => {
  if (props.elementId === null || props.elementId === undefined) return
  const targetId = props.elementId
  resetState()
  loading.value = true
  const [impactRes, candidateRes] = await Promise.allSettled([
    getElementImpact(props.elementId),
    getElementCandidates(props.elementId, {
      ...(props.runId !== null && props.runId !== undefined ? { run_id: props.runId } : {}),
      url: props.host || '',
    }, { silent: true }),
  ])
  // 期间切换元素/关闭弹窗：丢弃旧响应，避免覆盖新元素的展示
  if (!props.modelValue || props.elementId !== targetId) return
  if (impactRes.status === 'fulfilled') {
    impact.value = impactRes.value?.data || null
    absorbVersion(impact.value)
  }
  if (candidateRes.status === 'fulfilled') {
    const data = candidateRes.value?.data || {}
    candidates.value = Array.isArray(data.candidates) ? data.candidates : []
    source.value = data.source || (candidates.value.length ? 'live' : 'none')
    reason.value = data.reason || ''
    screenshots.value = {
      new: data.screenshots?.new || null,
      old: data.screenshots?.old || null,
    }
    absorbVersion(data)
  }
  loading.value = false
}

const requestMerge = () => {
  if (!locatorConflict.value) return
  emit('merge-requested', {
    source: { id: props.elementId, name: props.elementName },
    target: locatorConflict.value,
  })
}

// ---- 确认改库 ----
const handleConfirm = async () => {
  const cand = candidates.value[selectedIndex.value]
  if (!cand || submitting.value) return
  submitting.value = true
  conflictMessage.value = ''
  locatorConflict.value = null
  try {
    const res = await updateElementLocator(props.elementId, {
      method: cand.method,
      value: cand.value,
      elem_index: cand.elem_index || 0,
      expected_version: expectedVersion.value,
      run_id: props.runId,
    })
    const data = res?.data || {}
    ElMessage.success(res?.message || (data.same ? '定位与当前一致，无需修改' : '元素定位已更新'))
    emit('applied', data)
    emit('update:modelValue', false)
  } catch (e) {
    if (e?.response?.status === 409) {
      const payload = e.response?.data?.data || {}
      if (payload.reason === 'locator_conflict') {
        locatorConflict.value = payload.conflict_element || null
        conflictMessage.value = '该定位已被同项目其他元素使用，请重选候选或明确选择合并'
      } else if (payload.reason === 'locator_version_conflict') {
        const snapshot = payload.element
        if (snapshot) {
          currentElement.value = snapshot
          if (snapshot.locators_version !== undefined && snapshot.locators_version !== null) {
            expectedVersion.value = snapshot.locators_version
          }
        }
        conflictMessage.value = '元素已被他人修改，请重新确认'
      } else {
        conflictMessage.value = e.response?.data?.message || '当前改库请求存在冲突'
      }
    }
    // 其余错误由全局拦截器统一提示，此处不重复弹
  } finally {
    submitting.value = false
  }
}

// ---- 手动拾取（无候选兜底） ----
const repickVisible = ref(false)
const repickStarting = ref(false)
const repickId = ref(null)
const repickStatus = ref('choose')
const repickPicked = ref(null)
const repickConfirming = ref(false)
const repickAgent = ref(null)        // 执行设备（null=服务器本地）
let repickPollTimer = null
// BR（防孤儿浏览器）：卸载后创建类响应不得再写状态/起轮询，只能按返回 id 补发取消
let disposed = false

// 项目内在线 Agent（执行设备候选；无可用时仍可服务器本地拾取）
const repickAgents = ref([])
const repickAgentLabel = (agent) => (
  agent.host_info?.device_name ? `${agent.name}（${agent.host_info.device_name}）` : agent.name
)
const repickDeviceHint = computed(() => {
  if (repickAgent.value) return '浏览器将在所选设备上打开'
  return repickAgents.value.length ? '默认使用服务器本地浏览器' : '暂无在线 Agent，将使用服务器本地浏览器'
})
const fetchRepickAgents = async () => {
  const projectId = useProjectStore().lastProjectId
  if (!projectId) {
    repickAgents.value = []
    return
  }
  try {
    const res = await listAgents(projectId, { page_size: 100 }, { silent: true })
    repickAgents.value = (res.data?.results || []).filter((agent) => agent.status === 'online')
  } catch {
    repickAgents.value = []  // 拉取失败按无 Agent 处理，不阻塞本地拾取
  }
}

const openRepick = () => {
  resetRepickState()
  repickVisible.value = true
  fetchRepickAgents()
}

const stopRepickPolling = () => {
  if (repickPollTimer) {
    clearInterval(repickPollTimer)
    repickPollTimer = null
  }
}

const resetRepickState = () => {
  repickId.value = null
  repickStatus.value = 'choose'
  repickPicked.value = null
  repickConfirming.value = false
  repickAgent.value = null
}

const pollRepickOnce = async () => {
  if (!repickId.value) return
  try {
    const res = await getRepickStatus(repickId.value)
    const status = res.data?.status
    if (status === 'picked') {
      // 预览态停轮询：浏览器保持等待，等用户确认/重拾/取消
      repickStatus.value = 'picked'
      repickPicked.value = res.data.picked || null
      stopRepickPolling()
    } else if (['cancelled', 'timeout', 'failed'].includes(status)) {
      // 终态（用户直接关浏览器/超时/失败）：服务端已收口，不兜底 cancel
      repickStatus.value = status
      stopRepickPolling()
      repickVisible.value = false
      ElMessage.warning(
        { cancelled: '拾取已取消（浏览器已关闭）', timeout: '拾取超时，已自动取消', failed: '拾取失败，请重试' }[status],
      )
    }
  } catch {
    // 轮询失败静默，下趟重试
  }
}

const startRepickPolling = () => {
  stopRepickPolling()
  repickPollTimer = setInterval(pollRepickOnce, 2000)
}

const startRepick = async () => {
  if (repickStarting.value) return
  repickStarting.value = true
  try {
    const res = await repickElement(props.elementId, {
      url: props.host || '',
      ...(repickAgent.value ? { agent: repickAgent.value } : {}),
    })
    const newRepickId = res.data?.repick_id
    // 卸载/关窗晚于响应：服务端已开浏览器，按 id 补发取消（幂等收口），不再写状态也不起轮询
    if (disposed || !repickVisible.value) {
      if (newRepickId) cancelRepick(newRepickId).catch(() => {})
      return
    }
    repickId.value = newRepickId
    repickStatus.value = 'waiting'
    repickPicked.value = null
    repickVisible.value = true
    startRepickPolling()
  } catch {
    // 拦截器统一提示（并发超限 409 / 环境不可达 502 等）
  } finally {
    repickStarting.value = false
  }
}

const handleRepickAgain = () => {
  repickStatus.value = 'waiting'
  repickPicked.value = null
  ElMessage.info('请在弹出的浏览器中重新点击目标元素')
  startRepickPolling()
}

const handleRepickConfirm = async () => {
  repickConfirming.value = true
  try {
    const res = await confirmRepick(repickId.value)
    repickStatus.value = 'completed'  // 已确认：关窗不再兜底 cancel
    repickVisible.value = false
    ElMessage.success(res.message || '元素定位已更新')
    emit('applied', { repick_id: repickId.value, ...(res.data || {}) })
    emit('update:modelValue', false)
  } catch {
    // 拦截器统一提示；保持预览态可重试或取消
  } finally {
    repickConfirming.value = false
  }
}

const cancelRepickFlow = async () => {
  const id = repickId.value
  repickStatus.value = 'cancelled'  // 先置终态：关窗 @close 不再兜底重复 cancel
  repickVisible.value = false
  stopRepickPolling()
  if (id) {
    try {
      await cancelRepick(id)
    } catch {
      // 已收口按幂等处理
    }
  }
}

// 兜底收口（防孤儿浏览器）：非终态关窗自动 cancel（幂等，终态/已确认跳过）
const repickFallbackCancel = () => {
  const id = repickId.value
  if (!id || ['completed', 'cancelled', 'timeout', 'failed'].includes(repickStatus.value)) return
  repickStatus.value = 'cancelled'
  cancelRepick(id).catch(() => {})
}

const handleRepickBeforeClose = (hide) => {
  repickFallbackCancel()
  stopRepickPolling()
  repickVisible.value = false
  hide()
}

const handleRepickClose = () => {
  repickFallbackCancel()
  stopRepickPolling()
  resetRepickState()
}

// ---- 开关与生命周期 ----
const teardown = () => {
  stopRepickPolling()
  repickFallbackCancel()
  repickVisible.value = false
  resetRepickState()
}

const handleVisibleChange = (visible) => {
  if (!visible) teardown()
  emit('update:modelValue', visible)
}

watch(
  () => [props.modelValue, props.elementId],
  ([visible], previous) => {
    if (!visible) {
      teardown()
      return
    }
    if (previous && previous[0] === true && previous[1] === props.elementId) return
    load()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  disposed = true
  stopRepickPolling()
  repickFallbackCancel()
})
</script>

<style scoped>
.repair-dialog {
  min-height: 240px;
}

.repair-meta {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
  font-size: 13px;
}

.repair-element {
  font-weight: 600;
}

.repair-current {
  color: var(--fg-2);
}

.repair-current code,
.candidate-value,
.impact-step-value,
.repick-locator-value {
  font-family: var(--font-mono);
  font-size: 12px;
}

.repair-version {
  padding: 0 6px;
  border-radius: var(--radius-sm);
  font-size: 12px;
  color: var(--muted);
  background: var(--glass-bg-2);
}

.conflict-alert {
  margin-bottom: 12px;
}

.locator-conflict {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin: -4px 0 12px;
  font-size: 12px;
  color: var(--fg-2);
}

.locator-conflict code {
  margin-left: 6px;
}

.repair-section {
  margin-bottom: 18px;
}

.section-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}

.section-title {
  font-weight: 600;
  font-size: 14px;
}

.section-summary {
  font-size: 12px;
  color: var(--fg-2);
}

.section-hint {
  font-size: 12px;
  color: var(--muted);
}

.section-empty {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}

.impact-collapse {
  border-top: none;
}

.impact-case {
  margin-right: 10px;
  font-weight: 500;
}

.impact-case-steps {
  font-size: 12px;
  color: var(--muted);
}

.impact-step {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 4px 0;
  font-size: 13px;
}

.impact-step-seq {
  flex-shrink: 0;
  color: var(--muted);
  font-size: 12px;
}

.impact-step-action {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 4px;
  font-size: 12px;
  color: var(--accent);
  background: color-mix(in oklab, var(--accent) 10%, transparent);
}

.impact-step-value {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--fg-2);
}

.script-refs {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--muted);
}

.candidate-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.candidate-item {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 12px;
  border: 1px solid var(--border-soft);
  border-radius: var(--radius-sm);
  background: var(--glass-bg-2);
  cursor: pointer;
  transition: border-color 0.2s;
}

.candidate-item--active {
  border-color: var(--accent);
}

.candidate-radio {
  margin-right: 0;
}

.candidate-value {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--fg-2);
}

.candidate-similarity {
  flex-shrink: 0;
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
}

.candidate-stats {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--muted);
}

.screenshot-compare {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin-top: 12px;
}

.screenshot-col {
  min-width: 0;
}

.screenshot-title {
  margin-bottom: 6px;
  font-size: 12px;
  color: var(--muted);
}

.screenshot-img {
  width: 100%;
  max-height: 220px;
  object-fit: contain;
  border: 1px solid var(--border-soft);
  border-radius: var(--radius-sm);
  background: var(--surface);
}

.repick-hint {
  margin: 10px 0 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.4;
}

.form-hint {
  margin-left: 10px;
  font-size: 12px;
  color: var(--muted);
}

.repick-locators {
  margin-top: 12px;
}

.repick-locator-item {
  display: flex;
  align-items: baseline;
  gap: 8px;
  padding: 4px 0;
}

.repick-locator-value {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--fg-2);
}
</style>
