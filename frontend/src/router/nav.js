// US-NAV-01 B1：导航栈常量与「路径 → 域」映射，壳组件与测试共用同一份口径。

export const ROUTE_NAMES = {
  globalOverview: 'UiAutoOverview',
  projectOverview: 'UiAutoProjectOverview',
  globalWorkbench: 'UiAutoWorkbenchGlobal',
}

// 全局出口（B2 起指汇总大屏）：项目壳的返回目标与 403/404 状态页回退目标
export const RETURN_TARGET = '/ui-auto/overview'
export const PORTAL_TARGET = '/portal'
export const LOGIN_PATH = '/login'
export const USER_MANAGEMENT_PATH = '/settings/users'
// 无项目上下文（403/404/退出项目壳）时恢复的浏览器标题
export const GLOBAL_TITLE = 'UITestPlatform · UI 自动化'

// 主域（B1 顶栏四项；⚙ 为右区独立入口）
export const MAIN_DOMAINS = [
  { key: 'overview', label: '概览', icon: 'Odometer', segment: 'overview' },
  { key: 'cases', label: '用例', icon: 'Document', segment: 'cases' },
  { key: 'runs', label: '执行', icon: 'VideoPlay', segment: 'suites' },
  { key: 'reports', label: '报告', icon: 'DataAnalysis', segment: 'reports' },
]

export const SETTINGS_DOMAIN = { key: 'settings', label: '设置', icon: 'Setting', segment: 'settings' }

export const DOMAINS = [...MAIN_DOMAINS, SETTINGS_DOMAIN]

// 域页二级 tab：仅当前路径正好落在某一项时渲染（详情路由只保留主域高亮）
export const SECONDARY_TABS = {
  overview: [],
  cases: [
    { label: '用例', segment: 'cases' },
    { label: '元素库', segment: 'elements' },
    { label: '录制会话', segment: 'record-sessions' },
  ],
  runs: [
    { label: '测试集', segment: 'suites' },
    { label: '计划', segment: 'plans' },
  ],
  reports: [
    { label: '运行记录', segment: 'reports' },
    { label: '项目分析', segment: 'metrics' },
  ],
  settings: [
    { label: '项目信息', segment: 'settings' },
    { label: '登录态', segment: 'auth-profiles' },
    { label: 'Agent', segment: 'agents' },
    { label: '项目文件', segment: 'files' },
  ],
}

const PROJECT_PREFIX = '/ui-auto/projects'

export function projectPath(projectId, segment = '') {
  const id = Number(projectId)
  if (!Number.isFinite(id) || id <= 0) return RETURN_TARGET
  const tail = String(segment || '').replace(/^\/+/, '')
  return tail ? `${PROJECT_PREFIX}/${id}/${tail}` : `${PROJECT_PREFIX}/${id}`
}

// 取项目内相对路径；非项目路由或 projectId 非法返回 null
function projectTail(path) {
  const raw = String(path || '').split(/[?#]/)[0].replace(/\/+$/, '')
  if (!raw.startsWith(`${PROJECT_PREFIX}/`)) return null
  const rest = raw.slice(PROJECT_PREFIX.length + 1)
  const slash = rest.indexOf('/')
  const projectId = slash < 0 ? rest : rest.slice(0, slash)
  if (!/^\d+$/.test(projectId)) return null
  return slash < 0 ? '' : rest.slice(slash + 1).replace(/^\/+/, '')
}

// 契约表 1.2：具体路径优先（运行报告必须先于其父级详情匹配）
const DOMAIN_RULES = [
  [/^plans\/[^/]+\/runs\/[^/]+\/report\/?$/, 'reports'],
  [/^plans\/[^/]+\/runs\/[^/]+\/?$/, 'runs'],
  [/^plans(\/[^/]+)?\/?$/, 'runs'],
  [/^suites\/[^/]+\/runs\/[^/]+\/?$/, 'reports'],
  [/^suites(\/[^/]+)?\/?$/, 'runs'],
  [/^reports\/[^/]+\/detail\/?$/, 'reports'],
  [/^reports(\/[^/]+)?\/?$/, 'reports'],
  [/^metrics\/?$/, 'reports'],
  [/^(cases|elements)\/?$/, 'cases'],
  [/^record-sessions(\/[^/]+)?\/?$/, 'cases'],
  [/^(settings|auth-profiles|agents|files)\/?$/, 'settings'],
  [/^overview\/?$/, 'overview'],
]

export function domainOfPath(path) {
  const tail = projectTail(path)
  if (tail === null) return null
  if (!tail) return 'overview'
  const hit = DOMAIN_RULES.find(([pattern]) => pattern.test(tail))
  return hit ? hit[1] : null
}

export const DOMAIN_OF_PATH = domainOfPath

// 当前路径是否正好是某个二级 tab 首页；详情路由返回 null（不渲染二级 tab 行）
export function secondaryTabOfPath(path) {
  const tail = projectTail(path)
  if (!tail) return null
  const domain = domainOfPath(path)
  if (!domain) return null
  const tab = (SECONDARY_TABS[domain] || []).find((item) => item.segment === tail)
  return tab ? { ...tab, domain } : null
}

export function pageLabelOfPath(path) {
  const tab = secondaryTabOfPath(path)
  if (tab) return tab.label
  const domain = domainOfPath(path)
  const meta = DOMAINS.find((item) => item.key === domain)
  return meta ? meta.label : ''
}

/**
 * 登录回原校验：只接受 `/` 开头且非 `//` 的站内路径。
 * 额外排除 `/login` 自身（含尾斜杠变体，登录成功后再回登录页会与守卫互相弹跳）与反斜杠（部分浏览器把 `/\` 视作 `//`）。
 */
export function normalizeRedirect(raw) {
  if (typeof raw !== 'string') return null
  const value = raw.trim()
  if (!value.startsWith('/') || value.startsWith('//')) return null
  if (value.includes('\\')) return null
  if (value.split(/[?#]/)[0].replace(/\/+$/, '').toLowerCase() === LOGIN_PATH) return null
  return value
}
