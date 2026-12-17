import { afterEach, describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import { defineComponent, h, onBeforeUnmount, onMounted } from 'vue'

import DomainPage from '../DomainPage.vue'
import DomainPageSource from '../DomainPage.vue?raw'
import { DOMAIN_OF_PATH, SECONDARY_TABS } from '@/router/nav'

const PageStub = (text) => defineComponent({
  setup: () => () => h('div', text),
})

let childController
const CasesPage = defineComponent({
  setup() {
    onMounted(() => { childController = new AbortController() })
    onBeforeUnmount(() => { childController.abort() })
    return () => h('div', 'cases')
  },
})

const domainRoute = (domain, children) => ({
  path: '',
  component: DomainPage,
  props: { domain },
  children,
})

const makeRouter = () => createRouter({
  history: createMemoryHistory(),
  routes: [{
    path: '/ui-auto/projects/:projectId',
    component: { template: '<router-view />' },
    children: [
      domainRoute('cases', [
        { path: 'cases', component: CasesPage },
        { path: 'elements', component: PageStub('elements') },
        { path: 'record-sessions', component: PageStub('record-sessions') },
      ]),
      domainRoute('runs', [
        { path: 'suites', component: PageStub('suites') },
        { path: 'plans', component: PageStub('plans') },
      ]),
      domainRoute('reports', [
        { path: 'reports', component: PageStub('reports') },
        { path: 'metrics', component: PageStub('metrics') },
      ]),
      domainRoute('settings', [
        { path: 'settings', component: PageStub('settings') },
        { path: 'auth-profiles', component: PageStub('auth-profiles') },
        { path: 'agents', component: PageStub('agents') },
        { path: 'files', component: PageStub('files') },
      ]),
      { path: 'plans/:planId', component: PageStub('plan-detail') },
    ],
  }],
})

const mounted = []

const mountDomain = async (path) => {
  const router = makeRouter()
  await router.push(path)
  await router.isReady()
  const wrapper = mount({ template: '<router-view />' }, {
    global: { plugins: [router] },
  })
  mounted.push(wrapper)
  await flushPromises()
  return { router, wrapper }
}

afterEach(() => {
  mounted.splice(0).forEach((wrapper) => wrapper.unmount())
})

describe('DomainPage 域页容器', () => {
  it.each([
    ['cases', 'cases', 'cases'],
    ['elements', 'cases', 'elements'],
    ['record-sessions', 'cases', 'record-sessions'],
    ['suites', 'runs', 'suites'],
    ['plans', 'runs', 'plans'],
    ['reports', 'reports', 'reports'],
    ['metrics', 'reports', 'metrics'],
    ['settings', 'settings', 'settings'],
    ['auth-profiles', 'settings', 'auth-profiles'],
    ['agents', 'settings', 'agents'],
    ['files', 'settings', 'files'],
  ])('主页面 /%s 按路径激活对应 tab', async (segment, domain, active) => {
    const { wrapper } = await mountDomain(`/ui-auto/projects/7/${segment}`)

    expect(wrapper.findAll('.domain-tab')).toHaveLength(SECONDARY_TABS[domain].length)
    expect(wrapper.findAll('.domain-tab.is-active')).toHaveLength(1)
    expect(wrapper.find('.domain-tab.is-active').attributes('data-tab')).toBe(active)
    expect(wrapper.find('.domain-tab.is-active').attributes('aria-current')).toBe('page')
    wrapper.findAll('.domain-tab:not(.is-active)').forEach((tab) => {
      expect(tab.attributes('aria-current')).toBeUndefined()
    })
  })

  it('计划详情不渲染 tab 栏，路径仍归属执行主域', async () => {
    const { wrapper } = await mountDomain('/ui-auto/projects/7/plans/9')

    expect(wrapper.find('.domain-tabs').exists()).toBe(false)
    expect(DOMAIN_OF_PATH('/ui-auto/projects/7/plans/9')).toBe('runs')
  })

  it('切 tab 保留 days/tab/mode 等 query 持久键', async () => {
    const { router, wrapper } = await mountDomain(
      '/ui-auto/projects/7/cases?days=30&tab=failed&mode=compact'
    )

    await wrapper.find('[data-tab="elements"]').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/elements')
    expect(router.currentRoute.value.query).toEqual({ days: '30', tab: 'failed', mode: 'compact' })
    expect(wrapper.find('[data-tab="elements"]').attributes('aria-current')).toBe('page')
    expect(wrapper.find('[data-tab="cases"]').attributes('aria-current')).toBeUndefined()
  })

  it('切 tab 卸载旧页面并触发其 AbortController 清理', async () => {
    const { wrapper } = await mountDomain('/ui-auto/projects/7/cases')
    const signal = childController.signal
    expect(signal.aborted).toBe(false)

    await wrapper.find('[data-tab="elements"]').trigger('click')
    await flushPromises()

    expect(signal.aborted).toBe(true)
    expect(wrapper.text()).toContain('elements')
  })

  it('容器不新增 h1，避免与页面自身标题重复', async () => {
    const { wrapper } = await mountDomain('/ui-auto/projects/7/cases')

    expect(wrapper.find('h1').exists()).toBe(false)
    expect(wrapper.findAll('.domain-tabs')).toHaveLength(1)
  })

  it('滚动交给项目壳，tab 栏换行且域内容不新增滚动容器', async () => {
    const { wrapper } = await mountDomain('/ui-auto/projects/7/cases')
    const page = wrapper.find('.domain-page')
    const body = wrapper.find('.domain-body')

    expect(page.element.children).toHaveLength(2)
    expect(body.element.parentElement).toBe(page.element)
    expect(DomainPageSource).toMatch(/\.domain-page\s*\{[^}]*display:\s*flex;[^}]*flex-direction:\s*column;/s)
    expect(DomainPageSource).toMatch(/\.domain-tabs\s*\{[^}]*flex-wrap:\s*wrap;/s)
    expect(DomainPageSource).toMatch(/\.domain-tabs\s*\{[^}]*overflow-x:\s*visible;/s)
    expect(DomainPageSource).toMatch(/\.domain-body\s*\{[^}]*overflow:\s*visible;/s)
    expect(DomainPageSource.match(/overflow-y:\s*auto/g)).toBeNull()
  })
})
