<template>
  <div class="project-files">
    <el-card class="toolbar-card">
      <el-row :gutter="20" justify="space-between" align="middle">
        <el-col :span="16">
          <div class="toolbar-meta">
            <span class="toolbar-hint">
              项目文件随项目保存，可放脚本、测试数据等；录制/执行产生的文件在会话页「文件产物」查看
            </span>
            <span class="quota-summary">{{ quotaSummary }}</span>
          </div>
        </el-col>
        <el-col :span="8" style="text-align: right">
          <el-button :loading="loading" @click="fetchFiles">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
          <el-button type="primary" :loading="uploading" @click="triggerUpload">
            <el-icon><Upload /></el-icon>
            上传文件
          </el-button>
          <input ref="fileInput" type="file" class="file-input" @change="handleFileChange" />
        </el-col>
      </el-row>
      <!-- 413：单文件超限/配额不足的持久文案（toast 由全局拦截器给出，此处保留配额上下文） -->
      <el-alert
        v-if="uploadError"
        class="upload-error"
        type="error"
        show-icon
        :title="uploadError"
        @close="uploadError = ''"
      />
    </el-card>

    <el-card class="list-card">
      <el-table v-loading="loading" :data="fileList" stripe style="width: 100%">
        <el-table-column prop="name" label="文件名" min-width="260" show-overflow-tooltip />
        <el-table-column label="大小" width="120">
          <template #default="{ row }">{{ formatSize(row.size) }}</template>
        </el-table-column>
        <el-table-column label="修改时间" width="180">
          <template #default="{ row }">{{ formatTime(row.mtime) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="100" fixed="right">
          <template #default="{ row }">
            <el-button type="danger" link @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <!-- 空态引导：loading 期间不闪空态 -->
          <template v-if="!loading">
            <el-empty description="项目还没有文件；可上传脚本、测试数据等随项目一并归档的文件">
              <el-button type="primary" @click="triggerUpload">
                <el-icon><Upload /></el-icon>
                上传文件
              </el-button>
            </el-empty>
          </template>
        </template>
      </el-table>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Upload } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

import { deleteProjectFile, getProjectFiles, uploadProjectFile } from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'

const route = useRoute()
const projectId = computed(() => parseInt(route.params.projectId))

const life = usePageLifecycle()

const fileList = ref([])
const usage = ref(null)
const quota = ref(null)
const loading = ref(false)
const uploading = ref(false)
const uploadError = ref('')
const fileInput = ref(null)

const formatSize = (bytes) => {
  if (bytes === null || bytes === undefined || bytes === '') return '-'
  const size = Number(bytes)
  if (!Number.isFinite(size) || size < 0) return '-'
  if (size < 1024) return `${size} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let value = size / 1024
  let index = 0
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024
    index += 1
  }
  return `${value >= 10 ? Math.round(value) : value.toFixed(1)} ${units[index]}`
}

const formatTime = (time) => (time ? dayjs(time).format('YYYY-MM-DD HH:mm:ss') : '-')

// usage/quota 为后端字节数（int）；缺失按未知处理，不编造 0
const usageBytes = computed(() => (typeof usage.value === 'number' ? usage.value : null))
const quotaBytes = computed(() => (typeof quota.value === 'number' ? quota.value : null))

const quotaSummary = computed(() => {
  const usageText = formatSize(usageBytes.value)
  const quotaText = formatSize(quotaBytes.value)
  return quotaText === '-' ? `已用 ${usageText}` : `配额：已用 ${usageText} / ${quotaText}`
})

const fetchFiles = async () => {
  const gen = life.begin()
  loading.value = true
  try {
    const res = await getProjectFiles(projectId.value)
    if (life.isStale(gen)) return
    fileList.value = res.data?.files || []
    usage.value = res.data?.usage ?? null
    quota.value = res.data?.quota ?? null
  } catch (error) {
    if (life.isStale(gen)) return
    if (!error?.__handled) ElMessage.error('获取项目文件失败')
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

const triggerUpload = () => fileInput.value?.click()

const handleFileChange = async (event) => {
  const file = event.target.files?.[0]
  event.target.value = ''  // 清空后同一文件可再次选择
  if (!file) return
  uploading.value = true
  uploadError.value = ''
  try {
    await uploadProjectFile(projectId.value, file)
    if (life.isDisposed()) return
    ElMessage.success(`已上传「${file.name}」`)
    await fetchFiles()
  } catch (error) {
    if (life.isDisposed()) return
    if (error?.response?.status === 413) {
      const detail = error.response.data?.message || '文件超出单文件上限或项目配额'
      uploadError.value = `${detail}：文件「${file.name}」上传失败（已用 ${formatSize(usageBytes.value)} / 配额 ${formatSize(quotaBytes.value)}），请删除历史文件或压缩后重试`
    } else if (!error?.__handled) {
      uploadError.value = error?.message || '上传失败，请稍后重试'
    }
  } finally {
    if (!life.isDisposed()) uploading.value = false
  }
}

const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm(`确定删除项目文件「${row.name}」吗？删除后不可恢复。`, '警告',
      { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' })
  } catch {
    return
  }
  try {
    await deleteProjectFile(projectId.value, row.name)
    if (life.isDisposed()) return
    ElMessage.success('已删除')
    fetchFiles()
  } catch (error) {
    if (life.isDisposed()) return
    if (!error?.__handled) ElMessage.error(error?.message || '删除失败')
  }
}

onMounted(fetchFiles)
</script>

<style scoped>
.project-files { display: flex; flex-direction: column; gap: 12px; }
.toolbar-card { padding: 12px 16px; }
.toolbar-meta { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
.toolbar-hint { font-size: 13px; color: var(--ui-muted); }
.quota-summary { font-size: 13px; color: var(--ui-text); white-space: nowrap; }
.file-input { display: none; }
.upload-error { margin-top: 12px; }

/* ══ 深色覆盖（html.dark，方案 B：仅追加覆盖段，浅色零改动） ══ */
html.dark .toolbar-hint { color: var(--muted); }
html.dark .quota-summary { color: var(--fg-2); }
</style>
