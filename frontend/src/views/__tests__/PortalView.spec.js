import { afterEach, describe, expect, it } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import ElementPlus from 'element-plus'

import { useHelpStore } from '@/stores/help'
import PortalView from '../portal/PortalView.vue'

enableAutoUnmount(afterEach)
const destinations = [
  ['UI自动化平台', '/ui-auto'],
  ['接口测试平台', '/api-test'],
  ['轻量冒烟负载', '/perf-test'],
  ['测试管理平台', '/project-management'],
]

async function mountView(path = '/portal') {
  const pinia = createPinia()
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }],
  })
  await router.push(path)
  const wrapper = mount(PortalView, { global: { plugins: [pinia, router, ElementPlus] } })
  return { wrapper, router, help: useHelpStore(pinia) }
}

describe('PortalView', () => {
  it('目录展示四个带有可访问名称与说明的真实链接', async () => {
    const { wrapper } = await mountView()
    const links = wrapper.findAll('main ul a')
    expect(links).toHaveLength(destinations.length)
    for (const [i, link] of links.entries()) {
      expect(link.attributes('href')).toBe(destinations[i][1])
      expect(wrapper.get('#' + link.attributes('aria-labelledby')).text()).toBe(destinations[i][0])
      expect(wrapper.get('#' + link.attributes('aria-describedby')).text()).not.toBe('')
    }
  })

  it.each(destinations)('点击%s进入对应子系统', async (_, path) => {
    const { wrapper, router } = await mountView()
    await wrapper.get(`a[href="${path}"]`).trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe(path)
  })

  it('门户保留个人快捷入口和帮助，聚焦子系统切换曲面视角且不跳转', async () => {
    const { wrapper, help, router } = await mountView()
    expect(wrapper.find('time').exists()).toBe(false)
    expect(wrapper.findAll('.banner-links a').map(a => a.attributes('href')))
      .toEqual(['/workspace','/my-todos','/workspace?tab=records'])
    const link = wrapper.get('a[href="/api-test"]')
    await link.trigger('focus')
    expect(wrapper.get('canvas').attributes('data-focus')).toBe('1')
    expect(router.currentRoute.value.path).toBe('/portal')
    await link.trigger('blur')
    expect(wrapper.get('canvas').attributes('data-focus')).toBe('-1')
    await wrapper.get('button[aria-label="帮助中心"]').trigger('click')
    expect(help.visible).toBe(true)
  })

  it('权限待确认时保留重新验证入口', async () => {
    const { wrapper } = await mountView('/portal?userAccess=unverified')
    expect(wrapper.get('[role="alert"] a').attributes('href')).toBe('/settings/users')
  })
})
