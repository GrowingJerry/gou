<template>
  <!-- US-ELEM-02 #94：元素变更留痕抽屉（改库/合并/删除/清理；已删元素靠名称快照可查） -->
  <el-drawer
    :model-value="visible"
    title="变更留痕"
    size="880px"
    @update:model-value="handleVisibleChange"
  >
    <div class="changelog-drawer">
      <div class="toolbar">
        <el-select
          v-model="actionFilter"
          class="action-filter"
          placeholder="全部动作"
          @change="handleFilterChange"
        >
          <el-option label="全部动作" value="" />
          <el-option label="改库" value="update" />
          <el-option label="合并" value="merge" />
          <el-option label="删除" value="delete" />
          <el-option label="孤儿清理" value="cleanup" />
        </el-select>
        <el-tag
          v-if="activeElementId"
          class="element-chip"
          closable
          type="info"
          @close="clearElementFilter"
        >
          仅看元素：{{ activeElementName || `#${activeElementId}` }}
        </el-tag>
        <span class="toolbar-hint">项目级审计；已删除元素显示名称快照</span>
      </div>

      <el-alert
        v-if="error"
        class="error-alert"
        type="error"
        show-icon
        :closable="false"
        :title="error"
      >
        <template #default>
          <el-button link type="primary" @click="fetchLogs">重试</el-button>
        </template>
      </el-alert>

      <el-table v-loading="loading" :data="rows" stripe style="width: 100%">
        <el-table-column label="时间" width="165">
          <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column label="动作" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="actionTagType(row.action)">
              {{ row.action_display || actionText(row.action) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="元素" min-width="160">
          <template #default="{ row }">
            <span class="element-name">{{ row.element_name || '—' }}</span>
            <el-tag v-if="!row.element_id" size="small" type="info" class="deleted-tag">已删</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="操作人" width="110">
          <template #default="{ row }">{{ row.operator_name || '—' }}</template>
        </el-table-column>
        <el-table-column label="来源" width="110">
          <template #default="{ row }">{{ sourceText(row.source) }}</template>
        </el-table-column>
        <el-table-column label="定位变更" min-width="220">
          <template #default="{ row }">
            <el-tooltip :content="locatorText(row)" placement="top">
              <span class="locator-text">{{ locatorText(row) }}</span>
            </el-tooltip>
          </template>
        </el-table-column>
        <el-table-column label="明细" width="90">
          <template #default="{ row }">
            <el-popover v-if="hasDetail(row.detail)" placement="left" width="360" trigger="click">
              <template #reference>
                <el-button link type="primary">查看</el-button>
              </template>
              <pre class="detail-json">{{ prettyDetail(row.detail) }}</pre>
            </el-popover>
            <span v-else class="muted">—</span>
          </template>
        </el-table-column>
        <el-table-column label="关联" width="80">
          <template #default="{ row }">{{ row.run_id ? `#${row.run_id}` : '—' }}</template>
        </el-table-column>
        <template #empty>
          <el-empty v-if="!loading" description="暂无变更记录" :image-size="80" />
        </template>
      </el-table>

      <div class="pagination">
        <el-pagination
          v-model:current-page="page"
          v-model:page-size="pageSize"
          :page-sizes="[10, 20, 50]"
          :total="total"
          layout="total, sizes, prev, pager, next"
          @size-change="handleSizeChange"
          @current-change="fetchLogs"
        />
      </div>
    </div>
  </el-drawer>
</template>

<script setup>
import { ref, watch } from 'vue'
import dayjs from 'dayjs'

import { getElementChangeLogs } from '@/api/uiAuto'

const props = defineProps({
  visible: { type: Boolean, default: false },
  projectId: { type: Number, default: null },
  elementId: { type: Number, default: null },
  elementName: { type: String, default: '' },
})
const emit = defineEmits(['update:visible'])

const ACTION_TEXT = { update: '改库', merge: '合并', delete: '删除', cleanup: '孤儿清理' }
const SOURCE_TEXT = {
  auto: '自动改库',
  repick: '重新拾取',
  report_manual: '报告页改库',
  manual: '人工操作',
}

const rows = ref([])
const total = ref(0)
const page = ref(1)
const pageSize = ref(10)
const actionFilter = ref('')
const activeElementId = ref(null)
const activeElementName = ref('')
const loading = ref(false)
const error = ref('')

const actionText = (action) => ACTION_TEXT[action] || action || '—'
const sourceText = (source) => SOURCE_TEXT[source] || source || '—'

const actionTagType = (action) => {
  if (action === 'merge') return 'warning'
  if (action === 'delete') return 'danger'
  if (action === 'cleanup') return 'info'
  return 'primary'
}

const locatorText = (row) => {
  const oldText = row.old_method || row.old_value ? `${row.old_method || ''}=${row.old_value || ''}` : ''
  const newText = row.new_method || row.new_value ? `${row.new_method || ''}=${row.new_value || ''}` : ''
  if (oldText && newText) return `${oldText} → ${newText}`
  return newText || oldText || '—'
}

const hasDetail = (detail) => Boolean(detail && Object.keys(detail).length)
const prettyDetail = (detail) => JSON.stringify(detail || {}, null, 2)

const formatTime = (value) => (value ? dayjs(value).format('YYYY-MM-DD HH:mm:ss') : '—')

const fetchLogs = async () => {
  if (!props.projectId) return
  loading.value = true
  error.value = ''
  try {
    const params = { page: page.value, page_size: pageSize.value }
    if (actionFilter.value) params.action = actionFilter.value
    if (activeElementId.value) params.element_id = activeElementId.value
    const res = await getElementChangeLogs(props.projectId, params)
    rows.value = res.data?.results || []
    total.value = res.data?.total || 0
  } catch (err) {
    rows.value = []
    total.value = 0
    if (err?.response?.status === 403) {
      error.value = '无权查看该项目的变更留痕'
    } else {
      error.value = err?.message || '变更留痕加载失败'
    }
  } finally {
    loading.value = false
  }
}

const handleFilterChange = () => {
  page.value = 1
  fetchLogs()
}

const clearElementFilter = () => {
  activeElementId.value = null
  activeElementName.value = ''
  page.value = 1
  fetchLogs()
}

const handleSizeChange = () => {
  page.value = 1
  fetchLogs()
}

const handleVisibleChange = (visible) => {
  emit('update:visible', visible)
}

watch(
  () => props.visible,
  (visible) => {
    if (!visible) return
    activeElementId.value = props.elementId || null
    activeElementName.value = props.elementName || ''
    actionFilter.value = ''
    page.value = 1
    fetchLogs()
  },
)
</script>

<style scoped>
.changelog-drawer {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.action-filter {
  width: 160px;
}

.toolbar-hint {
  font-size: 12px;
  color: var(--ui-muted);
}

.element-chip {
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
}

.element-name {
  margin-right: 6px;
}

.deleted-tag {
  transform: translateY(-1px);
}

.locator-text {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: middle;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}

.detail-json {
  margin: 0;
  max-height: 320px;
  overflow: auto;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
}

.muted {
  color: var(--ui-muted);
}

.pagination {
  display: flex;
  justify-content: flex-end;
}

.error-alert {
  margin-bottom: 4px;
}

html.dark .toolbar-hint {
  color: var(--fg-3);
}

html.dark .locator-text {
  color: var(--fg-2);
}
</style>
