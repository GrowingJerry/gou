<template>
  <div class="plan-list">
      <el-card class="toolbar-card">
        <div class="toolbar-row">
          <el-input
            v-model="searchKeyword"
            class="search-input"
            placeholder="筛选当前页的计划名称"
            clearable
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
          <div class="toolbar-actions">
            <el-button type="primary" @click="openCreateDialog">
              <el-icon><Plus /></el-icon>
              新建计划
            </el-button>
          </div>
        </div>
      </el-card>

      <el-card class="list-card">
        <el-table v-loading="loading" :data="filteredPlans" stripe style="width: 100%">
          <el-table-column prop="name" label="名称" min-width="160" show-overflow-tooltip />
          <el-table-column label="目标" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">
              <span v-if="row.goal">{{ row.goal }}</span>
              <span v-else class="badge-na">—</span>
            </template>
          </el-table-column>
          <el-table-column label="状态" width="100" align="center">
            <template #default="{ row }">
              <el-tag
                :type="statusTagType(row.status)"
                size="small"
                :class="`plan-status plan-status--${row.status}`"
              >
                {{ row.status_display || statusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="stage_count" label="阶段数" width="90" align="center" />
          <el-table-column label="最近运行" min-width="220">
            <template #default="{ row }">
              <div v-if="row.last_run_status" class="run-cell">
                <el-tag :type="runTagType(row.last_run_status)" size="small">
                  {{ runStatusLabel(row.last_run_status) }}
                </el-tag>
                <span class="run-time">{{ formatTime(row.last_run_at) }}</span>
              </div>
              <span v-else class="badge-na">—</span>
            </template>
          </el-table-column>
          <el-table-column label="更新时间" width="180">
            <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="280" fixed="right">
            <template #default="{ row }">
              <el-button type="primary" link @click="goDetail(row)">进入</el-button>
              <el-button v-if="row.status === 'draft'" type="primary" link @click="openEditDialog(row)">
                编辑
              </el-button>
              <el-button type="primary" link @click="handleDuplicate(row)">复制</el-button>
              <!-- 归档只从 active 进入（后端：草稿不可归档，请先激活） -->
              <el-button v-if="row.status === 'active'" type="primary" link @click="handleArchive(row)">
                归档
              </el-button>
              <el-button type="danger" link @click="handleDelete(row)">删除</el-button>
            </template>
          </el-table-column>
          <template #empty>
            <!-- 空态引导：loading 期间不闪空态；搜索无结果 → 普通提示 -->
            <template v-if="!loading">
              <el-empty
                v-if="!searchKeyword"
                description="计划把多个测试集按顺序编排成一条执行流水线，按阶段门禁决定是否放行"
              >
                <el-button type="primary" @click="openCreateDialog">
                  <el-icon><Plus /></el-icon>
                  新建计划
                </el-button>
              </el-empty>
              <el-empty v-else description="未找到匹配的计划" />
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
            @current-change="fetchPlans"
          />
        </div>
      </el-card>

      <!-- 新建/编辑弹窗：仅 draft 计划可编辑，active/archived 走复制为新草稿 -->
      <el-dialog
        v-model="formDialogVisible"
        :title="editPlan ? '编辑计划' : '新建计划'"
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
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Search } from '@element-plus/icons-vue'

import {
  archivePlan, createPlan, deletePlan, duplicatePlan, getPlans, updatePlan,
} from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { getListPref, setListPref } from '@/utils/listPrefs'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))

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

const statusLabel = (status) => PLAN_STATUS_LABEL[status] || status
const statusTagType = (status) => PLAN_STATUS_TAG_TYPE[status] || 'info'
const runStatusLabel = (status) => RUN_STATUS_LABEL[status] || status
const runTagType = (status) => RUN_STATUS_TAG_TYPE[status] || 'info'
const formatTime = (t) => (t ? new Date(t).toLocaleString('zh-CN', { hour12: false }) : '—')

// ============ 列表 ============
// #64 列表偏好持久化：pageSize/搜索词跨会话恢复（按项目隔离搜索词）
const PREF_PAGE = 'plans'
const plans = ref([])
const loading = ref(false)
const total = ref(0)
const page = ref(1)
const pageSize = ref(getListPref(PREF_PAGE, 'pageSize', 10))
// 列表接口只收分页参数：名称按当前页本地过滤（不调用不存在的 keyword 参数）
const searchKeyword = ref(getListPref(PREF_PAGE, `keyword:${projectId.value}`, ''))

watch(searchKeyword, (value) => setListPref(PREF_PAGE, `keyword:${projectId.value}`, value))

const filteredPlans = computed(() => {
  const keyword = searchKeyword.value.trim().toLowerCase()
  if (!keyword) return plans.value
  return plans.value.filter((row) => (row.name || '').toLowerCase().includes(keyword))
})

const fetchPlans = async () => {
  const gen = life.begin()
  const { signal } = life.newController()
  loading.value = true
  try {
    const res = await getPlans(
      projectId.value, { page: page.value, page_size: pageSize.value }, { signal },
    )
    if (life.isStale(gen)) return
    plans.value = res.data.results || []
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
  setListPref(PREF_PAGE, 'pageSize', pageSize.value)
  fetchPlans()
}

const goDetail = (row) => {
  router.push(`/ui-auto/projects/${projectId.value}/plans/${row.id}`)
}

// ============ 新建/编辑 ============
const formRef = ref(null)
const formDialogVisible = ref(false)
const editPlan = ref(null)
const formSaving = ref(false)
const formError = ref('')
const form = reactive({ name: '', goal: '' })
const rules = { name: [{ required: true, message: '请输入计划名称', trigger: 'blur' }] }

const openCreateDialog = () => {
  editPlan.value = null
  formError.value = ''
  Object.assign(form, { name: '', goal: '' })
  formDialogVisible.value = true
  formRef.value?.clearValidate()
}

const openEditDialog = (row) => {
  editPlan.value = row
  formError.value = ''
  Object.assign(form, { name: row.name, goal: row.goal || '' })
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
    const payload = { name: form.name.trim(), goal: form.goal.trim() }
    if (editPlan.value) {
      await updatePlan(editPlan.value.id, payload)
      ElMessage.success('保存成功')
    } else {
      await createPlan(projectId.value, payload)
      ElMessage.success('创建成功')
    }
    formDialogVisible.value = false
    fetchPlans()
  } catch (e) {
    // 同项目重名 400：后端 message 落在弹窗内（拦截器另有全局 toast）
    formError.value = e?.response?.data?.message || e?.message || '保存失败'
  } finally {
    formSaving.value = false
  }
}

// ============ 归档 / 复制 / 删除 ============
const handleArchive = async (row) => {
  try {
    await ElMessageBox.confirm(
      `确定归档计划「${row.name}」吗？归档后只读，可复制为新草稿。`,
      '归档计划',
      { confirmButtonText: '确定归档', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await archivePlan(row.id)
  } catch {
    return  // 状态已变化等 400/409 由拦截器统一提示
  }
  ElMessage.success('已归档')
  fetchPlans()
}

const handleDuplicate = async (row) => {
  try {
    const res = await duplicatePlan(row.id)
    ElMessage.success(`已复制为新草稿「${res.data?.name || row.name}」`)
  } catch {
    return  // 拦截器统一提示
  }
  fetchPlans()
}

// active 计划不可删除：先归档（BR-5）；归档/草稿删除需二次确认
const handleDelete = async (row) => {
  if (row.status === 'active') {
    try {
      await ElMessageBox.alert('进行中的计划不可删除，请先归档后再删除。', '无法删除计划', {
        confirmButtonText: '知道了', type: 'warning',
      })
    } catch {
      // 关闭弹窗：不做任何事
    }
    return
  }
  try {
    await ElMessageBox.confirm(
      `确定删除计划「${row.name}」吗？其阶段编排会一并删除，历史运行记录保留。`,
      '删除计划',
      { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deletePlan(row.id)
  } catch (e) {
    // 后端 409 兜底提示（前端已拦 active，防状态并发变更）
    if (e?.response?.status === 409) {
      try {
        await ElMessageBox.alert('进行中的计划不可删除，请先归档后再删除。', '无法删除计划', {
          confirmButtonText: '知道了', type: 'warning',
        })
      } catch {
        // 关闭弹窗
      }
      return
    }
    return  // 其余错误由拦截器统一提示
  }
  ElMessage.success('已删除')
  if (plans.value.length === 1 && page.value > 1) page.value -= 1
  fetchPlans()
}

onMounted(fetchPlans)
</script>

<style scoped>
.plan-list {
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

.run-cell {
  display: flex;
  align-items: center;
  gap: 8px;
}

.run-time {
  font-size: 12px;
  color: var(--muted, #909399);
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
html.dark .badge-na,
html.dark .run-time {
  color: var(--muted);
}
</style>
