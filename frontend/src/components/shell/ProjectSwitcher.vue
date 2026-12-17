<template>
  <!-- US-NAV-01 F2：项目切换器（最近访问置顶 + keyword 防抖 + 滚动分页） -->
  <el-popover
    v-model:visible="visible"
    placement="bottom-start"
    width="min(340px, calc(100vw - 20px))"
    trigger="click"
    :teleported="false"
    popper-class="project-switcher-popper"
  >
    <template #reference>
      <button type="button" class="switcher-trigger" :aria-label="`切换项目，当前 ${displayName}`">
        <span class="trigger-name" :title="displayName">{{ displayName }}</span>
        <el-icon class="trigger-caret"><CaretBottom /></el-icon>
      </button>
    </template>

    <div class="switcher-panel">
      <el-input
        v-model="keyword"
        class="switcher-search"
        size="small"
        placeholder="搜索项目名称"
        clearable
        @input="onKeywordInput"
      >
        <template #prefix>
          <el-icon><Search /></el-icon>
        </template>
      </el-input>

      <div ref="listRef" class="switcher-list" @scroll="onScroll">
        <template v-if="!keyword && recentList.length">
          <div class="block-title">最近访问</div>
          <button
            v-for="item in recentList"
            :key="`recent-${item.id}`"
            type="button"
            class="project-row"
            :class="{ 'is-current': Number(item.id) === Number(projectId) }"
            @click="select(item)"
          >
            <span class="row-name" :title="item.name">{{ item.name }}</span>
            <span v-if="Number(item.id) === Number(projectId)" class="row-badge">当前</span>
          </button>
        </template>

        <div class="block-title">全部项目</div>
        <button
          v-for="item in listProjects"
          :key="`project-${item.id}`"
          type="button"
          class="project-row"
          :class="{ 'is-current': Number(item.id) === Number(projectId) }"
          @click="select(item)"
        >
          <span class="row-name" :title="item.name">{{ item.name }}</span>
          <span v-if="Number(item.id) === Number(projectId)" class="row-badge">当前</span>
        </button>

        <div v-if="loading" class="list-state is-loading">加载中…</div>
        <div v-else-if="loadError" class="list-state is-error" role="button" tabindex="0" @click="load({ reset: true })" @keydown.enter="load({ reset: true })">
          加载失败，点击重试
        </div>
        <div v-else-if="showEmpty" class="list-state is-empty">
          {{ keyword ? '未找到匹配的项目' : '暂无可访问项目' }}
        </div>
      </div>
    </div>
  </el-popover>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { CaretBottom, Search } from '@element-plus/icons-vue'

import { getAccessibleProjects } from '@/api/project'
import { ROUTE_NAMES } from '@/router/nav'
import { useUserStore } from '@/stores/user'
import { clearAllRecent, pushRecent, readRecent } from '@/utils/navRecent'

const PAGE_SIZE = 50
const SEARCH_DEBOUNCE = 300
const SCROLL_THRESHOLD = 24

const props = defineProps({
  projectId: { type: [Number, String], default: null },
  projectName: { type: String, default: '' },
})

const router = useRouter()
const userStore = useUserStore()

const visible = ref(false)
const keyword = ref('')
const projects = ref([])
const total = ref(0)
const page = ref(1)
const loading = ref(false)
const loadError = ref(false)
const recentList = ref([])
const listRef = ref(null)

let debounceTimer = null
let requestToken = 0

const userId = computed(() => userStore.user?.id ?? null)
const displayName = computed(() => props.projectName || (props.projectId ? `项目 #${props.projectId}` : '选择项目'))
const hasMore = computed(() => projects.value.length < total.value)
const recentIds = computed(() => new Set(recentList.value.map((item) => Number(item.id))))
// 搜索态直接用服务端结果：最近块此时不渲染，再去重会把命中的最近项目从列表里抹掉
const listProjects = computed(() => {
  if (keyword.value) return projects.value
  return projects.value.filter((item) => !recentIds.value.has(Number(item.id)))
})
const showEmpty = computed(() => !projects.value.length)

const syncRecents = () => {
  recentList.value = readRecent(userId.value)
}

const load = async ({ reset = false } = {}) => {
  const token = requestToken + 1
  requestToken = token
  if (reset) page.value = 1
  loading.value = true
  loadError.value = false
  try {
    const res = await getAccessibleProjects({
      keyword: keyword.value.trim(),
      page: page.value,
      page_size: PAGE_SIZE,
    })
    if (token !== requestToken) return
    const rows = Array.isArray(res?.data?.results) ? res.data.results : []
    total.value = Number(res?.data?.total) || 0
    projects.value = reset ? rows : [...projects.value, ...rows]
  } catch {
    if (token !== requestToken) return
    loadError.value = true
    if (reset) {
      projects.value = []
      total.value = 0
    }
  } finally {
    if (token === requestToken) loading.value = false
  }
}

const loadMore = () => {
  if (loading.value || !hasMore.value) return
  page.value += 1
  load()
}

const onScroll = (event) => {
  const el = event?.target
  if (!el) return
  if (el.scrollTop + el.clientHeight >= el.scrollHeight - SCROLL_THRESHOLD) loadMore()
}

const onKeywordInput = () => {
  if (debounceTimer) clearTimeout(debounceTimer)
  debounceTimer = setTimeout(() => {
    debounceTimer = null
    load({ reset: true })
  }, SEARCH_DEBOUNCE)
}

const select = (project) => {
  const id = Number(project?.id)
  if (!Number.isFinite(id) || id <= 0) return
  pushRecent(userId.value, { id, name: project.name })
  syncRecents()
  visible.value = false
  router.push({ name: ROUTE_NAMES.projectOverview, params: { projectId: id } })
}

const open = () => {
  visible.value = true
  syncRecents()
}

const close = () => {
  visible.value = false
}

watch(userId, (uid) => {
  if (!uid) {
    // 登出清理：最近访问属于个人，换人/登出后不留痕
    clearAllRecent()
    recentList.value = []
    projects.value = []
    total.value = 0
    return
  }
  syncRecents()
  if (visible.value) load({ reset: true })
})

// 每次打开都重拉第一页（项目可能在别处新建/删除）；面板内滚动分页由 onScroll 触发
watch(visible, (value) => {
  if (!value) {
    if (debounceTimer) {
      clearTimeout(debounceTimer)
      debounceTimer = null
    }
    document.removeEventListener('keydown', onKeydown)
    return
  }
  document.addEventListener('keydown', onKeydown)
  syncRecents()
  load({ reset: true })
})

// el-popover 默认不响应 Esc：契约要求切换器可 Esc 关闭
const onKeydown = (event) => {
  if (event.key === 'Escape') {
    visible.value = false
  }
}

onBeforeUnmount(() => {
  if (debounceTimer) clearTimeout(debounceTimer)
  document.removeEventListener('keydown', onKeydown)
})

defineExpose({ open, close, load, loadMore })
</script>

<style scoped>
.switcher-trigger {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  max-width: 260px;
  padding: 6px 12px;
  border: 1px solid var(--ui-hairline);
  border-radius: var(--ui-radius);
  background: var(--ui-surface);
  color: var(--ui-text);
  font-size: 15px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}

.switcher-trigger:hover {
  background: var(--ui-tint);
  border-color: var(--ui-primary);
}

.trigger-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.trigger-caret {
  color: var(--ink-navy-3);
  flex: none;
}

.switcher-panel {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.switcher-list {
  max-height: 320px;
  overflow-y: auto;
  padding-right: 2px;
}

.block-title {
  padding: 6px 4px 4px;
  font-size: 12px;
  color: var(--meta);
  letter-spacing: 1px;
}

.project-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  padding: 7px 10px;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--ink-navy-2);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.project-row:hover {
  background: var(--ui-tint);
  color: var(--ui-primary);
}

.project-row.is-current {
  background: var(--ui-tint);
  color: var(--ui-primary);
  font-weight: 600;
}

.row-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.row-badge {
  flex: none;
  font-size: 11px;
  font-weight: 500;
  color: var(--ui-primary);
}

.list-state {
  padding: 14px 6px;
  font-size: 12px;
  text-align: center;
  color: var(--meta);
}

.list-state.is-error {
  color: var(--danger);
  cursor: pointer;
}

html.dark .switcher-trigger {
  background: var(--glass-bg-2);
  color: var(--fg);
}

html.dark .switcher-trigger:hover {
  background: var(--glass-bg);
}

html.dark .trigger-caret,
html.dark .block-title,
html.dark .list-state {
  color: var(--fg-2);
}

html.dark .project-row {
  color: var(--fg-2);
}

html.dark .project-row:hover,
html.dark .project-row.is-current {
  background: var(--glass-bg);
  color: var(--el-color-primary);
}
</style>
