<template>
  <div v-loading="loading" class="plan-detail">
      <el-card class="header-card">
        <div class="header-row">
          <div class="header-main">
            <div class="header-title">
              <span class="plan-name">{{ plan.name || '-' }}</span>
              <el-tag
                :type="statusTagType(plan.status)"
                size="small"
                :class="`plan-status plan-status--${plan.status}`"
              >
                {{ plan.status_display || statusLabel(plan.status) }}
              </el-tag>
            </div>
            <div class="header-meta">
              <span class="header-goal">目标：{{ plan.goal || '未填写' }}</span>
              <span>阶段数：{{ stages.length }}</span>
              <span>创建人：{{ plan.created_by_name || '-' }}</span>
            </div>
          </div>
          <div class="header-actions">
            <el-button @click="goList">
              <el-icon><Back /></el-icon>
              返回列表
            </el-button>
            <el-button v-if="isDraft" @click="openEditDialog">
              <el-icon><Edit /></el-icon>
              编辑信息
            </el-button>
            <el-button v-if="isDraft" type="primary" @click="handleActivate">
              <el-icon><VideoPlay /></el-icon>
              激活
            </el-button>
            <el-button v-if="plan.status === 'active'" @click="handleArchive">归档</el-button>
            <!-- US-PLAN-02：最近一轮进行中/暂停中优先「查看进度」，空闲时再给「启动计划」 -->
            <el-button v-if="hasActiveRun" type="primary" @click="goActiveRun">
              <el-icon><Odometer /></el-icon>
              查看进度
            </el-button>
            <el-button v-else-if="plan.status === 'active'" type="primary" @click="handleStartRun">
              <el-icon><VideoPlay /></el-icon>
              启动计划
            </el-button>
            <el-button type="primary" @click="handleDuplicate">复制为新草稿</el-button>
          </div>
        </div>
      </el-card>

      <el-card class="content-card">
        <el-tabs v-model="activeTab" @tab-change="handleTabChange">
          <!-- Tab 1：阶段编排（默认；draft 可编辑，active/archived 只读） -->
          <el-tab-pane label="编排" name="stages">
            <div class="pane-toolbar">
              <span class="pane-hint">阶段按顺序串行执行，每阶段结束后按门禁规则决定是否放行</span>
              <el-button v-if="editable" type="primary" @click="openAddDialog">
                <el-icon><Plus /></el-icon>
                添加阶段
              </el-button>
            </div>

            <el-alert
              v-if="!editable && plan.status"
              :title="readonlyHint"
              type="info"
              :closable="false"
              show-icon
              class="readonly-alert"
            />

            <div ref="stageTrackRef" class="stage-track">
              <div v-for="stage in stages" :key="stage.id" class="stage-card">
                <div class="stage-card-head">
                  <span class="stage-no">{{ stage.stage_no }}</span>
                  <span class="stage-name">{{ stage.name || stage.suite_name || '未命名阶段' }}</span>
                  <el-icon v-if="editable" class="stage-drag" title="拖拽调整阶段顺序"><Rank /></el-icon>
                </div>
                <div
                  class="stage-suite"
                  :class="{ 'stage-suite--missing': !stage.suite }"
                >
                  {{ stage.suite_name || '测试集已删除' }}
                </div>
                <div class="stage-meta">用例数：{{ stage.suite_case_count }}</div>
                <div class="stage-gate">
                  <el-select
                    :model-value="stage.gate_rule"
                    size="small"
                    :disabled="!editable"
                    class="gate-select"
                    @change="(value) => handleGateChange(stage, value)"
                  >
                    <el-option
                      v-for="item in GATE_OPTIONS"
                      :key="item.value"
                      :label="item.label"
                      :value="item.value"
                    />
                  </el-select>
                  <el-button
                    v-if="editable"
                    type="danger"
                    link
                    size="small"
                    @click="handleDeleteStage(stage)"
                  >
                    删除
                  </el-button>
                </div>
              </div>

              <div v-if="!stages.length" class="stage-empty">
                <el-empty description="计划还没有阶段，添加测试集并排序即可编排流水线">
                  <el-button v-if="editable" type="primary" @click="openAddDialog">
                    <el-icon><Plus /></el-icon>
                    添加阶段
                  </el-button>
                </el-empty>
              </div>
            </div>
          </el-tab-pane>

          <!-- Tab 2：运行历史（US-PLAN-02 起可从这里进入单轮进度页；重跑等写入归 US-PLAN-03） -->
          <el-tab-pane label="运行历史" name="runs">
            <div class="pane-toolbar">
              <span class="pane-hint">共 {{ runTotal }} 轮，最新轮次在前</span>
            </div>
            <el-table v-loading="runsLoading" :data="runs" stripe style="width: 100%">
              <el-table-column label="轮次" width="100" align="center">
                <template #default="{ row }">第 {{ row.run_no }} 轮</template>
              </el-table-column>
              <el-table-column label="状态" width="120" align="center">
                <template #default="{ row }">
                  <el-tag :type="runTagType(row.status)" size="small">
                    {{ row.status_display || runStatusLabel(row.status) }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="当前阶段" width="120" align="center">
                <template #default="{ row }">
                  {{ row.current_stage_no ? `第 ${row.current_stage_no} 阶段` : '—' }}
                </template>
              </el-table-column>
              <el-table-column label="触发者" width="140">
                <template #default="{ row }">{{ row.trigger_by_name || '—' }}</template>
              </el-table-column>
              <el-table-column label="开始时间" width="180">
                <template #default="{ row }">{{ formatTime(row.started_at) }}</template>
              </el-table-column>
              <el-table-column label="结束时间" width="180">
                <template #default="{ row }">{{ formatTime(row.finished_at) }}</template>
              </el-table-column>
              <el-table-column label="耗时" width="120" align="center">
                <template #default="{ row }">{{ formatDuration(row.duration_seconds) }}</template>
              </el-table-column>
              <el-table-column label="操作" width="90" align="center" fixed="right">
                <template #default="{ row }">
                  <el-button type="primary" link size="small" @click="goPlanRun(row)">进度</el-button>
                </template>
              </el-table-column>
              <template #empty>
                <el-empty v-if="!runsLoading" description="暂无运行记录" />
              </template>
            </el-table>
          </el-tab-pane>
        </el-tabs>
      </el-card>

      <!-- 编辑信息弹窗：仅 draft 可改（active/archived 走复制为新草稿） -->
      <el-dialog
        v-model="formDialogVisible"
        title="编辑计划信息"
        width="520px"
        :close-on-click-modal="false"
      >
        <el-alert v-if="formError" :title="formError" type="error" :closable="false" show-icon class="form-error" />
        <el-form ref="formRef" :model="form" :rules="rules" label-width="80px">
          <el-form-item label="名称" prop="name">
            <el-input v-model="form.name" maxlength="100" placeholder="如：夜间回归计划" />
          </el-form-item>
          <el-form-item label="目标" prop="goal">
            <el-input
              v-model="form.goal"
              type="textarea"
              :rows="3"
              maxlength="500"
              show-word-limit
              placeholder="这轮计划要验什么（可留空）"
            />
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="formDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="formSaving" @click="handleSave">确定</el-button>
        </template>
      </el-dialog>

      <!-- 添加阶段弹窗：按名称搜索测试集，名称默认取集名可改，门禁默认严格阻断 -->
      <el-dialog v-model="addDialogVisible" title="添加阶段" width="520px" :close-on-click-modal="false">
        <el-form label-width="80px">
          <el-form-item label="测试集" required>
            <el-select
              v-model="addForm.suite_id"
              filterable
              remote
              :remote-method="searchSuites"
              :loading="suiteLoading"
              placeholder="输入名称搜索测试集"
              style="width: 100%"
              @change="handleSuiteChange"
            >
              <el-option v-for="suite in suiteOptions" :key="suite.id" :label="suite.name" :value="suite.id" />
            </el-select>
          </el-form-item>
          <el-form-item label="目的标签">
            <el-select
              v-model="addForm.purpose_tag"
              clearable
              placeholder="全部"
              style="width: 100%"
              @change="handlePurposeChange"
            >
              <el-option
                v-for="item in SUITE_PURPOSE_OPTIONS"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="阶段名称">
            <el-input v-model="addForm.name" maxlength="100" placeholder="默认取测试集名称" />
          </el-form-item>
          <el-form-item label="门禁">
            <el-select v-model="addForm.gate_rule" style="width: 100%">
              <el-option
                v-for="item in GATE_OPTIONS"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="addDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="addSaving" @click="handleAddStage">确定</el-button>
        </template>
      </el-dialog>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Back, Edit, Odometer, Plus, Rank, VideoPlay } from '@element-plus/icons-vue'
import Sortable from 'sortablejs'

import {
  activatePlan, addPlanStage, archivePlan, deletePlanStage, duplicatePlan, getPlan, getPlanRuns,
  getSuites, reorderPlanStages, startPlan, updatePlan, updatePlanStage,
} from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))
const planId = computed(() => parseInt(route.params.planId))

const life = usePageLifecycle()

const PLAN_STATUS_LABEL = { draft: '草稿', active: '进行中', archived: '已归档' }
const PLAN_STATUS_TAG_TYPE = { draft: 'info', active: 'primary', archived: 'info' }
const RUN_STATUS_LABEL = {
  running: '执行中', paused: '已暂停', passed: '已通过',
  failed: '未通过', conditional: '有条件通过', aborted: '已终止',
}
const RUN_STATUS_TAG_TYPE = {
  running: 'warning', paused: 'warning', passed: 'success',
  failed: 'danger', conditional: 'warning', aborted: 'info',
}
// 门禁三档中文与后端 choices 一致
const GATE_OPTIONS = [
  { value: 'strict', label: '严格阻断' },
  { value: 'manual', label: '人工确认' },
  { value: 'auto', label: '自动放行' },
]
// 测试集目的标签（与后端 TestSuite.PURPOSE_CHOICES 对齐；空=全部）
const SUITE_PURPOSE_OPTIONS = [
  { value: 'smoke', label: '冒烟' },
  { value: 'regression', label: '回归' },
  { value: 'acceptance', label: '验收' },
  { value: 'custom', label: '自定义' },
]

const statusLabel = (status) => PLAN_STATUS_LABEL[status] || status
const statusTagType = (status) => PLAN_STATUS_TAG_TYPE[status] || 'info'
const runStatusLabel = (status) => RUN_STATUS_LABEL[status] || status
const runTagType = (status) => RUN_STATUS_TAG_TYPE[status] || 'info'
const gateLabel = (gate) => GATE_OPTIONS.find((item) => item.value === gate)?.label || gate
const formatTime = (t) => (t ? new Date(t).toLocaleString('zh-CN', { hour12: false }) : '—')

// 单轮耗时（秒级）：与集详情运行历史同口径，0 秒不显示成「—」
const formatDuration = (value) => {
  if (value === null || value === undefined || value === '') return '—'
  const seconds = Math.round(Number(value))
  if (!Number.isFinite(seconds) || seconds < 0) return '—'
  if (seconds === 0) return '不足 1 秒'
  if (seconds < 60) return `${seconds} 秒`
  return `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}

// ============ 详情/阶段 ============
const loading = ref(false)
const plan = ref({})
const stages = ref([])
const isDraft = computed(() => plan.value.status === 'draft')
// draft 是唯一可编辑态；active/archived 只读并提示复制为新草稿
const editable = computed(() => isDraft.value)
const readonlyHint = computed(() => `${statusLabel(plan.value.status)}计划只读，可复制为新草稿`)
// 最近一轮仍在进行/暂停：头部改显「查看进度」，避免误以为可以再启动一轮
const hasActiveRun = computed(() =>
  Boolean(plan.value.last_run_id)
  && ['running', 'paused'].includes(plan.value.last_run_status))
const totalCaseCount = computed(() =>
  stages.value.reduce((sum, stage) => sum + Number(stage.suite_case_count || 0), 0))

const fetchDetail = async ({ signal } = {}) => {
  const gen = life.begin()
  loading.value = true
  try {
    const res = await getPlan(planId.value, signal ? { signal } : {})
    if (life.isStale(gen)) return
    plan.value = res.data || {}
    stages.value = res.data?.stages || []
  } catch (error) {
    // 卸载取消（AbortController）不算失败；真实错误维持原有抛出语义
    if (life.isStale(gen)) return
    throw error
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
  await initSortable()
}

const goList = () => {
  router.push(`/ui-auto/projects/${projectId.value}/plans`)
}

// ============ 拖拽排序（复用 sortablejs；仅 draft 挂载） ============
const stageTrackRef = ref(null)
let sortable = null
let sortableEl = null

const destroySortable = () => {
  if (sortable) {
    sortable.destroy()
    sortable = null
  }
  sortableEl = null
}

const initSortable = async () => {
  await nextTick()
  const el = stageTrackRef.value
  if (!editable.value || !el || !stages.value.length) {
    destroySortable()
    return
  }
  if (sortable && sortableEl === el) return
  destroySortable()
  try {
    sortable = Sortable.create(el, {
      handle: '.stage-drag',
      animation: 150,
      onEnd: handleDragEnd,
    })
    sortableEl = el
  } catch {
    // jsdom 等无布局环境初始化失败不影响功能
  }
}

const handleDragEnd = async ({ oldIndex, newIndex }) => {
  if (oldIndex === newIndex) return
  const previous = [...stages.value]
  const reordered = [...stages.value]
  const [moved] = reordered.splice(oldIndex, 1)
  reordered.splice(newIndex, 0, moved)
  stages.value = reordered
  try {
    const res = await reorderPlanStages(planId.value, reordered.map((stage) => stage.id))
    // 以后端返回的 stage_no 为准；缺失时保留本地顺序
    if (Array.isArray(res.data?.stages)) stages.value = res.data.stages
    ElMessage.success('阶段顺序已保存')
  } catch {
    stages.value = previous
    // 回滚信息是通用拦截器 toast 不含的，固定提示一次（说明本地已还原）
    ElMessage.error('阶段顺序保存失败，已回滚')
  }
  await initSortable()
}

// ============ 门禁切换 ============
const handleGateChange = async (stage, value) => {
  const previous = stage.gate_rule
  stage.gate_rule = value
  stage.gate_rule_display = gateLabel(value)
  try {
    const res = await updatePlanStage(planId.value, stage.id, { gate_rule: value })
    if (res.data) Object.assign(stage, res.data)
    ElMessage.success('门禁已保存')
  } catch {
    stage.gate_rule = previous
    stage.gate_rule_display = gateLabel(previous)
    // 回滚信息是通用拦截器 toast 不含的，固定提示一次（说明本地已还原）
    ElMessage.error('门禁保存失败，已回滚')
  }
}

const handleDeleteStage = async (stage) => {
  const title = stage.name || stage.suite_name || `第 ${stage.stage_no} 阶段`
  try {
    await ElMessageBox.confirm(`确定删除阶段「${title}」吗？`, '删除阶段',
      { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' })
  } catch {
    return
  }
  try {
    await deletePlanStage(planId.value, stage.id)
  } catch {
    return  // 拦截器统一提示
  }
  ElMessage.success('阶段已删除')
  // 后续 stage_no 由后端重排，重新拉详情保证序号与门禁一致
  await fetchDetail()
}

// ============ 添加阶段 ============
const addDialogVisible = ref(false)
const addSaving = ref(false)
const suiteLoading = ref(false)
const suiteOptions = ref([])
const addForm = reactive({ suite_id: null, name: '', gate_rule: 'strict', purpose_tag: '' })
const suiteKeyword = ref('')

const loadSuites = async (keyword = suiteKeyword.value) => {
  suiteKeyword.value = keyword || ''
  suiteLoading.value = true
  try {
    const res = await getSuites(projectId.value, {
      page_size: 100,
      keyword: suiteKeyword.value.trim() || undefined,
      purpose_tag: addForm.purpose_tag || undefined,
    })
    suiteOptions.value = res.data.results || []
  } finally {
    suiteLoading.value = false
  }
}

const searchSuites = (keyword) => {
  loadSuites(keyword || '')
}

// 目的标签变化：保留当前关键词重新拉取
const handlePurposeChange = () => {
  loadSuites(suiteKeyword.value)
}

const openAddDialog = () => {
  addForm.suite_id = null
  addForm.name = ''
  addForm.gate_rule = 'strict'
  addForm.purpose_tag = ''
  suiteKeyword.value = ''
  addDialogVisible.value = true
  loadSuites('')
}

// 名称默认取测试集名，可改
const handleSuiteChange = (suiteId) => {
  const suite = suiteOptions.value.find((item) => item.id === suiteId)
  if (suite) addForm.name = suite.name
}

const handleAddStage = async () => {
  if (!addForm.suite_id) {
    ElMessage.warning('请先选择测试集')
    return
  }
  addSaving.value = true
  try {
    const payload = { suite_id: addForm.suite_id, gate_rule: addForm.gate_rule }
    const name = addForm.name.trim()
    if (name) payload.name = name
    const res = await addPlanStage(planId.value, payload)
    if (res.data) stages.value = [...stages.value, res.data]
    addDialogVisible.value = false
    ElMessage.success('阶段已添加')
    await initSortable()
  } catch {
    // 跨项目/已归档等 400 由拦截器统一提示
  } finally {
    addSaving.value = false
  }
}

// ============ 状态机操作 ============
// 激活失败：后端 400 回传 data.errors 问题清单，逐项列出（不吞掉原因）
const activationErrors = (error) => {
  const candidates = [
    error?.response?.data?.data?.errors,
    error?.response?.data?.errors,
    error?.data?.errors,
  ]
  return candidates.find((list) => Array.isArray(list) && list.length) || []
}

const escapeHtml = (text) => String(text).replace(/[&<>]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[ch]))

const showActivationErrors = async (errors) => {
  const html = errors.map((item) => `• ${escapeHtml(item)}`).join('<br>')
  try {
    await ElMessageBox.alert(html, '无法激活计划', {
      confirmButtonText: '知道了', type: 'warning', dangerouslyUseHTMLString: true,
    })
  } catch {
    // 关闭弹窗
  }
}

const handleActivate = async () => {
  try {
    await activatePlan(planId.value)
  } catch (error) {
    const errors = activationErrors(error)
    if (errors.length) {
      await showActivationErrors(errors)
      return
    }
    return  // 其余错误由拦截器统一提示
  }
  ElMessage.success('计划已激活')
  await fetchDetail()
}

const handleArchive = async () => {
  try {
    await ElMessageBox.confirm(
      `确定归档计划「${plan.value.name}」吗？归档后只读，可复制为新草稿。`,
      '归档计划',
      { confirmButtonText: '确定归档', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await archivePlan(planId.value)
  } catch {
    return  // 拦截器统一提示
  }
  ElMessage.success('计划已归档')
  await fetchDetail()
}

const handleDuplicate = async () => {
  let newPlan = null
  try {
    const res = await duplicatePlan(planId.value)
    newPlan = res.data
  } catch {
    return  // 拦截器统一提示
  }
  ElMessage.success(`已复制为新草稿「${newPlan?.name || ''}」`)
  if (newPlan?.id) router.push(`/ui-auto/projects/${projectId.value}/plans/${newPlan.id}`)
}

// ============ 计划执行（US-PLAN-02） ============
const runDetailPath = (runId) =>
  `/ui-auto/projects/${projectId.value}/plans/${planId.value}/runs/${runId}`

const goPlanRun = (row) => {
  router.push(runDetailPath(row.id))
}

const goActiveRun = () => {
  if (!plan.value.last_run_id) return
  router.push(runDetailPath(plan.value.last_run_id))
}

// 启动前二次确认：明确本轮阶段数与用例总量；409（已有运行）由拦截器提示
const handleStartRun = async () => {
  try {
    await ElMessageBox.confirm(
      `计划「${plan.value.name}」将按顺序执行 ${stages.value.length} 个阶段、共 ${totalCaseCount.value} 条用例，`
      + '执行期间不可重复启动。确定启动？',
      '启动计划',
      { confirmButtonText: '确定启动', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  let started = null
  try {
    const res = await startPlan(planId.value)
    started = res.data?.plan_run || null
  } catch {
    return  // 拦截器统一提示
  }
  if (!started?.id) {
    // 兼容回包缺 plan_run 的情况：留在详情页并刷新最近运行状态
    await fetchDetail()
    return
  }
  // 首阶段就可能直接失败（阶段集被删/环境缺失），此时进度页会展示 error，不报「已启动」
  if (started.status !== 'failed') ElMessage.success(`已启动第 ${started.run_no ?? 1} 轮`)
  router.push(runDetailPath(started.id))
}

// ============ 编辑信息（仅 draft） ============
const formRef = ref(null)
const formDialogVisible = ref(false)
const formSaving = ref(false)
const formError = ref('')
const form = reactive({ name: '', goal: '' })
const rules = { name: [{ required: true, message: '请输入计划名称', trigger: 'blur' }] }

const openEditDialog = () => {
  formError.value = ''
  Object.assign(form, { name: plan.value.name || '', goal: plan.value.goal || '' })
  formDialogVisible.value = true
  formRef.value?.clearValidate()
}

const handleSave = async () => {
  formError.value = ''
  // 名称必填：先做显式兜底（jsdom 下 EP validate 恒 resolve，见既有口径），同时保留表单规则红字
  if (!form.name.trim()) {
    formError.value = '请输入计划名称'
    return
  }
  if (formRef.value) {
    const valid = await formRef.value.validate().then(() => true).catch(() => false)
    if (!valid) return
  }
  formSaving.value = true
  try {
    await updatePlan(planId.value, { name: form.name.trim(), goal: form.goal.trim() })
    ElMessage.success('保存成功')
    formDialogVisible.value = false
    await fetchDetail()
  } catch (e) {
    formError.value = e?.response?.data?.message || e?.message || '保存失败'
  } finally {
    formSaving.value = false
  }
}

// ============ 运行历史（只读） ============
const activeTab = ref(route.query.tab === 'runs' ? 'runs' : 'stages')
const runs = ref([])
const runTotal = ref(0)
const runsLoading = ref(false)

const fetchRuns = async () => {
  runsLoading.value = true
  try {
    const res = await getPlanRuns(planId.value, { page: 1, page_size: 20 })
    if (life.isDisposed()) return
    runs.value = res.data.results || []
    runTotal.value = res.data.total ?? runs.value.length
  } finally {
    if (!life.isDisposed()) runsLoading.value = false
  }
}

const handleTabChange = (name) => {
  if (name === 'runs') fetchRuns()
}

onMounted(async () => {
  const { signal } = life.newController()
  await fetchDetail({ signal })
  if (activeTab.value === 'runs') fetchRuns()
})

// 复制为新草稿/切换计划是同一路由换 planId：组件被复用不会重新挂载，需显式重拉
watch(planId, async () => {
  const { signal } = life.newController()
  activeTab.value = 'stages'
  runs.value = []
  runTotal.value = 0
  await fetchDetail({ signal })
  if (activeTab.value === 'runs') fetchRuns()
})

onBeforeUnmount(destroySortable)
</script>

<style scoped>
.plan-detail {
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
  min-width: 0;
}

.header-title {
  display: flex;
  align-items: center;
  gap: 10px;
}

.plan-name {
  font-size: 20px;
  font-weight: 600;
}

.header-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 18px;
  margin-top: 10px;
  font-size: 13px;
  color: var(--muted, #606266);
}

.header-goal {
  max-width: 640px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.header-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
  flex-shrink: 0;
}

/* 抵消 EP 按钮默认间距，由 gap 统一控制 */
.header-actions .el-button {
  margin-left: 0;
}

.content-card {
  min-height: 400px;
}

.pane-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 16px;
}

.pane-hint {
  font-size: 13px;
  color: var(--muted, #909399);
}

.readonly-alert {
  margin-bottom: 16px;
}

/* 横排阶段卡片轨道：玻璃面 + 横向滚动，窄屏不换行 */
.stage-track {
  display: flex;
  align-items: stretch;
  gap: 16px;
  padding: 4px 2px 12px;
  overflow-x: auto;
}

.stage-card {
  flex: 0 0 240px;
  padding: 16px;
  border-radius: 14px;
  background: linear-gradient(152deg, var(--glass-bg, rgba(255, 255, 255, 0.5)) 0%, var(--glass-bg-2, rgba(255, 255, 255, 0.3)) 100%);
  border: 1px solid var(--glass-border, rgba(255, 255, 255, 0.78));
  backdrop-filter: blur(var(--glass-blur, 22px)) saturate(175%);
  -webkit-backdrop-filter: blur(var(--glass-blur, 22px)) saturate(175%);
  box-shadow: var(--glass-shadow, 0 12px 30px -18px rgba(23, 74, 178, 0.3));
}

.stage-card-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.stage-no {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  flex: none;
  border-radius: 50%;
  font-size: 12px;
  font-weight: 600;
  color: var(--ui-on-primary);
  background: var(--accent, #0071e3);
}

.stage-name {
  flex: 1;
  min-width: 0;
  font-size: 14px;
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage-drag {
  cursor: grab;
  color: var(--muted, #909399);
}

.stage-drag:active {
  cursor: grabbing;
}

.stage-suite {
  margin-top: 10px;
  font-size: 13px;
  color: var(--fg-2, #606266);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stage-suite--missing {
  color: var(--danger, #f56c6c);
  font-weight: 600;
}

.stage-meta {
  margin-top: 4px;
  font-size: 12px;
  color: var(--muted, #909399);
}

.stage-gate {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
}

.gate-select {
  width: 128px;
}

.stage-empty {
  flex: 1;
  min-width: 320px;
}

/* 已归档计划：状态 tag 压暗，与草稿灰区分 */
.plan-status--archived {
  color: var(--meta, #64748b);
  background: rgba(100, 116, 139, 0.12);
  border-color: rgba(100, 116, 139, 0.28);
}

.form-error {
  margin-bottom: 12px;
}

/* ══ 深色覆盖（html.dark，方案 B：仅追加覆盖段，浅色零改动；颜色一律走 glass token） ══ */
html.dark .header-meta,
html.dark .pane-hint,
html.dark .stage-meta {
  color: var(--muted);
}

html.dark .stage-suite {
  color: var(--fg-2);
}
</style>
