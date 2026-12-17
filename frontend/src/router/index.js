import { createRouter, createWebHistory } from 'vue-router'

import { LOGIN_PATH, PORTAL_TARGET, ROUTE_NAMES, USER_MANAGEMENT_PATH, normalizeRedirect } from './nav'
import { isAuthUndetermined } from '../api/request'
import { modules } from '../views/platform/catalog'
import { useUserStore } from '../stores/user'

export { normalizeRedirect } from './nav'

const ProjectShell = () => import('../components/shell/ProjectShell.vue')
const GlobalShell = () => import('../components/shell/GlobalShell.vue')
const PlatformShell = () => import('../components/shell/PlatformShell.vue')
const DomainPage = () => import('../components/domain/DomainPage.vue')

// US-NAV-03 B3：主页面按域挂载容器，canonical path/name 与详情路由保持不变
const projectChildren = [
  {
    path: 'overview',
    name: ROUTE_NAMES.projectOverview,
    component: () => import('../views/ui-auto/OverviewDashboardView.vue'),
  },
  {
    // B1 只交付这一条重定向：旧工作台入口回概览，保留 query/hash（旧路由名已退役）
    path: 'workbench',
    redirect: (to) => ({
      name: ROUTE_NAMES.projectOverview,
      params: to.params,
      query: to.query,
      hash: to.hash,
    }),
  },
  {
    path: '',
    component: DomainPage,
    props: { domain: 'cases' },
    children: [
      {
        path: '',
        redirect: (to) => ({
          name: ROUTE_NAMES.projectOverview,
          params: to.params,
          query: to.query,
          hash: to.hash,
        }),
      },
      {
        path: 'cases',
        name: 'UiAutoCases',
        component: () => import('../views/ui-auto/CaseListView.vue'),
      },
      {
        path: 'elements',
        name: 'UiAutoElements',
        component: () => import('../views/ui-auto/ElementListView.vue'),
      },
      {
        path: 'record-sessions',
        name: 'UiAutoRecordSessionList',
        component: () => import('../views/ui-auto/RecordSessionListView.vue'),
      },
    ],
  },
  {
    path: '',
    component: DomainPage,
    props: { domain: 'runs' },
    children: [
      {
        path: 'suites',
        name: 'UiAutoSuites',
        component: () => import('../views/ui-auto/SuiteListView.vue'),
      },
      {
        // US-PLAN-01：计划列表（多测试集有序编排）
        path: 'plans',
        name: 'UiAutoPlans',
        component: () => import('../views/ui-auto/PlanListView.vue'),
      },
    ],
  },
  {
    path: '',
    component: DomainPage,
    props: { domain: 'reports' },
    children: [
      {
        path: 'reports',
        name: 'UiAutoReports',
        component: () => import('../views/ui-auto/ReportListView.vue'),
      },
      {
        // US-METRICS-02：大报表页（五区块 + 7/30/90 三档）
        path: 'metrics',
        name: 'UiAutoMetrics',
        component: () => import('../views/ui-auto/MetricsDashboardView.vue'),
      },
    ],
  },
  {
    path: '',
    component: DomainPage,
    props: { domain: 'settings' },
    children: [
      {
        path: 'settings',
        name: 'UiAutoProjectSettings',
        component: () => import('../views/ui-auto/UiAutoProjectSettings.vue'),
      },
      {
        path: 'auth-profiles',
        name: 'UiAutoAuthProfiles',
        component: () => import('../views/ui-auto/AuthProfileListView.vue'),
      },
      {
        path: 'agents',
        name: 'UiAutoAgents',
        component: () => import('../views/ui-auto/AgentListView.vue'),
      },
      {
        // PR-3：项目文件（上传/删除，随项目归档）
        path: 'files',
        name: 'UiAutoProjectFiles',
        component: () => import('../views/ui-auto/ProjectFilesView.vue'),
      },
    ],
  },
  {
    // US-PLAN-01：计划详情（阶段编排 + 运行历史只读）
    path: 'plans/:planId',
    name: 'UiAutoPlanDetail',
    component: () => import('../views/ui-auto/PlanDetailView.vue'),
  },
  {
    // US-PLAN-02：计划运行进度（阶段进度 + 人工门禁）
    path: 'plans/:planId/runs/:planRunId',
    name: 'UiAutoPlanRun',
    component: () => import('../views/ui-auto/PlanRunDetailView.vue'),
  },
  {
    // US-PLAN-03：计划验收报告（阶段合并概览 + 用例明细 + Word/PDF 导出）
    path: 'plans/:planId/runs/:planRunId/report',
    name: 'UiAutoPlanReport',
    component: () => import('../views/ui-auto/PlanReportView.vue'),
  },
  {
    path: 'suites/:suiteId',
    name: 'UiAutoSuiteDetail',
    component: () => import('../views/ui-auto/SuiteDetailView.vue'),
  },
  {
    // US-SUITE-02：集报告（单轮聚合：矩阵 + 失败聚类）
    path: 'suites/:suiteId/runs/:suiteRunId',
    name: 'UiAutoSuiteReport',
    component: () => import('../views/ui-auto/SuiteReportView.vue'),
  },
  {
    path: 'record-sessions/:sessionId',
    name: 'UiAutoRecordSession',
    component: () => import('../views/ui-auto/RecordSessionView.vue'),
  },
  {
    path: 'reports/:runId',
    name: 'UiAutoReport',
    redirect: (to) => ({
      name: 'UiAutoReportDetail',
      params: { projectId: to.params.projectId, reportId: to.params.runId },
      query: to.query,
      hash: to.hash,
    }),
  },
  {
    path: 'reports/:reportId/detail',
    name: 'UiAutoReportDetail',
    component: () => import('../views/ui-auto/ReportDetailView.vue'),
  },
]

// 全局壳挂载：子系统页共用品牌顶栏 + 左菜单（B1 建壳，B2 启用左菜单两项）
const shellRoute = (path, name, component, meta = {}) => ({
  path,
  component: GlobalShell,
  meta: { requiresAuth: true, ...meta },
  children: [{ path: '', ...(name ? { name } : {}), component }],
})

const routes = [
  {
    path: '/login',
    name: 'Login',
    component: () => import('../views/LoginView.vue'),
    meta: { requiresAuth: false },
  },
  {
    path: '/portal',
    name: 'Portal',
    component: () => import('../views/portal/PortalView.vue'),
    meta: { requiresAuth: true },
  },
  {
    // US-NAV-02 B2：汇总大屏 + 全局工作台共用 GlobalShell 父级（左菜单切换不重挂壳）
    path: '/ui-auto',
    component: GlobalShell,
    meta: { requiresAuth: true },
    // 全局出口改指大屏概览；/ui-auto/projects 仅留 URL 兜底（B3 下线）
    redirect: '/ui-auto/overview',
    children: [
      {
        path: 'overview',
        name: ROUTE_NAMES.globalOverview,
        component: () => import('../views/ui-auto/GlobalOverviewView.vue'),
      },
      {
        path: 'workbench',
        name: ROUTE_NAMES.globalWorkbench,
        component: () => import('../views/ui-auto/GlobalWorkbenchView.vue'),
      },
    ],
  },
  {
    path: '/ui-auto/projects/:projectId',
    component: ProjectShell,
    meta: { requiresAuth: true },
    // 只有父级自身被命中（无子路由）时才重定向到概览
    redirect: (to) => ({
      name: ROUTE_NAMES.projectOverview,
      params: { projectId: to.params.projectId },
      query: to.query,
      hash: to.hash,
    }),
    children: projectChildren,
  },
  {
    path: '/ui-auto/projects',
    meta: { requiresAuth: true },
    redirect: (to) => ({
      name: ROUTE_NAMES.globalOverview,
      query: to.query,
      hash: to.hash,
    }),
  },
  {
    path: '/project-members',
    component: PlatformShell,
    meta: { requiresAuth: true, requiresSupervisor: true },
    children: [{
      path: '',
      name: 'ProjectMembers',
      component: () => import('../views/settings/ProjectMembersView.vue'),
    }],
  },
  {
    path: '/change-password',
    component: PlatformShell,
    meta: { requiresAuth: true },
    children: [{
      path: '',
      name: 'ChangePassword',
      component: () => import('../views/settings/ChangePasswordView.vue'),
    }],
  },
  {
    path: '/settings/integration-health',
    component: PlatformShell,
    meta: { requiresAuth: true, requiresSupervisor: true },
    children: [{
      path: '',
      name: 'IntegrationHealth',
      component: () => import('../views/settings/IntegrationHealthView.vue'),
    }],
  },
  shellRoute(USER_MANAGEMENT_PATH, 'UserManagement',
    () => import('../views/settings/UserManagementView.vue'), { requiresUserManagement: true }),
  shellRoute('/settings/ai-provider', 'AIProviderSettings',
    () => import('../views/settings/AIProviderView.vue'), { requiresStaff: true }),
  {
    path: '/knowledge/expert/:tab(opinions|materials|assets|impacts)',
    redirect: (to) => ({ path: '/knowledge', query: { ...to.query, expert: to.params.tab }, hash: to.hash }),
  },
  {
    path: '/test-mgmt',
    redirect: (to) => ({ path: '/project-management', query: to.query, hash: to.hash }),
  },
  {
    path: '/',
    component: PlatformShell,
    meta: { requiresAuth: true },
    children: modules.map(({ path }) => path).map((path) => ({
      path,
      component: () => import('../views/platform/Workspace.vue'),
    })),
  },
  { path: '/', redirect: '/portal' },
  { path: '/:pathMatch(.*)*', redirect: '/portal' },
]

const router = createRouter({
  history: createWebHistory(),
  routes,
})

// 路由守卫：requiresAuth 页面需登录，未登录带 redirect 回登录页
router.beforeEach(async (to, from, next) => {
  const userStore = useUserStore()
  if (to.meta.requiresAuth) {
    if (!userStore.isLoggedIn) {
      try {
        await userStore.fetchCurrentUser()
      } catch (e) {
        // 只有「明确未登录」才跳登录页；网络错误/5xx 无法判定时放行，避免把已登录用户踢走
        if (!isAuthUndetermined(e)) {
          return next({ path: '/login', query: { redirect: to.fullPath } })
        }
      }
    }
    if (userStore.user?.must_change_password && to.name !== 'ChangePassword') {
      return next({ name: 'ChangePassword', replace: true })
    }
    if (to.meta.requiresSupervisor && userStore.user?.role !== 'supervisor') {
      return next(PORTAL_TARGET)
    }
    if (to.meta.requiresUserManagement && !userStore.canManageUsers) {
      const userAccess = userStore.isLoggedIn ? 'denied' : 'unverified'
      return next({ path: PORTAL_TARGET, query: { userAccess }, replace: true })
    }
    // staff 专属页（如 AI Provider 设置）：非管理员弹回门户（后端接口另有 403 兜底）
    if (to.meta.requiresStaff && !userStore.user?.is_staff) {
      return next(PORTAL_TARGET)
    }
    next()
  } else {
    // 已登录访问 /login（含尾斜杠与大小写变体），跳回门户（整页刷新后 store 为空，需先拉一次用户态）
    if (to.path.replace(/\/+$/, '').toLowerCase() === LOGIN_PATH) {
      if (!userStore.isLoggedIn) {
        try {
          await userStore.fetchCurrentUser()
        } catch {
          // 未登录，正常进入登录页
        }
      }
      if (userStore.isLoggedIn) {
        return next(normalizeRedirect(to.query.redirect) || PORTAL_TARGET)
      }
    }
    next()
  }
})

export default router
