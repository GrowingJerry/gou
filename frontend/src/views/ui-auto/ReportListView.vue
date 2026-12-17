<template>
  <div class="report-list">
    <!-- 顶部操作栏 -->
      <el-card class="toolbar-card">
        <el-row :gutter="20" justify="space-between" align="middle">
          <el-col :span="16">
            <el-input
              v-model="searchKeyword"
              placeholder="搜索用例名称或环境"
              clearable
              @input="handleSearch"
            >
              <template #prefix>
                <el-icon><Search /></el-icon>
              </template>
            </el-input>
          </el-col>
          <el-col :span="8" style="text-align: right">
            <el-button type="primary" :loading="exporting" @click="handleExportWord">
              <el-icon><Download /></el-icon>
              导出 Word 汇总
            </el-button>
          </el-col>
        </el-row>
      </el-card>

      <!-- 报告列表 -->
      <el-card class="list-card">
        <!-- #115：类型过滤 tab（三源聚合） -->
        <el-radio-group
          v-model="reportType"
          size="small"
          class="type-tabs"
          @change="handleTypeChange"
        >
          <el-radio-button value="all">全部</el-radio-button>
          <el-radio-button value="case">单用例</el-radio-button>
          <el-radio-button value="suite">测试集</el-radio-button>
          <el-radio-button value="plan">测试计划</el-radio-button>
        </el-radio-group>
        <el-table v-loading="loading" :data="reportList" stripe style="width: 100%">
          <el-table-column label="类型" width="100" align="center">
            <template #default="{ row }">
              <el-tag :type="typeTagType(row.type)" size="small">{{ row.type_label }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="name" label="报告名称" min-width="180" show-overflow-tooltip />
          <el-table-column label="执行环境" min-width="160" show-overflow-tooltip>
            <template #default="{ row }">{{ row.host || '-' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="110" align="center">
            <template #default="{ row }">
              <el-tag :type="statusTagType(row.status)" size="small">
                {{ row.status_label }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="通过率" width="100" align="center">
            <template #default="{ row }">
              <span v-if="row.total > 0">{{ Math.round(row.pass_rate) }}%</span>
              <span v-else>-</span>
            </template>
          </el-table-column>
          <el-table-column label="总计/通过/失败" width="170" align="center">
            <template #default="{ row }">
              <span v-if="row.total > 0">{{ row.total }} / {{ row.passed }} / {{ row.failed }}</span>
              <span v-else>-</span>
            </template>
          </el-table-column>
          <el-table-column label="时间" width="180">
            <template #default="{ row }">{{ formatDate(row.time) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="110" fixed="right">
            <template #default="{ row }">
              <el-button type="primary" link @click="viewReport(row)">查看详情</el-button>
            </template>
          </el-table-column>
          <template #empty>
            <!-- 空态引导：loading 期间不闪空态；非搜索 → 引导去执行用例，搜索无结果 → 普通提示 -->
            <template v-if="!loading">
              <el-empty v-if="searchKeyword" description="未找到匹配的报告" />
              <el-empty v-else-if="reportType !== 'all'" description="暂无该类型的报告" />
              <el-empty v-else description="报告中心汇总每次用例执行的结果与通过率，可查看详情、导出汇总">
                <el-button type="primary" @click="goExecuteCases">
                  <el-icon><VideoPlay /></el-icon>
                  去执行用例
                </el-button>
              </el-empty>
            </template>
          </template>
        </el-table>

        <div class="pagination-container">
          <el-pagination
            v-model:current-page="pagination.page"
            v-model:page-size="pagination.pageSize"
            :page-sizes="[10, 20, 50, 100]"
            :total="pagination.total"
            layout="total, sizes, prev, pager, next, jumper"
            @size-change="handleSizeChange"
            @current-change="fetchReports"
          />
        </div>
      </el-card>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Download, Search, VideoPlay } from '@element-plus/icons-vue'
import dayjs from 'dayjs'

import { exportWord, getAggregatedReports } from '@/api/uiAuto'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { getListPref, setListPref } from '@/utils/listPrefs'

const route = useRoute()
const router = useRouter()
const projectId = computed(() => parseInt(route.params.projectId))

const life = usePageLifecycle()

const reportList = ref([])
const loading = ref(false)
// #64 列表偏好持久化：pageSize/搜索词跨会话恢复
const PREF_PAGE = 'reports'
const searchKeyword = ref(getListPref(PREF_PAGE, `keyword:${projectId.value}`, ''))  // #64 P3：按项目隔离
const pagination = reactive({ page: 1, pageSize: getListPref(PREF_PAGE, 'pageSize', 10), total: 0 })
// #115：三源聚合类型过滤（全部/单用例/测试集/测试计划）
const reportType = ref('all')

const statusTagType = (s) => ({
  queued: 'info', running: 'warning', success: 'success', failed: 'danger',
  timeout: 'danger', blocked: 'danger', partial: 'warning', passed: 'success',
  conditional: 'warning', aborted: 'info', paused: 'warning',
}[s] || 'info')
// #115：类型徽标配色（单用例蓝/测试集紫/计划青）
const typeTagType = (t) => ({ case: 'primary', suite: 'warning', plan: 'success' }[t] || 'info')
const formatDate = (date) => (date ? dayjs(date).format('YYYY-MM-DD HH:mm:ss') : '-')

let searchTimer = null
const handleSearch = () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    setListPref(PREF_PAGE, `keyword:${projectId.value}`, searchKeyword.value)  // #64 搜索词写回偏好（按项目隔离）
    pagination.page = 1
    fetchReports()
  }, 300)
}
life.onDispose(() => clearTimeout(searchTimer))

// #64 pageSize 写回偏好后再拉取
const handleSizeChange = (size) => {
  pagination.pageSize = size
  setListPref(PREF_PAGE, 'pageSize', size)
  fetchReports()
}

const fetchReports = async () => {
  const gen = life.begin()
  const { signal } = life.newController()
  loading.value = true
  try {
    const params = {
      page: pagination.page,
      page_size: pagination.pageSize,
      keyword: searchKeyword.value || undefined,
    }
    // #115：三源聚合，type 过滤随 tab 下发
    const res = await getAggregatedReports(projectId.value, {
      ...params,
      type: reportType.value,
    }, { signal })
    if (life.isStale(gen)) return
    reportList.value = res.data.results || []
    pagination.total = res.data.total || 0
  } catch (error) {
    if (life.isStale(gen)) return
    if (!error?.__handled) ElMessage.error('获取报告列表失败')
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

// #115：切换类型 tab 重置分页并拉取
const handleTypeChange = () => {
  pagination.page = 1
  fetchReports()
}

// #115：明细直达——三源各自跳对应详情页
const viewReport = (row) => {
  router.push(row.url)
}

// 空态主按钮：报告由用例执行产生，引导到用例管理发起执行
const goExecuteCases = () => {
  router.push(`/ui-auto/projects/${projectId.value}/cases`)
}

const exporting = ref(false)
const handleExportWord = async () => {
  exporting.value = true
  try {
    // 拦截器对 blob 响应原样返回 Blob（response.data）
    const blob = await exportWord(projectId.value)
    if (life.isDisposed()) return
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `report_summary_${projectId.value}_${dayjs().format('YYYYMMDD_HHmmss')}.docx`
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(link.href)
    ElMessage.success('导出成功')
  } catch (error) {
    // 错误提示由全局拦截器统一处理
  } finally {
    if (!life.isDisposed()) exporting.value = false
  }
}

onMounted(() => {
  fetchReports()
})
</script>

<style scoped>
.report-list {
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
