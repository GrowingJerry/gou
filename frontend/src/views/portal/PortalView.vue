<template>
  <div class="portal-page">
    <header class="portal-nav">
      <div class="portal-width nav-inner">
        <div class="brand">
          <span class="brand-mark"><OrbitMark /></span>
          <div class="brand-text"><b lang="en">TESTHUB</b><span>测试管理平台</span></div>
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

    <main class="portal-width">
      <Filament class="portal-art" :focus="activeSystem" />
      <div class="portal-banner">
        <div class="banner-copy">
          <h1>测试工作台</h1>
          <nav class="banner-links" aria-label="个人工作">
            <router-link :view-transition="canTransition" to="/workspace">进入项目工作台 <WorkspaceIcon name="arrow-right" /></router-link>
            <router-link :view-transition="canTransition" to="/my-todos"><WorkspaceIcon name="clipboard-list" />我的待办</router-link>
            <router-link :view-transition="canTransition" to="/workspace?tab=records"><WorkspaceIcon name="calendar-days" />工作记录</router-link>
          </nav>
        </div>
      </div>

      <section class="directory" aria-labelledby="systems-heading">
        <div v-if="route.query.userAccess === 'denied' || route.query.userAccess === 'unverified'" class="access-notice" role="alert">
          <WorkspaceIcon name="circle-alert" />
          <span v-if="route.query.userAccess === 'denied'">当前账号无权管理用户。</span>
          <span v-else>无法确认用户管理权限。<router-link :to="USER_MANAGEMENT_PATH">重新验证</router-link></span>
        </div>
        <h2 id="systems-heading">子系统入口</h2>
        <ul class="modules">
          <li v-for="(node,index) in portalNodes" :key="node.route">
            <router-link :view-transition="canTransition" :to="node.route" class="portal-card" :aria-labelledby="`title-${node.icon}`"
              :aria-describedby="`desc-${node.icon}`" @click.exact="showToast(node.name)"
              @focus="activeSystem=index" @blur="activeSystem=-1" @mouseenter="activeSystem=index" @mouseleave="activeSystem=-1">
              <WorkspaceIcon class="module-icon" :name="node.icon" />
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
import Filament from '@/components/particles/Filament.vue'
import OrbitMark from '@/components/OrbitMark.vue'
import { onBeforeUnmount, onMounted, ref } from 'vue'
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

const activeSystem = ref(-1)
const motion = window.matchMedia?.('(prefers-reduced-motion: no-preference)')
const canTransition = ref(!!motion?.matches)
function updateMotion(event) {
  canTransition.value = event.matches
}
const portalNodes = [
  { route: '/ui-auto', name: 'UI自动化平台', icon: 'monitor-check', desc: '用例录制、自动执行与自愈报告' },
  { route: '/api-test', name: '接口测试平台', icon: 'braces', desc: '接口编排、环境管理与执行报告' },
  { route: '/perf-test', name: '轻量冒烟负载', icon: 'gauge', desc: '授权目标的延迟与错误率采样' },
  { route: '/project-management', name: '测试管理平台', icon: 'clipboard-list', desc: '用例计划、数据工厂与文档协作' },
]

let toastTimer
const toastText = ref('')
function showToast(name) {
  clearTimeout(toastTimer)
  toastText.value = `正在进入 ${name}…`
  toastTimer = setTimeout(() => { toastText.value = '' }, 2200)
}
onMounted(() => {
  document.title = '测试工作台 · 测试管理平台'
  motion?.addEventListener?.('change', updateMotion)
})
onBeforeUnmount(() => {
  motion?.removeEventListener?.('change', updateMotion)
  clearTimeout(toastTimer)
})
</script>

<style scoped>
.portal-page,.portal-page * { box-sizing:border-box; }
.portal-page {
  min-height:100svh; overflow:clip; color:var(--ui-text);
  background:radial-gradient(ellipse at 79% 50%,var(--ui-tint),transparent 58%),var(--ui-surface);
  font:var(--ui-body)/var(--ui-leading) var(--ui-font);
}
.portal-width { width:min(86%,1360px); margin-inline:auto; }
.nav-inner,.brand,.nav-actions,.nav-action,.session-state,.brand-text,.banner-links,.banner-links a,.portal-card,.access-notice {
  display:flex; align-items:center;
}
.nav-inner { min-height:84px; justify-content:space-between; gap:10px; }
.brand { gap:10px; }
.brand-mark { display:grid; place-items:center; color:var(--ui-primary); }
.brand-mark svg { width:38px; height:38px; }
.brand-text { gap:16px; }
.brand-text b { font:740 21px/1.3 'Segoe UI',sans-serif; letter-spacing:.125em; }
.brand-text span { border-left:1px solid var(--ui-line); padding-left:16px; font-weight:540; color:var(--ui-muted); }
.nav-actions { gap:7px; }
.nav-action,.portal-nav :deep(.theme-btn) {
  border:none; font:inherit; background:none; cursor:pointer; color:var(--ui-muted);
  min-width:40px; min-height:40px; border-radius:9px;
}
.nav-action { justify-content:center; padding-inline:11px; gap:7px; }
.nav-action svg { width:17px; height:17px; }
.nav-action .caret { width:13px; }
.nav-action:hover,.portal-nav :deep(.theme-btn:hover) { color:var(--ui-text); background:var(--ui-tint); }
.session-state { font-size:13px; gap:7px; margin-right:14px; color:var(--ui-muted); }
.session-state::before { content:''; width:7px; height:7px; background:var(--ui-success); border-radius:50%; }
main { min-height:calc(100svh - 84px); position:relative; display:grid; grid-template-columns:43% minmax(0,1fr);
  grid-template-rows:auto auto; align-content:center; gap:clamp(38px,7vh,74px) 0; padding-block:38px max(55px,9vh); }
.portal-banner,.directory { grid-column:1; position:relative; }
.portal-art { position:absolute; width:64%; height:min(56vw,96%,890px); top:47%; right:-7%; transform:translateY(-50%); }
.banner-copy h1 { margin:0 0 32px; font-size:clamp(48px,5.05vw,80px); letter-spacing:-.035em; font-weight:670; line-height:1.16; }
.banner-links { gap:clamp(14px,2vw,30px); flex-wrap:wrap; }
.banner-links a { min-height:48px; gap:8px; font-size:15px; font-weight:570; text-decoration:none; color:var(--ui-text); }
.banner-links a:first-child { gap:20px; padding:0 20px; background:var(--ui-brand); color:white; border-radius:12px; }
.banner-links svg { width:18px; height:18px; }
.banner-links a:hover { color:var(--ui-primary); }
.banner-links a:first-child:hover { color:white; background:#173ab0; }
.directory h2 { margin:0 0 8px; color:var(--ui-muted); font-size:14px; font-weight:530; }
.modules { padding:0; list-style:none; margin:0; }
.modules li { border-bottom:1px solid var(--ui-line); }
.portal-card { min-height:clamp(63px,9vh,85px); gap:18px; color:var(--ui-text); text-decoration:none; padding:10px 0; }
.module-icon { flex:none; width:23px; height:23px; color:var(--ui-primary); stroke-width:1.6; }
.card-copy { display:flex; align-items:baseline; gap:20px; flex:1; }
.card-name { font-size:17px; font-weight:610; min-width:7em; }
.card-desc { font-size:13px; color:var(--ui-muted); }
.card-arrow { margin-left:auto; width:19px; height:19px; color:var(--ui-muted); transform:rotate(-38deg); }
.portal-card:is(:hover,:focus-visible) :is(.card-name,.card-arrow) { color:var(--ui-primary); }
.access-notice { padding:12px 0; color:var(--ui-danger); gap:8px; }
.access-notice svg { width:18px; }
.portal-page :is(a,button):focus-visible { outline:2px solid var(--ui-keyboard-focus); outline-offset:3px; }
@media(prefers-reduced-motion:no-preference) {
  .portal-page { view-transition-name:portal-launch; }
  .card-arrow,.banner-links a,.portal-card { transition:transform .22s var(--ui-ease),color .2s,background .2s; }
  .portal-card:is(:hover,:focus-visible) .card-arrow { transform:rotate(0); }
  .portal-card:hover,.banner-links a:first-child:hover { transform:translateX(4px); }
  .banner-links a:active { transform:scale(.98); }
}
@media(max-width:1230px) {
  main { grid-template-columns:46% 1fr; }
  .portal-width { width:90%; }
  .card-copy { display:grid; gap:2px; }
  .banner-links { gap:14px; }
  .banner-links a { font-size:14px; }
  .banner-links a:first-child { padding-inline:14px; gap:10px; }
}
@media(max-width:940px) {
  main { grid-template-columns:50% 1fr; }
  .banner-links a:not(:first-child) svg,.brand-text span,.session-state { display:none; }
}
@media(max-width:750px) {
  .nav-inner { min-height:65px; }
  .nav-actions { gap:0; }
  .nav-action span,.nav-action .caret { display:none; }
  .brand-text b { font-size:17px; }
  .brand-mark svg { width:30px; height:30px; }
  .brand { gap:6px; }
  .portal-width { max-width:520px; }
  main { min-height:0; display:flex; flex-direction:column; gap:0; padding-block:0 32px; }
  .portal-art { position:static; align-self:center; transform:none; width:100%; height:clamp(205px,32vh,355px); }
  .banner-copy h1 { font-size:36px; text-align:center; margin:6px 0 20px; }
  .banner-links { justify-content:center; gap:18px; }
  .banner-links a { min-height:44px; }
  .directory { margin-top:32px; }
  .portal-card { min-height:67px; padding:10px 0; gap:14px; }
  .card-name { font-size:16px; }
  .card-desc { font-size:12px; }
}
@media(max-width:370px) {
  .banner-links { gap:10px; }
  .banner-links svg { display:none; }
  .banner-links a:first-child { padding-inline:10px; }
}
</style>
