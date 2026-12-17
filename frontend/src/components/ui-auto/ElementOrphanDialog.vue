<template>
  <!-- US-ELEM-02：孤儿元素清理——自动建库、无引用、7 天未更新；预览后确认删除 -->
  <el-dialog
    :model-value="visible"
    title="孤儿元素清理"
    width="720px"
    :close-on-click-modal="false"
    @update:model-value="handleVisibleChange"
  >
    <div class="orphan-dialog">
      <el-alert
        class="orphan-hint"
        type="info"
        :closable="false"
        show-icon
        title="孤儿元素：录制/扫描自动建库、无步骤与自愈候选引用且 7 天未更新的元素；手动创建的元素不参与清理"
      />
      <el-table v-loading="loading" :data="orphans" stripe style="width: 100%">
        <el-table-column prop="name" label="元素名称" min-width="160" show-overflow-tooltip />
        <el-table-column prop="page" label="页面" min-width="120" />
        <el-table-column label="来源" width="90" align="center">
          <template #default="{ row }">
            <span class="orphan-source">{{ sourceText(row.source) }}</span>
          </template>
        </el-table-column>
        <el-table-column label="最后更新" width="170">
          <template #default="{ row }">{{ formatTime(row.updated_at) }}</template>
        </el-table-column>
        <template #empty>
          <el-empty v-if="loaded && !loading" description="没有符合条件的孤儿元素" />
        </template>
      </el-table>
      <p class="orphan-summary">共 {{ total }} 个候选，清理后不可恢复</p>
    </div>

    <template #footer>
      <el-button @click="handleVisibleChange(false)">取消</el-button>
      <el-button
        type="danger"
        :loading="submitting"
        :disabled="loading || submitting || total === 0"
        @click="handleConfirm"
      >
        清理 {{ total }} 个元素
      </el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { ref, watch } from 'vue'
import dayjs from 'dayjs'
import { ElMessage, ElMessageBox } from 'element-plus'

import { cleanupOrphans, getOrphanPreview } from '@/api/uiAuto'

const props = defineProps({
  visible: { type: Boolean, default: false },
  projectId: { type: [Number, String], default: null },
})

const emit = defineEmits(['update:visible', 'cleaned'])

const orphans = ref([])
const total = ref(0)
const loading = ref(false)
const loaded = ref(false)
const submitting = ref(false)

// 与 ElementListView 来源列同口径（服务端未给 source_display 时按枚举兜底）
const sourceText = (source) => ({ record: '录制', scan: '扫描', manual: '手动' }[source] || '手动')
const formatTime = (t) => (t ? dayjs(t).format('YYYY-MM-DD HH:mm') : '-')

const loadPreview = async () => {
  if (props.projectId === null || props.projectId === undefined) return
  loading.value = true
  try {
    const res = await getOrphanPreview(props.projectId)
    const data = res.data || {}
    orphans.value = Array.isArray(data.results) ? data.results : []
    total.value = data.total ?? orphans.value.length
  } catch {
    // 错误提示由拦截器统一弹出
    orphans.value = []
    total.value = 0
  } finally {
    loading.value = false
    loaded.value = true
  }
}

const handleConfirm = async () => {
  if (submitting.value || total.value === 0) return
  try {
    await ElMessageBox.confirm(
      `确定清理 ${total.value} 个孤儿元素吗？清理后不可恢复。`,
      '清理孤儿元素',
      { confirmButtonText: '确定清理', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  submitting.value = true
  try {
    const res = await cleanupOrphans(props.projectId)
    const data = res.data || {}
    const deleted = data.deleted ?? 0
    const skipped = data.skipped ?? 0
    if (deleted > 0) {
      ElMessage.success(`已清理 ${deleted} 个孤儿元素${skipped > 0 ? `，跳过 ${skipped} 个` : ''}`)
    } else {
      ElMessage.info('没有符合条件的孤儿元素')
    }
    emit('cleaned', data)
    emit('update:visible', false)
  } catch {
    // 错误提示由拦截器统一弹出，保留弹窗供重试
  } finally {
    submitting.value = false
  }
}

const handleVisibleChange = (visible) => {
  emit('update:visible', visible)
}

watch(
  () => props.visible,
  (visible) => {
    if (!visible) return
    orphans.value = []
    total.value = 0
    loaded.value = false
    submitting.value = false
    loadPreview()
  },
  { immediate: true },
)
</script>

<style scoped>
.orphan-dialog {
  min-height: 200px;
}

.orphan-hint {
  margin-bottom: 12px;
}

.orphan-source {
  font-size: 12px;
  color: var(--fg-2);
}

.orphan-summary {
  margin: 12px 0 0;
  font-size: 12px;
  color: var(--muted);
}
</style>
