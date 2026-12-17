import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import { modules } from '@/views/platform/catalog'
import GlobalShell from '../GlobalShell.vue'
import shellSource from '../GlobalShell.vue?raw'
import { GLOBAL_TITLE } from '@/router/nav'

// 壳不做网络请求，仅需剥离认证模块副作用
vi.mock('@/api/auth', () => ({
  getCsrfToken: vi.fn(),
  getCurrentUser: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
}))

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

vi.stubGlobal('localStorage', memoryStorage())
vi.stubGlobal('sessionStorage', memoryStorage())

const makeRouter = () => createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/ui-auto',
      component: GlobalShell,
      redirect: '/ui-auto/overview',
      children: [
        { path: 'overview', name: 'UiAutoOverview', component: { template: '<div class="child-overview" />' } },
        { path: 'workbench', name: 'UiAutoWorkbenchGlobal', component: { template: '<div class="child-workbench" />' } },
      ],
    },
    {
      path: '/ui-auto/projects',
      component: GlobalShell,
      children: [{ path: '', name: 'UiAutoProjects', component: { template: '<div class="child-projects" />' } }],
    },
    { path: '/portal', component: { template: '<div class="portal-stub" />' } },
  ],
})

const mounted = []

const mountShell = async (path = '/ui-auto/overview') => {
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

const activeNav = (wrapper) => wrapper.findAll('.nav-item.is-active').map((item) => item.attributes('data-nav'))

describe('GlobalShell（大屏壳：左菜单 + 顶栏 + 单滚动容器）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    document.body.innerHTML = ''
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
  })

  it('平台左菜单与模块路由对应，顶栏入口保留', async () => {
    const { wrapper } = await mountShell()

    const items = wrapper.findAll('.nav-item')
    expect(items.map((item) => item.text())).toEqual([...modules.map(m => m.title), 'UI 自动化', '最近执行'])
    expect(items.map((item) => item.attributes('data-nav'))).toEqual([...modules.map(m => m.path.slice(1)), 'overview', 'workbench'])

    // 顶栏：帮助 / 主题 / 返回门户 / 头像下拉
    expect(wrapper.find('.shell-header .help-entry-btn').exists()).toBe(true)
    expect(wrapper.find('.shell-header .theme-switcher').exists()).toBe(true)
    expect(wrapper.find('.shell-header .portal-btn').text()).toContain('返回门户')
    expect(wrapper.find('.shell-header .user-dropdown').exists()).toBe(true)
  })

  it('按 route.path 高亮当前项，/ui-auto/projects 兜底页无高亮', async () => {
    const { router, wrapper } = await mountShell('/ui-auto/overview')
    expect(activeNav(wrapper)).toEqual(['overview'])

    await router.push('/ui-auto/workbench')
    await flushPromises()
    expect(activeNav(wrapper)).toEqual(['workbench'])
    expect(wrapper.find('.child-workbench').exists()).toBe(true)

    await router.push('/ui-auto/projects')
    await flushPromises()
    expect(activeNav(wrapper)).toEqual([])
    expect(wrapper.find('.child-projects').exists()).toBe(true)
  })

  it('点击菜单跳转大屏/工作台', async () => {
    const { router, wrapper } = await mountShell('/ui-auto/overview')

    await wrapper.find('[data-nav=workbench]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('UiAutoWorkbenchGlobal')

    await wrapper.find('[data-nav=overview]').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('UiAutoOverview')
  })

  it('挂载即写全局标题，离开时恢复同一值（不残留上一个项目名）', async () => {
    document.title = '项目甲·概览'
    const { wrapper } = await mountShell('/ui-auto/workbench')
    expect(document.title).toBe(GLOBAL_TITLE)

    document.title = '项目甲·用例'
    wrapper.unmount()
    mounted.splice(mounted.indexOf(wrapper), 1)
    expect(document.title).toBe(GLOBAL_TITLE)
  })

  it('菜单容器是 nav，激活项标记 aria-current=page', async () => {
    const { router, wrapper } = await mountShell('/ui-auto/overview')

    const navs = wrapper.findAll('nav')
    expect(navs).toHaveLength(1)
    expect(navs[0].attributes('aria-label')).toBe('全局导航')
    expect(navs[0].findAll('.nav-item')).toHaveLength(modules.length + 2)

    const currentOf = () => wrapper.findAll('.nav-item').slice(-2).map((item) => item.attributes('aria-current') || '')
    expect(currentOf()).toEqual(['page', ''])

    await router.push('/ui-auto/workbench')
    await flushPromises()
    expect(currentOf()).toEqual(['', 'page'])

    await router.push('/ui-auto/projects')
    await flushPromises()
    expect(currentOf()).toEqual(['', ''])
  })

  it('只有 main 一个滚动容器（1280px 不出双滚动条）', async () => {
    const { wrapper } = await mountShell()

    expect(wrapper.findAll('main')).toHaveLength(1)
    const main = wrapper.find('main.shell-main')
    expect(main.exists()).toBe(true)
    // 左菜单与 main 是同一行布局的两块，菜单不在滚动容器内部
    const body = wrapper.find('.shell-body')
    expect(body.find('aside.shell-aside').exists()).toBe(true)
    expect(body.find('aside.shell-aside').element.contains(main.element)).toBe(false)

    // jsdom 不算布局：滚动正交性用 SFC 样式契约断言（全文件只允许 main 纵向滚动）
    const css = shellSource.slice(shellSource.indexOf('<style'))
    const ruleOf = (selector) => {
      const start = css.indexOf(`${selector} {`)
      expect(start, selector).toBeGreaterThan(-1)
      return css.slice(start, css.indexOf('}', start) + 1)
    }
    expect(ruleOf('.shell-main')).toContain('overflow-y: auto')
    expect(ruleOf('.shell-aside')).toContain('overflow-y: auto')
    expect(ruleOf('.global-shell')).toContain('overflow: hidden')
    expect(css.match(/overflow-y:\s*auto/g) || []).toHaveLength(2)
  })

  it('左菜单使用共享主题的底色、文字与选中色', () => {
    const css = shellSource.slice(shellSource.indexOf('<style'))
    expect(css).toContain('background: var(--ui-chrome-bg)')
    expect(css).toContain('backdrop-filter: var(--ui-chrome-filter)')
    expect(css).toContain('background: var(--ui-subtle)')
    expect(css).toContain('var(--ui-text)')
    expect(css).toContain('var(--ui-tint)')
  })
})
