<template>
  <div class="suite-list">
      <el-card class="toolbar-card">
        <div class="toolbar-row">
          <el-input
            v-model="searchKeyword"
            class="search-input"
            placeholder="筛选当前页的测试集名称"
            clearable
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
          <div class="toolbar-actions">
            <el-button type="primary" @click="openCreateDialog">
              <el-icon><Plus /></el-icon>
              新建测试集
            </el-button>
          </div>
        </div>
      </el-card>

      <el-card class="list-card">
        <el-table v-loading="loading" :data="filteredSuites" stripe style="width: 100%">
          <el-table-column prop="name" label="名称" min-width="160" show-overflow-tooltip />
          <el-table-column label="目的标签" width="110" align="center">
            <template #default="{ row }">
              <el-tag :type="purposeTagType(row.purpose_tag)" size="small">
                {{ row.purpose_tag_display }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="case_count" label="用例数" width="90" align="center" />
          <el-table-column label="最近运行状态" width="130" align="center">
            <template #default="{ row }">
              <el-tag v-if="row.last_run_status" :type="runTagType(row.last_run_status)" size="small">
                {{ runStatusLabel(row) }}
              </el-tag>
              <span v-else class="badge-na">未运行</span>
            </template>
          </el-table-column>
          <el-table-column label="最近运行时间" width="180">
            <template #default="{ row }">{{ formatTime(row.last_run_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="240" fixed="right">
            <template #default="{ row }">
              <el-button type="primary" link @click="goDetail(row)">查看</el-button>
              <!-- 空集不可运行：disabled 按钮需外包 span 才能触发 tooltip -->
              <el-tooltip :disabled="row.case_count > 0" content="请先添加用例" placement="top">
                <span>
                  <el-button type="warning" link :disabled="row.case_count === 0" @click="handleRun(row)">
                    运行
                  </el-button>
                </span>
              </el-tooltip>
              <el-button type="primary" link @click="openEditDialog(row)">编辑</el-button>
              <el-button type="danger" link @click="handleDelete(row)">删除</el-button>
            </template>
          </el-table-column>
          <template #empty>
            <!-- 空态引导：loading 期间不闪空态；搜索无结果 → 普通提示 -->
            <template v-if="!loading">
              <el-empty
                v-if="!searchKeyword"
                description="测试集把相关用例打包成一组，一键并发运行并汇总通过率"
              >
                <el-button type="primary" @click="openCreateDialog">
                  <el-icon><Plus /></el-icon>
                  新建测试集
                </el-button>
              </el-empty>
              <el-empty v-else description="未找到匹配的测试集" />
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
            @size-change="handleSizeChange"
            @current-change="fetchSuites"
          />
        </div>
      </el-card>

      <!-- 新建/编辑弹窗 -->
      <el-dialog
        v-model="formDialogVisible"
        :title="editSuite ? '编辑测试集' : '新建测试集'"
        width="520px"
        :close-on-click-modal="false"
      >
        <el-alert v-if="formError" :title="formError" type="error" :closable="false" show-icon class="form-error" />
        <el-form ref="formRef" :model="form" :rules="rules" label-width="90px">
          <el-form-item label="名称" prop="name">
            <el-input v-model="form.name" maxlength="100" placeholder="如：登录冒烟集" />
          </el-form-item>
          <el-form-item label="目的标签" prop="purpose_tag">
            <el-select v-model="form.purpose_tag" style="width: 100%">
              <el-option
                v-for="item in PURPOSE_OPTIONS"
                :key="item.value"
                :label="item.label"
                :value="item.value"
              />
            </el-select>
          </el-form-item>
          <el-form-item label="环境">
            <el-select v-model="form.environment" clearable placeholder="沿用运行时选择的环境" style="width: 100%">
              <el-option v-for="env in projectEnvs" :key="env" :label="env" :value="env" />
            </el-select>
            <span class="form-hint">留空则沿用运行时选择的环境</span>
          </el-form-item>
          <el-form-item label="登录态">
            <el-select v-model="form.auth_profile" clearable placeholder="不绑定（按用例/环境默认）" style="width: 100%">
              <el-option v-for="profile in authProfiles" :key="profile.id" :label="profile.name" :value="profile.id" />
            </el-select>
            <span class="form-hint">集级登录态低于用例级绑定、高于环境默认</span>
          </el-form-item>
        </el-form>
        <template #footer>
          <el-button @click="formDialogVisible = false">取消</el-button>
          <el-button type="primary" :loading="formSaving" @click="handleSave">确定</el-button>
        </template>
      </el-dialog>

      <!-- 集未设置环境时，运行前选环境（BR-3：空=沿用运行时选择） -->
      <el-dialog
        v-model="runDialogVisible"
        :title="`运行测试集：${runSuiteRow?.name || ''}`"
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
        <p class="run-summary">{{ runConfirmText(runSuiteRow) }}</p>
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
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Search } from '@element-plus/icons-vue'

import { getProjectMeta } from '@/api/project'
import {
  createSuite, deleteSuite, getAuthProfiles, getSuiteEstimate, getSuites, runSuite,
  updateSuite,
} from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { useShellStore } from '@/stores/shell'
import { isValidHost } from '@/utils/validators'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))
const shellStore = useShellStore()

const life = usePageLifecycle()

const PURPOSE_OPTIONS = [
  { value: 'smoke', label: '冒烟' },
  { value: 'regression', label: '回归' },
  { value: 'acceptance', label: '验收' },
  { value: 'custom', label: '自定义' },
]
const PURPOSE_TAG_TYPE = { smoke: 'success', regression: 'primary', acceptance: 'warning', custom: 'info' }
const RUN_STATUS_LABEL = {
  queued: '排队中', running: '执行中', success: '全部通过', failed: '全部失败', partial: '部分通过',
}
const RUN_STATUS_TAG_TYPE = {
  queued: 'info', running: 'warning', success: 'success', failed: 'danger', partial: 'warning',
}

const purposeTagType = (tag) => PURPOSE_TAG_TYPE[tag] || 'info'
const runStatusLabel = (row) => {
  if (!row) return '-'
  const status = row.last_run_status
  if (!status) return '未运行'
  // 全 blocked 与「全部失败」区分（P3-5）
  if (status === 'failed' && row.last_run_blocked > 0
      && !row.last_run_fail && !row.last_run_pass) {
    return '全部阻断'
  }
  return RUN_STATUS_LABEL[status] || status
}
const runTagType = (status) => RUN_STATUS_TAG_TYPE[status] || 'info'
const formatTime = (t) => (t ? new Date(t).toLocaleString('zh-CN', { hour12: false }) : '-')

// ============ 列表 ============
const suites = ref([])
const loading = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
// 后端列表暂无 keyword 过滤参数：按当前页本地过滤（不调用不存在的参数）
const searchKeyword = ref('')

const filteredSuites = computed(() => {
  const keyword = searchKeyword.value.trim().toLowerCase()
  if (!keyword) return suites.value
  return suites.value.filter((row) => (row.name || '').toLowerCase().includes(keyword))
})

const fetchSuites = async () => {
  const gen = life.begin()
  const { signal } = life.newController()
  loading.value = true
  try {
    const res = await getSuites(
      projectId.value, { page: page.value, page_size: pageSize.value }, { signal },
    )
    if (life.isStale(gen)) return
    suites.value = res.data.results || []
    total.value = res.data.total || 0
  } catch (e) {
    // 路由离开主动取消（ERR_CANCELED）不当作页面异常
    if (!life.isStale(gen)) throw e
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

const handleSizeChange = () => {
  page.value = 1
  fetchSuites()
}

const goDetail = (row) => {
  router.push(`/ui-auto/projects/${projectId.value}/suites/${row.id}`)
}

// ============ 新建/编辑 ============
const formRef = ref(null)
const formDialogVisible = ref(false)
const editSuite = ref(null)
const formSaving = ref(false)
const formError = ref('')
const form = reactive({ name: '', purpose_tag: 'custom', environment: '', auth_profile: null })
const rules = { name: [{ required: true, message: '请输入测试集名称', trigger: 'blur' }] }

const openCreateDialog = () => {
  editSuite.value = null
  formError.value = ''
  Object.assign(form, { name: '', purpose_tag: 'custom', environment: '', auth_profile: null })
  formDialogVisible.value = true
  formRef.value?.clearValidate()
}

const openEditDialog = (row) => {
  editSuite.value = row
  formError.value = ''
  Object.assign(form, {
    name: row.name,
    purpose_tag: row.purpose_tag,
    environment: row.environment || '',
    auth_profile: row.auth_profile || null,
  })
  formDialogVisible.value = true
  formRef.value?.clearValidate()
}

const handleSave = async () => {
  formError.value = ''
  // 名称必填：先做显式兜底（jsdom 下 EP validate 恒 resolve，见既有口径），同时保留表单规则红字
  if (!form.name.trim()) {
    formError.value = '请输入测试集名称'
    return
  }
  if (formRef.value) {
    const valid = await formRef.value.validate().then(() => true).catch(() => false)
    if (!valid) return
  }
  formSaving.value = true
  try {
    const payload = {
      name: form.name.trim(),
      purpose_tag: form.purpose_tag,
      environment: form.environment || '',
      auth_profile: form.auth_profile || null,
    }
    if (editSuite.value) {
      await updateSuite(editSuite.value.id, payload)
      ElMessage.success('保存成功')
    } else {
      await createSuite(projectId.value, payload)
      ElMessage.success('创建成功')
    }
    formDialogVisible.value = false
    fetchSuites()
  } catch (e) {
    // 同项目重名 400：后端 message 落在弹窗内（拦截器另有全局 toast）
    formError.value = e?.response?.data?.message || e?.message || '保存失败'
  } finally {
    formSaving.value = false
  }
}

// ============ 删除 ============
const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确定删除测试集「${row.name}」吗？其运行历史会一并删除，历史报告保留。`,
      '删除测试集',
      { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteSuite(row.id)
  } catch (e) {
    // 409：仍被测试计划引用（后端回传 blocking_plans + archive_url），弹计划清单阻断
    if (e?.response?.status === 409) {
      showDeleteBlocked(e.response.data?.data)
      return
    }
    return  // 其余错误由拦截器统一提示
  }
  ElMessage.success('已删除')
  if (suites.value.length === 1 && page.value > 1) page.value -= 1
  fetchSuites()
}

// 409 阻断弹窗：列出引用该集的计划；确认后跳归档入口（后端给前端路由或绝对地址）
const showDeleteBlocked = async (payload = {}) => {
  const plans = Array.isArray(payload?.blocking_plans) ? payload.blocking_plans : []
  const archiveUrl = payload?.archive_url || ''
  const names = plans.map((p) => p?.plan_name || `计划 #${p?.plan_id ?? '-'}`).join('、')
  const message = names
    ? `以下测试计划仍在使用该测试集：${names}。请先归档计划后再删除。`
    : '该测试集仍被测试计划使用，请先归档计划后再删除。'
  try {
    await ElMessageBox.alert(message, '无法删除测试集', {
      confirmButtonText: archiveUrl ? '去归档' : '知道了',
      showCancelButton: Boolean(archiveUrl),
      cancelButtonText: '关闭',
      type: 'warning',
    })
  } catch {
    return  // 关闭弹窗：不跳转
  }
  if (!archiveUrl) return
  if (/^https?:\/\//i.test(archiveUrl)) window.open(archiveUrl, '_blank', 'noopener')
  else router.push(archiveUrl)
}

// ============ 运行 ============
const projectEnvs = ref([])
const authProfiles = ref([])
const runSuiteRow = ref(null)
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
const runConfirmText = (row) => (row
  ? `将运行「${row.name}」共 ${row.case_count} 条用例，将并发执行（受项目并发上限约束）。`
  : '')

const fetchEstimate = async (row) => {
  runEstimate.value = null
  try {
    const res = await getSuiteEstimate(row.id)
    runEstimate.value = res.data
  } catch {
    // 预估是辅助信息，失败不阻断运行
  }
}

const submitRun = async (row, host = '') => {
  runLoading.value = true
  try {
    const res = await runSuite(row.id, host)
    ElMessage.success(`第 ${res.data.run_no} 轮已提交，共 ${res.data.total} 条用例`)
    runDialogVisible.value = false
    router.push({ path: `/ui-auto/projects/${projectId.value}/suites/${row.id}`, query: { tab: 'runs' } })
  } catch {
    // 空集/环境非法 400、项目无权限等由拦截器统一提示
  } finally {
    runLoading.value = false
  }
}

const handleRun = async (row) => {
  if (!row.case_count) return
  await fetchEstimate(row)
  if (row.environment) {
    const text = estimateText.value
      ? `${runConfirmText(row)}\n${estimateText.value}` : runConfirmText(row)
    try {
      await ElMessageBox.confirm(text, `运行测试集：${row.name}`,
        { confirmButtonText: '确认运行', cancelButtonText: '取消', type: 'warning' })
    } catch {
      return
    }
    await submitRun(row)
    return
  }
  runSuiteRow.value = row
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
  await submitRun(runSuiteRow.value, runHost.value)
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
    // 无登录态时下拉为空
  }
}

onMounted(() => {
  fetchSuites()
  loadProjectContext()
})
</script>

<style scoped>
.suite-list {
  padding: 0;
}

.toolbar-card {
  margin-bottom: 20px;
}

.toolbar-row {
  display: flex;
  align-items: center;
  gap: 16px;
}

.search-input {
  width: 320px;
  flex-shrink: 0;
}

.toolbar-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

/* 抵消 EP 按钮默认间距，由 gap 统一控制 */
.toolbar-actions .el-button {
  margin-left: 0;
}

.list-card {
  min-height: 400px;
}

.pagination-container {
  margin-top: 20px;
  display: flex;
  justify-content: flex-end;
}

.badge-na {
  color: var(--ui-muted);
  font-size: 12px;
}

.form-hint {
  margin-left: 10px;
  font-size: 12px;
  color: var(--ui-muted);
}

.form-error {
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
html.dark .badge-na,
html.dark .form-hint {
  color: var(--muted);
}

html.dark .run-summary {
  color: var(--fg-2);
}
</style>
