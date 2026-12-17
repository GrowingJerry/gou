import { describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import PlaceholderView from '../PlaceholderView.vue'
import ApiTestPlaceholder from '@/views/api-test/PlaceholderView.vue'
import PerfTestPlaceholder from '@/views/perf-test/PlaceholderView.vue'
import TestMgmtPlaceholder from '@/views/test-mgmt/PlaceholderView.vue'

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/portal', component: { template: '<div>portal</div>' } },
  ],
})

const mountView = async (component, props) => {
  await testRouter.push('/portal')
  await testRouter.isReady()
  const wrapper = mount(component, {
    props,
    global: { plugins: [testRouter, ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

// US-NAV-01 B1：占位页由 GlobalShell 承载，自身不再渲染左菜单壳
const expectShellFree = (wrapper) => {
  expect(wrapper.find('.subsystem-layout').exists()).toBe(false)
  expect(wrapper.findAll('.el-menu-item')).toHaveLength(0)
  expect(wrapper.find('.layout-header').exists()).toBe(false)
}

describe('PlaceholderView 去壳（US-NAV-01 B1）', () => {
  it('可独立挂载：渲染规划中文案与返回门户入口，不再渲染 旧壳 壳', async () => {
    const wrapper = await mountView(PlaceholderView, {
      subsystemName: '接口测试平台',
      description: '接口测试功能正在规划建设中，敬请期待...',
    })
    expectShellFree(wrapper)
    expect(wrapper.find('.placeholder-container').exists()).toBe(true)
    expect(wrapper.text()).toContain('接口测试平台 · 规划中')
    expect(wrapper.text()).toContain('接口测试功能正在规划建设中')
    expect(wrapper.findAll('button').some((b) => b.text().includes('返回门户'))).toBe(true)
  })

  it('不再声明 menuItems prop（壳已由 GlobalShell 承担）', () => {
    expect(PlaceholderView.props).toHaveProperty('subsystemName')
    expect(PlaceholderView.props).toHaveProperty('description')
    expect(PlaceholderView.props).not.toHaveProperty('menuItems')
  })
})

describe('子系统占位页去壳（US-NAV-01 B1）', () => {
  it.each([
    ['接口测试平台', ApiTestPlaceholder],
    ['性能测试平台', PerfTestPlaceholder],
    ['测试管理平台', TestMgmtPlaceholder],
  ])('%s 占位页只渲染内容层，不渲染 旧壳 壳', async (name, component) => {
    const wrapper = await mountView(component)
    expectShellFree(wrapper)
    expect(wrapper.text()).toContain(`${name} · 规划中`)
  })
})
