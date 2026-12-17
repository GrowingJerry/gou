<template>
  <!-- US-ELEM-02：手动合并元素——源固定，目标远端搜索，预览影响面与脚本引用硬阻断 -->
  <el-dialog
    :model-value="visible"
    title="合并元素"
    width="720px"
    :close-on-click-modal="false"
    @update:model-value="handleVisibleChange"
  >
    <div class="merge-dialog">
      <section class="merge-section">
        <div class="section-title">源元素（合并后逻辑退役，历史关系保留）</div>
        <div v-if="source" class="element-card">
          <span class="element-name">{{ source.name }}</span>
          <el-tag size="small" type="info">{{ sourceLabel }}</el-tag>
          <span class="element-page">{{ source.page }}</span>
          <code class="element-locator">{{ source.method }}={{ source.value }}</code>
        </div>
        <p v-else class="section-empty">未选择源元素</p>
      </section>

      <section class="merge-section">
        <div class="section-title">目标元素（保留）</div>
        <el-select
          v-model="targetId"
          filterable
          remote
          clearable
          :remote-method="searchTargets"
          :loading="searching"
          placeholder="输入名称搜索要保留的元素"
          class="target-select"
          style="width: 100%"
        >
          <el-option
            v-for="item in targetOptions"
            :key="item.id"
            :label="targetLabel(item)"
            :value="item.id"
            :disabled="item.id === sourceId"
          />
        </el-select>
        <p class="section-hint">源元素的全部步骤（含未绑定用例的会话步骤）改绑到目标，源元素逻辑退役，历史 ID 沿合并链解析</p>
      </section>

      <section v-loading="loading" class="merge-section merge-impact">
        <template v-if="preview">
          <div class="section-head">
            <span class="section-title">合并影响</span>
            <span class="section-summary">
              共 {{ impact.total_cases }} 个用例 {{ impact.total_steps }} 个步骤 ·
              源 v{{ preview.source_version }} / 目标 v{{ preview.target_version }}
            </span>
          </div>
          <p v-if="!impactCases.length" class="section-empty">该元素无已绑定用例步骤</p>
          <el-collapse v-else class="impact-collapse">
            <el-collapse-item v-for="item in impactCases" :key="item.case_id" :name="item.case_id">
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
          <p class="merge-unbound">未绑定用例的步骤：{{ preview.unbound_steps ?? 0 }} 个（一并改绑）</p>

          <el-alert
            v-if="preview.active_tasks?.length"
            class="merge-alert"
            type="error"
            :closable="false"
            show-icon
            :title="`源或目标存在 ${preview.active_tasks.length} 个未收口拾取任务，请先收口后重试`"
          />
          <el-alert
            v-if="scriptRefs.length"
            class="merge-alert"
            type="error"
            :closable="false"
            show-icon
            title="脚本引用阻断：以下用例脚本硬编码了源元素 id，请先更新脚本"
          >
            <div v-for="name in scriptRefs" :key="name" class="script-ref">{{ name }}</div>
          </el-alert>
          <el-alert
            v-else-if="preview.blocked"
            class="merge-alert"
            type="error"
            :closable="false"
            show-icon
            :title="preview.block_reason || '当前元素不可合并'"
          />
        </template>
        <p v-else-if="!loading" class="section-empty">选择目标元素后展示合并影响</p>
      </section>

      <el-alert
        v-if="errorMessage"
        class="merge-alert"
        type="warning"
        :closable="false"
        show-icon
        :title="errorMessage"
      />
    </div>

    <template #footer>
      <el-button v-if="errorMessage" :disabled="loading" @click="refreshPreview">刷新预览</el-button>
      <el-button @click="handleVisibleChange(false)">取消</el-button>
      <el-button type="primary" :loading="submitting" :disabled="confirmDisabled" @click="handleConfirm">
        确认合并
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import { getElementMergeOperation, getElements, getMergePreview, mergeElements } from '@/api/uiAuto'

const props = defineProps({
  visible: { type: Boolean, default: false },
  projectId: { type: [Number, String], default: null },
  source: { type: Object, default: null },
  // 疑似重复「去合并」预填目标；普通合并入口传 null 由用户搜索选择
  target: { type: Object, default: null },
})

const emit = defineEmits(['update:visible', 'merged'])

const targetId = ref(null)
const targetOptions = ref([])
const searching = ref(false)
const loading = ref(false)
const preview = ref(null)
const submitting = ref(false)
const recovering = ref(false)
const operationId = ref(null)
const errorMessage = ref('')

const sourceId = computed(() => props.source?.id ?? null)
// 与列表来源列同口径（疑似重复摘要只带 source 枚举，没有 source_display）
const SOURCE_TEXT = { record: '录制', scan: '扫描', manual: '手动' }
const sourceLabel = computed(() => props.source?.source_display || SOURCE_TEXT[props.source?.source] || '手动')
const impact = computed(() => preview.value?.impact || { total_cases: 0, total_steps: 0, cases: [], script_refs: [] })
const impactCases = computed(() => impact.value.cases || [])
const scriptRefs = computed(() => impact.value.script_refs || [])
const confirmDisabled = computed(() => (
  loading.value
  || submitting.value
  || recovering.value
  || !preview.value
  || Boolean(preview.value.blocked)
  || scriptRefs.value.length > 0
  || !targetId.value
  || targetId.value === sourceId.value
))

const targetLabel = (item) => (item.page ? `${item.name} · ${item.page}` : item.name)

// 目标搜索：排除源元素自身（同 id 合并后端 400，前端先挡）
const loadTargets = async (keyword = '') => {
  if (props.projectId === null || props.projectId === undefined) return
  searching.value = true
  try {
    const res = await getElements(props.projectId, {
      page: 1,
      page_size: 20,
      keyword: keyword || undefined,
    })
    const results = res.data?.results || []
    const options = results.filter((item) => item.id !== sourceId.value)
    // 预填目标可能不在首屏搜索结果里，补回以便回显
    if (props.target && !options.some((item) => item.id === props.target.id)) {
      options.unshift(props.target)
    }
    targetOptions.value = options
  } catch {
    // 错误提示由拦截器统一弹出，此处仅保留预填目标可回显
    targetOptions.value = props.target ? [props.target] : []
  } finally {
    searching.value = false
  }
}

const searchTargets = (keyword) => {
  loadTargets(keyword || '')
}

const newOperationId = () => (
  globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`
)
const ensureOperationId = () => {
  if (!operationId.value) operationId.value = newOperationId()
  return operationId.value
}

let recoveryTimer = null
let recoveryDeadline = 0
const clearRecoveryTimer = () => {
  if (recoveryTimer) clearTimeout(recoveryTimer)
  recoveryTimer = null
}
const startRecovery = (id) => {
  recovering.value = true
  recoveryDeadline = Date.now() + 30000
  const tick = async () => {
    try {
      const res = await getElementMergeOperation(id)
      const operation = res?.data || {}
      if (operation.status === 'succeeded') {
        finishMergeSuccess(res)
        return
      }
      if (operation.status === 'blocked') {
        recovering.value = false
        errorMessage.value = '合并被阻断，请刷新预览后使用新 operation 重试'
        return
      }
      if (operation.status === 'failed') {
        recovering.value = false
        errorMessage.value = '合并执行失败，可按原 operation 重试'
        return
      }
    } catch {
      // 查询失败保持 operation，下一轮继续确认当前状态
    }
    if (Date.now() >= recoveryDeadline) {
      recovering.value = false
      errorMessage.value = '合并结果仍不确定，请稍后按 operation 继续查询'
      return
    }
    recoveryTimer = setTimeout(tick, 1000)
  }
  recoveryTimer = setTimeout(tick, 1000)
}

let previewToken = 0
const loadPreview = async () => {
  const tid = targetId.value
  preview.value = null
  errorMessage.value = ''
  // 空值（clearable 清空）/ 同 id / 无源元素 都不请求预览
  if (!tid || tid === sourceId.value || sourceId.value === null) return
  const token = ++previewToken
  loading.value = true
  try {
    const res = await getMergePreview(sourceId.value, tid)
    if (token !== previewToken) return
    preview.value = res.data || null
  } catch (e) {
    if (token !== previewToken) return
    errorMessage.value = e?.response?.data?.message || e?.message || '合并影响加载失败'
  } finally {
    if (token === previewToken) loading.value = false
  }
}

watch(targetId, () => {
  operationId.value = null
  loadPreview()
})

const resetState = () => {
  previewToken += 1
  targetId.value = null
  targetOptions.value = []
  preview.value = null
  searching.value = false
  loading.value = false
  submitting.value = false
  recovering.value = false
  operationId.value = null
  clearRecoveryTimer()
  errorMessage.value = ''
}

const openDialog = () => {
  resetState()
  if (props.target) {
    targetOptions.value = [props.target]
    targetId.value = props.target.id
  }
  loadTargets('')
}

const finishMergeSuccess = (res) => {
  recovering.value = false
  const operation = res?.data || {}
  const result = operation.result || {}
  ElMessage.success(`已合并，改绑 ${result.rebound_steps ?? 0} 个步骤，源元素已逻辑退役`)
  emit('merged', result)
  emit('update:visible', false)
}

const refreshPreview = () => {
  operationId.value = null
  errorMessage.value = ''
  loadPreview()
}

const handleConfirm = async () => {
  if (confirmDisabled.value) return
  submitting.value = true
  errorMessage.value = ''
  const id = ensureOperationId()
  try {
    const res = await mergeElements(sourceId.value, {
      target: targetId.value,
      source_version: preview.value.source_version,
      target_version: preview.value.target_version,
      merge_operation_id: id,
    })
    if ((res?.data?.status || 'succeeded') === 'pending') {
      startRecovery(id)
    } else {
      finishMergeSuccess(res)
    }
  } catch (e) {
    const httpStatus = e?.response?.status
    if (httpStatus === 409) {
      errorMessage.value = e.response?.data?.message || '当前合并被阻断'
    } else if (!httpStatus || httpStatus >= 500) {
      startRecovery(id)
    } else {
      errorMessage.value = e?.response?.data?.message || e?.message || '合并请求失败'
    }
  } finally {
    submitting.value = false
  }
}

const handleVisibleChange = (visible) => {
  if (!visible) {
    clearRecoveryTimer()
    recovering.value = false
  }
  emit('update:visible', visible)
}

onBeforeUnmount(clearRecoveryTimer)

watch(
  () => props.visible,
  (visible) => {
    if (visible) openDialog()
  },
  { immediate: true },
)
</script>

<style scoped>
.merge-dialog {
  min-height: 220px;
}

.merge-section {
  margin-bottom: 16px;
}

.section-title {
  margin-bottom: 8px;
  font-weight: 600;
  font-size: 14px;
}

.section-head {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}

.section-head .section-title {
  margin-bottom: 0;
}

.section-summary {
  font-size: 12px;
  color: var(--fg-2);
}

.section-hint {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--muted);
  line-height: 1.4;
}

.section-empty {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}

.element-card {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 8px 12px;
  border: 1px solid var(--border-soft);
  border-radius: var(--radius-sm);
  background: var(--glass-bg-2);
}

.element-name {
  font-weight: 600;
}

.element-page {
  font-size: 12px;
  color: var(--fg-2);
}

.element-locator,
.impact-step-value {
  font-family: var(--font-mono);
  font-size: 12px;
  word-break: break-all;
}

.merge-impact {
  min-height: 80px;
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
  font-size: 12px;
  color: var(--muted);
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

.merge-unbound {
  margin: 8px 0 0;
  font-size: 12px;
  color: var(--fg-2);
}

.merge-alert {
  margin-top: 10px;
}

.script-ref {
  font-size: 12px;
  line-height: 1.6;
}
</style>
