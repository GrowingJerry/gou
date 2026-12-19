<template>
  <div class="element-list">
    <el-card class="toolbar-card">
      <el-row :gutter="20" justify="space-between" align="middle">
        <el-col :span="16" :xs="24" :sm="24">
          <!-- 搜索只作用于「全部元素」Tab；其余 Tab 各自有独立工具栏 -->
          <el-row v-show="activeTab === 'all'" :gutter="12">
            <el-col :span="12">
              <el-input
                v-model="searchKeyword"
                placeholder="按元素名称搜索"
                clearable
                @input="handleSearch"
              >
                <template #prefix>
                  <el-icon><Search /></el-icon>
                </template>
              </el-input>
            </el-col>
            <el-col :span="12">
              <el-input
                v-model="searchPage"
                placeholder="按页面名称搜索"
                clearable
                @input="handleSearch"
              >
                <template #prefix>
                  <el-icon><Search /></el-icon>
                </template>
              </el-input>
            </el-col>
          </el-row>
        </el-col>
        <el-col :span="8" :xs="24" :sm="24" class="element-toolbar-actions">
          <el-button type="primary" @click="openCreateDialog">
            <el-icon><Plus /></el-icon>
            新建元素
          </el-button>
          <el-button @click="orphanVisible = true">孤儿清理</el-button>
          <el-button @click="openChangeLog()">变更留痕</el-button>
          <!-- US-ELEM-03：扫描建库（无头扫描 → 暂存勾选 → 确认入库） -->
          <el-button @click="scanVisible = true">扫描建库</el-button>
        </el-col>
      </el-row>
    </el-card>

    <el-card class="list-card">
      <el-tabs v-model="activeTab" class="element-tabs" @tab-change="handleTabChange">
        <!-- Tab 1（默认）：全部元素（搜索/分页/新建沿用原样式与偏好） -->
        <el-tab-pane label="全部元素" name="all">
          <el-table v-loading="loading" :data="elementList" stripe style="width: 100%">
            <el-table-column prop="id" label="ID" width="80" />
            <el-table-column prop="name" label="元素名称" min-width="150">
              <template #default="{ row }">
                <!-- US-ELEM-01：自动建库元素加「自动」标记（source/auto_created 由服务端写入） -->
                <span class="name-cell">
                  <span class="name-text">{{ row.name }}</span>
                  <el-tooltip v-if="row.auto_created" :content="autoTagTip(row.source)" placement="top">
                    <el-tag type="info" size="small" effect="plain" class="auto-tag">自动</el-tag>
                  </el-tooltip>
                </span>
              </template>
            </el-table-column>
            <el-table-column prop="page" label="页面" min-width="120" />
            <el-table-column label="来源" width="90" align="center">
              <template #default="{ row }">
                <el-tag :type="sourceTagType(row.source)" size="small" class="source-tag">{{ sourceText(row) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="method" label="定位方式" width="130" />
            <el-table-column prop="value" label="定位值" min-width="200" show-overflow-tooltip />
            <el-table-column prop="elem_index" label="序号" width="80" align="center" />
            <!-- US-ELEM-02：引用面与失效状态（服务端注解，列表零 N+1） -->
            <el-table-column label="绑定用例数" width="110" align="center">
              <template #default="{ row }">{{ row.bound_case_count ?? 0 }}</template>
            </el-table-column>
            <el-table-column label="绑定步骤数" width="110" align="center">
              <template #default="{ row }">{{ row.bound_step_count ?? 0 }}</template>
            </el-table-column>
            <el-table-column label="状态" width="90" align="center">
              <template #default="{ row }">
                <el-tag :type="statusTagType(row)" size="small" class="status-tag">{{ statusText(row) }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column label="操作" :width="compact ? 92 : 310" fixed="right">
              <template #default="{ row }">
                <template v-if="!compact">
                  <el-button type="primary" link @click="openRepair(row)">改库</el-button>
                  <el-button type="primary" link @click="openEditDialog(row)">编辑</el-button>
                  <el-button type="primary" link @click="openMerge(row)">合并</el-button>
                  <el-button type="primary" link @click="openChangeLog(row)">查看留痕</el-button>
                  <el-button type="danger" link @click="handleDelete(row)">删除</el-button>
                </template>
                <el-dropdown v-else trigger="click" @command="(command) => handleRowCommand(command, row)">
                  <el-button size="small" :aria-label="'操作 ' + row.name">操作 ▾</el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="edit">编辑</el-dropdown-item>
                      <el-dropdown-item command="repair">改库</el-dropdown-item>
                      <el-dropdown-item command="merge">合并</el-dropdown-item>
                      <el-dropdown-item command="logs">查看留痕</el-dropdown-item>
                      <el-dropdown-item command="delete" divided class="element-delete">删除</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
              </template>
            </el-table-column>
            <template #empty>
              <!-- 空态引导：loading 期间不闪空态；非搜索 → 新建引导，名称/页面搜索无结果 → 普通提示 -->
              <template v-if="!loading">
                <el-empty v-if="!searchKeyword && !searchPage" description="元素库统一管理页面元素的定位方式，供用例步骤引用与自愈">
                  <el-button type="primary" @click="openCreateDialog">
                    <el-icon><Plus /></el-icon>
                    新建元素
                  </el-button>
                </el-empty>
                <el-empty v-else description="未找到匹配的元素" />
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
              @current-change="fetchElements"
            />
          </div>
        </el-tab-pane>

        <!-- Tab 2：失效待处理（首次进入拉取，角标=去重元素数） -->
        <el-tab-pane name="stale">
          <template #label>
            <span class="tab-label">
              失效待处理
              <el-badge v-if="staleTotal > 0" :value="staleTotal" type="warning" class="tab-badge" />
            </span>
          </template>
          <div v-loading="staleLoading" class="stale-pane">
            <p class="pane-hint">执行期自愈留下的未采纳候选，按用例分组；行内「改库」可采纳新定位或手动拾取</p>
            <el-empty v-if="staleLoaded && !staleGroups.length" description="暂无失效待处理元素" />
            <div
              v-for="(group, idx) in staleGroups"
              :key="group.case_id ?? `unbound-${idx}`"
              :ref="(el) => setStaleGroupEl(idx, el)"
              class="stale-group"
              :class="{ 'is-focused': isFocusedGroup(group) }"
            >
              <div class="stale-group-head">
                <span class="stale-case">{{ group.case_name || '未绑定用例' }}</span>
                <span class="stale-group-count">{{ (group.elements || []).length }} 个元素</span>
              </div>
              <el-table
                :data="group.elements || []"
                size="small"
                stripe
                style="width: 100%"
                :row-class-name="staleRowClass"
              >
                <el-table-column prop="element_name" label="元素名称" min-width="150" show-overflow-tooltip />
                <el-table-column prop="page" label="页面" width="120" />
                <el-table-column label="旧定位" min-width="240">
                  <template #default="{ row }">
                    <code class="locator-text">{{ row.old_method }}={{ row.old_value }}</code>
                  </template>
                </el-table-column>
                <el-table-column prop="candidates_count" label="候选数" width="90" align="center" />
                <el-table-column label="置信度" width="90" align="center">
                  <template #default="{ row }">{{ formatPercent(row.confidence) }}</template>
                </el-table-column>
                <el-table-column label="操作" width="90" fixed="right">
                  <template #default="{ row }">
                    <el-button type="primary" link @click="openStaleRepair(row)">改库</el-button>
                  </template>
                </el-table-column>
              </el-table>
            </div>
          </div>
        </el-tab-pane>

        <!-- Tab 3：疑似重复（仅点击扫描；结果只读，不落库） -->
        <el-tab-pane label="疑似重复" name="duplicates">
          <div class="pane-toolbar">
            <span class="pane-hint">按元素 HTML 相似度扫描项目内疑似重复的元素；合并会删除源元素并改绑其步骤</span>
            <el-button type="primary" :loading="dupScanning" @click="handleScanDuplicates">扫描</el-button>
          </div>
          <el-alert
            v-if="dupTruncated"
            class="dup-alert"
            type="warning"
            :closable="false"
            show-icon
            title="结果已达扫描上限，仅展示部分疑似重复；建议先合并或清理后重新扫描"
          />
          <el-table v-if="duplicatesScanned" v-loading="dupScanning" :data="dupPairs" stripe style="width: 100%">
            <el-table-column label="源元素（合并后删除）" min-width="180">
              <template #default="{ row }">
                <span class="dup-name">{{ row.source?.name }}</span>
                <span class="dup-page">{{ row.source?.page }}</span>
              </template>
            </el-table-column>
            <el-table-column label="目标元素（保留）" min-width="180">
              <template #default="{ row }">
                <span class="dup-name">{{ row.target?.name }}</span>
                <span class="dup-page">{{ row.target?.page }}</span>
              </template>
            </el-table-column>
            <el-table-column label="相似度" width="100" align="center">
              <template #default="{ row }">{{ formatPercent(row.similarity) }}</template>
            </el-table-column>
            <el-table-column label="操作" width="110" fixed="right">
              <template #default="{ row }">
                <el-button type="primary" link @click="openMergeFromPair(row)">去合并</el-button>
              </template>
            </el-table-column>
            <template #empty>
              <el-empty v-if="!dupScanning" description="未发现疑似重复" />
            </template>
          </el-table>
        </el-tab-pane>
      </el-tabs>
    </el-card>

    <!-- 新建/编辑对话框 -->
    <el-dialog
      v-model="showDialog"
      :title="dialogMode === 'create' ? '新建元素' : '编辑元素'"
      width="600px"
      :close-on-click-modal="false"
    >
      <el-form ref="formRef" :model="formData" :rules="formRules" label-width="100px">
        <el-form-item label="元素名称" prop="name">
          <el-input v-model="formData.name" placeholder="如：登录按钮" />
        </el-form-item>
        <el-form-item label="页面" prop="page">
          <el-input v-model="formData.page" placeholder="如：登录页" />
        </el-form-item>
        <el-form-item label="定位方式" prop="method">
          <el-select v-model="formData.method" placeholder="选择定位方式" style="width: 100%">
            <el-option label="id" value="id" />
            <el-option label="xpath" value="xpath" />
            <el-option label="css selector" value="css selector" />
            <el-option label="tag name" value="tag name" />
            <el-option label="class name" value="class name" />
            <el-option label="link text" value="link text" />
            <el-option label="partial link text" value="partial link text" />
          </el-select>
        </el-form-item>
        <el-form-item label="定位值" prop="value">
          <el-input v-model="formData.value" placeholder="如：//button[@id='login']" />
        </el-form-item>
        <el-form-item label="HTML快照" prop="tag_html">
          <el-input v-model="formData.tag_html" placeholder="可选，用于自愈" />
        </el-form-item>
        <el-form-item label="序号" prop="elem_index">
          <el-input-number v-model="formData.elem_index" :min="0" :step="1" />
          <div class="field-hint">同一定位值命中多个元素时取第 N 个（从 0 起），默认 0；非唯一标识，重复无碍</div>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showDialog = false">取消</el-button>
        <el-button type="primary" :loading="submitting" @click="handleSubmit">确定</el-button>
      </template>
    </el-dialog>

    <!-- US-SUITE-03 / US-ELEM-02：元素级修复入口（失效待处理行带 run_id 取该次留痕候选，列表行无 run 上下文走实时计算） -->
    <ElementRepairDialog
      v-model="repairVisible"
      :element-id="repairElement?.id ?? null"
      :element-name="repairElement?.name || ''"
      :run-id="repairRunId"
      :host="projectEnvironments[0] || ''"
      @applied="handleRepairApplied"
      @merge-requested="handleMergeRequested"
    />

    <!-- US-ELEM-02：手动合并 / 孤儿清理 -->
    <ElementMergeDialog
      :visible="mergeVisible"
      :project-id="projectId"
      :source="mergeSource"
      :target="mergeTarget"
      @update:visible="mergeVisible = $event"
      @merged="handleMerged"
    />
    <ElementOrphanDialog
      :visible="orphanVisible"
      :project-id="projectId"
      @update:visible="orphanVisible = $event"
      @cleaned="handleOrphansCleaned"
    />
    <!-- US-ELEM-03：扫描建库（确认入库后刷新列表并失效失效待处理缓存） -->
    <ElementScanDialog
      v-model="scanVisible"
      :project-id="projectId"
      @confirmed="handleScanConfirmed"
      @locate="handleScanLocate"
    />
    <!-- #94：元素变更留痕（项目级 / 行内按 element_id） -->
    <ChangeLogDrawer
      v-model:visible="changeLogVisible"
      :project-id="projectId"
      :element-id="changeLogElementId"
      :element-name="changeLogElementName"
    />
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { useCompactRows } from './useCompactRows'
import { useRoute } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Plus, Search } from '@element-plus/icons-vue'

import ChangeLogDrawer from '@/components/ui-auto/ChangeLogDrawer.vue'
import ElementMergeDialog from '@/components/ui-auto/ElementMergeDialog.vue'
import ElementOrphanDialog from '@/components/ui-auto/ElementOrphanDialog.vue'
import ElementRepairDialog from '@/components/ui-auto/ElementRepairDialog.vue'
import ElementScanDialog from '@/components/ui-auto/ElementScanDialog.vue'
import {
  createElement, deleteElement, getElements, getStaleElementGroups,
  scanDuplicateElements, updateElement,
} from '@/api/uiAuto'
import { getProjectMeta } from '@/api/project'
import { usePageLifecycle } from '@/composables/usePageLifecycle'
import { useShellStore } from '@/stores/shell'
import { getListPref, setListPref } from '@/utils/listPrefs'

const route = useRoute()
const projectId = computed(() => parseInt(route.params.projectId))
const shellStore = useShellStore()

const life = usePageLifecycle()

// US-ELEM-01：来源列只读展示（source 由服务端写入；服务端未给展示文案时按枚举兜底，存量/空值按手动）
const sourceText = (row) => row.source_display || ({ record: '录制', scan: '扫描', manual: '手动' }[row.source] || '手动')
const sourceTagType = (s) => ({ record: 'primary', scan: 'warning', manual: 'info' }[s] || 'info')
const autoTagTip = (s) => ({ record: '录制自动建库', scan: '扫描自动建库' }[s] || '系统自动建库')

// US-ELEM-02：状态列（stale=存在未采纳自愈留痕；缺省按正常，兼容旧后端）
const statusText = (row) => row.status_display || (row.status === 'stale' ? '待处理' : '正常')
const statusTagType = (row) => (row.status === 'stale' ? 'warning' : 'success')

const formatPercent = (value) => {
  const num = Number(value)
  if (!Number.isFinite(num)) return '-'
  const pct = num <= 1 ? num * 100 : num
  return `${Math.round(pct)}%`
}

// 三 Tab：各自数据独立加载（stale 首次进入拉取，疑似重复仅点击扫描）
const activeTab = ref('all')

const elementList = ref([])
const loading = ref(false)
// #64 列表偏好持久化：pageSize + 双搜索词跨会话恢复（keyword/pageKeyword 两键）
const PREF_PAGE = 'elements'
const searchKeyword = ref(getListPref(PREF_PAGE, `keyword:${projectId.value}`, ''))  // BUG-019：元素名称搜索（后端 keyword 参数）
const searchPage = ref(getListPref(PREF_PAGE, `pageKeyword:${projectId.value}`, ''))  // #64 P3：按项目隔离
const pagination = reactive({ page: 1, pageSize: getListPref(PREF_PAGE, 'pageSize', 10), total: 0 })

const showDialog = ref(false)
const dialogMode = ref('create')
const submitting = ref(false)
const formRef = ref(null)
// US-SUITE-03：元素级修复（实时候选/手动拾取）
const repairVisible = ref(false)
const repairElement = ref(null)
// 失效待处理行内改库带上 run_id，走该次执行的留痕候选
const repairRunId = ref(null)
const projectEnvironments = ref([])
const formData = reactive({
  id: null, name: '', page: '', method: '', value: '', tag_html: '', elem_index: 0,
})

// ---- US-ELEM-02：失效待处理 / 疑似重复 / 合并 / 孤儿清理 ----
const staleGroups = ref([])
const staleTotal = ref(0)
const staleLoading = ref(false)
const staleLoaded = ref(false)
// US-METRICS-02：[修复] 跳转承接（query tab=stale&element=<id>）——定位分组并高亮
const focusedStaleId = ref(null)
const staleGroupEls = ref([])
const setStaleGroupEl = (idx, el) => { staleGroupEls.value[idx] = el }
const isFocusedGroup = (group) => Number(focusedStaleId.value) > 0
  && (group.elements || []).some((el) => Number(el.element_id) === Number(focusedStaleId.value))
const staleRowClass = ({ row }) => (
  Number(row.element_id) === Number(focusedStaleId.value) ? 'focused-row' : ''
)
const focusStaleElement = async (raw) => {
  const target = Number(raw)
  if (!target) return
  const idx = staleGroups.value.findIndex(
    (group) => (group.elements || []).some((el) => Number(el.element_id) === target))
  if (idx < 0) {
    ElMessage.info('该元素暂无待处理留痕（可能已改库、合并或删除）')
    return
  }
  focusedStaleId.value = target
  await nextTick()
  staleGroupEls.value[idx]?.scrollIntoView?.({ block: 'center', behavior: 'smooth' })
}

const dupPairs = ref([])
const dupScanning = ref(false)
const dupTruncated = ref(false)
const duplicatesScanned = ref(false)

const mergeVisible = ref(false)
const mergeSource = ref(null)
const mergeTarget = ref(null)

const orphanVisible = ref(false)
const scanVisible = ref(false)

// #94：变更留痕抽屉——全局（项目级）与行内（按 element_id）双入口
const changeLogVisible = ref(false)
const changeLogElementId = ref(null)
const changeLogElementName = ref('')

const openChangeLog = (row = null) => {
  changeLogElementId.value = row?.id ?? null
  changeLogElementName.value = row?.name || ''
  changeLogVisible.value = true
}

const compact = useCompactRows()

const handleRowCommand = (command, row) => {
  if (command === 'edit') openEditDialog(row)
  if (command === 'repair') openRepair(row)
  if (command === 'merge') openMerge(row)
  if (command === 'delete') handleDelete(row)
  if (command === 'logs') openChangeLog(row)
}

const formRules = {
  name: [{ required: true, message: '请输入元素名称', trigger: 'blur' }],
  page: [{ required: true, message: '请输入页面', trigger: 'blur' }],
  method: [{ required: true, message: '请选择定位方式', trigger: 'change' }],
  value: [{ required: true, message: '请输入定位值', trigger: 'blur' }],
}

let searchTimer = null
const handleSearch = () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    // #64 两个搜索框同口径写回偏好
    setListPref(PREF_PAGE, `keyword:${projectId.value}`, searchKeyword.value)
    setListPref(PREF_PAGE, `pageKeyword:${projectId.value}`, searchPage.value)
    pagination.page = 1
    fetchElements()
  }, 300)
}
life.onDispose(() => clearTimeout(searchTimer))

// #64 pageSize 写回偏好后再拉取
const handleSizeChange = (size) => {
  pagination.pageSize = size
  setListPref(PREF_PAGE, 'pageSize', size)
  fetchElements()
}

const fetchElements = async () => {
  const gen = life.begin()
  const { signal } = life.newController()
  loading.value = true
  try {
    const res = await getElements(projectId.value, {
      page: pagination.page,
      page_size: pagination.pageSize,
      keyword: searchKeyword.value || undefined,
      page_keyword: searchPage.value || undefined,
    }, { signal })
    if (life.isStale(gen)) return
    elementList.value = res.data.results || []
    pagination.total = res.data.total || 0
  } catch (error) {
    if (life.isStale(gen)) return
    if (!error?.__handled) ElMessage.error('获取元素列表失败')
  } finally {
    if (!life.isStale(gen)) loading.value = false
  }
}

// ---- US-ELEM-02：三 Tab 数据加载 ----

// 切换 Tab 按需拉取：stale 首次进入拉取；疑似重复只由「扫描」触发
const handleTabChange = (name) => {
  if (name === 'stale' && !staleLoaded.value && !staleLoading.value) fetchStaleGroups()
}

const fetchStaleGroups = async () => {
  staleLoading.value = true
  try {
    const res = await getStaleElementGroups(projectId.value)
    if (life.isDisposed()) return
    const data = res.data || {}
    staleGroups.value = Array.isArray(data.groups) ? data.groups : []
    staleTotal.value = data.total ?? staleGroups.value.reduce((sum, g) => sum + (g.elements || []).length, 0)
  } catch (error) {
    if (life.isDisposed()) return
    if (!error?.__handled) ElMessage.error('获取失效待处理元素失败')
  } finally {
    if (!life.isDisposed()) {
      staleLoading.value = false
      staleLoaded.value = true
    }
  }
}

// 元素面变化（改库/删除/合并/清理）后失效缓存：在 stale Tab 上立即重拉，否则下次进入再拉
const invalidateStale = () => {
  staleLoaded.value = false
  if (activeTab.value === 'stale') fetchStaleGroups()
}

const handleScanDuplicates = async () => {
  if (dupScanning.value) return
  dupScanning.value = true
  try {
    const res = await scanDuplicateElements(projectId.value)
    if (life.isDisposed()) return
    const data = res.data || {}
    dupPairs.value = Array.isArray(data.pairs) ? data.pairs : []
    dupTruncated.value = Boolean(data.truncated)
    duplicatesScanned.value = true
  } catch (error) {
    if (life.isDisposed()) return
    if (!error?.__handled) ElMessage.error('扫描疑似重复元素失败')
  } finally {
    if (!life.isDisposed()) dupScanning.value = false
  }
}

const openStaleRepair = (row) => {
  repairElement.value = { id: row.element_id, name: row.element_name }
  repairRunId.value = row.run_id ?? null
  repairVisible.value = true
}

const handleRepairApplied = () => {
  fetchElements()
  invalidateStale()
}

const openMerge = (row, target = null) => {
  mergeSource.value = row
  mergeTarget.value = target
  mergeVisible.value = true
}

const handleMergeRequested = ({ source, target }) => {
  repairVisible.value = false
  openMerge({ ...(repairElement.value || {}), ...source }, target)
}

const openMergeFromPair = (pair) => {
  openMerge(pair.source, pair.target)
}

const handleMerged = () => {
  const sourceId = mergeSource.value?.id
  // 源元素已删除：直接剔除引用它的疑似重复对，避免「去合并」指向已删元素
  if (sourceId !== undefined && sourceId !== null) {
    dupPairs.value = dupPairs.value.filter((p) => p.source?.id !== sourceId && p.target?.id !== sourceId)
  }
  fetchElements()
  invalidateStale()
}

const handleOrphansCleaned = (data) => {
  const ids = Array.isArray(data?.ids) ? data.ids : []
  if (ids.length) {
    dupPairs.value = dupPairs.value.filter((p) => !ids.includes(p.source?.id) && !ids.includes(p.target?.id))
  }
  fetchElements()
  invalidateStale()
}

// US-ELEM-03：扫描确认入库后，列表与失效待处理缓存同时失效
const handleScanConfirmed = () => {
  fetchElements()
  invalidateStale()
}

// US-ELEM-03：已存在元素 → 关闭弹窗并按名称定位到元素库列表
const handleScanLocate = (item) => {
  scanVisible.value = false
  const name = item?.name || ''
  if (!name) return
  searchPage.value = ''
  searchKeyword.value = name
  pagination.page = 1
  // 搜索框走 @input 防抖，程序赋值不会触发；显式拉一次，避免列表仍是旧结果
  fetchElements()
}

const openCreateDialog = () => {
  dialogMode.value = 'create'
  Object.assign(formData, {
    id: null, name: '', page: '', method: '', value: '', tag_html: '', elem_index: 0,
  })
  showDialog.value = true
}

const openEditDialog = (row) => {
  dialogMode.value = 'edit'
  Object.assign(formData, {
    id: row.id,
    name: row.name,
    page: row.page,
    method: row.method,
    value: row.value,
    tag_html: row.tag_html || '',
    elem_index: row.elem_index || 0,
  })
  showDialog.value = true
}

const handleSubmit = async () => {
  try {
    await formRef.value.validate()
    submitting.value = true
    const payload = {
      name: formData.name,
      page: formData.page,
      method: formData.method,
      value: formData.value,
      tag_html: formData.tag_html,
      elem_index: formData.elem_index,
    }
    if (dialogMode.value === 'create') {
      await createElement(projectId.value, payload)
      ElMessage.success('元素创建成功')
    } else {
      await updateElement(formData.id, payload)
      ElMessage.success('元素更新成功')
    }
    showDialog.value = false
    fetchElements()
  } catch (error) {
    if (error !== 'cancel' && !error?.__handled) {
      ElMessage.error(error.message || '操作失败')
    }
  } finally {
    submitting.value = false
  }
}

const handleDelete = (row) => {
  ElMessageBox.confirm(`确定要删除元素「${row.name}」吗？`, '删除元素', {
    confirmButtonClass: 'ui-danger-confirm',
    confirmButtonText: '确定删除',
    cancelButtonText: '取消',
    type: 'warning',
  })
    .then(async () => {
      try {
        await deleteElement(row.id)
        ElMessage.success('删除成功')
        fetchElements()
        invalidateStale()
      } catch (error) {
        // 元素被用例/脚本引用（400 + cases 列表）→ 展示受影响用例范围，提示先解除引用
        const cases = error?.response?.data?.data?.cases ?? error?.response?.data?.cases
        if (error?.response?.status === 400 && Array.isArray(cases) && cases.length) {
          const names = cases.map(n => `「${n}」`).join('、')
          ElMessageBox.alert(
            `该元素正被 ${cases.length} 处引用 ${names}，删除后相关用例执行将失败，请先解除引用后再删除。`,
            '无法删除元素',
            { confirmButtonText: '知道了', type: 'error' },
          ).catch(() => {})
          return
        }
        // 删除请求已静默全局 toast，这里兜底给一次页面提示（引用阻断走上面的详情弹窗）
        const backendMessage = error?.response?.data?.message
        ElMessage.error(
          (typeof backendMessage === 'string' && backendMessage)
          || (error?.response ? '删除失败' : '网络异常，请检查连接'),
        )
      }
    })
    .catch(() => {})
}

const openRepair = (row) => {
  repairElement.value = row
  repairRunId.value = null
  repairVisible.value = true
}

const fetchProjectEnvironments = async () => {
  // 壳已缓存项目 meta 时直接复用（避免绕过壳的 403/404 分流）
  const cachedMeta = shellStore.metaOf(projectId.value)
  if (cachedMeta) {
    projectEnvironments.value = cachedMeta.environments || []
    return
  }
  try {
    const res = await getProjectMeta(projectId.value)
    if (life.isDisposed()) return
    projectEnvironments.value = res.data?.environments || []
  } catch {
    if (life.isDisposed()) return
    projectEnvironments.value = []
  }
}

onMounted(async () => {
  fetchElements()
  fetchProjectEnvironments()
  // US-METRICS-02：健康榜 [修复] 直达失效待处理 Tab 并定位元素
  if (String(route.query.tab) === 'stale') {
    activeTab.value = 'stale'
    await fetchStaleGroups()
    await focusStaleElement(route.query.element)
  }
})
</script>

<style scoped>
.element-list {
  padding: 0;
}

.element-toolbar-actions { display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
.element-toolbar-actions .el-button { margin: 0; }
@media (min-width: 992px) { .element-toolbar-actions { row-gap: 6px; } }
@media (max-width: 991px) {
  .toolbar-card > :deep(.el-card__body > .el-row) { row-gap: 12px; }
  .element-toolbar-actions { justify-content: flex-start; }
}
@media (max-width: 560px) {
  .element-toolbar-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .element-list :deep(.el-card__body) { padding: 12px; }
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

.field-hint {
  font-size: 12px;
  color: var(--ui-muted);
  line-height: 1.4;
  margin-top: 2px;
}

.name-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}

.name-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.auto-tag {
  flex-shrink: 0;
}

/* ---- US-ELEM-02：三 Tab ---- */
.tab-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.tab-badge {
  line-height: 1;
}

.pane-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 12px;
}

.pane-hint {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}

.stale-pane {
  min-height: 160px;
}

.stale-group {
  margin-bottom: 18px;
}

/* US-METRICS-02：[修复] 跳转定位高亮 */
.stale-group.is-focused {
  outline: 2px solid var(--el-color-primary, #409eff);
  outline-offset: 4px;
  border-radius: 6px;
}

:deep(.focused-row) {
  background: var(--el-color-primary-light-9, #ecf5ff) !important;
}

.stale-group-head {
  display: flex;
  align-items: baseline;
  gap: 10px;
  margin-bottom: 8px;
}

.stale-case {
  font-weight: 600;
  font-size: 14px;
}

.stale-group-count {
  font-size: 12px;
  color: var(--muted);
}

.locator-text {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--fg-2);
  word-break: break-all;
}

.dup-alert {
  margin-bottom: 12px;
}

.dup-name {
  margin-right: 8px;
}

.dup-page {
  font-size: 12px;
  color: var(--muted);
}

/* ══ 深色覆盖（html.dark，方案 B：仅追加覆盖段，浅色零改动） ══ */
html.dark .field-hint {
  color: var(--muted);
}
</style>
