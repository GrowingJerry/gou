<template>
  <div class="portal-page">
    <header class="portal-nav">
      <div class="portal-width nav-inner">
        <div class="brand">
          <span class="brand-mark"><WorkspaceIcon name="layers-2" /></span>
          <div class="brand-text"><b>测试管理平台</b><span lang="en">Test Management Platform</span></div>
        </div>
        <div class="nav-actions">
          <span v-if="userStore.isLoggedIn" class="session-state">已登录</span>
          <button type="button" class="nav-action" aria-label="帮助中心" title="帮助中心" @click="helpStore.open()">
            <WorkspaceIcon name="book-open-check" /><span>帮助中心</span>
          </button>
          <el-dropdown v-if="userStore.canManageUsers" trigger="click" :popper-options="menuPosition" @command="path => router.push(path)">
            <button type="button" class="nav-action" :aria-label="`账户菜单：${userStore.user.username}`" title="账户菜单">
              <WorkspaceIcon name="contact" /><span>账户</span><WorkspaceIcon name="chevron-down" class="caret" />
            </button>
            <template #dropdown>
              <el-dropdown-menu><el-dropdown-item :command="USER_MANAGEMENT_PATH">用户管理</el-dropdown-item></el-dropdown-menu>
            </template>
          </el-dropdown>
          <ThemeSwitcher :popper-options="menuPosition" />
        </div>
      </div>
    </header>

    <main>
      <div class="portal-banner">
        <div class="portal-width banner-inner">
          <div class="banner-copy">
            <h1>测试工作台</h1>
            <div class="banner-meta">
              <span><WorkspaceIcon name="calendar-days" />{{ dateText }}</span>
              <time class="clock" :datetime="clockText"><WorkspaceIcon name="clock" />{{ clockText }}</time>
            </div>
          </div>
          <img class="banner-art" src="@/assets/field-verification.webp" width="1440" height="516" alt="">
        </div>
      </div>

      <section class="portal-width directory" aria-labelledby="systems-heading">
        <div v-if="route.query.userAccess === 'denied' || route.query.userAccess === 'unverified'" class="access-notice" role="alert">
          <WorkspaceIcon name="circle-alert" />
          <span v-if="route.query.userAccess === 'denied'">当前账号无权管理用户。</span>
          <span v-else>无法确认用户管理权限。<router-link :to="USER_MANAGEMENT_PATH">重新验证</router-link></span>
        </div>
        <div class="directory-heading">
          <h2 id="systems-heading">子系统入口</h2>
          <span>{{ portalNodes.length }} 个系统已启用</span>
        </div>
        <ul class="card-grid">
          <li v-for="node in portalNodes" :key="node.route">
            <router-link :to="node.route" class="portal-card" :aria-labelledby="`title-${node.icon}`"
              :aria-describedby="`desc-${node.icon}`" @click.exact="showToast(node.name)">
              <span class="card-icon"><WorkspaceIcon :name="node.icon" /></span>
              <span class="card-copy">
                <strong :id="`title-${node.icon}`" class="card-name">{{ node.name }}</strong>
                <span :id="`desc-${node.icon}`" class="card-desc">{{ node.desc }}</span>
              </span>
              <WorkspaceIcon name="arrow-right" class="card-arrow" />
            </router-link>
          </li>
        </ul>
      </section>
    </main>
    <div class="glass-toast" :class="{ show: toastText }" role="status" aria-live="polite">{{ toastText }}</div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import ThemeSwitcher from '@/components/ThemeSwitcher.vue'
import WorkspaceIcon from '@/components/WorkspaceIcon.vue'
import { USER_MANAGEMENT_PATH } from '@/router/nav'
import { useHelpStore } from '@/stores/help'
import { useUserStore } from '@/stores/user'

const router = useRouter()
const route = useRoute()
const userStore = useUserStore()
const helpStore = useHelpStore()
const menuPosition = { strategy: 'fixed' }

const portalNodes = [
  { route: '/ui-auto', name: 'UI自动化平台', icon: 'monitor-check', desc: '用例录制、自动执行与自愈报告' },
  { route: '/api-test', name: '接口测试平台', icon: 'braces', desc: '接口编排、环境管理与执行报告' },
  { route: '/perf-test', name: '轻量冒烟负载', icon: 'gauge', desc: '对授权目标做短时 GET 采样，查看延迟与错误率' },
  { route: '/project-management', name: '测试管理平台', icon: 'clipboard-list', desc: '用例计划、数据工厂与文档协作' },
]

const now = ref(new Date())
const dateFormat = new Intl.DateTimeFormat('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'long' })
const timeFormat = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' })
const dateText = computed(() => dateFormat.format(now.value))
const clockText = computed(() => timeFormat.format(now.value))
let clockTimer
let toastTimer
const toastText = ref('')
function showToast(name) {
  clearTimeout(toastTimer)
  toastText.value = `正在进入 ${name}…`
  toastTimer = setTimeout(() => { toastText.value = '' }, 2200)
}
onMounted(() => {
  document.title = '测试工作台 · 测试管理平台'
  clockTimer = setInterval(() => { now.value = new Date() }, 1000)
})
onBeforeUnmount(() => {
  clearInterval(clockTimer)
  clearTimeout(toastTimer)
})
</script>

<style scoped>
.portal-page, .portal-page * { box-sizing: border-box; }
.portal-page {
  min-height: 100vh;
  min-height: 100svh;
  background: var(--ui-canvas);
  color: var(--ui-text);
  font: var(--ui-body)/var(--ui-leading) var(--ui-font);
}
.portal-width { width: min(calc(100% - 2 * var(--space-8)), 70rem); margin-inline: auto; }
.portal-nav {
  background: var(--ui-chrome-bg);
  border-bottom: 1px solid var(--ui-hairline);
  -webkit-backdrop-filter: var(--ui-chrome-filter);
  backdrop-filter: var(--ui-chrome-filter);
}
.nav-inner, .brand, .nav-actions, .nav-action, .banner-meta, .banner-meta > *, .directory-heading, .access-notice {
  display: flex;
  align-items: center;
}
.nav-inner { min-height: 68px; justify-content: space-between; gap: var(--space-4); }
.brand { gap: var(--space-3); }
.brand-mark {
  width: 40px; height: 40px; flex: none; display: grid; place-items: center;
  background: var(--ui-primary); color: var(--ui-on-primary); border-radius: var(--ui-dialog-radius);
}
.brand-mark svg { width: 24px; height: 24px; }
.brand-text { display: grid; line-height: 1.3; }
.brand-text b { font-size: var(--ui-section); font-weight: 650; }
.brand-text span, .directory-heading > span { font-size: var(--ui-caption); color: var(--ui-muted); }
.nav-actions { gap: var(--space-2); }
.session-state { color: var(--ui-success); margin-inline-end: var(--space-4); font-size: var(--ui-caption); }
.session-state::before {
  content: ''; display: inline-block; vertical-align: .12em; width: 6px; height: 6px;
  margin-inline-end: var(--space-2); border-radius: var(--radius-pill); background: currentColor;
}
.nav-action, .portal-nav :deep(.theme-btn) {
  min-height: var(--ui-control); min-width: var(--ui-control);
  border: 0; border-radius: var(--ui-radius); background: transparent; color: var(--ui-muted); cursor: pointer;
}
.nav-action { justify-content: center; gap: var(--space-2); padding-inline: var(--space-2); font: inherit; }
.nav-action svg { width: 18px; height: 18px; }
.nav-action .caret { width: 14px; height: 14px; }
.nav-action:hover, .portal-nav :deep(.theme-btn:hover) { background: var(--ui-tint); color: var(--ui-primary); }

.portal-banner { background: var(--ui-banner); color: var(--ui-banner-title); }
.banner-inner {
  position: relative; isolation: isolate; display: flex; align-items: center;
  min-height: 176px; padding-block: var(--space-8); background: var(--ui-banner);
}
.banner-copy { position: relative; z-index: 1; width: 52%; }
.banner-copy h1 { margin: 0; color: inherit; font-size: 2rem; line-height: 1.25; font-weight: 650; letter-spacing: 0; }
.banner-meta { flex-wrap: wrap; gap: var(--space-1) var(--space-4); margin-top: var(--space-4); color: var(--ui-banner-meta); }
.banner-meta > * { gap: var(--space-2); }
.banner-meta svg { width: 16px; height: 16px; }
.clock { font-variant-numeric: tabular-nums; }
.banner-art {
  position: absolute; inset: 0 0 0 auto; margin-block: auto;
  width: 45%; height: 100%; object-fit: contain; object-position: right center;
  filter: grayscale(1) invert(1) contrast(1.2); mix-blend-mode: screen;
  pointer-events: none;
}
.directory { padding-block: var(--space-8) var(--space-12); }
.directory-heading { justify-content: space-between; gap: var(--space-3); margin-bottom: var(--space-4); }
.directory-heading h2 { margin: 0; font-size: var(--ui-section); font-weight: 600; }
.card-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-4); margin: 0; padding: 0; list-style: none; }
.portal-card {
  display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: var(--space-4); align-items: center;
  min-height: 120px; height: 100%; padding: var(--space-6);
  border: 1px solid var(--ui-hairline); border-radius: var(--ui-panel-radius);
  background: var(--ui-surface); color: var(--ui-text); text-decoration: none; box-shadow: var(--ui-shadow);
}
.card-icon {
  display: grid; place-items: center; width: 48px; height: 48px;
  border-radius: var(--ui-dialog-radius); background: var(--ui-tint); color: var(--ui-primary);
}
.card-icon svg { width: 26px; height: 26px; }
.card-copy { display: grid; gap: var(--space-1); }
.card-name { font-size: var(--ui-section); line-height: 1.4; font-weight: 600; }
.card-desc { color: var(--ui-muted); line-height: 1.5; }
.card-arrow { width: 20px; height: 20px; color: var(--ui-primary); }
@media (hover: hover) {
  .portal-card:hover { border-color: var(--ui-primary); }
  .portal-card:hover .card-name { color: var(--ui-primary); }
}
.portal-page :is(a, button):focus-visible, .portal-nav :deep(.theme-btn:focus-visible) {
  outline: 2px solid var(--ui-focus); outline-offset: 3px;
}
.access-notice {
  gap: var(--space-2); padding: var(--space-3) var(--space-4); margin-bottom: var(--space-4);
  background: var(--ui-warning-bg); color: var(--ui-warning); border-radius: var(--ui-radius);
}
.access-notice a { color: inherit; text-decoration: underline; }
@media (prefers-reduced-motion: no-preference) {
  .portal-card { transition: border-color var(--motion-fast); }
  .card-arrow { transition: transform var(--motion-fast) var(--ease-standard); }
}
@media (hover: hover) and (prefers-reduced-motion: no-preference) {
  .portal-card:hover .card-arrow { transform: translateX(3px); }
}
@media (max-width: 720px) {
  .portal-width { width: calc(100% - 2 * var(--space-4)); }
  .card-grid { grid-template-columns: minmax(0, 1fr); gap: var(--space-3); }
  .portal-card { min-height: 92px; padding: var(--space-4); }
  .banner-inner { min-height: 144px; }
  .directory { padding-block: var(--space-6); }
}
@media (max-width: 520px) {
  .nav-inner { min-height: 60px; gap: var(--space-1); }
  .brand { gap: var(--space-2); }
  .brand-mark { width: 32px; height: 32px; }
  .brand-mark svg { width: 20px; height: 20px; }
  .brand-text b { font-size: 1rem; }
  .brand-text span, .session-state, .nav-action span, .nav-action .caret { display: none; }
  .nav-actions { gap: 0; }
  .banner-inner { min-height: 128px; padding-block: var(--space-5); }
  .banner-copy { width: 62%; }
  .banner-copy h1 { font-size: 1.5rem; }
  .banner-meta { font-size: var(--ui-caption); margin-top: var(--space-2); }
  .banner-art { width: 36%; }
  .portal-card { gap: var(--space-3); }
  .card-icon { width: 40px; height: 40px; }
  .card-name { font-size: 1rem; }
}
@media (forced-colors: active) {
  .banner-art { visibility: hidden; }
  .portal-card { border-color: LinkText; }
}
</style>
