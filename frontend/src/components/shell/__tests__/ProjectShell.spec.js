import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'
import { defineComponent, h, onMounted } from 'vue'

// US-NAV-01：壳的外部边界全部替身化（不触网、不建真 WS）
const apiMock = vi.hoisted(() => ({
  getProjectMeta: vi.fn(),
  getAccessibleProjects: vi.fn(() => Promise.resolve({ data: { results: [], total: 0 } })),
}))
vi.mock('@/api/project', () => apiMock)

const requestMock = vi.hoisted(() => ({
  get: vi.fn(() => Promise.resolve({ data: { results: [] } })),
}))
// 保留 request 模块的认证错误判定导出（真实实现），只替换 axios 实例
vi.mock('@/api/request', async (importOriginal) => ({
  ...(await importOriginal()),
  default: requestMock,
  setCsrfToken: vi.fn(),
}))

const wsMock = vi.hoisted(() => {
  const clients = []
  const createWsClient = vi.fn((options) => {
    const client = { options, connect: vi.fn(), close: vi.fn(), send: vi.fn() }
    clients.push(client)
    return client
  })
  return { clients, createWsClient }
})
vi.mock('@/utils/wsClient', () => ({
  createWsClient: wsMock.createWsClient,
  WS_FAIL_THRESHOLD: 3,
  WS_CLOSE_FORBIDDEN: 4403,
}))

import ProjectShell from '../ProjectShell.vue'
import shellSource from '../ProjectShell.vue?raw'
import DomainPage from '@/components/domain/DomainPage.vue'
import domainSource from '@/components/domain/DomainPage.vue?raw'
import { GLOBAL_TITLE } from '@/router/nav'
import { useHelpStore } from '@/stores/help'
import { useProjectStore } from '@/stores/project'
import { useShellStore } from '@/stores/shell'
import { useUserStore } from '@/stores/user'

const memoryStorage = () => {
  let store = {}
  return {
    getItem: (key) => (key in store ? store[key] : null),
    setItem: (key, value) => { store[key] = String(value) },
    removeItem: (key) => { delete store[key] },
    key: (index) => Object.keys(store)[index] ?? null,
    get length() { return Object.keys(store).length },
    clear: () => { store = {} },
  }
}

// 本环境 jsdom 的 localStorage 被 Node 内建不可用实现遮蔽（沿用旧壳测试先例）
vi.stubGlobal('localStorage', memoryStorage())
vi.stubGlobal('sessionStorage', memoryStorage())

const childMounts = { overview: 0, cases: 0 }
const makeChild = (name, key, text) => defineComponent({
  name,
  setup() {
    onMounted(() => { childMounts[key] += 1 })
    return () => h('div', { class: `child-${key}` }, text)
  },
})
const OverviewChild = makeChild('OverviewChild', 'overview', 'overview-stub')
const CasesChild = makeChild('CasesChild', 'cases', 'cases-stub')

const makeRouter = () => createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: { template: '<div class="login-stub">login</div>' } },
    { path: '/ui-auto/projects', component: { template: '<div class="global-stub">global</div>' } },
    {
      path: '/ui-auto/projects/:projectId',
      component: ProjectShell,
      children: [
        { path: 'overview', name: 'UiAutoProjectOverview', component: OverviewChild },
        {
          path: '',
          component: DomainPage,
          props: { domain: 'cases' },
          children: [
            { path: 'cases', name: 'UiAutoCases', component: CasesChild },
            { path: 'record-sessions/:sessionId', name: 'UiAutoRecordSession', component: CasesChild },
          ],
        },
        {
          path: '',
          component: DomainPage,
          props: { domain: 'reports' },
          children: [
            { path: 'reports', component: { template: '<div>reports</div>' } },
            { path: 'metrics', component: { template: '<div>metrics</div>' } },
          ],
        },
        {
          path: '',
          component: DomainPage,
          props: { domain: 'settings' },
          children: [
            { path: 'settings', component: { template: '<div>settings</div>' } },
          ],
        },
      ],
    },
  ],
})

const mounted = []

const mountShell = async (path = '/ui-auto/projects/7/overview') => {
  const router = makeRouter()
  await router.push(path)
  await router.isReady()
  const wrapper = mount({ template: '<router-view />' }, {
    attachTo: document.body,
    global: { plugins: [router, ElementPlus] },
  })
  mounted.push(wrapper)
  await flushPromises()
  return { router, wrapper }
}

const forbidButton = (wrapper) => wrapper.findAll('button').find((btn) => btn.text().includes('切换项目'))

describe('ProjectShell 访问检查与渲染闸门', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    document.body.innerHTML = ''
    document.title = ''
    childMounts.overview = 0
    childMounts.cases = 0
    apiMock.getProjectMeta.mockReset()
    apiMock.getAccessibleProjects.mockClear()
    apiMock.getProjectMeta.mockResolvedValue({ data: { id: 7, name: '项目甲', role: 'owner' } })
    wsMock.clients.length = 0
    wsMock.createWsClient.mockClear()
    requestMock.get.mockReset()
    requestMock.get.mockResolvedValue({ data: { results: [] } })
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
    vi.useRealTimers()
  })

  it('meta 未返回前不渲染子页（骨架），返回后才挂子路由并设标题', async () => {
    let resolveMeta
    apiMock.getProjectMeta.mockReturnValue(new Promise((resolve) => { resolveMeta = resolve }))
    const { wrapper } = await mountShell()

    expect(apiMock.getProjectMeta).toHaveBeenCalledWith(7)
    expect(wrapper.find('.child-overview').exists()).toBe(false)
    expect(wrapper.find('.shell-skeleton').exists()).toBe(true)

    resolveMeta({ data: { id: 7, name: '项目甲', role: 'owner' } })
    await flushPromises()

    expect(wrapper.find('.child-overview').exists()).toBe(true)
    expect(document.title).toBe('项目甲·概览')
  })

  it('404：项目不存在状态页，URL 不变，标题回全局', async () => {
    apiMock.getProjectMeta.mockRejectedValue({ response: { status: 404 } })
    const { router, wrapper } = await mountShell()

    expect(wrapper.text()).toContain('项目不存在')
    expect(router.currentRoute.value.fullPath).toBe('/ui-auto/projects/7/overview')
    expect(document.title).toBe(GLOBAL_TITLE)
    expect(wrapper.find('.child-overview').exists()).toBe(false)
    expect(useShellStore().isProjectUnavailable(7)).toBe(true)

    await forbidButton(wrapper).trigger('click')
    await flushPromises()
    expect(apiMock.getAccessibleProjects).toHaveBeenCalled()
  })

  it('403 且已登录：无权访问状态页，不跳登录', async () => {
    apiMock.getProjectMeta.mockRejectedValue({ response: { status: 403 } })
    const userStore = useUserStore()
    userStore.fetchCurrentUser = vi.fn().mockResolvedValue()

    const { router, wrapper } = await mountShell()

    expect(userStore.fetchCurrentUser).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('无权访问该项目')
    expect(router.currentRoute.value.fullPath).toBe('/ui-auto/projects/7/overview')
    expect(document.title).toBe(GLOBAL_TITLE)
  })

  it('403 且未登录：带 redirect 跳登录页', async () => {
    apiMock.getProjectMeta.mockRejectedValue({ response: { status: 403 } })
    const userStore = useUserStore()
    userStore.fetchCurrentUser = vi.fn().mockRejectedValue(new Error('未认证'))

    const { router } = await mountShell()

    expect(router.currentRoute.value.path).toBe('/login')
    expect(router.currentRoute.value.query.redirect).toBe('/ui-auto/projects/7/overview')
  })

  it('403 且会话探测无法判定（网络错误）：不跳登录页，落可重试错误骨架', async () => {
    apiMock.getProjectMeta.mockRejectedValue({ response: { status: 403 } })
    const userStore = useUserStore()
    userStore.fetchCurrentUser = vi.fn().mockRejectedValue(
      Object.assign(new Error('Network Error'), { __authState: 'unknown' })
    )

    const { router, wrapper } = await mountShell()

    expect(router.currentRoute.value.fullPath).toBe('/ui-auto/projects/7/overview')
    expect(wrapper.text()).toContain('项目信息加载失败，请重试')
    expect(wrapper.find('.child-overview').exists()).toBe(false)
  })

  it('5xx/超时：骨架 + 重试按钮，重试成功才放行子页（URL 全程不变）', async () => {
    apiMock.getProjectMeta.mockRejectedValueOnce({ response: { status: 502 } })
    const { router, wrapper } = await mountShell()

    expect(wrapper.text()).toContain('项目信息加载失败，请重试')
    expect(router.currentRoute.value.fullPath).toBe('/ui-auto/projects/7/overview')
    expect(wrapper.find('.child-overview').exists()).toBe(false)

    apiMock.getProjectMeta.mockResolvedValueOnce({ data: { id: 7, name: '项目甲' } })
    await wrapper.find('.shell-error .el-button').trigger('click')
    await flushPromises()

    expect(wrapper.find('.child-overview').exists()).toBe(true)
    expect(router.currentRoute.value.fullPath).toBe('/ui-auto/projects/7/overview')
  })

  it('meta 未 resolve 即卸载：迟到响应不改标题、不写壳状态', async () => {
    let resolveMeta
    apiMock.getProjectMeta.mockReturnValue(new Promise((resolve) => { resolveMeta = resolve }))
    const { wrapper } = await mountShell()

    wrapper.unmount()
    expect(document.title).toBe(GLOBAL_TITLE)

    resolveMeta({ data: { id: 7, name: '项目甲', role: 'owner' } })
    await flushPromises()

    expect(document.title).toBe(GLOBAL_TITLE)
    expect(useShellStore().metaOf(7)).toBeNull()
  })

  it('meta 403 未 resolve 即卸载：迟到失败不再重新分流跳登录', async () => {
    let rejectMeta
    apiMock.getProjectMeta.mockReturnValue(new Promise((resolve, reject) => { rejectMeta = reject }))
    const userStore = useUserStore()
    userStore.fetchCurrentUser = vi.fn().mockRejectedValue(new Error('未认证'))
    const { router, wrapper } = await mountShell()
    const replaceSpy = vi.spyOn(router, 'replace')

    wrapper.unmount()
    rejectMeta({ response: { status: 403 } })
    await flushPromises()

    expect(userStore.fetchCurrentUser).not.toHaveBeenCalled()
    expect(replaceSpy).not.toHaveBeenCalled()  // 不跳登录页
    expect(document.title).toBe(GLOBAL_TITLE)
    replaceSpy.mockRestore()
  })
})

describe('ProjectShell 顶栏与二级 tab', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    document.body.innerHTML = ''
    document.title = ''
    childMounts.overview = 0
    childMounts.cases = 0
    apiMock.getProjectMeta.mockReset()
    apiMock.getProjectMeta.mockResolvedValue({ data: { id: 7, name: '项目甲', role: 'owner' } })
    wsMock.clients.length = 0
    wsMock.createWsClient.mockClear()
    requestMock.get.mockReset()
    requestMock.get.mockResolvedValue({ data: { results: [] } })
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
    vi.useRealTimers()
  })

  it('B3 域内 tab 替代中间态二级导航：主域高亮 + 详情不显示 tab', async () => {
    const { router, wrapper } = await mountShell('/ui-auto/projects/7/cases')

    expect(document.title).toBe('项目甲·用例')
    expect(wrapper.find('.domain-item.is-active').attributes('data-domain')).toBe('cases')
    expect(wrapper.find('.domain-item.is-active').attributes('aria-current')).toBe('page')
    wrapper.findAll('.domain-item:not(.is-active)').forEach((item) => {
      expect(item.attributes('aria-current')).toBeUndefined()
    })
    expect(wrapper.findAll('.domain-tab').map((item) => item.text())).toEqual(['用例', '元素库', '录制会话'])
    expect(wrapper.find('.domain-tab.is-active').text()).toBe('用例')
    // 中间态二级导航已移除
    expect(wrapper.find('.secondary-nav').exists()).toBe(false)

    await router.push('/ui-auto/projects/7/record-sessions/12')
    await flushPromises()

    expect(wrapper.find('.domain-tabs').exists()).toBe(false)
    expect(wrapper.find('.domain-item.is-active').attributes('data-domain')).toBe('cases')
    expect(document.title).toBe('项目甲·用例')
  })

  it('主域与二级 tab 连续切换保留 days/tab 持久 query 并更新 aria-current', async () => {
    const { router, wrapper } = await mountShell('/ui-auto/projects/7/metrics?days=30&tab=failed')

    expect(wrapper.find('[data-domain="reports"]').attributes('aria-current')).toBe('page')
    expect(wrapper.find('[data-domain="cases"]').attributes('aria-current')).toBeUndefined()

    await wrapper.find('.domain-item[data-domain="reports"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/reports')
    expect(router.currentRoute.value.query).toEqual({ days: '30', tab: 'failed' })
    expect(wrapper.find('[data-tab="reports"]').attributes('aria-current')).toBe('page')
    expect(wrapper.find('[data-tab="metrics"]').attributes('aria-current')).toBeUndefined()

    await wrapper.find('.domain-tab[data-tab="metrics"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/metrics')
    expect(router.currentRoute.value.query).toEqual({ days: '30', tab: 'failed' })
    expect(wrapper.find('[data-domain="reports"]').attributes('aria-current')).toBe('page')
    expect(wrapper.find('[data-domain="cases"]').attributes('aria-current')).toBeUndefined()
    expect(wrapper.find('[data-tab="metrics"]').attributes('aria-current')).toBe('page')
    expect(wrapper.find('[data-tab="reports"]').attributes('aria-current')).toBeUndefined()
  })

  it('从项目分析进入设置再返回项目分析时完整保留 query', async () => {
    const { router, wrapper } = await mountShell(
      '/ui-auto/projects/7/metrics?days=30&tab=runs&mode=ai'
    )

    await wrapper.find('.gear-btn').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/settings')
    expect(router.currentRoute.value.query).toEqual({ days: '30', tab: 'runs', mode: 'ai' })

    await wrapper.find('.domain-item[data-domain="reports"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/reports')
    expect(router.currentRoute.value.query).toEqual({ days: '30', tab: 'runs', mode: 'ai' })

    await wrapper.find('.domain-tab[data-tab="metrics"]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/metrics')
    expect(router.currentRoute.value.query).toEqual({ days: '30', tab: 'runs', mode: 'ai' })
  })

  it('403/404 状态页不渲染二级 tab（避免误以为该域可用）', async () => {
    apiMock.getProjectMeta.mockRejectedValueOnce({ response: { status: 404 } })
    const { wrapper } = await mountShell('/ui-auto/projects/7/cases')
    expect(wrapper.text()).toContain('项目不存在')
    expect(wrapper.find('.secondary-nav').exists()).toBe(false)
    expect(wrapper.find('.domain-tabs').exists()).toBe(false)
  })

  it('切换项目：代次 +1、记录最近项目、子路由 key 重挂载', async () => {
    const { router, wrapper } = await mountShell('/ui-auto/projects/7/overview')
    expect(childMounts.overview).toBe(1)
    expect(useShellStore().metaOf(7)).toMatchObject({ name: '项目甲' })
    const generationBefore = useShellStore().generation

    apiMock.getProjectMeta.mockResolvedValue({ data: { id: 8, name: '项目乙', role: 'owner' } })
    await router.push('/ui-auto/projects/8/overview')
    await flushPromises()

    expect(childMounts.overview).toBe(2)
    expect(useProjectStore().lastProjectId).toBe(8)
    expect(useShellStore().generation).toBeGreaterThan(generationBefore)
    expect(useShellStore().metaOf(7)).toBeNull()
    expect(document.title).toBe('项目乙·概览')
    expect(wrapper.find('.child-overview').exists()).toBe(true)
  })

  it('WS 4403：不重连也不降级轮询（停订阅）', async () => {
    vi.useFakeTimers()
    const { wrapper } = await mountShell()
    await flushPromises()

    expect(wsMock.createWsClient).toHaveBeenCalledTimes(1)
    expect(wsMock.createWsClient.mock.calls[0][0].path).toBe('/ws/agents/?project=7&project_id=7')
    const baseCalls = requestMock.get.mock.calls.length

    const { onClose } = wsMock.createWsClient.mock.calls[0][0]
    onClose({ code: 4403, failCount: 0, willRetry: false })
    await flushPromises()
    vi.advanceTimersByTime(30000)
    await flushPromises()

    expect(wsMock.createWsClient).toHaveBeenCalledTimes(1)
    expect(requestMock.get).toHaveBeenCalledTimes(baseCalls)
    expect(wrapper.find('.agent-status').exists()).toBe(true)
  })
})

describe('ProjectShell D3 滚动与焦点契约', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    document.body.innerHTML = ''
    apiMock.getProjectMeta.mockReset()
    apiMock.getProjectMeta.mockResolvedValue({ data: { id: 7, name: '项目甲', role: 'owner' } })
    wsMock.clients.length = 0
    wsMock.createWsClient.mockClear()
    requestMock.get.mockReset()
    requestMock.get.mockResolvedValue({ data: { results: [] } })
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
  })

  it('顶栏与主区在窄屏内排列，shell-main 是纵向滚动容器', async () => {
    const { wrapper } = await mountShell()
    const canvas = wrapper.find('.shell-canvas')
    expect(canvas.exists()).toBe(true)
    expect(canvas.find('.shell-header').exists()).toBe(true)
    expect(canvas.find('main.shell-main').exists()).toBe(true)

    const ruleOf = (source, selector) => {
      const start = source.indexOf(`${selector} {`)
      expect(start, selector).toBeGreaterThan(-1)
      return source.slice(start, source.indexOf('}', start) + 1)
    }
    expect(ruleOf(shellSource, '.project-shell')).toContain('min-width: 0')
    expect(ruleOf(shellSource, '.shell-main')).toContain('overflow-y: auto')
    expect(ruleOf(shellSource, '.shell-main')).toContain('min-width: 0')
    expect(ruleOf(domainSource, '.domain-body')).toContain('overflow: visible')
  })

  it('项目内 el-card 使用工作台统一表面、微边框及阴影', () => {
    const start = shellSource.indexOf('.shell-main :deep(.el-card) {')
    expect(start).toBeGreaterThan(-1)
    const rule = shellSource.slice(start, shellSource.indexOf('}', start) + 1)
    expect(rule).toContain('var(--ui-surface)')
    expect(rule).toContain('var(--ui-hairline)')
    expect(rule).toContain('var(--ui-shadow)')
  })

  it('更多菜单焦点进入、方向键移动、Enter 执行，Esc 回触发器', async () => {
    const { wrapper } = await mountShell()
    const helpStore = useHelpStore()
    const openHelp = vi.spyOn(helpStore, 'open')
    const trigger = wrapper.find('.more-trigger')
    const more = wrapper.findAllComponents({ name: 'ElDropdown' })
      .find((item) => item.classes().includes('more-menu'))
    expect(trigger.exists()).toBe(true)

    await trigger.trigger('click')
    more.vm.$emit('visible-change', true)
    await flushPromises()
    await new Promise((resolve) => setTimeout(resolve, 0))
    let items = [...document.querySelectorAll('.project-more-menu .el-dropdown-menu__item')]
    expect(items.length).toBeGreaterThan(2)
    expect(document.activeElement).toBe(items[0])

    items[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
    await flushPromises()
    expect(document.activeElement).toBe(items[1])
    items[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    await flushPromises()
    expect(openHelp).toHaveBeenCalledTimes(1)

    await trigger.trigger('click')
    more.vm.$emit('visible-change', true)
    await flushPromises()
    await new Promise((resolve) => setTimeout(resolve, 0))
    items = [...document.querySelectorAll('.project-more-menu .el-dropdown-menu__item')]
    items[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    more.vm.$emit('visible-change', false)
    await flushPromises()
    expect(document.activeElement).toBe(trigger.element)
  })

  it('焦点进入壳内操作时只请求最近位置滚动', async () => {
    const { wrapper } = await mountShell()
    const button = wrapper.find('.gear-btn')
    const scrollIntoView = vi.fn()
    button.element.scrollIntoView = scrollIntoView
    await button.trigger('focusin')
    expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest', inline: 'nearest' })
  })
})
