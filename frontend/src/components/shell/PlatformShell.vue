<script setup>
import OrbitMark from '@/components/OrbitMark.vue'
import { useNavigationTrail } from './navigationMotion'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import PmChrome from './PmChrome.vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, ArrowRight, Bell, Download, EditPen, Grid, House, Search, Setting } from '@element-plus/icons-vue'
import ModuleGlyph from './ModuleGlyph.vue'
import WorkspaceIcon from '@/components/WorkspaceIcon.vue'
import { getAccessibleProjects } from '@/api/project'
import { USER_MANAGEMENT_PATH } from '@/router/nav'
import { useUserStore } from '@/stores/user'
import { clearAllRecent } from '@/utils/navRecent'
import { modules } from '@/views/platform/catalog'


const pmHelp = ref(false)
const rail = ref(false)
const groups = [['workspace', '工作空间'], ['platform', '平台能力']]
const route = useRoute()
const router = useRouter()
const user = useUserStore()
const projects = ref([])
const loading = ref(true)
const loadError = ref(false)
const searching = ref(false)
const keyword = ref('')
const main = ref(null)
const trail = ref(null)
useNavigationTrail(main, trail, () => route.path, () => route.path === '/workspace' ? route.query.tab || 'workspace' : '')
const account = computed(() => user.user?.username || '用户')
const module = computed(() => modules.find(({ path }) => path === currentPath.value))
const currentPath = computed(() => route.path.replace(/\/+$/, ''))
const workspacePage = computed(() => currentPath.value === '/workspace')
const pmPage = computed(() => ['/project-management', '/test-mgmt', '/my-todos'].includes(currentPath.value))
const pmRole = ref(false)
const accountSupervisor = computed(() => user.user?.role == null ? pmRole.value : user.user.role === 'supervisor')
const pmTrail = ref('')
const pmBusy = ref(true)
const pmControls = ref(null)
const pmReview = ref(0), pmRecordDisabled = ref(true)
function updatePmShell({ trail, busy, reviewCount, recordDisabled, supervisor }) { pmTrail.value = trail; pmBusy.value = busy; pmReview.value = reviewCount; pmRole.value = supervisor; pmRecordDisabled.value = recordDisabled }
const dateLabel = new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric', weekday: 'long' }).format(new Date())
const current = computed(() => projects.value.find(({ id }) => String(id) === route.query.project))
const invalidProject = computed(() => !loading.value && !loadError.value && route.query.project != null && !current.value)
const searchInput = ref(null)
const searchList = ref(null)
const selected = ref(0)
const shortcutKey = typeof navigator !== 'undefined' && /Mac/.test(navigator.platform) ? '⌘ K' : 'Ctrl K'
const matches = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  const items = modules.map(item => ({ title:item.title, group:'页面', to:target(item.path) }))
  items.splice(3, 0, ...[['records','工作记录'],['calendar','工作日历'],['analytics','数据分析']].map(([tab,title]) => ({
    title, group:'工作台', to:{ path:'/workspace', query:{ ...target('/workspace').query, tab } },
  })))
  if (q) {
    for (const project of projects.value) {
      items.push({ title:project.name, group:'项目', to:{ path:'/project-management', query:{ project:String(project.id) } } })
    }
  }
  return items.filter(item => item.title?.toLowerCase().includes(q))
})
watch(keyword, () => { selected.value = 0 })
function searchKey(event) {
  if (event.isComposing || !matches.value.length) return
  if (event.key === 'Enter') {
    event.preventDefault()
    const item = matches.value[selected.value]
    if (item) { searching.value = false; router.push(item.to) }
  } else if (['ArrowDown', 'ArrowUp'].includes(event.key)) {
    event.preventDefault()
    const n = matches.value.length
    selected.value = (selected.value + (event.key === 'ArrowDown' ? 1 : -1) + n) % n
    searchList.value?.children[selected.value]?.scrollIntoView?.({block:'nearest'})
  }
}

async function loadProjects(silent = false) {
  if (!silent) loading.value = true
  loadError.value = false
  const results = []
  try {
    for (let page = 1; ; page++) {
      const { data } = await getAccessibleProjects({ page, page_size: 100 }, { silent: true })
      results.push(...data.results)
      if (results.length >= data.total || !data.results.length) break
    }
    projects.value = results
  } catch {
    loadError.value = true
  } finally {
    loading.value = false
  }
}

function target(path) {
  if (['/project-management', '/my-todos'].includes(path)) return { path }
  return { path, query: current.value ? { project: String(current.value.id) } : {} }
}

function selectProject(id) {
  const query = {}
  for (const key of ['section', 'tab', 'delivery', 'expert']) {
    if (typeof route.query[key] === 'string') query[key] = route.query[key]
  }
  if (id) query.project = String(id)
  router.push({ query })
}

function openSearch() {
  selected.value = 0
  keyword.value = ''
  searching.value = true
}

function shortcut(event) {
  if (event.isComposing || event.defaultPrevented || searching.value || document.querySelector('[aria-modal=true]:not([aria-hidden=true])')?.getClientRects().length) return
  if (!pmDrawerOpen.value && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    openSearch()
  }
}

async function command(value) {
  if (value === 'logout') {
    if (!await user.logout()) return
    clearAllRecent()
    window.location.href = '/login'
  } else {
    router.push(value)
  }
}

watch(() => route.path, () => {
  pmTrail.value = ''
  pmBusy.value = true
  searching.value = false
  main.value?.scrollTo?.({ top: 0 })
  document.title = `${module.value?.title || '工作台'} · 测试管理平台`
}, { immediate: true })
onMounted(() => {
  loadProjects()
  window.addEventListener('keydown', shortcut)
})
const pmDrawerOpen = ref(false)
onUnmounted(() => window.removeEventListener('keydown', shortcut))
</script>

<template>
  <div class="platform-shell platform-workbench-shell" :class="{ 'pm-shell': pmPage, 'nav-rail': rail }">
    <a :inert="pmDrawerOpen" class="platform-skip" href="#platform-main">跳至主要内容</a>
    <button class="rail-toggle" type="button" aria-controls="platform-sidebar" :aria-expanded="!rail"
      :title="rail ? '展开导航文字' : '收起导航文字'" :aria-label="rail ? '展开导航文字' : '收起导航文字'" @click="rail = !rail">
      <component :is="rail ? ArrowRight : ArrowLeft" />
    </button>
    <PmChrome v-if="pmPage" @search="openSearch" @drawer="pmDrawerOpen = $event" :path="currentPath" :trail="pmTrail" :account="account" :supervisor="accountSupervisor" :can-manage-users="user.canManageUsers" :staff="!!user.user?.is_staff" :busy="pmBusy" :count="pmReview" :record-disabled="pmRecordDisabled" :date="dateLabel" :target="target" @account="command" @action="pmControls?.pmAction($event)" @help="pmHelp=true" />
    <aside v-else id="platform-sidebar" class="platform-sidebar">
      <router-link :to="target('/workspace')" class="platform-brand" aria-label="测试管理平台首页">
        <span class="platform-brand-mark"><OrbitMark /></span>
        <span class="platform-brand-copy"><strong>测试管理平台</strong><small lang="en">TESTHUB</small></span>
      </router-link>
      <nav class="platform-nav" aria-label="平台导航">
        <div v-for="[key, label] in groups" :key="key" role="group" :aria-label="label">
          <div class="platform-nav-heading" aria-hidden="true">{{ key === 'workspace' ? '测试科室工作空间' : label }}</div>
          <router-link v-for="item in modules.filter(m => m.group === key)" :key="item.path"
            :to="target(item.path)" :title="item.title" :aria-label="item.title" class="platform-nav-item">
            <ModuleGlyph :icon="item.icon" />
            <span class="platform-nav-text">{{ item.title }}</span>
            <small v-if="item.demo" aria-hidden="true">AI</small>
          </router-link>
        </div>
      </nav>
      <router-link class="platform-side-footer" to="/portal" title="返回门户" aria-label="返回门户"><Grid /><span>返回门户</span></router-link>
    </aside>
    <header v-if="!pmPage" class="platform-topbar">
      <button type="button" class="platform-mobile-nav platform-icon-link" aria-label="导航与查找页面" title="导航与查找页面" @click="openSearch"><WorkspaceIcon name="menu" /></button>
      <nav v-if="workspacePage || pmPage" class="platform-breadcrumb platform-workbench-trail" aria-label="面包屑">
        <router-link :to="target('/workspace')" aria-label="工作台首页"><House /></router-link> /
        <span aria-current="page">{{ workspacePage ? '项目工作台' : pmTrail || (currentPath === '/my-todos' ? '我的待办' : '项目总览') }}</span>
      </nav>
      <span v-else class="platform-breadcrumb">/ {{ module?.title || '测试管理' }}</span>
      <select v-if="!workspacePage && !pmPage" class="platform-project" aria-label="切换当前项目" :disabled="loading || loadError"
        :value="current ? String(current.id) : ''" @change="selectProject($event.target.value)">
        <option value="">{{ loading ? '加载项目…' : '全部项目 / 请选择项目' }}</option>
        <option v-for="item in projects" :key="item.id" :value="String(item.id)">{{ item.name }}</option>
      </select>
      <div class="platform-spacer" />
      <button v-if="workspacePage" class="quick-find" type="button" aria-label="查找页面" @click="openSearch">快速跳转 <kbd>{{ shortcutKey }}</kbd></button>
      <time v-if="workspacePage || pmPage" class="platform-workbench-date">{{ dateLabel }}</time>
      <button v-if="workspacePage || pmPage" type="button" class="platform-search platform-workbench-record" aria-label="记录工作"
        :disabled="pmPage ? pmBusy || pmRecordDisabled : loading || loadError" @click="pmPage ? pmControls?.pmAction('record') : router.replace({ query: { ...route.query, intent: 'record' } })"><EditPen /><span>记录工作</span></button>
      <button v-if="workspacePage || pmPage" type="button" class="platform-icon-link" :aria-label="pmPage ? '导出项目备份' : '导出工作记录'" :title="pmPage ? '导出项目备份' : '导出工作记录'"
        :disabled="pmPage ? pmBusy : loading || loadError" @click="pmPage ? pmControls?.pmAction('backup') : router.replace({ query: { ...route.query, intent: 'export' } })"><Download /></button>
      <button v-else type="button" class="platform-search platform-desktop-search" aria-label="查找页面" title="查找页面" @click="openSearch">
        <Search /><span>查找页面</span><kbd aria-hidden="true">{{ shortcutKey }}</kbd>
      </button>
      <router-link class="platform-icon-link" :to="target('/my-todos')" aria-label="查看待办" title="查看待办"><Bell /></router-link>
      <el-dropdown @command="command">
        <button type="button" class="platform-profile" :aria-label="`当前用户：${account}`">
          <span class="platform-avatar">{{ account.slice(0, 1) }}</span><span class="platform-name">{{ account }}</span>
        </button>
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item command="/portal">返回门户</el-dropdown-item>
            <el-dropdown-item v-if="user.user?.role === 'supervisor'" command="/project-members">项目成员</el-dropdown-item>
            <el-dropdown-item v-if="user.canManageUsers" :command="USER_MANAGEMENT_PATH">用户管理</el-dropdown-item>
            <el-dropdown-item v-if="user.user?.is_staff" command="/settings/ai-provider" :icon="Setting">AI Provider 设置</el-dropdown-item>
            <el-dropdown-item v-if="user.user?.role === 'supervisor'" command="/settings/integration-health">接入状态</el-dropdown-item>
            <el-dropdown-item command="/change-password">修改密码</el-dropdown-item>
            <el-dropdown-item command="logout" divided>退出登录</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
    </header>
    <main :inert="pmDrawerOpen" id="platform-main" ref="main" tabindex="-1" class="platform-main">
      <router-view v-slot="{ Component }">
        <component :is="Component" ref="pmControls" @pm-shell="updatePmShell" :projects="projects" :current="current" :loading="loading"
          :load-error="loadError" :invalid-project="invalidProject" @refresh-projects="loadProjects(true)" @retry-projects="loadProjects()" @select-project="selectProject" />
      </router-view>
    </main>
    <span ref="trail" class="nav-trail" aria-hidden="true" />
    <el-dialog v-model="pmHelp" title="项目工作空间" width="min(440px,92vw)"><p>项目与待办按当前登录账号的权限展示。各阶段的办理、验证和工作记录保留在对应项目中。</p></el-dialog>
    <el-dialog class="quick-dialog" v-model="searching" title="快速跳转" width="min(540px, 92vw)" :close-on-click-modal="false" @opened="searchInput?.focus()">
      <el-input ref="searchInput" v-model="keyword" :prefix-icon="Search" aria-label="页面名称" clearable
        placeholder="搜索页面或项目名称" @keydown="searchKey" />
      <nav ref="searchList" class="platform-search-results" aria-label="页面搜索结果">
        <router-link v-for="(item,i) in matches" :key="$router.resolve(item.to).fullPath" :to="item.to"
          :class="{chosen:i===selected}" @click="searching = false" @focus="selected=i">
          <small>{{ item.group }}</small>{{ item.title }}<kbd v-if="i===selected">↵</kbd>
        </router-link>
        <p v-if="!matches.length" role="status">没有匹配的页面或项目</p>
      </nav>
      <div class="find-hints">↑ ↓ 选择　 Enter 打开　 Esc 关闭</div>
    </el-dialog>
  </div>
</template>

<style scoped>
.nav-trail {
  position:fixed; top:0; left:0; width:28px; height:4px; z-index:12;
  opacity:0; pointer-events:none; border-radius:4px;
  background:linear-gradient(90deg,#47bce9,#2056eb 55%,#8e74fb);
}
.platform-shell {
  font-family: var(--ui-font);
  display: grid;
  grid-template: 68px minmax(0, 1fr) / 230px minmax(0, 1fr);
  height: 100vh;
  height: 100dvh;
  color: var(--quality-ink);
  background: var(--quality-canvas);
  font-size: var(--ui-body);
}
.platform-workbench-shell {
  font-family: var(--ui-font);
  grid-template: 64px minmax(0, 1fr) / 220px minmax(0, 1fr);
}
.platform-workbench-shell .platform-sidebar { background: color-mix(in srgb, var(--quality-canvas), var(--quality-soft) 40%); padding-bottom: 0; }
.platform-workbench-shell :is(.platform-nav-item, .platform-workspace-label, .platform-icon-link, .platform-profile, .platform-search) { box-sizing: border-box; }
.platform-workbench-shell .platform-nav { padding-top: 5px; }
.platform-workbench-shell .platform-side-footer { padding: 13px 8px; }
.platform-workbench-shell .platform-brand small { letter-spacing: 0; }
.platform-workbench-shell .platform-workspace-label { background: var(--quality-surface); }
.platform-workbench-shell .platform-workbench-record { min-height: 39px; background: var(--quality-surface); }
.platform-workbench-shell .platform-workbench-record:hover { background: var(--quality-soft); }
.platform-workbench-shell .platform-brand { min-height: 62px; padding: 0 6px; }
.platform-workbench-shell .platform-brand-mark { background: var(--ui-primary); color: var(--ui-on-primary); }
.platform-workbench-shell .platform-workspace-label { margin-inline: 0; }
.platform-workbench-shell .platform-nav-item { min-height: 38px; }
.platform-workbench-shell .platform-nav-item.router-link-exact-active { font-weight:650; }
.platform-workbench-shell .platform-main { padding: 30px 32px; }
.platform-workbench-trail { display: flex; align-items: center; gap: 10px; }
.platform-workbench-trail a { display: flex; color: inherit; text-decoration: none; }
.platform-workbench-trail a:hover { color: var(--quality-accent); }
.platform-workbench-date { color: var(--quality-muted); font-size: 11px; white-space: nowrap; }
.platform-sidebar { grid-column: 1; grid-row: 1 / -1; display: flex; flex-direction: column; padding: 0 14px 18px; background: var(--quality-surface); border-right: 1px solid var(--quality-line); min-height: 0; }
.platform-brand { display: flex; align-items: center; gap: 11px; min-height: 85px; padding: 0 15px; color: inherit; text-decoration: none; }
.platform-brand-mark { display: grid; place-items: center; width: 34px; height: 38px; border-radius: 10px; background: var(--ui-primary); color: var(--ui-on-primary); }
.platform-brand-mark svg { width: 23px; }
.platform-brand strong { display: block; font-size: 20px; line-height: 1.3; }
.platform-brand small { white-space: nowrap; color: var(--quality-muted); font-size: 10px; }
.platform-workspace-label { margin: 0 8px 12px; padding: 9px 10px; background: var(--quality-canvas); border: 1px solid var(--quality-line); border-radius: 8px; }
.platform-nav { overflow: auto; flex: 1; }
.platform-nav-heading { padding: 13px 14px 5px; color: var(--quality-muted); font-size: 11px; }
.platform-nav-item { min-height: 41px; display: flex; align-items: center; gap: 12px; padding: 8px 12px; margin: 2px 0; color: var(--quality-muted); text-decoration: none; border-radius: 7px; }
.platform-nav-item svg, .platform-topbar svg, .platform-side-footer svg { width: 17px; height: 17px; flex: none; }
.platform-nav-item:hover, .platform-nav-item.router-link-exact-active { color: var(--quality-accent); background: var(--quality-soft); }
.platform-nav-item.router-link-exact-active { font-weight: 650; }
.platform-nav-item small { margin-left: auto; font-size: 9px; border: 1px solid var(--quality-line); border-radius: 4px; padding: 0 4px; }
.platform-side-footer { text-decoration: none; display: flex; gap: 8px; align-items: center; color: var(--quality-muted); border-top: 1px solid var(--quality-line); padding: 13px 8px 0; font-size: 11px; }
.platform-topbar { display: flex; align-items: center; gap: 14px; padding: 0 34px; min-width: 0; background: var(--ui-chrome-bg); -webkit-backdrop-filter: var(--ui-chrome-filter); backdrop-filter: var(--ui-chrome-filter); border-bottom: 1px solid var(--ui-hairline); }
.platform-breadcrumb { color: var(--quality-muted); white-space: nowrap; }
.platform-project, .platform-search { min-height: 34px; border: 1px solid var(--ui-control-line); border-radius: var(--ui-radius); background: var(--ui-surface); color: var(--quality-ink); font: inherit; }
.platform-project { border-radius: var(--ui-input-radius); width: 218px; min-width: 0; padding: 4px 8px; }
.platform-spacer { flex: 1; }
.platform-search, .platform-icon-link, .platform-profile { display: flex; align-items: center; justify-content: center; gap: 8px; }
.platform-search { padding: 4px 9px; cursor: pointer; }
.platform-search kbd { color: var(--quality-muted); font-size: 11px; }
.platform-icon-link, .platform-profile { min-width: 40px; min-height: 40px; padding: 4px; border: 0; border-radius: var(--ui-radius); color: var(--quality-ink); background: transparent; cursor: pointer; }
.platform-search:hover, .platform-icon-link:hover, .platform-profile:hover { color: var(--quality-accent); background: var(--quality-soft); }
.platform-avatar { display: grid; place-items: center; width: 32px; height: 32px; background: var(--quality-soft); border-radius: 50%; color: var(--quality-accent); }
.platform-mobile-nav { display: none; }
.platform-name { max-width: 10rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.platform-main { min-width: 0; overflow: auto; padding: 34px; }
.platform-skip { position: fixed; top: -5rem; left: 10px; z-index: 3000; padding: 8px; color: var(--ui-text); background: var(--ui-surface); }
.platform-skip:focus { top: 8px; }
.platform-shell :is(a, button, select):focus-visible { outline: 2px solid var(--ui-keyboard-focus); outline-offset: -2px; }
.platform-workbench-shell :deep(.quick-dialog .el-input__inner:focus-visible) { outline:none; }
.platform-search-results { display: grid; max-height: min(350px, 45vh); overflow: auto; margin-top: 12px; }
.platform-search-results a { color: var(--el-text-color-primary); padding: 9px; border-radius: 6px; text-decoration: none; }
.platform-search-results a { display:flex; gap:12px; align-items:center; min-height:44px; overflow-wrap:anywhere; }
.platform-search-results small { color:var(--ui-muted); width:42px; flex:none; font-size:12px; }
.platform-search-results kbd { margin-left:auto; }
.platform-search-results a:hover,.platform-search-results a.chosen { background:var(--ui-tint); color:var(--ui-primary-hover); }
.find-hints { font-size:12px; margin-top:14px; color:var(--ui-muted); }
.platform-workbench-shell :deep(.quick-find) {
  display:inline-flex; align-items:center; gap:12px; white-space:nowrap; cursor:pointer;
  padding:6px 10px; border-radius:10px; color:var(--ui-muted); border:1px solid var(--ui-line);
  background:var(--ui-subtle); font:500 13px var(--ui-font);
}
.platform-workbench-shell :deep(.quick-find kbd) { font:12px var(--ui-font); border-radius:5px; padding:2px 5px; background:var(--ui-surface); }
.platform-workbench-shell :deep(.quick-find:hover) { color:var(--ui-primary); border-color:var(--ui-primary); }
@media(max-width:1230px) { .platform-workbench-shell :deep(.quick-find) { display:none; } }
@media (max-width: 960px) {
  .platform-shell { grid-template-columns: 74px minmax(0, 1fr); }
  .platform-sidebar { padding: 0 9px 12px; }
  .platform-brand { justify-content: center; min-height: 75px; padding: 0; }
  .platform-brand-copy, .platform-workspace-label, .platform-nav-heading, .platform-nav-text,
  .platform-nav-item small, .platform-side-footer span { display: none; }
  .platform-nav-item { justify-content: center; min-height: 44px; margin: 5px 0; }
  .platform-side-footer { justify-content: center; }
  .platform-breadcrumb { display: none; }
}
@media (max-width: 720px) {
  .platform-shell { grid-template-rows: 58px minmax(0, 1fr); }
  .platform-topbar { padding: 0 12px; gap: 4px; }
  .platform-search span, .platform-search kbd, .platform-name { display: none; }
  .platform-search { min-height: 40px; min-width: 40px; padding: 4px; }
  .platform-main { padding: 20px 16px; }
}
@media (max-width: 960px) {
  .platform-workbench-shell .platform-workbench-trail, .platform-workbench-date { display: none; }
  .platform-workbench-shell .platform-main { padding: 20px 16px; }
}
@media (max-width: 420px) {
  .platform-shell { grid-template-columns: 54px minmax(0, 1fr); }
  .platform-sidebar { padding-inline: 4px; }
  .platform-main { padding-inline: 10px; }
  .platform-topbar { padding-inline: 4px; }
  .platform-topbar .platform-project { width: 0; min-width: 0; flex: 1; }
  .platform-topbar .platform-spacer { flex: none; }
  .platform-project { font-size: 12px; }
  .platform-workbench-shell .platform-main { padding: 16px 8px; }
}

@media (max-width: 680px) {
  .platform-shell:not(.pm-shell) { grid-template-columns: minmax(0, 1fr); }
  .platform-sidebar, .platform-desktop-search { display: none; }
  .platform-mobile-nav { display: inline-flex; }
  .platform-workbench-shell .platform-main { padding: var(--space-4) var(--space-3); }
  .platform-topbar { padding-inline: var(--space-2); }
  .platform-topbar :is(.platform-icon-link, .platform-profile, .platform-project) { min-height: 44px; }
  .platform-icon-link, .platform-profile { min-width: 44px; }
}
.pm-shell .platform-main { grid-column:2; grid-row:2; padding:0; }
@media (min-width:721px) and (max-width:1200px) { .pm-shell { grid-template-columns:198px minmax(0,1fr); } }
@media (max-width:720px) { .pm-shell {grid-template:58px minmax(0,1fr) / minmax(0,1fr);} .pm-shell .platform-main {grid-column:1;} }
</style>
