<template>
  <div class="record-session-list">
    <el-card class="toolbar-card">
      <el-row :gutter="20" justify="space-between" align="middle">
        <el-col :span="12">
          <el-input
            v-model="searchKeyword"
            placeholder="搜索会话名称"
            clearable
            @input="handleSearch"
          >
            <template #prefix>
              <el-icon><Search /></el-icon>
            </template>
          </el-input>
        </el-col>
        <el-col :span="12" style="text-align: right">
          <el-button :loading="loading" @click="fetchSessions">
            <el-icon><Refresh /></el-icon>
            刷新
          </el-button>
        </el-col>
      </el-row>
    </el-card>

    <el-card class="list-card">
      <el-table v-loading="loading" :data="sessionList" stripe style="width: 100%">
        <el-table-column prop="id" label="ID" width="70" />
        <el-table-column prop="name" label="会话名称" min-width="150" />
        <el-table-column prop="host" label="目标环境" min-width="200" show-overflow-tooltip />
        <el-table-column label="模式" width="90" align="center">
          <template #default="{ row }">
            <el-tag :type="row.mode === 'ai' ? 'warning' : 'info'" size="small">
              {{ row.mode === 'ai' ? 'AI' : '人工' }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110" align="center">
          <template #default="{ row }">
            <el-tag :type="statusTagType(row.status)" size="small">
              {{ statusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="step_count" label="步骤数" width="90" align="center" />
        <el-table-column label="创建时间" width="170">
          <template #default="{ row }">
            {{ formatDate(row.created_at) }}
          </template>
        </el-table-column>
        <el-table-column label="操作" width="150" fixed="right">
          <template #default="{ row }">
            <el-button type="primary" link @click="enterSession(row)">进入</el-button>
            <el-button type="danger" link @click="handleDelete(row)">删除</el-button>
          </template>
        </el-table-column>
        <template #empty>
          <!-- 空态引导：loading 期间不闪空态；非搜索 → 新建引导（入口在用例管理页），搜索无结果 → 普通提示 -->
          <template v-if="!loading">
            <el-empty v-if="!searchKeyword" description="录制会话承载人工/AI 录制的操作步骤，可回看并生成用例脚本">
              <el-button type="primary" @click="goCreateSession">
                <el-icon><VideoCamera /></el-icon>
                新建录制会话
              </el-button>
            </el-empty>
            <el-empty v-else description="未找到匹配的录制会话" />
          </template>
        </template>
      </el-table>

      <div class="pagination-container">
        <el-pagination
          v-model:current-page="pagination.page"
          v-model:page-size="pagination.pageSize"
          :page-sizes="[10, 20, 50]"
          :total="pagination.total"
          layout="total, sizes, prev, pager, next"
          @size-change="handleSizeChange"
          @current-change="fetchSessions"
        />
      </div>
    </el-card>
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Refresh, Search, VideoCamera } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

import { deleteRecordSession, getRecordSessions } from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { getListPref, setListPref } from '@/utils/listPrefs'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))

const life = usePageLifecycle()

const sessionList = ref([])
const loading = ref(false)
// #64 列表偏好持久化：pageSize/搜索词跨会话恢复（localStorage 按页键隔离）
const PREF_PAGE = 'record-sessions'
const searchKeyword = ref(getListPref(PREF_PAGE, `keyword:${projectId.value}`, ''))  // #64 P3：按项目隔离
const pagination = reactive({ page: 1, pageSize: getListPref(PREF_PAGE, 'pageSize', 10), total: 0 })

const statusTagType = (s) => ({ recording: 'danger', stopped: 'info', generated: 'success' }[s] || 'info')
const statusText = (s) => ({ recording: '录制中', stopped: '已停止', generated: '已生成脚本' }[s] || s)
const formatDate = (date) => (date ? dayjs(date).format('YYYY-MM-DD HH:mm:ss') : '-')

let searchTimer = null
const handleSearch = () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    setListPref(PREF_PAGE, `keyword:${projectId.value}`, searchKeyword.value)  // #64 搜索词写回偏好（按项目隔离）
    pagination.page = 1
    fetchSessions()
  }, 300)
}
life.onDispose(() => clearTimeout(searchTimer))

// #64 pageSize 写回偏好后再拉取（v-model 已先行更新 pageSize，实参兜底一致）
const handleSizeChange = (size) => {
  pagination.pageSize = size
  setListPref(PREF_PAGE, 'pageSize', size)
  fetchSessions()
}

const fetchSessions = async () => {
  const gen = life.begin()
  loading.value = true
  try {
    const res = await getRecordSessions(projectId.value, {
      page: pagination.page,
      page_size: pagination.pageSize,
      keyword: searchKeyword.value || undefined,
    })
    if (life.isStale(gen)) return
    sessionList.value = res.data.results || []
    pagination.total = res.data.total || 0
  } catch (error) {
    if (life.isStale(gen)) return
    if (!error?.__handled) ElMessage.error('获取录制会话列表失败')
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

// 进入会话页：AI 会话带 ?mode=ai（停止后才会自动提交 AI 生成任务）
const enterSession = (row) => {
  const query = row.mode === 'ai' ? { mode: 'ai' } : {}
  router.push({
    path: `/ui-auto/projects/${projectId.value}/record-sessions/${row.id}`,
    query,
  })
}

// 空态主按钮：录制发起入口在用例管理页（人工录制 / AI 录制）
const goCreateSession = () => {
  router.push(`/ui-auto/projects/${projectId.value}/cases`)
}

const handleDelete = (row) => {
  ElMessageBox.confirm(
    `确定要删除录制会话「${row.name}」吗？其下步骤将一并删除，不可恢复！`,
    '删除确认',
    { confirmButtonClass: 'ui-danger-confirm', confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' }
  )
    .then(async () => {
      try {
        await deleteRecordSession(row.id)
        ElMessage.success('会话已删除')
        fetchSessions()
      } catch (error) {
        if (!error?.__handled) ElMessage.error('删除失败')
      }
    })
    .catch(() => {})
}

onMounted(fetchSessions)
onActivated(fetchSessions)

const handlePageShow = (event) => {
  if (event.persisted) fetchSessions()
}
window.addEventListener('pageshow', handlePageShow)
life.onDispose(() => window.removeEventListener('pageshow', handlePageShow))
</script>

<style scoped>
.record-session-list {
  padding: 0;
}

.toolbar-card {
  margin-bottom: 20px;
}

.list-card {
  min-height: 400px;
}

.pagination-container {
  margin-top: 20px;
  display: flex;
  justify-content: flex-end;
}
</style>
