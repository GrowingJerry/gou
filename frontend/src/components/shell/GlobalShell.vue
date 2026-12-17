<template>
  <!-- US-NAV-01 B1 建壳；US-NAV-02 B2 启用左菜单两项（汇总/工作台），顶栏与内容出口不变 -->
  <div class="global-shell">
    <a class="shell-skip" href="#shell-main">跳至主要内容</a>
    <el-header height="60px" class="shell-header">
      <div class="header-left">
        <div class="brand-badge">QA</div>
        <span class="shell-title">测试管理平台</span>
      </div>
      <div class="header-right">
        <el-tooltip content="帮助中心" placement="bottom">
          <el-button text circle class="help-entry-btn" aria-label="帮助中心" @click="helpStore.open()">
            <el-icon><QuestionFilled /></el-icon>
          </el-button>
        </el-tooltip>
        <ThemeSwitcher />
        <el-button text class="portal-btn" @click="goPortal">
          <el-icon><ArrowLeft /></el-icon>
          返回门户
        </el-button>
        <el-dropdown @command="handleUserCommand">
          <span class="user-dropdown">
            {{ userStore.user?.username || '用户' }}
            <el-icon><CaretBottom /></el-icon>
          </span>
          <template #dropdown>
            <el-dropdown-menu>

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

    <div class="shell-body">
      <aside class="shell-aside">
        <nav class="nav-list" aria-label="全局导航">
          <button
            v-for="item in NAV_ITEMS"
            :key="item.key"
            type="button"
            class="nav-item"
            :class="{ 'is-active': activeKey === item.key }"
            :data-nav="item.key"
            :aria-current="activeKey === item.key ? 'page' : null"
            @click="goNav(item.path)"
          >
            <el-icon class="nav-icon"><component :is="item.icon" /></el-icon>
            <span>{{ item.label }}</span>
          </button>
        </nav>
      </aside>

      <main id="shell-main" class="shell-main" tabindex="-1">
        <router-view />
      </main>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, CaretBottom, Odometer, QuestionFilled, Tickets } from '@element-plus/icons-vue'

import { modules } from '@/views/platform/catalog'
import ThemeSwitcher from '@/components/ThemeSwitcher.vue'
import { GLOBAL_TITLE, PORTAL_TARGET, USER_MANAGEMENT_PATH } from '@/router/nav'
import { useHelpStore } from '@/stores/help'
import { useUserStore } from '@/stores/user'
import { clearAllRecent } from '@/utils/navRecent'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const helpStore = useHelpStore()

const NAV_ITEMS = [
  ...modules.map(m => ({key:m.path.slice(1),label:m.title,path:m.path,icon:Tickets})),
  { key: 'overview', label: 'UI 自动化', path: '/ui-auto/overview', icon: Odometer },
  { key: 'workbench', label: '最近执行', path: '/ui-auto/workbench', icon: Tickets },
]

// 只按精确路径高亮：/ui-auto/projects 等兜底页允许无高亮
const activeKey = computed(() => {
  const path = String(route.path || '').replace(/\/+$/, '')
  return NAV_ITEMS.find((item) => item.path === path)?.key || ''
})

const goNav = (path) => {
  router.push(route.query.project && modules.some(m=>m.path===path)?{path,query:{project:route.query.project}}:path)
}

// 全局页不带项目上下文：挂载与离开都写回全局标题，避免残留 frontend 或上一个项目名
onMounted(() => {
  document.title = GLOBAL_TITLE
})

onBeforeUnmount(() => {
  document.title = GLOBAL_TITLE
})

const goPortal = () => {
  router.push(PORTAL_TARGET)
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
</script>

<style scoped>
.global-shell {
  height: 100vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  height: 100dvh;
  background: var(--ui-canvas);
  color: var(--ui-text);
  font: var(--ui-body)/var(--ui-leading) var(--ui-font);
}

.shell-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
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
  gap: 12px;
}

.brand-badge {
  width: 30px;
  height: 30px;
  border-radius: 9px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  font-weight: 700;
  background: var(--ui-primary);
  color: var(--ui-on-primary);
  box-shadow: var(--ui-shadow);
}

.shell-title {
  font-size: 17px;
  font-weight: 700;
  letter-spacing: 0.5px;
  color: var(--ui-text);
}

.header-right {
  display: flex;
  align-items: center;
  gap: 6px;
}

.help-entry-btn {
  color: var(--ui-muted);
}

.portal-btn {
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

.shell-body {
  flex: 1;
  min-height: 0;
  display: flex;
  align-items: stretch;
}

.shell-aside {
  flex: none;
  width: 180px;
  padding: 14px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  overflow-y: auto;
  border-right: 1px solid var(--glass-border);
  background: var(--ui-subtle);
  backdrop-filter: blur(var(--glass-blur)) saturate(170%);
  -webkit-backdrop-filter: blur(var(--glass-blur)) saturate(170%);
}

.nav-list {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.nav-item {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 9px 12px;
  border: none;
  border-radius: 10px;
  background: transparent;
  color: var(--ui-muted);
  font-size: 14px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.nav-item:hover {
  background: var(--ui-tint);
  color: var(--ui-primary);
}

.nav-item.is-active {
  background: var(--ui-tint);
  color: var(--ui-primary);
  font-weight: 600;
  box-shadow: inset 0 0 0 1px rgba(59, 130, 246, 0.22);
}

.nav-icon {
  font-size: 16px;
}

.shell-main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  padding: 20px;
  overflow-y: auto;
  background: transparent;
}

@media (max-width:700px){.shell-aside{width:70px;padding:8px 3px}.nav-item{font-size:12px;padding:7px 4px}.nav-icon{display:none}.shell-main{padding:8px}.shell-title{font-size:14px}.brand-badge,.portal-btn{display:none}}
</style>
