import { afterEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import ElementPlus, { ElDropdownItem } from 'element-plus'

import { useUserStore } from '@/stores/user'
import { getAccessibleProjects } from '@/api/project'
import { clearAllRecent } from '@/utils/navRecent'
import PortalView from '@/views/portal/PortalView.vue'
import GlobalShell from '../GlobalShell.vue'
import PlatformShell from '../PlatformShell.vue'
import PmChrome from '../PmChrome.vue'
import ProjectShell from '../ProjectShell.vue'

vi.mock('@/api/project', () => ({
  getProjectMeta: vi.fn(async () => ({ data: { name: '项目甲' } })),
  getAccessibleProjects: vi.fn(async () => ({ data: { results: [], total: 0 } })),
}))
vi.mock('@/utils/navRecent', async (load) => ({ ...(await load()), clearAllRecent: vi.fn() }))
enableAutoUnmount(afterEach)

async function mountShell(shell, path) {
  const pinia = createPinia()
  setActivePinia(pinia)
  const store = useUserStore()
  store.$patch({ isLoggedIn: true, user: { username: 'admin', role: 'supervisor', is_staff: true } })
  const page = { name: 'ShellChild', emits: ['pm-shell'], template: '<div />' }
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/ui-auto/projects/:projectId/overview', component: page },
    { path: '/:pathMatch(.*)*', component: page },
  ] })
  await router.push({ path, query: { project: '7' } })
  const wrapper = mount(shell, { attachTo: document.body, global: { plugins: [pinia, router, ElementPlus],
    stubs: { ThemeSwitcher: true, ProjectSwitcher: true, AgentStatusIndicator: true, BatchPickBar: true, PmChrome },
  } })
  await flushPromises()
  return { store, router, wrapper }
}

it.each(['/workspace', '/project-management'])('收起 %s 导航文字保留所有可访问目标', async path => {
  const { wrapper, router } = await mountShell(PlatformShell, path)
  const toggle = wrapper.get('.rail-toggle')
  const entries = () => wrapper.findAll('#platform-sidebar nav a').map(a => [
    a.attributes('aria-label'), a.attributes('href'), a.find('svg').element.childElementCount,
  ])
  const before = entries()
  expect(before.length).toBeGreaterThan(1)
  expect(before.every(([label, href, count]) => label && href && count)).toBe(true)
  await toggle.trigger('click')
  expect(toggle.attributes('aria-expanded')).toBe('false')
  expect(wrapper.classes()).toContain('nav-rail')
  expect(entries()).toEqual(before)
  await toggle.trigger('click')
  expect(toggle.attributes('aria-expanded')).toBe('true')
  expect(router.currentRoute.value.query.project).toBe('7')
})

describe('项目选择器', () => {
  it.each([
    ['/deployments', { delivery: 'app', submission: '42' }, { delivery: 'app' }],
    ['/knowledge', { expert: 'opinions', opinion: '42', version: '2' }, { expert: 'opinions' }],
    ['/knowledge', { expert: 'assets', asset: '13', impact: '7' }, { expert: 'assets' }],
    ['/documents', { stage: 'config', type: 'plan', record: '42' }, {}],
    ['/api-test', { section: 'config', tab: 'environments', record: '42' }, { section: 'config', tab: 'environments' }],
  ])('切换 %s 的项目时保留功能页并清除旧项目的详情', async (path, details, keep) => {
    getAccessibleProjects.mockResolvedValueOnce({ data: { results: [{ id: 7, name: '项目甲' }, { id: 8, name: '项目乙' }], total: 2 } })
    const { router, wrapper } = await mountShell(PlatformShell, path)
    await router.push({ path, query: { project: '7', ...details } })
    await wrapper.get('select[aria-label="切换当前项目"]').setValue('8')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ project: '8', ...keep })
  })
})

describe('账户菜单的用户管理入口', () => {
  it.each([
    ['平台工作台', PlatformShell, '/workspace'],
    ['项目管理', PlatformShell, '/project-management'],
    ['UI 全局页', GlobalShell, '/ui-auto/overview'],
    ['UI 项目页', ProjectShell, '/ui-auto/projects/7/overview'],
  ])('%s 退出失败时保留当前导航记录和页面', async (_, shell, path) => {
    const { store, router, wrapper } = await mountShell(shell, path)
    const logout = vi.spyOn(store, 'logout').mockResolvedValue(false)
    clearAllRecent.mockClear()
    const item = wrapper.findAllComponents(ElDropdownItem).find(entry => entry.text() === '退出登录')
    await item.get('[role="menuitem"]').trigger('click')
    await flushPromises()
    expect(logout).toHaveBeenCalledOnce()
    expect(clearAllRecent).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe(path)
  })

  it.each([
    ['门户', PortalView, '/portal', 1],
    ['UI 自动化全局壳', GlobalShell, '/ui-auto/overview', 1],
    ['UI 自动化项目壳（账户和窄屏更多菜单）', ProjectShell, '/ui-auto/projects/7/overview', 2],
    ['平台工作台', PlatformShell, '/workspace', 1],
    ['项目管理顶栏', PlatformShell, '/project-management', 1],
  ])('%s：按能力显隐，点击进入同一全局地址，不带项目上下文', async (_, shell, path, count) => {
    const { store, router, wrapper } = await mountShell(shell, path)
    const entries = () => wrapper.findAllComponents(ElDropdownItem).filter((item) => item.text() === '用户管理')
    await flushPromises()
    expect(entries()).toHaveLength(0)
    store.user = { username: 'member', role: 'tester', is_staff: false, can_manage_users: true }
    await flushPromises()
    expect(entries()).toHaveLength(count)
    for (const item of entries()) {
      await item.get('[role="menuitem"]').trigger('click')
      await flushPromises()
      expect(router.currentRoute.value.fullPath).toBe('/settings/users')
      await router.push({ path, query: { project: '7' } })
      await flushPromises()
    }
    store.user.can_manage_users = false
    await flushPromises()
    expect(entries()).toHaveLength(0)
  })

  it('项目管理的账户身份优先使用 /me.role，项目负责人既不能改标签也不能解锁入口', async () => {
    const { store, wrapper } = await mountShell(PlatformShell, '/project-management')
    const project = wrapper.getComponent({ name: 'ShellChild' })
    const label = () => wrapper.get('.role-button small').text()
    store.user = { username: 'member', role: 'tester', can_manage_users: false }
    project.vm.$emit('pm-shell', { supervisor: true, recordDisabled: false })
    await flushPromises()
    expect(label()).toBe('测试人员')
    expect(wrapper.findAllComponents(ElDropdownItem).some(item => item.text() === '用户管理')).toBe(false)
    store.user.role = 'supervisor'
    project.vm.$emit('pm-shell', { supervisor: false, recordDisabled: true })
    await flushPromises()
    expect(label()).toBe('测试主管')
    expect(wrapper.get('[aria-label="记录工作"]').element.disabled).toBe(true)
    delete store.user.role
    project.vm.$emit('pm-shell', { supervisor: true, recordDisabled: false })
    await flushPromises()
    expect(label()).toBe('测试主管')
  })
})
