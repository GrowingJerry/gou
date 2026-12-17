<template>
  <!-- US-AI-01：意图 → AI 步骤草稿 → 审阅转正跳会话页（不走录制，不带 ?mode=ai） -->
  <el-dialog
    :model-value="visible"
    title="AI 生成步骤"
    width="720px"
    :close-on-click-modal="false"
    @update:model-value="handleVisibleChange"
  >
    <!-- 输入态：会话名称（可选）+ 目标环境（必选）+ 意图 -->
    <div v-if="phase === 'input'" class="ai-steps-input">
      <el-form label-width="90px">
        <el-form-item label="会话名称">
          <el-input
            v-model="form.name"
            placeholder="默认取意图前 20 字"
            maxlength="100"
          />
        </el-form-item>
        <el-form-item label="目标环境" required>
          <el-select
            v-model="form.host"
            placeholder="请选择目标环境"
            style="width: 100%"
          >
            <el-option v-for="env in environments" :key="env" :label="env" :value="env" />
          </el-select>
        </el-form-item>
        <el-form-item label="意图" required>
          <el-input
            v-model="form.intent"
            type="textarea"
            :rows="4"
            maxlength="2000"
            show-word-limit
            placeholder="登录系统并新建一个名为xx的项目"
          />
          <div class="form-hint">勿输入真实密码等敏感信息；步骤中的密码请用占位符</div>
        </el-form-item>
      </el-form>
    </div>

    <!-- 生成中：2s 轮询任务态，关对话框/卸载即停 -->
    <div v-else-if="phase === 'generating'" v-loading="true" class="ai-steps-generating">
      <el-icon class="generating-icon"><Loading /></el-icon>
      AI 正在生成步骤草稿…
    </div>

    <!-- 审阅态：低置信度黄条 + warnings + 可编辑步骤列表 -->
    <div v-else-if="phase === 'review'" class="ai-steps-review">
      <el-alert
        v-if="confidence !== null && confidence < 0.5"
        type="warning"
        :closable="false"
        show-icon
        title="AI 置信度较低，请逐条审阅"
        class="review-alert"
      />
      <div v-if="warnings.length" class="review-warnings">
        <div v-for="(w, i) in warnings" :key="i" class="warning-item">{{ w }}</div>
      </div>
      <div v-if="notes" class="review-notes">{{ notes }}</div>
      <div class="step-list">
        <div v-for="(step, idx) in editSteps" :key="idx" class="step-row">
          <span class="step-seq">{{ idx + 1 }}</span>
          <el-tag size="small" effect="plain" class="step-action">{{ actionText(step.action) }}</el-tag>
          <span class="step-target" :title="step.target_desc">{{ step.target_desc || '-' }}</span>
          <el-input
            v-model="step.value"
            size="small"
            class="step-value"
            :placeholder="valuePlaceholder(step.action)"
          />
          <el-input
            v-model="step.input_value"
            size="small"
            class="step-input-value"
            placeholder="输入值（可选）"
          />
          <div class="step-ops">
            <el-button link type="primary" :disabled="idx === 0" @click="moveStep(idx, -1)">上移</el-button>
            <el-button link type="primary" :disabled="idx === editSteps.length - 1" @click="moveStep(idx, 1)">下移</el-button>
            <el-button link type="danger" @click="removeStep(idx)">删除</el-button>
          </div>
        </div>
        <el-empty v-if="!editSteps.length" description="草稿为空，可放弃后重新生成" :image-size="60" />
      </div>
    </div>

    <!-- 失败态：错误文案 + 回输入态（保留原意图） -->
    <div v-else class="ai-steps-failed">
      <el-alert
        type="error"
        :closable="false"
        show-icon
        :title="errorText || 'AI 生成失败'"
      />
      <el-button style="margin-top: 12px" @click="backToInput">重新编辑意图</el-button>
    </div>

    <template #footer>
      <template v-if="phase === 'input'">
        <el-button @click="handleVisibleChange(false)">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="handleSubmit">生成步骤</el-button>
      </template>
      <template v-else-if="phase === 'review'">
        <el-button @click="handleAbandon">放弃</el-button>
        <el-button
          type="primary"
          :loading="confirming"
          :disabled="!editSteps.length"
          @click="handleConfirm"
        >确认生成会话</el-button>
      </template>
    </template>
  </el-dialog>
</template>

<script setup>
import { onBeforeUnmount, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Loading } from '@element-plus/icons-vue'

import { confirmAISteps, getAITask, submitAIStepsTask } from '@/api/uiAuto'
import { actionText } from './actionText'

const props = defineProps({
  visible: { type: Boolean, default: false },
  projectId: { type: Number, required: true },
  environments: { type: Array, default: () => [] },  // host 下拉选项
})

const emit = defineEmits(['update:visible', 'confirmed'])

// 状态机：input（意图输入）→ generating（提交 + 2s 轮询）→ review（草稿审阅）/ failed（可回 input，保留原文）
const phase = ref('input')
const form = reactive({ name: '', host: '', intent: '' })
const submitting = ref(false)
const confirming = ref(false)
const taskId = ref(null)
const editSteps = ref([])   // 审阅态可编辑草稿（{action, value, input_value, target_desc}）
const confidence = ref(null)
const warnings = ref([])
const notes = ref('')
const errorText = ref('')

let pollTimer = null
const stopPolling = () => {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const resetState = () => {
  stopPolling()
  phase.value = 'input'
  form.name = ''
  form.host = ''
  form.intent = ''
  submitting.value = false
  confirming.value = false
  taskId.value = null
  editSteps.value = []
  confidence.value = null
  warnings.value = []
  notes.value = ''
  errorText.value = ''
}

// 打开即重置回输入态；关闭即停轮询
watch(() => props.visible, (v) => {
  if (v) resetState()
  else stopPolling()
})

const handleVisibleChange = (v) => {
  emit('update:visible', v)
}

const valuePlaceholder = (action) => ({
  open: 'URL，如 https://example.com',
  key_press: '按键，如 Enter',
  wait: '秒数',
  sleep: '秒数',
}[action] || '定位，如 #submit')

// ---- 提交 + 轮询 ----
const TERMINAL = ['success', 'failed', 'timeout']

const handleSubmit = async () => {
  if (!form.host) {
    ElMessage.warning('请选择目标环境')
    return
  }
  if (!form.intent.trim()) {
    ElMessage.warning('请输入意图描述')
    return
  }
  submitting.value = true
  try {
    const res = await submitAIStepsTask({
      project_id: props.projectId,
      task_type: 'intent_to_steps',
      input_payload: { intent: form.intent.trim(), host: form.host, name: form.name.trim() },
    })
    taskId.value = res.data.task_id
    phase.value = 'generating'
    startPolling()
  } catch (e) {
    // 429 排队 / 403 / 400 由全局拦截器提示
    if (!e?.__handled) ElMessage.error(e.message || 'AI 任务提交失败')
  } finally {
    submitting.value = false
  }
}

const startPolling = () => {
  stopPolling()
  let polls = 0
  const MAX_POLLS = 150  // 2s×150=5 分钟上限（审核：worker 死亡时不再无限轮询）
  pollTimer = setInterval(async () => {
    polls += 1
    if (polls > MAX_POLLS) {
      stopPolling()
      errorText.value = '生成超时（超过 5 分钟未返回，AI 服务可能不可用）'
      phase.value = 'failed'
      return
    }
    try {
      const res = await getAITask(taskId.value)
      const status = res.data.status
      if (!TERMINAL.includes(status)) return
      stopPolling()
      if (status === 'success') {
        const out = res.data.output_json || {}
        editSteps.value = (out.steps || []).map((s) => ({
          action: s.action || '',
          value: s.value || '',
          input_value: s.input_value || '',
          target_desc: s.target_desc || '',
        }))
        confidence.value = out.confidence ?? null
        warnings.value = Array.isArray(out.warnings) ? out.warnings : []
        notes.value = out.notes || ''
        phase.value = 'review'
      } else {
        errorText.value = res.data.error || (status === 'timeout' ? 'AI 生成超时' : 'AI 生成失败')
        phase.value = 'failed'
      }
    } catch { /* 轮询失败静默，下趟重试 */ }
  }, 2000)
}

// ---- 审阅态编辑 ----
const moveStep = (idx, dir) => {
  const target = idx + dir
  if (target < 0 || target >= editSteps.value.length) return
  const arr = editSteps.value
  ;[arr[idx], arr[target]] = [arr[target], arr[idx]]
}

const removeStep = (idx) => {
  editSteps.value.splice(idx, 1)
}

const handleAbandon = async () => {
  try {
    await ElMessageBox.confirm('确定放弃当前步骤草稿吗？', '提示', {
      confirmButtonText: '放弃',
      cancelButtonText: '取消',
      type: 'warning',
    })
  } catch {
    return  // 取消放弃：留在审阅态
  }
  emit('update:visible', false)
  resetState()
}

const handleConfirm = async () => {
  confirming.value = true
  try {
    const payload = {
      host: form.host,
      ...(form.name.trim() ? { name: form.name.trim() } : {}),
      steps: editSteps.value.map((s) => ({
        action: s.action,
        value: s.value,
        input_value: s.input_value,
        target_desc: s.target_desc,
      })),
    }
    const res = await confirmAISteps(props.projectId, taskId.value, payload)
    // 转正警告透出（审核：非法步丢弃/匹配失败等 warnings 不再静默）
    const confirmWarnings = res.data.warnings || []
    if (confirmWarnings.length) {
      ElMessage.warning(`已转正，但有 ${confirmWarnings.length} 条提示：${confirmWarnings[0]}${confirmWarnings.length > 1 ? ' 等' : ''}`)
    }
    ElMessage.success(`已生成会话「${res.data.session_name}」（共 ${res.data.step_count} 步）`)
    emit('confirmed', res.data.session_id)
  } catch (e) {
    // 409 已转正过等由拦截器提示
    if (!e?.__handled) ElMessage.error(e.message || '确认失败')
  } finally {
    confirming.value = false
  }
}

// ---- 失败态 ----
const backToInput = () => {
  stopPolling()
  errorText.value = ''
  phase.value = 'input'  // 保留原意图/环境/名称
}

onBeforeUnmount(stopPolling)
</script>

<style scoped>
/* 简约科技风：与 RecordSessionView 卡片/StepCardFlow 同色系（浅蓝边 + 白底 + 灰蓝辅助字） */
.form-hint {
  margin-top: 6px;
  font-size: 12px;
  color: var(--ui-muted);
  line-height: 1.4;
}

.ai-steps-generating {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  min-height: 120px;
  font-size: 13px;
  color: var(--ui-muted);
}

.generating-icon {
  color: var(--ui-primary);
  font-size: 16px;
}

.review-alert {
  margin-bottom: 10px;
}

.review-warnings {
  margin-bottom: 10px;
}

.warning-item {
  font-size: 12px;
  color: var(--ui-warning);
  line-height: 1.6;
}

.review-notes {
  margin-bottom: 10px;
  font-size: 12px;
  color: var(--ui-muted);
}

.step-list {
  max-height: 380px;
  overflow-y: auto;
}

.step-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  margin-bottom: 8px;
  border: 1px solid var(--ui-line);
  border-radius: 6px;
  background: var(--ui-surface);
  transition: border-color 0.2s, box-shadow 0.2s;
}

.step-row:hover {
  border-color: var(--ui-primary);
  box-shadow: 0 2px 8px color-mix(in srgb, var(--ui-primary) 15%, transparent);
}

.step-seq {
  flex-shrink: 0;
  width: 20px;
  text-align: right;
  color: var(--ui-muted);
  font-size: 12px;
}

.step-action {
  flex-shrink: 0;
}

.step-target {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
  color: var(--ui-text);
}

.step-value {
  width: 170px;
  flex-shrink: 0;
}

.step-input-value {
  width: 130px;
  flex-shrink: 0;
}

.step-ops {
  flex-shrink: 0;
  display: flex;
  align-items: center;
}

/* ── 深色覆盖（html.dark）：步骤行走 glass token 面/边；#409eff 生成图标深色下可读不覆盖 ── */
html.dark .form-hint { color: var(--meta); }
html.dark .ai-steps-generating { color: var(--muted); }
html.dark .warning-item { color: var(--warn); }
html.dark .review-notes { color: var(--meta); }
html.dark .step-row { background: var(--surface); border-color: var(--border); }
html.dark .step-row:hover { border-color: var(--accent); box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35); }
html.dark .step-seq { color: var(--meta); }
html.dark .step-target { color: var(--fg); }
</style>
