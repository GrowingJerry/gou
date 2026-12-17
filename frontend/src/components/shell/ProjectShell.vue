<template>
  <!-- US-NAV-01 B1：项目壳（单条顶栏 + 子路由出口） -->
  <div class="project-shell" @focusin="ensureFocusVisible">
    <a class="shell-skip" href="#shell-main">跳至主要内容</a>
    <div class="shell-canvas">
      <el-header height="60px" class="shell-header">
      <div class="header-left">
        <ProjectSwitcher
          ref="switcherRef"
          :project-id="projectId"
          :project-name="meta?.name || ''"
        />
        <el-tooltip content="项目设置" placement="bottom">
          <button type="button" class="icon-btn gear-btn" aria-label="项目设置" @click="goSettings">
            <el-icon><Setting /></el-icon>
          </button>
        </el-tooltip>
      </div>

      <nav class="domain-nav" aria-label="主域导航">
        <button
          v-for="domain in MAIN_DOMAINS"
          :key="domain.key"
          type="button"
          class="domain-item"
          :class="{ 'is-active': domain.key === activeDomain }"
          :aria-current="domain.key === activeDomain ? 'page' : undefined"
          :data-domain="domain.key"
          @click="goDomain(domain)"
        >
          {{ domain.label }}
        </button>
      </nav>

      <div class="header-right">
        <AgentStatusIndicator v-if="state === 'ready'" :project-id="projectId" />
        <el-tooltip content="帮助中心" placement="bottom">
          <button type="button" class="icon-btn help-entry-btn aux-action" aria-label="帮助中心" @click="helpStore.open()">
            <el-icon><QuestionFilled /></el-icon>
          </button>
        </el-tooltip>
        <ThemeSwitcher class="aux-action" />
        <el-button text class="global-btn" @click="goGlobal">
          <el-icon><HomeFilled /></el-icon>
          返回大屏
        </el-button>
        <el-dropdown class="aux-action" @command="handleUserCommand">
          <span class="user-dropdown">
            {{ userStore.user?.username || '用户' }}
            <el-icon><CaretBottom /></el-icon>
          </span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="profile">个人中心</el-dropdown-item>
              <el-dropdown-item v-if="userStore.canManageUsers" :command="USER_MANAGEMENT_PATH">用户管理</el-dropdown-item>
              <el-dropdown-item v-if="userStore.user?.is_staff" command="aiProvider">
                AI Provider 设置
              </el-dropdown-item>
              <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-dropdown
          class="more-menu"
          trigger="click"
          popper-class="project-more-menu"
          @command="handleMoreCommand"
          @visible-change="handleMoreVisibility"
        >
          <button ref="moreTriggerRef" type="button" class="icon-btn more-trigger" aria-label="更多操作">
            <el-icon><MoreFilled /></el-icon>
          </button>
          <template #dropdown>
            <el-dropdown-menu @keydown.stop="handleMoreKeydown" @focusin="handleMoreFocusIn">
              <el-dropdown-item command="help">帮助中心</el-dropdown-item>
              <el-dropdown-item command="theme:light" divided>浅色主题</el-dropdown-item>
              <el-dropdown-item command="theme:dark">深色主题</el-dropdown-item>
              <el-dropdown-item command="theme:system">跟随系统</el-dropdown-item>
              <el-dropdown-item command="profile" divided>个人中心</el-dropdown-item>
              <el-dropdown-item v-if="userStore.canManageUsers" :command="USER_MANAGEMENT_PATH">用户管理</el-dropdown-item>
              <el-dropdown-item v-if="userStore.user?.is_staff" command="aiProvider">
                AI Provider 设置
              </el-dropdown-item>
              <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>
    </el-header>

    <main id="shell-main" class="shell-main" tabindex="-1">
      <ProjectStatePage
        v-if="state === 'forbidden' || state === 'not-found'"
        :state="state"
        :project-name="meta?.name || ''"
        @switch-project="openSwitcher"
      />

      <div v-else-if="state === 'error'" class="shell-error">
        <div class="skeleton-bar" />
        <div class="skeleton-bar" />
        <div class="skeleton-bar is-short" />
        <el-icon :size="26" class="error-icon"><WarningFilled /></el-icon>
        <p class="error-text">项目信息加载失败，请重试</p>
        <el-button type="primary" plain @click="retry">重试</el-button>
      </div>

      <router-view v-else-if="state === 'ready'" :key="childKey" />

      <div v-else class="shell-skeleton" aria-busy="true">
        <div class="skeleton-bar" />
        <div class="skeleton-bar" />
        <div class="skeleton-bar is-short" />
      </div>
    </main>
    </div>

    <BatchPickBar />
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { CaretBottom, HomeFilled, MoreFilled, QuestionFilled, Setting, WarningFilled } from '@element-plus/icons-vue'

import AgentStatusIndicator from '@/components/AgentStatusIndicator.vue'
import ThemeSwitcher from '@/components/ThemeSwitcher.vue'
import BatchPickBar from '@/components/shell/BatchPickBar.vue'
import ProjectStatePage from '@/components/shell/ProjectStatePage.vue'
import ProjectSwitcher from '@/components/shell/ProjectSwitcher.vue'
import { getProjectMeta } from '@/api/project'
import { isAuthUndetermined } from '@/api/request'
import {
  DOMAIN_OF_PATH, GLOBAL_TITLE, LOGIN_PATH, MAIN_DOMAINS, RETURN_TARGET, USER_MANAGEMENT_PATH,
  pageLabelOfPath, projectPath,
} from '@/router/nav'
import { useProjectStore } from '@/stores/project'
import { useShellStore } from '@/stores/shell'
import { useHelpStore } from '@/stores/help'
import { useUserStore } from '@/stores/user'
import { clearAllRecent, pushRecent, removeRecent } from '@/utils/navRecent'
import { setThemeMode } from '@/utils/theme'

const route = useRoute()
const router = useRouter()
const projectStore = useProjectStore()
const shellStore = useShellStore()
const helpStore = useHelpStore()
const userStore = useUserStore()

const switcherRef = ref(null)
const moreTriggerRef = ref(null)
const state = ref('loading')
const meta = ref(null)

const projectId = computed(() => {
  const id = Number(route.params.projectId)
  return Number.isFinite(id) && id > 0 ? id : null
})

// 项目切换靠这份 key 让子路由整棵重挂载，丢弃上一项目的组件内存态
const childKey = computed(() => `${projectId.value}:${shellStore.generation}`)

const activeDomain = computed(() => DOMAIN_OF_PATH(route.path))

let loadSeq = 0
let disposed = false

// 卸载或换项目后迟到的 meta 响应一律丢弃：不改标题、不跳登录、不写壳状态
const isStaleLoad = (seq) => disposed || seq !== loadSeq

const setTitle = () => {
  if (disposed) return
  const name = meta.value?.name
  const label = pageLabelOfPath(route.path)
  document.title = name && label ? `${name}·${label}` : (name || GLOBAL_TITLE)
}

const setGlobalTitle = () => {
  document.title = GLOBAL_TITLE
}

const goLogin = () => {
  if (disposed) return
  router.replace({ path: LOGIN_PATH, query: { redirect: route.fullPath } })
}

const loadMeta = async (id) => {
  if (disposed) return
  const seq = loadSeq + 1
  loadSeq = seq
  meta.value = null
  if (!id) {
    state.value = 'not-found'
    setGlobalTitle()
    return
  }
  state.value = 'loading'
  try {
    const res = await getProjectMeta(id)
    if (isStaleLoad(seq)) return
    meta.value = res?.data || null
    shellStore.setMeta(id, meta.value)
    state.value = 'ready'
    if (userStore.user?.id && meta.value?.name) {
      pushRecent(userStore.user.id, { id, name: meta.value.name })
    }
    setTitle()
  } catch (err) {
    if (isStaleLoad(seq)) return
    const status = err?.response?.status
    if (status === 404) {
      shellStore.markUnavailable(id, 'not-found')
      removeRecent(userStore.user?.id, id)
      state.value = 'not-found'
      setGlobalTitle()
      return
    }
    if (status === 403) {
      // 403 可能是「会话过期」也可能是「无权访问」：拉一次用户态分流
      try {
        await userStore.fetchCurrentUser()
      } catch (e) {
        if (isStaleLoad(seq)) return
        if (isAuthUndetermined(e)) {
          // 会话无法判定：保留 URL 落到可重试错误骨架，不把可能已登录的用户踢到登录页
          state.value = 'error'
          setGlobalTitle()
          return
        }
        goLogin()
        return
      }
      if (isStaleLoad(seq)) return
      shellStore.markUnavailable(id, 'forbidden')
      removeRecent(userStore.user?.id, id)
      state.value = 'forbidden'
      setGlobalTitle()
      return
    }
    // 5xx/超时：保留 URL，骨架 + 重试
    state.value = 'error'
    setGlobalTitle()
  }
}

const retry = () => {
  loadMeta(projectId.value)
}

const openSwitcher = () => {
  switcherRef.value?.open()
}

const goDomain = (domain) => {
  router.push({ path: projectPath(projectId.value, domain.segment), query: route.query })
}

const goSettings = () => {
  router.push({ path: projectPath(projectId.value, 'settings'), query: route.query })
}

const goGlobal = () => {
  router.push(RETURN_TARGET)
}

const handleUserCommand = async (command) => {
  if (command === 'logout') {
    if (!await userStore.logout()) return
    clearAllRecent()
    // 整页硬跳：清空 pinia/定时器等内存态，守卫以全新状态判定
    window.location.href = '/login'
  } else if (command === USER_MANAGEMENT_PATH) {
    router.push(USER_MANAGEMENT_PATH)
  } else if (command === 'aiProvider') {
    router.push('/settings/ai-provider')
  }
}

const moreMenuItems = () => [...document.querySelectorAll(
  '.project-more-menu .el-dropdown-menu__item:not(.is-disabled)',
)]

const handleMoreVisibility = (visible) => {
  if (visible) {
    setTimeout(() => moreMenuItems()[0]?.focus(), 0)
    return
  }
  nextTick(() => moreTriggerRef.value?.focus({ preventScroll: true }))
}

const handleMoreFocusIn = (event) => {
  if (event.target?.classList?.contains('el-dropdown-menu')) moreMenuItems()[0]?.focus()
}

const handleMoreKeydown = (event) => {
  if (!['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) return
  const items = moreMenuItems()
  if (!items.length) return
  const current = Math.max(items.indexOf(document.activeElement), 0)
  if (event.key === 'Enter') {
    event.preventDefault()
    items[current].click()
    return
  }
  event.preventDefault()
  const delta = event.key === 'ArrowDown' ? 1 : -1
  const next = Math.min(Math.max(current + delta, 0), items.length - 1)
  items[next].focus()
}

const handleMoreCommand = (command) => {
  if (command.startsWith('theme:')) {
    setThemeMode(command.slice('theme:'.length))
  } else if (command === 'help') {
    helpStore.open()
  } else {
    handleUserCommand(command)
  }
}

const ensureFocusVisible = (event) => {
  event.target?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
}

watch(projectId, (id, prev) => {
  if (!id) {
    shellStore.clearAll()
    state.value = 'not-found'
    setGlobalTitle()
    return
  }
  if (prev) shellStore.clearProject(prev)
  // 切项目：清 meta + 代次 +1，子页与在途请求按代次失效
  shellStore.clearAll()
  shellStore.bumpGeneration()
  projectStore.setLastProject(id)
  loadMeta(id)
}, { immediate: true })

watch(() => route.path, () => {
  if (state.value === 'ready') setTitle()
})

onBeforeUnmount(() => {
  disposed = true
  loadSeq += 1
  setGlobalTitle()
})
</script>

<style scoped>
.project-shell {
  height: 100vh;
  display: flex;
  flex-direction: column;
  min-width: 0;
  height: 100dvh;
  overflow: hidden;
  color: var(--ui-text);
  background: var(--ui-canvas);
  font: var(--ui-body)/var(--ui-leading) var(--ui-font);
}

.shell-canvas {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.shell-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex: none;
  background: var(--ui-chrome-bg);
  -webkit-backdrop-filter: var(--ui-chrome-filter);
  backdrop-filter: var(--ui-chrome-filter);
  border-bottom: 1px solid var(--ui-hairline);
  padding: 0 20px;
}

.header-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.header-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
}

.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  padding: 0;
  border: none;
  border-radius: 8px;
  background: transparent;
  color: var(--ui-muted);
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.icon-btn:hover {
  background: var(--ui-tint);
  color: var(--ui-primary);
}

.domain-nav {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
}

.domain-item {
  padding: 6px 14px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--ui-muted);
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.domain-item:hover {
  background: var(--ui-tint);
  color: var(--ui-primary);
}

.domain-item.is-active {
  background: var(--ui-tint);
  color: var(--ui-primary);
  font-weight: 600;
  box-shadow: inset 0 0 0 1px var(--ui-hairline);
}

.global-btn {
  color: var(--ui-muted);
}

.user-dropdown {
  display: flex;
  align-items: center;
  gap: 4px;
  cursor: pointer;
  padding: 6px 12px;
  border-radius: 8px;
  color: var(--ui-text);
  transition: background 0.15s;
}

.user-dropdown:hover {
  background: var(--ui-tint);
}

.more-menu {
  display: none;
}

@media (max-width: 1100px) {
  .header-right .aux-action {
    display: none;
  }

  .header-right .more-menu {
    display: inline-flex;
  }

  .domain-item {
    padding: 6px 10px;
  }
}

.shell-main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow-x: visible;
  overflow-y: auto;
  padding: 20px;
  background: transparent;
}

.shell-main :deep(.el-card) {
  border-radius: var(--ui-panel-radius);
  border: 1px solid var(--ui-hairline);
  background: var(--ui-surface);
  box-shadow: var(--ui-shadow);
}

.shell-main :deep(.el-card__header) {
  border-bottom-color: var(--glass-border);
  background: transparent;
}

.shell-skeleton,
.shell-error {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 28px;
}

.skeleton-bar {
  width: 100%;
  height: 44px;
  border-radius: 12px;
  background: linear-gradient(90deg, var(--ui-subtle), var(--ui-surface), var(--ui-subtle));
  background-size: 200% 100%;
  animation: skeleton-shimmer 1.4s ease-in-out infinite;
}

.skeleton-bar.is-short {
  width: 60%;
}

@keyframes skeleton-shimmer {
  0% { background-position: 130% 0; }
  100% { background-position: -30% 0; }
}

.error-icon {
  color: var(--warn);
}

.error-text {
  margin: 0;
  font-size: 14px;
  color: var(--ink-navy-3);
}

@media (max-width: 719px) {
  .shell-header { display: grid; grid-template-columns: minmax(0, 1fr) auto; height: auto; padding: var(--space-2); gap: var(--space-1); }
  .header-left { min-width: 0; }
  .header-left :deep(.switcher-trigger) { min-width: 0; max-width: 100%; }
  .header-right { gap: 0; }
  .domain-nav { grid-column: 1 / -1; grid-row: 2; display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .domain-item, .icon-btn { min-height: var(--ui-control); }
  .domain-item { padding: var(--space-1); }
  .shell-main { padding: var(--space-2); }
  .global-btn { padding-inline: var(--space-1); }
  .header-right :deep(.agent-label) { display: none; }
}
</style>
