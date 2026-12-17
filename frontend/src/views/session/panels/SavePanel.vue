<template>
  <!-- US-SESSION-01 PBI-05-FE：保存面板（右面板 Tab②）——试跑状态条（F15 三态）+ 保存方式
       （绑定=覆盖 / 新建 / 回填）+ 前置用例（F14）+ 敏感值（US-SECRET-01）+ 脚本源码折叠区（F13，
       复用 ScriptSourcePanel 双向联动）+ 400 行内透出。脚本状态经 SESSION_CTX 共享（scriptContent
       唯一载体）；试跑状态由壳经 props 透传（与验证面板同一份 useVerifyRun）。 -->
  <div class="save-panel">
    <!-- 试跑状态条（F15）：绿=通过；非绿=失败数 + 看失败/重跑；未验证=引导去试跑 -->
    <div class="save-verify-bar">
      <el-alert
        v-if="verifyStarted && verifyStatus === 'success'"
        type="success"
        :closable="false"
        show-icon
        class="save-verify-alert"
        title="试跑验证通过，可放心保存"
      />
      <template v-else-if="verifyStarted">
        <el-alert
          type="warning"
          :closable="false"
          show-icon
          class="save-verify-alert"
          :title="failedSteps.length ? `上次试跑有 ${failedSteps.length} 步失败` : '上次试跑未通过'"
        />
        <div class="save-verify-actions">
          <el-button
            v-if="failedSteps.length"
            size="small"
            type="primary"
            plain
            class="goto-failed-btn"
            @click="emit('goto-verify', failedSteps[0].seq)"
          >查看失败步骤</el-button>
          <el-button size="small" class="rerun-btn" @click="emit('start-verify')">重新试跑</el-button>
        </div>
      </template>
      <template v-else>
        <el-alert
          type="info"
          :closable="false"
          show-icon
          class="save-verify-alert"
          title="本会话尚未试跑验证"
        />
        <div class="save-verify-actions">
          <el-button
            size="small"
            type="primary"
            plain
            class="goto-verify-btn"
            @click="emit('start-verify')"
          >去试跑</el-button>
        </div>
      </template>
    </div>

    <!-- 保存方式：绑定会话=覆盖模式（US-ENTRY-02 BR-3）；否则新建/回填二选一 -->
    <el-alert
      v-if="save.boundCase.value"
      type="warning"
      :closable="false"
      show-icon
      class="save-mode-alert"
      :title="`本会话已绑定用例「${save.boundCaseName.value}」，保存将覆盖该用例脚本（旧脚本文件将被删除，不可恢复）`"
    />
    <template v-else>
      <el-radio-group v-model="save.saveMode.value" class="save-mode-group">
        <el-radio value="new" class="save-mode-radio">保存为新用例</el-radio>
        <el-radio value="apply" class="save-mode-radio">回填到已有用例（覆盖该用例脚本）</el-radio>
      </el-radio-group>
      <el-form label-width="90px" class="save-form">
        <el-form-item v-if="save.saveMode.value === 'new'" label="用例名称" required>
          <el-input
            v-model="save.saveCaseName.value"
            placeholder="默认取会话名称，可修改（撞名会被阻断）"
            maxlength="100"
            class="save-name-input"
            @input="save.onNameInput"
          />
        </el-form-item>
        <el-form-item v-else label="回填到用例" required>
          <el-select
            v-model="save.targetCaseId.value"
            placeholder="请选择目标用例"
            filterable
            remote
            clearable
            :remote-method="searchCases"
            :loading="caseLoading"
            class="target-case-select"
            style="width: 100%"
          >
            <el-option v-for="c in caseOptions" :key="c.id" :label="c.name" :value="c.id" />
          </el-select>
        </el-form-item>
      </el-form>
    </template>

    <!-- 前置用例（F14，US-REUSE-01 同口径：有序执行，一层/自引用由后端校验提示） -->
    <div class="pre-case-section">
      <div class="section-label">前置用例</div>
      <el-select
        v-model="save.preCases.value"
        multiple
        filterable
        remote
        :remote-method="searchCases"
        :loading="caseLoading"
        placeholder="选择同项目用例（按列表顺序依次执行）"
        class="pre-case-select"
        style="width: 100%"
        @change="save.onPreCasesChange"
      >
        <el-option v-for="c in preCaseOptions" :key="c.id" :label="c.name" :value="c.id" />
      </el-select>
      <!-- WP5 5.10：新建/绑定/回填三模式默认都取会话前置；显式修改后以当前选择为准 -->
      <div class="pre-case-default-hint" :class="{ 'is-touched': save.preCasesTouched.value }">
        {{ preCaseDefaultHint }}
      </div>
      <div v-if="save.preCases.value.length" class="pre-case-plan">
        将依次执行：{{ preCasePlanText }}
      </div>
      <div class="pre-main-script-hint">前置步骤不写入主脚本；保存只提交本会话录制的脚本与前置声明</div>
    </div>

    <!-- 前置生成变量（US-RECORD-05）：与前置回传值相同的步骤值可一键替换为 {{chain.key}} -->
    <div v-if="chainCandidates.length" class="chain-section">
      <div class="section-label">前置生成变量</div>
      <div v-for="item in chainCandidates" :key="item.key" class="chain-item">
        <div class="chain-item-head">
          <code class="chain-var">{{ item.varText }}</code>
          <span class="chain-value" :title="item.value">{{ item.value }}</span>
          <el-button
            size="small"
            type="primary"
            plain
            class="chain-apply-btn"
            :loading="chainApplyingKey === item.key"
            :disabled="!item.stepIds.length || !!chainApplyingKey"
            @click="applyChainVar(item)"
          >转为占位符</el-button>
        </div>
        <div class="chain-hint">
          <template v-if="item.stepIds.length">
            该值来自前置生成，命中 {{ item.stepIds.length }} 个步骤的输入值
          </template>
          <template v-else>该值来自前置生成，当前步骤未使用该值（或为敏感输入，不参与替换）</template>
        </div>
      </div>
    </div>

    <!-- 敏感值（US-SECRET-01：检测到密码行时展示） -->
    <div v-if="save.sensitiveLineCount.value > 0" class="secret-section">
      <div class="section-label">登录密码</div>
      <el-input
        v-model="save.secretPassword.value"
        type="password"
        show-password
        placeholder="输入本次使用的登录密码"
        maxlength="100"
        class="secret-input"
      />
      <div class="secret-hint">
        检测到 {{ save.sensitiveLineCount.value }} 处密码输入行。密码暂存在本机当前标签页。试跑时提交到平台供本次运行使用，保存时提交到平台用例供后续运行使用。脚本使用占位符，保存成功后清除本机暂存。
      </div>
    </div>

    <!-- 脚本源码折叠区（F13：默认收起；展开即生成，step_map 行点定位步骤 / 行点步骤高亮源码，
         唯一化开关重生成；编辑态直接改 scriptContent，提交即取此值） -->
    <div class="source-collapse">
      <div
        class="source-toggle"
        tabindex="0"
        @click="toggleSource"
        @keydown.enter="toggleSource"
      >脚本源码 {{ sourceOpen ? '收起' : '展开' }}</div>
      <div v-if="sourceOpen" class="source-body">
        <div class="source-toolbar">
          <span class="unique-switch-label">输入值唯一化</span>
          <el-switch v-model="uniqueInput" :disabled="scriptLoading" class="unique-switch" />
          <el-radio-group v-model="sourceEditMode" size="small" class="source-mode-toggle">
            <el-radio-button value="preview">预览</el-radio-button>
            <el-radio-button value="edit">编辑</el-radio-button>
          </el-radio-group>
        </div>
        <el-alert
          v-if="scriptWarnings.length > 0"
          type="warning"
          :closable="false"
          show-icon
          class="source-warning-alert"
          :title="`${scriptWarnings.length} 个步骤未匹配元素库（使用内联定位符）`"
        />
        <el-input
          v-if="sourceEditMode === 'edit'"
          v-model="scriptContent"
          type="textarea"
          :rows="14"
          class="source-editor"
          spellcheck="false"
        />
        <ScriptSourcePanel
          v-else
          class="source-panel"
          :script="scriptContent"
          :step-map="scriptStepMap"
          :stats="scriptStats"
          :warnings="scriptWarnings"
          :loading="scriptLoading"
          :error="scriptError"
          :selected-step-id="selectedStepId"
          @select-step="handleSourceSelectStep"
          @refresh="regenScript"
          @close="closeSource"
        />
      </div>
    </div>

    <!-- 400 校验族行内透出（E3 语法错 / E4 前置校验族：持久呈现，改完再交） -->
    <el-alert
      v-if="save.saveError.value"
      type="error"
      :closable="false"
      show-icon
      class="save-error-alert"
      :title="save.saveError.value"
    />

    <el-button
      type="primary"
      class="save-submit-btn"
      :loading="save.submitting.value"
      :disabled="!save.canSubmit.value"
      @click="save.submit"
    >
      {{ submitText }}
    </el-button>
  </div>
</template>

<script setup>
import { computed, inject, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'

import ScriptSourcePanel from '@/components/ui-auto/ScriptSourcePanel.vue'
import { SESSION_CTX } from '../composables/sessionContext'
import { useSaveCases } from '../composables/useSaveCases'
import { useSavePanel } from '../composables/useSavePanel'

const props = defineProps({
  // 试跑状态（壳内共享 useVerifyRun 派生，与验证面板同一份）
  verifyStatus: { type: String, default: '' },
  verifyStarted: { type: Boolean, default: false },
  failedSteps: { type: Array, default: () => [] },
})
const emit = defineEmits(['goto-verify', 'start-verify', 'saved'])

const ctx = inject(SESSION_CTX)
const {
  sourceOpen,
  scriptContent,
  scriptStepMap,
  scriptStats,
  scriptWarnings,
  scriptLoading,
  scriptError,
  uniqueInput,
  selectedStepId,
  openSource,
  closeSource,
  regenScript,
  handleSourceSelectStep,
  projectId,
} = ctx

const save = useSavePanel({ props, emit })
const { caseOptions, caseLoading, searchCases, loadTargetCase } = useSaveCases({ projectId })

const sourceEditMode = ref('preview')   // 'preview' 对照联动 | 'edit' 直接编辑脚本
const toggleSource = () => (sourceOpen.value ? closeSource() : openSource())

const submitText = computed(() => {
  if (save.boundCase.value) return `保存并覆盖用例「${save.boundCaseName.value}」脚本`
  return save.saveMode.value === 'apply' ? '回填到目标用例' : '保存为用例'
})

// ---- 前置用例（F14 / WP5 5.10）：候选排除目标自身；新建/绑定/回填三模式默认都取会话前置 ----
const excludeCaseId = computed(() =>
  save.boundCase.value || (save.saveMode.value === 'apply' ? save.targetCaseId.value : null))
// id → name 名册（搜索选项 + 目标详情 pre_case_items 合并，选中项名称可回显）
const knownCases = ref({})
watch(caseOptions, (list) => {
  for (const c of list || []) knownCases.value[c.id] = c.name
}, { immediate: true })
const preCaseOptions = computed(() => {
  const opts = caseOptions.value.filter((c) => c.id !== excludeCaseId.value)
  // 已选前置不在当前搜索前 50 条时，从名册补项回显（否则 chip 只显示裸 id）
  const seen = new Set(opts.map((c) => c.id))
  for (const id of save.preCases.value || []) {
    if (!seen.has(id) && id !== excludeCaseId.value && knownCases.value[id]) {
      opts.push({ id, name: knownCases.value[id] })
    }
  }
  return opts
})
const preCaseName = (id) => knownCases.value[id] || `#${id}`
const preCasePlanText = computed(() => save.preCases.value.map(preCaseName).join(' → '))
// 会话声明的 pre_cases（WP5 5.10 / 后端 5.4 继承口径）：非空才算声明，空数组按未声明处理
const sessionPreCases = computed(() => {
  const ids = ctx.session.value?.pre_cases
  return Array.isArray(ids) && ids.length ? ids : null
})
// 值签名：会话轮询整体替换 session 对象，按引用 watch 会每个轮询周期都触发一次
const sessionPreCasesKey = computed(() =>
  (sessionPreCases.value ? sessionPreCases.value.join(',') : ''))
const preCaseDefaultHint = computed(() => {
  if (save.preCasesTouched.value) return '已显式修改前置：保存按当前选择提交'
  if (sessionPreCases.value) return '默认继承本会话前置；可在此显式修改'
  if (excludeCaseId.value) return '本会话未声明前置：沿用目标用例现值；可在此显式修改'
  return '本会话未声明前置；可在此显式修改'
})

// 会话未声明前置时，既有用例（绑定 / 回填目标）的现值充当基线：与后端 apply「未携带
// pre_cases 不改现值」同口径，避免默认空列表把用例既有前置静默清空；按 id 缓存不重复请求
const casePreCases = ref({})
const loadCasePreCases = async (caseId) => {
  if (caseId in casePreCases.value) return casePreCases.value[caseId]
  const detail = await loadTargetCase(caseId)
  if (!detail) return null
  knownCases.value[detail.id] = detail.name
  for (const item of detail.pre_case_items || []) knownCases.value[item.id] = item.name
  const ids = (detail.pre_cases || []).slice()
  casePreCases.value = { ...casePreCases.value, [caseId]: ids }
  return ids
}
// 三模式统一默认：会话前置优先；用户显式修改后任何刷新（会话轮询 / 切目标 / 切模式）都不回填
const syncPreCasesDefault = async () => {
  if (save.preCasesTouched.value) return
  if (sessionPreCases.value) {
    save.preCases.value = sessionPreCases.value.slice()
    for (const item of ctx.session.value?.pre_case_items || []) knownCases.value[item.id] = item.name
    return
  }
  const caseId = excludeCaseId.value
  if (!caseId) {
    save.preCases.value = []
    return
  }
  const ids = await loadCasePreCases(caseId)
  // 等待期间用户改了前置或换了模式/目标：以新状态为准，旧响应不回填
  if (save.preCasesTouched.value || caseId !== excludeCaseId.value) return
  // 详情取不到时不留上一个目标的现值，避免把别的用例前置当成默认提交
  save.preCases.value = ids ? ids.slice() : []
}
watch([sessionPreCasesKey, save.boundCase, save.saveMode, save.targetCaseId],
  syncPreCasesDefault, { immediate: true })

// ---- US-RECORD-05：前置生成变量一键转占位符（pre_chain_vars）----
// 只做相同值匹配，不猜测；敏感输入步（extra.sensitive 或 input_value='***'）不参与替换
const isSensitiveStep = (s) => !!(s.extra && s.extra.sensitive) || s.input_value === '***'
const chainVars = computed(() => {
  const raw = ctx.session.value?.pre_chain_vars
  if (!raw) return []
  const entries = Array.isArray(raw)
    ? raw.map((it) => [it?.key ?? it?.name, it?.value])
    : Object.entries(raw)
  return entries
    .map(([key, value]) => ({ key: String(key ?? ''), value: value == null ? '' : String(value) }))
    .filter((it) => it.key && it.value)
})
const chainCandidates = computed(() => chainVars.value.map((it) => ({
  ...it,
  varText: `{{chain.${it.key}}}`,
  stepIds: (ctx.stepList.value || [])
    .filter((s) => !isSensitiveStep(s) && String(s.input_value ?? '') === it.value)
    .map((s) => s.id),
})))
const chainApplyingKey = ref('')
const applyChainVar = async (item) => {
  if (!item.stepIds.length || chainApplyingKey.value) return
  chainApplyingKey.value = item.key
  try {
    await ctx.applyChainPlaceholder(item.stepIds, item.key)
    ElMessage.success(`已将 ${item.stepIds.length} 个步骤值替换为 {{chain.${item.key}}}`)
  } catch (e) {
    // 拦截器统一提示
  } finally {
    chainApplyingKey.value = ''
  }
}

searchCases('')  // 首屏候选
</script>

<style scoped>
.save-panel { display: flex; flex-direction: column; gap: 12px; }
.save-verify-bar { display: flex; flex-direction: column; gap: 8px; }
.save-verify-actions { display: flex; gap: 8px; }
.save-verify-actions .el-button { margin-left: 0; }
.save-mode-group { display: flex; flex-direction: column; align-items: stretch; gap: 4px; }
.save-mode-radio { margin-right: 0; }
.save-form { margin-top: 4px; }
.section-label { font-size: 13px; color: var(--ui-text); margin-bottom: 6px; }
.pre-case-plan { font-size: 12px; color: var(--ui-muted); margin-top: 6px; }
.pre-case-default-hint { font-size: 12px; color: var(--ui-muted); margin-top: 6px; }
.pre-case-default-hint.is-touched { color: var(--ui-primary); }
.pre-main-script-hint { font-size: 12px; color: var(--ui-muted); margin-top: 4px; }
/* US-RECORD-05：前置生成变量一键转占位符 */
.chain-section { display: flex; flex-direction: column; gap: 6px; }
.chain-item { border: 1px solid var(--ui-line); border-radius: 6px; padding: 8px 10px; }
.chain-item-head { display: flex; align-items: center; gap: 8px; }
.chain-var { font-family: Consolas, Monaco, Menlo, monospace; font-size: 12px; color: var(--ui-primary); }
.chain-value {
  flex: 1; min-width: 0; font-size: 12px; color: var(--ui-muted);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.chain-hint { font-size: 12px; color: var(--ui-muted); margin-top: 4px; }
.secret-section { display: flex; flex-direction: column; }
.secret-hint { font-size: 12px; color: var(--ui-muted); margin-top: 6px; }
/* 源码折叠区：切换行对齐验证面板折叠条观感；内容固定高，内部滚动 */
.source-collapse { border: 1px dashed var(--ui-line); border-radius: 6px; }
.source-toggle { padding: 6px 10px; font-size: 12px; color: var(--ui-primary); cursor: pointer; user-select: none; }
.source-body { padding: 0 10px 10px; display: flex; flex-direction: column; gap: 8px; }
.source-toolbar { display: flex; align-items: center; gap: 8px; }
.unique-switch-label { font-size: 12px; color: var(--ui-muted); }
.source-mode-toggle { margin-left: auto; }
.source-panel { height: 320px; }
.source-editor { font-family: Consolas, Monaco, Menlo, monospace; }
.save-submit-btn { align-self: flex-start; }

html.dark .section-label { color: var(--fg); }
html.dark .secret-hint,
html.dark .pre-case-plan,
html.dark .pre-case-default-hint,
html.dark .pre-main-script-hint,
html.dark .chain-hint,
html.dark .unique-switch-label { color: var(--muted); }
html.dark .chain-item { border-color: var(--border-soft); }
html.dark .chain-var { color: var(--accent); }
html.dark .chain-value { color: var(--fg-2); }
html.dark .source-collapse { border-color: var(--border-soft); }
</style>
