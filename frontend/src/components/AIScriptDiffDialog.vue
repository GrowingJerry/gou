<template>
  <el-dialog
    :model-value="visible"
    title="AI 生成脚本预览"
    width="90%"
    top="5vh"
    :close-on-click-modal="false"
    @update:model-value="$emit('update:visible', $event)"
  >
    <!-- 顶部统计 -->
    <el-row :gutter="16" style="margin-bottom: 12px">
      <el-col :span="6">
        <el-statistic title="步骤数" :value="stepCount" />
      </el-col>
      <el-col :span="6">
        <el-statistic title="脚本字符数" :value="scriptContent.length" />
      </el-col>
      <el-col :span="6">
        <el-statistic title="生成尝试次数" :value="attempts || 1" />
      </el-col>
      <el-col :span="6" style="display: flex; align-items: center">
        <el-tag type="success" size="large">✓ 已通过 AST 校验</el-tag>
      </el-col>
    </el-row>

    <!-- 视图切换：编辑预览 / 改动对比（AI 原稿 vs 编辑稿，红绿行级 diff） -->
    <div class="view-toggle">
      <el-radio-group v-model="viewMode" size="small">
        <el-radio-button value="edit">编辑预览</el-radio-button>
        <el-radio-button value="compare" :disabled="!hasChanges">
          改动对比<template v-if="hasChanges">（+{{ changeStats.added }} -{{ changeStats.deleted }}）</template>
        </el-radio-button>
      </el-radio-group>
      <span v-if="!hasChanges" class="no-change-hint">无改动（与 AI 原稿一致）</span>
    </div>

    <!-- diff 左右对比（编辑预览模式） -->
    <el-row v-if="viewMode === 'edit'" :gutter="12">
      <!-- 左侧：原始步骤 JSON（只读） -->
      <el-col :span="10">
        <div class="diff-pane">
          <div class="diff-pane-header">
            <el-icon><Document /></el-icon>
            <span>原始录制步骤（只读）</span>
          </div>
          <el-input
            :model-value="stepsJson"
            type="textarea"
            :rows="22"
            readonly
            class="diff-textarea readonly"
          />
        </div>
      </el-col>
      <!-- 右侧：AI 生成脚本（可编辑） -->
      <el-col :span="14">
        <div class="diff-pane">
          <div class="diff-pane-header">
            <el-icon><MagicStick /></el-icon>
            <span>AI 生成脚本（可编辑）</span>
            <el-button
              v-if="hasChanges"
              type="warning"
              link
              size="small"
              style="margin-left: auto"
              @click="resetScript"
            >
              重置为原始生成
            </el-button>
          </div>
          <el-input
            v-model="scriptContent"
            type="textarea"
            :rows="22"
            class="diff-textarea editable"
            spellcheck="false"
          />
        </div>
      </el-col>
    </el-row>

    <!-- 改动对比模式：左 AI 原稿（红=删除）/ 右编辑稿（绿=新增） -->
    <div v-else class="diff-pane compare-pane">
      <div class="diff-pane-header">
        <el-icon><MagicStick /></el-icon>
        <span>AI 原稿（左，红=删除） vs 你的编辑（右，绿=新增）</span>
      </div>
      <div class="compare-body">
        <div
          v-for="(row, idx) in diffRows"
          :key="idx"
          class="compare-row"
          :class="row.type"
        >
          <span class="line-no">{{ row.leftNo || '' }}</span>
          <span class="line-text">{{ row.left }}</span>
          <span class="line-no">{{ row.rightNo || '' }}</span>
          <span class="line-text">{{ row.right }}</span>
        </div>
      </div>
    </div>

    <!-- 敏感值填写区（US-SECRET-01：检测到密码行时展示） -->
    <div v-if="sensitiveLineCount > 0" class="secret-section">
      <el-form-item label="登录密码" label-width="100px">
        <el-input
          v-model="secretPassword"
          type="password"
          show-password
          placeholder="输入本次使用的登录密码"
          maxlength="100"
        />
      </el-form-item>
      <div class="secret-hint">
        检测到 {{ sensitiveLineCount }} 处密码输入行。密码暂存在本机当前标签页。试跑时提交到平台供本次运行使用，保存时提交到平台用例供后续运行使用。脚本使用占位符，保存成功后清除本机暂存。
      </div>
    </div>

    <!-- 试跑面板（US-VERIFY-01：2s 轮询步骤进度/失败截图/错误信息；通过后保存解禁） -->
    <div v-if="dryRunId" class="dryrun-panel">
      <div class="dryrun-header">
        <span class="dryrun-title">试跑 #{{ dryRunId }}</span>
        <el-tag :type="dryRunTagType" size="small">{{ dryRunStatusText }}</el-tag>
        <el-button
          v-if="!dryRunning && dryRunStatus"
          link
          type="primary"
          size="small"
          @click="handleDryRun"
        >
          再次试跑
        </el-button>
      </div>
      <div ref="dryRunStepsEl" class="dryrun-steps">
        <div
          v-for="s in dryRunSteps"
          :key="s.seq"
          class="dryrun-step"
          :class="{ failed: !s.ok }"
        >
          <span class="dryrun-seq">#{{ s.seq }}</span>
          <span class="dryrun-action">{{ s.action }}</span>
          <span class="dryrun-target" :title="s.target">{{ s.target }}</span>
          <span class="dryrun-result">{{ s.result }}</span>
        </div>
        <div v-if="dryRunning && dryRunSteps.length === 0" class="dryrun-empty">
          执行中，等待步骤回传（每 2 秒刷新）...
        </div>
      </div>
      <el-alert
        v-if="dryRunError"
        type="error"
        :title="dryRunError"
        :closable="false"
        show-icon
        style="margin-top: 8px"
      />
      <div v-if="dryRunShot" style="margin-top: 8px">
        <div class="dryrun-shot-label">失败截图：</div>
        <el-image
          :src="dryRunShot"
          fit="contain"
          style="max-height: 240px; border: 1px solid #f56c6c; border-radius: 4px"
          :preview-src-list="[dryRunShot]"
        />
      </div>
    </div>

    <!-- 底部：保存方式（US-ENTRY-01：默认直存新用例；回填到已有用例折叠高级，D6） -->
    <!-- US-ENTRY-02 BR-3：绑定会话进入覆盖迭代模式——隐藏命名与高级回填，只留覆盖保存 -->
    <el-alert
      v-if="boundCaseId"
      type="warning"
      :closable="false"
      show-icon
      style="margin-top: 16px"
      :title="`本会话已绑定用例「${boundCaseName || boundCaseId}」，保存将覆盖该用例脚本（旧脚本文件将被删除，不可恢复）`"
    />
    <el-form v-else label-width="100px" style="margin-top: 16px">
      <el-form-item label="用例名称" required>
        <el-input
          v-model="saveCaseName"
          placeholder="默认取会话名称，可修改（撞名会被阻断）"
          maxlength="100"
        />
      </el-form-item>
      <el-collapse class="advanced-collapse">
        <el-collapse-item title="高级：回填到已有用例（覆盖该用例脚本）" name="adv-apply">
          <el-form-item label="回填到用例" label-width="100px">
            <el-select
              v-model="targetCaseId"
              placeholder="请选择目标用例"
              filterable
              clearable
              :loading="caseLoading"
              style="width: 100%"
            >
              <el-option v-for="c in caseOptions" :key="c.id" :label="c.name" :value="c.id">
                <span>{{ c.name }}</span>
                <span style="color: var(--meta); font-size: 12px; margin-left: 8px">
                  {{ c.script_name ? '(已有脚本，将覆盖)' : '(无脚本)' }}
                </span>
              </el-option>
            </el-select>
          </el-form-item>
        </el-collapse-item>
      </el-collapse>
    </el-form>

    <template #footer>
      <el-button @click="$emit('update:visible', false)">稍后处理</el-button>
      <!-- US-VERIFY-01：试跑（通过前全部保存按钮禁用，D8 门禁） -->
      <el-button
        type="success"
        :loading="dryRunning"
        :disabled="!scriptContent.trim()"
        @click="handleDryRun"
      >
        试跑
      </el-button>
      <!-- US-ENTRY-02：绑定会话 → 覆盖保存（二次确认） -->
      <el-tooltip :disabled="!saveGated" content="请先试跑通过" placement="top">
        <span>
          <el-button
            v-if="boundCaseId"
            type="warning"
            :loading="submitting"
            :disabled="!scriptContent.trim() || saveGated"
            @click="handleOverwriteBoundCase"
          >
            保存并覆盖用例「{{ boundCaseName || boundCaseId }}」脚本
          </el-button>
        </span>
      </el-tooltip>
      <template v-if="!boundCaseId">
        <el-tooltip :disabled="!saveGated" content="请先试跑通过" placement="top">
          <span>
            <el-button
              v-if="targetCaseId"
              type="warning"
              :loading="submitting"
              :disabled="!scriptContent.trim() || saveGated"
              @click="handleApply"
            >
              回填到「{{ caseNameOf(targetCaseId) }}」
            </el-button>
            <el-button
              v-else
              type="primary"
              :loading="submitting"
              :disabled="!saveCaseName.trim() || !scriptContent.trim() || saveGated"
              @click="handleSaveAsCase"
            >
              保存为用例
            </el-button>
          </span>
        </el-tooltip>
      </template>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Document, MagicStick } from '@element-plus/icons-vue'
import { applyScript, dryRunSession, getCases, getDryRunStatus, saveAsCase } from '@/api/uiAuto'
import { diffLines, diffStats } from '@/utils/lineDiff'
import { countLoginPasswordLines } from '@/utils/stepSensitive'

const props = defineProps({
  visible: { type: Boolean, default: false },
  sessionId: { type: Number, required: true },
  projectId: { type: Number, required: true },
  steps: { type: Array, default: () => [] },
  generatedScript: { type: String, default: '' },
  attempts: { type: Number, default: 1 },
  taskId: { type: Number, default: 0 },
  sessionName: { type: String, default: '' },  // US-ENTRY-01：直存用例默认名（缺省退回 录制会话 #id）
  boundCaseId: { type: Number, default: 0 },    // US-ENTRY-02：绑定会话 → 覆盖迭代模式
  boundCaseName: { type: String, default: '' },
})

const emit = defineEmits(['update:visible', 'applied'])

// ============ 状态 ============
const scriptContent = ref('')
const originalScript = ref('')
const targetCaseId = ref(null)
const saveCaseName = ref('')  // US-ENTRY-01 直存新用例名称（默认取会话名称）
const caseOptions = ref([])
const caseLoading = ref(false)
const caseNameOf = (id) => (caseOptions.value.find((c) => c.id === id) || {}).name || ''
const submitting = ref(false)
const viewMode = ref('edit')  // edit=编辑预览 | compare=改动对比

// ============ 计算属性 ============
const stepCount = computed(() => props.steps.length)
const stepsJson = computed(() => JSON.stringify(props.steps, null, 2))
const hasChanges = computed(() => scriptContent.value !== originalScript.value)
const diffRows = computed(() => diffLines(originalScript.value, scriptContent.value))
const changeStats = computed(() => diffStats(diffRows.value))

// ============ 用例列表 ============
const loadCaseOptions = async () => {
  caseLoading.value = true
  try {
    const res = await getCases(props.projectId, { page: 1, page_size: 100 })
    caseOptions.value = res.data.results || []
  } catch {
    ElMessage.error('获取用例列表失败')
  } finally {
    caseLoading.value = false
  }
}

// ============ watch：对话框打开时初始化（immediate 覆盖初始即为 visible 的场景） ============
// 注：immediate 回调在 watch 注册时同步执行，loadCaseOptions 必须先于本 watch 定义（TDZ）
// 编辑稿记忆（会话+任务+尝试次数 键，BUG-033：旧键缺 taskId，同会话新任务的 AI 原稿会被旧编辑稿盖住）：
// 回填成功后重开优先恢复用户的编辑稿；AI 原稿仍保留作「重置/改动对比」基准
const editStorageKey = computed(() => `ai_script_edit_${props.sessionId}_${props.taskId}_${props.attempts}`)

// ============ 敏感值填写（US-SECRET-01：输入时在当前标签页暂存，BR-1） ============
const secretPassword = ref('')
const sensitiveLineCount = computed(() => countLoginPasswordLines(scriptContent.value))
const secretStorageKey = computed(() => `case_secret_${props.sessionId}_${props.taskId}`)
watch(secretPassword, (val) => {
  if (val) sessionStorage.setItem(secretStorageKey.value, val)
  else sessionStorage.removeItem(secretStorageKey.value)
})
const buildSecretPayload = () =>
  sensitiveLineCount.value && secretPassword.value.trim() ? { secrets: { 登录密码: secretPassword.value.trim() } } : {}
const clearSecretStash = () => {
  sessionStorage.removeItem(secretStorageKey.value)
  secretPassword.value = ''
}

// ============ 试跑（US-VERIFY-01：先试跑后保存 + D8 强制门禁） ============
const dryRunId = ref(0)
const dryRunStatus = ref('')
const dryRunSteps = ref([])
const dryRunError = ref('')
const dryRunShot = ref('')
const dryRunStepsEl = ref(null)
let dryRunTimer = null
// #57 轮询容错（对齐 #32/CaseListView 轮询容错族）：silent 抖动不弹全局 toast；
// 连续失败计数（成功一次清零），≥MAX 才停轮落 failed——单次异常不再静默锁死弹窗
let dryRunPollFailCount = 0
const MAX_DRYRUN_POLL_FAILS = 3

const dryRunning = computed(() => ['queued', 'running'].includes(dryRunStatus.value))
// #57 P3：追踪中断与「试跑失败」语义区分——tag 与 alert 同源，不再自相矛盾
const dryRunStatusText = computed(() => {
  if (dryRunStatus.value === 'failed' && (dryRunError.value || '').includes('追踪中断')) return '追踪中断'
  return ({ queued: '排队中', running: '执行中', success: '试跑通过', failed: '试跑失败', timeout: '试跑超时' }[dryRunStatus.value] || '待启动')
})
const dryRunTagType = computed(() =>
  ({ queued: 'info', running: 'warning', success: 'success', failed: 'danger', timeout: 'danger' }[dryRunStatus.value] || 'info'))

// 门禁（BR-3/BR-7）：试跑通过哈希与当前脚本一致才解禁；编辑/重新生成使哈希变化即失效
const dryRunPassedHash = ref('')
const scriptHash = (str) => {
  let h = 0
  for (let i = 0; i < str.length; i++) { h = (h * 31 + str.charCodeAt(i)) | 0 }
  return String(h)
}
const saveGated = computed(() => dryRunPassedHash.value !== scriptHash(scriptContent.value))

const stopDryRunPolling = () => {
  if (dryRunTimer) {
    clearInterval(dryRunTimer)
    dryRunTimer = null
  }
}

const pollDryRunOnce = async () => {
  try {
    // silent：抖动 1-2 次不弹全局 toast，由下方连续失败计数容错收口
    const res = await getDryRunStatus(dryRunId.value, { silent: true })
    dryRunPollFailCount = 0
    const d = res.data
    dryRunStatus.value = d.status
    dryRunSteps.value = d.steps || []
    dryRunError.value = d.error || ''
    dryRunShot.value = d.failure_screenshot || ''
    const el = dryRunStepsEl.value
    if (el) el.scrollTop = el.scrollHeight  // 步骤流滚动跟随最新
    if (['success', 'failed', 'timeout'].includes(d.status)) {
      stopDryRunPolling()
      if (d.status === 'success') {
        dryRunPassedHash.value = scriptHash(scriptContent.value)
        ElMessage.success('试跑通过，可以保存了')
      }
    }
  } catch (e) {
    // 404 终态（试跑任务已删/不存在）：立即停轮不计数，落 failed 解锁并露出「再次试跑」
    if (e?.response?.status === 404) {
      stopDryRunPolling()
      dryRunStatus.value = 'failed'
      dryRunError.value = '试跑任务不存在或已被清理，请再次试跑'
      return
    }
    dryRunPollFailCount += 1
    if (dryRunPollFailCount < MAX_DRYRUN_POLL_FAILS) return  // 抖动容忍：等待下趟轮询
    // 连续失败收口：停轮 + 落 failed（解除 dryRunning 转圈锁与保存门禁死锁）+ 显式提示
    // （silent 轮询不经全局 toast，终态必须在这里补提示）
    stopDryRunPolling()
    dryRunStatus.value = 'failed'
    dryRunError.value = '试跑状态追踪中断（网络异常或服务无响应），请再次试跑'
    ElMessage.error(dryRunError.value)
  }
}

const startDryRunPolling = () => {
  stopDryRunPolling()
  dryRunPollFailCount = 0
  pollDryRunOnce()
  dryRunTimer = setInterval(pollDryRunOnce, 2000)
}

const handleDryRun = async () => {
  if (!scriptContent.value.trim()) {
    ElMessage.warning('脚本内容不能为空')
    return
  }
  dryRunStatus.value = ''
  dryRunSteps.value = []
  dryRunError.value = ''
  dryRunShot.value = ''
  try {
    const res = await dryRunSession(props.sessionId, {
      script: scriptContent.value,
      ...buildSecretPayload(),
    })
    dryRunId.value = res.data.run_id
    startDryRunPolling()
  } catch (e) {
    // 409：挂到进行中的试跑（AC-4 刷新恢复）；其余错误拦截器已提示
    const activeId = e?.response?.data?.data?.run_id
    if (e?.response?.status === 409 && activeId) {
      dryRunId.value = activeId
      startDryRunPolling()
    }
  }
}

const resetDryRunState = () => {
  stopDryRunPolling()
  dryRunPollFailCount = 0
  dryRunId.value = 0
  dryRunStatus.value = ''
  dryRunSteps.value = []
  dryRunError.value = ''
  dryRunShot.value = ''
  dryRunPassedHash.value = ''
}

onBeforeUnmount(stopDryRunPolling)

watch(
  () => props.visible,
  async (val) => {
    if (val) {
      const saved = sessionStorage.getItem(editStorageKey.value)
      scriptContent.value = saved ?? (props.generatedScript || '')
      originalScript.value = props.generatedScript || ''
      targetCaseId.value = null
      saveCaseName.value = props.sessionName || `录制会话 ${props.sessionId}`  // US-ENTRY-01 默认名
      secretPassword.value = sessionStorage.getItem(secretStorageKey.value) || ''  // 恢复本机暂存
      resetDryRunState()  // US-VERIFY-01：重新打开时试跑/门禁态归零
      viewMode.value = 'edit'
      await loadCaseOptions()
    } else {
      stopDryRunPolling()  // 对话框关闭即停轮询（服务端试跑继续，重开点试跑 409 挂回）
    }
  },
  { immediate: true },
)

// ============ 重置脚本 ============
const resetScript = () => {
  scriptContent.value = originalScript.value
  sessionStorage.removeItem(editStorageKey.value)  // 放弃改动：清除编辑记忆（重开不再恢复）
  viewMode.value = 'edit'  // 还原后无改动，回编辑视图（对比视图自动禁用）
}

// ============ 确认回填 ============
const handleApply = async () => {
  if (!targetCaseId.value) {
    ElMessage.warning('请选择目标用例')
    return
  }
  if (!scriptContent.value.trim()) {
    ElMessage.warning('脚本内容不能为空')
    return
  }
  submitting.value = true
  try {
    const res = await applyScript(props.sessionId, {
      case_id: targetCaseId.value,
      script: scriptContent.value,
      ...buildSecretPayload(),
    })
    // 成功提示由父级 handleScriptApplied 统一弹出（避免双 toast）
    sessionStorage.setItem(editStorageKey.value, scriptContent.value)  // 记忆编辑稿，重开恢复
    clearSecretStash()  // 保存成功即弃（BR-1）
    emit('update:visible', false)
    emit('applied', res.data)
  } catch (e) {
    ElMessage.error(e.message || '回填失败')
  } finally {
    submitting.value = false
  }
}

// ============ 保存为用例（US-ENTRY-01 主路径：录制后建用例） ============
const handleSaveAsCase = async () => {
  if (!saveCaseName.value.trim()) {
    ElMessage.warning('请填写用例名称')
    return
  }
  if (!scriptContent.value.trim()) {
    ElMessage.warning('脚本内容不能为空')
    return
  }
  submitting.value = true
  try {
    const res = await saveAsCase(props.sessionId, {
      name: saveCaseName.value.trim(),
      script: scriptContent.value,
      ...buildSecretPayload(),
    })
    sessionStorage.setItem(editStorageKey.value, scriptContent.value)  // 记忆编辑稿（与回填同款）
    clearSecretStash()  // 保存成功即弃（BR-1）
    emit('update:visible', false)
    emit('applied', res.data)
  } catch (e) {
    ElMessage.error(e.message || '保存失败')
  } finally {
    submitting.value = false
  }
}
// ============ 覆盖保存（US-ENTRY-02 BR-3：绑定会话迭代覆盖同一用例，保存前二次确认） ============
const handleOverwriteBoundCase = async () => {
  if (!scriptContent.value.trim()) {
    ElMessage.warning('脚本内容不能为空')
    return
  }
  const caseLabel = props.boundCaseName || `用例 #${props.boundCaseId}`
  try {
    await ElMessageBox.confirm(
      `将覆盖用例「${caseLabel}」的既有脚本，旧脚本文件将被删除（不可恢复）。是否继续？`,
      '覆盖确认',
      { confirmButtonText: '确认覆盖', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return  // 取消：不执行任何写入（AC-边界 5）
  }
  submitting.value = true
  try {
    const res = await applyScript(props.sessionId, {
      case_id: props.boundCaseId,
      script: scriptContent.value,
      ...buildSecretPayload(),
    })
    sessionStorage.setItem(editStorageKey.value, scriptContent.value)  // 记忆编辑稿，重开恢复
    clearSecretStash()  // 保存成功即弃（BR-1）
    emit('update:visible', false)
    emit('applied', res.data)
  } catch (e) {
    ElMessage.error(e.message || '覆盖保存失败')
  } finally {
    submitting.value = false
  }
}

</script>

<style scoped>
.secret-section { margin-top: 12px; padding: 8px 12px 0; background: var(--ui-warning-bg); border-radius: 4px; }
.secret-hint { margin: -8px 0 8px 100px; font-size: 12px; color: var(--ui-warning); }

/* 试跑面板（US-VERIFY-01） */
.dryrun-panel { margin-top: 12px; border: 1px solid var(--ui-line); border-radius: 4px; padding: 8px 12px; }
.dryrun-header { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
.dryrun-title { font-size: 13px; font-weight: 600; color: var(--ui-text); }
.dryrun-steps { max-height: 180px; overflow-y: auto; font-size: 12px; }
.dryrun-step { display: flex; gap: 8px; padding: 2px 4px; border-radius: 3px; color: var(--ui-muted); }
.dryrun-step.failed { background: color-mix(in srgb, var(--ui-danger) 12%, transparent); color: var(--ui-danger); }
.dryrun-seq { color: var(--ui-muted); min-width: 30px; }
.dryrun-action { min-width: 60px; font-weight: 600; }
.dryrun-target { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dryrun-result { max-width: 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dryrun-empty { padding: 8px; text-align: center; color: var(--ui-muted); }
.dryrun-shot-label { font-size: 12px; color: var(--ui-danger); margin-bottom: 4px; }

.advanced-collapse {
  width: 100%;
  border: none;
}

.advanced-collapse :deep(.el-collapse-item__header) {
  font-size: 13px;
  color: var(--ui-muted);
  border: none;
}

.advanced-collapse :deep(.el-collapse-item__wrap) {
  border: none;
}

.diff-pane {
  border: 1px solid var(--ui-line);
  border-radius: 4px;
  overflow: hidden;
}
.diff-pane-header {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 12px;
  background: var(--ui-subtle);
  border-bottom: 1px solid var(--ui-line);
  font-size: 13px;
  font-weight: 600;
  color: var(--ui-text);
}
.diff-textarea :deep(textarea) {
  font-family: 'Consolas', 'Monaco', 'Menlo', monospace;
  font-size: 13px;
  line-height: 1.6;
  border: none;
  border-radius: 0;
}
.diff-textarea.readonly :deep(textarea) {
  background: var(--ui-subtle);
  color: var(--ui-muted);
}
.diff-textarea.editable :deep(textarea) {
  background: #1e1e1e;
  color: #d4d4d4;
}

/* 视图切换 */
.view-toggle {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}
.no-change-hint {
  font-size: 12px;
  color: var(--ui-muted);
}

/* 改动对比（深色，红=删除/绿=新增，对齐编辑器观感） */
.compare-pane {
  border-color: #3a3a3a;
}
.compare-body {
  max-height: 60vh;
  overflow: auto;
  background: #1e1e1e;
  font-family: 'Consolas', 'Monaco', 'Menlo', monospace;
  font-size: 13px;
  line-height: 1.6;
}
.compare-row {
  display: grid;
  grid-template-columns: 44px 1fr 44px 1fr;
  white-space: pre-wrap;
  word-break: break-all;
  color: #d4d4d4;
}
.compare-row .line-no {
  padding: 0 8px;
  text-align: right;
  color: #6e7681;
  user-select: none;
  background: #252526;
}
.compare-row .line-text {
  padding: 0 8px;
  min-height: 1.6em;
}
.compare-row.del {
  background: rgba(229, 83, 75, 0.16);
}
.compare-row.del .line-text:nth-child(2) {
  background: rgba(229, 83, 75, 0.22);
}
.compare-row.add {
  background: rgba(87, 171, 90, 0.14);
}
.compare-row.add .line-text:nth-child(4) {
  background: rgba(87, 171, 90, 0.22);
}

/* ── 深色覆盖（html.dark）：编辑预览/敏感值区/试跑面板的浅色硬编码压暗；
     compare 对比区原本即深色编辑器配色（#1e1e1e + 红绿 rgba），双主题通用不覆盖 ── */
html.dark .secret-section { background: color-mix(in srgb, var(--warn) 10%, transparent); }
html.dark .secret-hint { color: var(--warn); }
html.dark .dryrun-panel { border-color: var(--border); }
html.dark .dryrun-title { color: var(--fg); }
html.dark .dryrun-step { color: var(--muted); }
html.dark .dryrun-step.failed {
  background: color-mix(in srgb, var(--danger) 14%, transparent);
  color: var(--danger);
}
html.dark .dryrun-seq { color: var(--meta); }
html.dark .dryrun-empty { color: var(--meta); }
html.dark .dryrun-shot-label { color: var(--danger); }
html.dark .advanced-collapse :deep(.el-collapse-item__header) { color: var(--muted); }
html.dark .diff-pane { border-color: var(--border); }
html.dark .diff-pane-header {
  background: var(--surface);
  border-bottom-color: var(--border);
  color: var(--fg);
}
html.dark .diff-textarea.readonly :deep(textarea) {
  background: var(--bg);
  color: var(--muted);
}
html.dark .no-change-hint { color: var(--meta); }
</style>
