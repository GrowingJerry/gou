import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const authMock = vi.hoisted(() => ({
  getCsrfToken: vi.fn(),
  getCurrentUser: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
}))
vi.mock('@/api/auth', () => authMock)

import router from '../index'
import {
  DOMAIN_OF_PATH, GLOBAL_TITLE, ROUTE_NAMES, RETURN_TARGET, SECONDARY_TABS, SETTINGS_DOMAIN,
  normalizeRedirect, pageLabelOfPath, projectPath, secondaryTabOfPath,
} from '../nav'
import { useUserStore } from '@/stores/user'

const projectRoute = () => router.getRoutes().find((route) => (
  route.path === '/ui-auto/projects/:projectId' && childHasOverview(route)
))
const childHasOverview = (route) => route.children?.some((child) => child.path === 'overview')
const childOf = (path) => projectRoute().children.find((child) => child.path === path)
const memberRoutes = () => projectRoute().children.flatMap((child) => (
  child.children?.length ? child.children : [child]
))

const PROJECT_PARAMS = {
  projectId: 7, planId: 9, planRunId: 44, suiteId: 3, suiteRunId: 55,
  runId: 21, reportId: 22, sessionId: 12,
}

const paramNamesOf = (path) => (path.match(/:\w+/g) || []).map((item) => item.slice(1))

describe('项目路由嵌套', () => {
  it('项目壳下挂四个域容器，overview、workbench 与八条详情路由保持原级', () => {
    const parent = projectRoute()
    expect(parent).toBeTruthy()
    expect(parent.children).toHaveLength(14)
    expect(parent.meta.requiresAuth).toBe(true)

    const containers = parent.children.filter((child) => child.path === '')
    expect(containers.map((child) => child.props.domain)).toEqual(['cases', 'runs', 'reports', 'settings'])
    expect(parent.children.filter((child) => child.path.includes(':'))).toHaveLength(8)
    const named = memberRoutes().filter((child) => child.name)
    expect(named).toHaveLength(20)
    expect(named.map((child) => child.name)).toContain(ROUTE_NAMES.projectOverview)
  })

  it('每条具名子路由都能映射到主域（无不可达页面）', () => {
    memberRoutes().filter((child) => child.name).forEach((child) => {
      const params = { projectId: PROJECT_PARAMS.projectId }
      paramNamesOf(child.path).forEach((name) => { params[name] = PROJECT_PARAMS[name] })
      const resolved = router.resolve({ name: child.name, params })
      expect(DOMAIN_OF_PATH(resolved.path), `${child.name} → ${resolved.path}`).toBeTruthy()
    })
  })

  it('workbench 重定向到概览并保留 query/hash', () => {
    const redirect = childOf('workbench').redirect
    expect(typeof redirect).toBe('function')
    const to = { params: { projectId: '7' }, query: { tab: '2' }, hash: '#sec' }
    expect(redirect(to)).toEqual({
      name: ROUTE_NAMES.projectOverview,
      params: { projectId: '7' },
      query: { tab: '2' },
      hash: '#sec',
    })
  })

  it('旧工作台路由名退役，三个 name 互不相同', () => {
    const legacyName = ['UiAuto', 'Workbench'].join('')
    expect(router.hasRoute(legacyName)).toBe(false)
    expect(router.hasRoute(ROUTE_NAMES.projectOverview)).toBe(true)
    expect(ROUTE_NAMES.globalWorkbench).toBe('UiAutoWorkbenchGlobal')
    expect(new Set(Object.values(ROUTE_NAMES)).size).toBe(3)
  })

  it('既有页面 name 全部保留（含 staff 专属设置页与无 name 占位页）', () => {
    const preserved = [
      'UiAutoCases', 'UiAutoSuites', 'UiAutoPlans', 'UiAutoPlanDetail', 'UiAutoPlanRun',
      'UiAutoPlanReport', 'UiAutoSuiteDetail', 'UiAutoSuiteReport', 'UiAutoElements',
      'UiAutoAuthProfiles', 'UiAutoAgents', 'UiAutoProjectFiles', 'UiAutoRecordSessionList',
      'UiAutoRecordSession', 'UiAutoReport', 'UiAutoReports', 'UiAutoMetrics',
      'UiAutoReportDetail', 'UiAutoProjectSettings', 'AIProviderSettings',
    ]
    preserved.forEach((name) => expect(router.hasRoute(name), name).toBe(true))
    const placeholderPaths = ['/api-test', '/perf-test', '/test-mgmt']
    placeholderPaths.forEach((path) => {
      const records = router.getRoutes().filter((route) => route.path === path)
      expect(records.length, path).toBeGreaterThan(0)
      // 占位页保持无 name（父级全局壳也同样无 name）
      records.forEach((record) => expect(record.name, path).toBeUndefined())
    })
  })
})

describe('US-NAV-02 大屏动线（全局路由与 RETURN_TARGET）', () => {
  it('/ui-auto redirect 切指大屏概览，RETURN_TARGET 同步', () => {
    const record = router.getRoutes().find((route) => route.path === '/ui-auto')
    expect(record).toBeTruthy()
    expect(record.redirect).toBe('/ui-auto/overview')
    expect(RETURN_TARGET).toBe('/ui-auto/overview')
    expect(projectPath(null)).toBe(RETURN_TARGET)
  })

  it('概览与工作台两条路由挂在同一个 GlobalShell 父级下', async () => {
    const overview = router.resolve('/ui-auto/overview')
    const workbench = router.resolve('/ui-auto/workbench')

    expect(overview.name).toBe(ROUTE_NAMES.globalOverview)
    expect(workbench.name).toBe(ROUTE_NAMES.globalWorkbench)
    expect(overview.matched).toHaveLength(2)
    expect(workbench.matched).toHaveLength(2)
    expect(overview.matched[0]).toBe(workbench.matched[0])
    expect(overview.matched[0].path).toBe('/ui-auto')
    expect(overview.matched[0].meta.requiresAuth).toBe(true)

    const shellModule = await overview.matched[0].components.default()
    const GlobalShell = (await import('@/components/shell/GlobalShell.vue')).default
    expect(shellModule.default).toBe(GlobalShell)
  })

  it('/ui-auto/projects 重定向大屏并保 query/hash，不再挂载项目列表', () => {
    const record = router.getRoutes().find((route) => route.path === '/ui-auto/projects')
    expect(record).toBeTruthy()
    expect(router.hasRoute('UiAutoProjects')).toBe(false)
    expect(record.components).toBeUndefined()
    expect(record.redirect({
      query: { days: '30', tab: 'failed' },
      hash: '#summary',
    })).toEqual({
      name: ROUTE_NAMES.globalOverview,
      query: { days: '30', tab: 'failed' },
      hash: '#summary',
    })
  })
})

describe('DOMAIN_OF_PATH 主域映射（契约表 1.2）', () => {
  const table = [
    ['/ui-auto/projects/7/overview', 'overview'],
    ['/ui-auto/projects/7/cases', 'cases'],
    ['/ui-auto/projects/7/elements', 'cases'],
    ['/ui-auto/projects/7/record-sessions', 'cases'],
    ['/ui-auto/projects/7/record-sessions/12', 'cases'],
    ['/ui-auto/projects/7/suites', 'runs'],
    ['/ui-auto/projects/7/suites/3', 'runs'],
    ['/ui-auto/projects/7/plans', 'runs'],
    ['/ui-auto/projects/7/plans/9', 'runs'],
    ['/ui-auto/projects/7/plans/9/runs/44', 'runs'],
    ['/ui-auto/projects/7/reports', 'reports'],
    ['/ui-auto/projects/7/reports/21', 'reports'],
    ['/ui-auto/projects/7/reports/21/detail', 'reports'],
    ['/ui-auto/projects/7/metrics', 'reports'],
    ['/ui-auto/projects/7/suites/3/runs/55', 'reports'],
    ['/ui-auto/projects/7/plans/9/runs/44/report', 'reports'],
    ['/ui-auto/projects/7/settings', 'settings'],
    ['/ui-auto/projects/7/auth-profiles', 'settings'],
    ['/ui-auto/projects/7/agents', 'settings'],
    ['/ui-auto/projects/7/files', 'settings'],
  ]

  it.each(table)('%s → %s', (path, domain) => {
    expect(DOMAIN_OF_PATH(path)).toBe(domain)
  })

  it('忽略 query/hash 与尾斜杠，项目根落概览', () => {
    expect(DOMAIN_OF_PATH('/ui-auto/projects/7/cases?tab=2#top')).toBe('cases')
    expect(DOMAIN_OF_PATH('/ui-auto/projects/7/plans/9/runs/44/report')).toBe('reports')
    expect(DOMAIN_OF_PATH('/ui-auto/projects/7/')).toBe('overview')
    expect(DOMAIN_OF_PATH('/ui-auto/projects/7')).toBe('overview')
  })

  it('非项目路径与未知子路径返回 null', () => {
    expect(DOMAIN_OF_PATH('/ui-auto/projects')).toBeNull()
    expect(DOMAIN_OF_PATH('/portal')).toBeNull()
    expect(DOMAIN_OF_PATH('/ui-auto/projects/abc/cases')).toBeNull()
    expect(DOMAIN_OF_PATH('/ui-auto/projects/7/workbench')).toBeNull()
    expect(DOMAIN_OF_PATH('')).toBeNull()
  })
})

describe('域页二级 tab', () => {
  it('四个域的二级 tab 表齐全，项目信息为设置域首 tab', () => {
    expect(SECONDARY_TABS.cases.map((tab) => tab.segment)).toEqual(['cases', 'elements', 'record-sessions'])
    expect(SECONDARY_TABS.runs.map((tab) => tab.segment)).toEqual(['suites', 'plans'])
    expect(SECONDARY_TABS.reports.map((tab) => tab.segment)).toEqual(['reports', 'metrics'])
    expect(SECONDARY_TABS.settings.map((tab) => tab.segment)).toEqual(['settings', 'auth-profiles', 'agents', 'files'])
    expect(SECONDARY_TABS.settings[0]).toEqual({ label: '项目信息', segment: 'settings' })
    expect(SETTINGS_DOMAIN.segment).toBe('settings')
    expect(SECONDARY_TABS.overview).toEqual([])
  })

  it('仅主页面命中二级 tab，详情路由不显示', () => {
    expect(secondaryTabOfPath('/ui-auto/projects/7/cases')).toMatchObject({ segment: 'cases', domain: 'cases' })
    expect(secondaryTabOfPath('/ui-auto/projects/7/metrics')).toMatchObject({ segment: 'metrics', domain: 'reports' })
    expect(secondaryTabOfPath('/ui-auto/projects/7/plans/9')).toBeNull()
    expect(secondaryTabOfPath('/ui-auto/projects/7/suites/3/runs/55')).toBeNull()
    expect(secondaryTabOfPath('/ui-auto/projects/7/record-sessions/12')).toBeNull()
  })

  it('页面名用于浏览器标题', () => {
    expect(pageLabelOfPath('/ui-auto/projects/7/cases')).toBe('用例')
    expect(pageLabelOfPath('/ui-auto/projects/7/metrics')).toBe('项目分析')
    expect(pageLabelOfPath('/ui-auto/projects/7/plans/9')).toBe('执行')
    expect(pageLabelOfPath('/ui-auto/projects/7/plans/9/runs/44/report')).toBe('报告')
    expect(pageLabelOfPath('/ui-auto/projects/7/agents')).toBe('Agent')
    expect(pageLabelOfPath('/portal')).toBe('')
  })

  it('projectPath 拼项目内路径，非法 id 回落大屏概览', () => {
    expect(projectPath(7)).toBe('/ui-auto/projects/7')
    expect(projectPath('7', 'cases')).toBe('/ui-auto/projects/7/cases')
    expect(projectPath(null, 'cases')).toBe(RETURN_TARGET)
    expect(GLOBAL_TITLE).toContain('UITestPlatform')
  })
})

describe('normalizeRedirect（登录回原）', () => {
  it('接受站内路径（含 query/hash）', () => {
    expect(normalizeRedirect('/ui-auto/projects/7/overview')).toBe('/ui-auto/projects/7/overview')
    expect(normalizeRedirect('/ui-auto/projects/7/cases?tab=2#top')).toBe('/ui-auto/projects/7/cases?tab=2#top')
    expect(normalizeRedirect('  /portal  ')).toBe('/portal')
  })

  it('拒绝跨站/协议相对/空值', () => {
    expect(normalizeRedirect('//evil.com')).toBeNull()
    expect(normalizeRedirect('https://evil.com')).toBeNull()
    expect(normalizeRedirect('javascript:alert(1)')).toBeNull()
    expect(normalizeRedirect('/\\evil.com')).toBeNull()
    expect(normalizeRedirect('')).toBeNull()
    expect(normalizeRedirect(null)).toBeNull()
    expect(normalizeRedirect(undefined)).toBeNull()
    expect(normalizeRedirect(['/portal'])).toBeNull()
  })

  it('拒绝登录页自身（避免与守卫互跳）', () => {
    expect(normalizeRedirect('/login')).toBeNull()
    expect(normalizeRedirect('/login?redirect=/portal')).toBeNull()
    expect(normalizeRedirect('/login?redirect=/x')).toBeNull()
  })

  it('拒绝登录页的尾斜杠变体（/login/ 同样不参与回跳）', () => {
    expect(normalizeRedirect('/login/')).toBeNull()
    expect(normalizeRedirect('/login/?redirect=/portal')).toBeNull()
    expect(normalizeRedirect('/login//')).toBeNull()
    expect(normalizeRedirect('/login/#x')).toBeNull()
  })

  it('拒绝登录页大小写变体（/Login 不得回跳，否则登录后原地打转）', () => {
    expect(normalizeRedirect('/Login')).toBeNull()
    expect(normalizeRedirect('/LOGIN/')).toBeNull()
    expect(normalizeRedirect('/Login?redirect=/x')).toBeNull()
  })
})

describe('真实路由导航（重定向落地）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    authMock.getCurrentUser.mockReset()
    const userStore = useUserStore()
    userStore.isLoggedIn = true
    userStore.user = { id: 1, username: 'tester', is_staff: false }
  })

  it('/ui-auto/projects/:id/workbench → 概览，query 与 hash 保留', async () => {
    await router.push('/ui-auto/projects/7/workbench?tab=2#sec')
    expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.projectOverview)
    expect(router.currentRoute.value.params.projectId).toBe('7')
    expect(router.currentRoute.value.query).toEqual({ tab: '2' })
    expect(router.currentRoute.value.hash).toBe('#sec')
  })

  it('旧报告路径 redirect 到 detail，runId 映射且 query/hash 保留', async () => {
    await router.push('/ui-auto/projects/7/reports/21?tab=timeline#steps')
    expect(router.currentRoute.value.name).toBe('UiAutoReportDetail')
    expect(router.currentRoute.value.params).toMatchObject({ projectId: '7', reportId: '21' })
    expect(router.currentRoute.value.query).toEqual({ tab: 'timeline' })
    expect(router.currentRoute.value.hash).toBe('#steps')
  })

  it('/ui-auto 改指大屏概览，项目根落概览', async () => {
    const record = router.getRoutes().find((route) => route.path === '/ui-auto')
    expect(record.redirect).toBe('/ui-auto/overview')

    // 门户动线落地：/ui-auto 经 redirect 后地址栏停在大屏概览
    await router.push('/ui-auto')
    expect(router.currentRoute.value.path).toBe('/ui-auto/overview')
    expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.globalOverview)

    await router.push('/ui-auto/projects/7')
    expect(router.currentRoute.value.name).toBe(ROUTE_NAMES.projectOverview)
  })

  it('未登录访问受保护页面：跳登录页并带 redirect 回原地址', async () => {
    const userStore = useUserStore()
    userStore.isLoggedIn = false
    userStore.fetchCurrentUser = vi.fn().mockRejectedValue(new Error('未认证'))

    await router.push('/ui-auto/projects/7/cases')
    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query.redirect).toBe('/ui-auto/projects/7/cases')
  })

  it('会话探测 403（明确未登录）：清空用户态并跳登录页带原地址', async () => {
    authMock.getCurrentUser.mockRejectedValue({ response: { status: 403, data: { detail: '未认证' } } })
    const userStore = useUserStore()
    userStore.isLoggedIn = false

    await router.push('/ui-auto/projects/7/cases')

    expect(userStore.isLoggedIn).toBe(false)
    expect(userStore.user).toBeNull()
    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query.redirect).toBe('/ui-auto/projects/7/cases')
  })

  it('会话探测无法判定（网络错误）：不把已登录用户踢到登录页，放行且保留用户态', async () => {
    authMock.getCurrentUser.mockRejectedValue(Object.assign(new Error('Network Error'), { config: {} }))
    const userStore = useUserStore()
    userStore.isLoggedIn = false  // 整页刷新后 store 为空，但会话可能仍有效
    userStore.user = { id: 1, username: 'tester', is_staff: false }

    await router.push('/ui-auto/projects/7/cases')

    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/cases')
    expect(userStore.user).toEqual({ id: 1, username: 'tester', is_staff: false })
  })

  it('staff 专属页：非管理员弹回门户', async () => {
    await router.push('/settings/ai-provider')
    expect(router.currentRoute.value.path).toBe('/portal')
  })

  it('/ui-auto/projects 落地大屏，随后访问 /login/ 仍回门户', async () => {
    await router.push('/ui-auto/projects?days=30#summary')
    expect(router.currentRoute.value.path).toBe('/ui-auto/overview')
    expect(router.currentRoute.value.query).toEqual({ days: '30' })
    expect(router.currentRoute.value.hash).toBe('#summary')

    await router.push('/login/')
    expect(router.currentRoute.value.path).toBe('/portal')
  })
})
