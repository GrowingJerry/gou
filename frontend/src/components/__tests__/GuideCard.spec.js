import { describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import GuideCard from '../GuideCard.vue'

const makeProgress = (overrides = {}) => ({
  steps: {
    agent: { state: 'todo', deviceName: '' },
    case: { state: 'todo' },
    suite: { state: 'todo' },
    report: { state: 'todo' },
    ...overrides,
  },
  retry: vi.fn(),
})

const makeRouter = (withMetrics = true) => createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/workbench', name: 'UiAutoProjectOverview', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/cases', name: 'UiAutoCases', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/suites', name: 'UiAutoSuites', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/agents', name: 'UiAutoAgents', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/reports', name: 'UiAutoReports', component: { template: '<div />' } },
    ...(withMetrics
      ? [{ path: '/ui-auto/projects/:projectId/metrics', name: 'UiAutoMetrics', component: { template: '<div />' } }]
      : []),
  ],
})

const mountCard = async (progress, withMetrics = true) => {
  const router = makeRouter(withMetrics)
  await router.push('/')
  await router.isReady()
  const wrapper = mount(GuideCard, {
    props: { progress, projectId: 7 },
    global: { plugins: [router, ElementPlus] },
  })
  return { wrapper, router }
}

const buttonByText = (wrapper, text) => wrapper.findAll('button')
  .find((btn) => btn.text().includes(text))

describe('GuideCard（US-GUIDE-01 V-1）', () => {
  it('渲染四步任务清单，未完成前置时③④锁定', async () => {
    const { wrapper } = await mountCard(makeProgress())

    const steps = wrapper.findAll('.guide-step')
    expect(steps).toHaveLength(4)
    expect(steps[0].text()).toContain('下载并启动 Agent')
    expect(steps[1].text()).toContain('录制你的第一个用例')
    expect(steps[2].text()).toContain('创建测试集并跑一轮')
    expect(steps[2].text()).toContain('完成②后解锁')
    expect(steps[3].text()).toContain('查看报告与大报表')
    expect(steps[3].text()).toContain('完成③后解锁')
    expect(buttonByText(wrapper, '去创建测试集')).toBeUndefined()
  })

  it('未完成 Agent 步骤直达下载弹窗', async () => {
    const { wrapper, router } = await mountCard(makeProgress())
    await buttonByText(wrapper, '去下载').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('UiAutoAgents')
    expect(router.currentRoute.value.query).toEqual({ download: '1' })
  })

  it('前置完成后逐级解锁并显示跳转入口', async () => {
    const first = await mountCard(makeProgress({ case: { state: 'done' } }))
    expect(first.wrapper.findAll('.guide-step')[2].text()).not.toContain('完成②后解锁')
    expect(buttonByText(first.wrapper, '去创建测试集')).toBeTruthy()
    expect(first.wrapper.findAll('.guide-step')[3].text()).toContain('完成③后解锁')

    const second = await mountCard(makeProgress({
      case: { state: 'done' },
      suite: { state: 'done' },
    }))
    expect(second.wrapper.findAll('.guide-step')[3].text()).not.toContain('完成③后解锁')
    expect(buttonByText(second.wrapper, '去看报告')).toBeTruthy()
  })

  it('①完成显示 device-name 与复制入口，点击复用添加 Agent 弹窗', async () => {
    const { wrapper, router } = await mountCard(makeProgress({
      agent: { state: 'done', deviceName: 'DESKTOP-A' },
    }))

    expect(wrapper.text()).toContain('已连接（DESKTOP-A）')
    await buttonByText(wrapper, '复制启动命令').trigger('click')
    await flushPromises()

    expect(router.currentRoute.value.name).toBe('UiAutoAgents')
    expect(router.currentRoute.value.query).toEqual({ add: '1' })
  })

  it('未完成步跳转：②用例页、③测试集页', async () => {
    const { wrapper, router } = await mountCard(makeProgress({
      case: { state: 'done' },
    }))

    await buttonByText(wrapper, '去创建测试集').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('UiAutoSuites')

    const casesCard = await mountCard(makeProgress())
    await buttonByText(casesCard.wrapper, '去录制').trigger('click')
    await flushPromises()
    expect(casesCard.router.currentRoute.value.name).toBe('UiAutoCases')
  })

  it('④按路由存在性跳大报表，未注册时回退报告列表（BR-14）', async () => {
    const withMetrics = await mountCard(makeProgress({ case: { state: 'done' }, suite: { state: 'done' } }))
    await buttonByText(withMetrics.wrapper, '去看报告').trigger('click')
    await flushPromises()
    expect(withMetrics.router.currentRoute.value.name).toBe('UiAutoMetrics')

    const withoutMetrics = await mountCard(
      makeProgress({ case: { state: 'done' }, suite: { state: 'done' } }), false)
    await buttonByText(withoutMetrics.wrapper, '去看报告').trigger('click')
    await flushPromises()
    expect(withoutMetrics.router.currentRoute.value.name).toBe('UiAutoReports')
  })

  it('判定失败只影响该步，可重试', async () => {
    const progress = makeProgress({ agent: { state: 'error', deviceName: '' } })
    const { wrapper } = await mountCard(progress)

    expect(wrapper.findAll('.guide-step')[0].text()).toContain('判定失败')
    // 其余步不受影响：②仍可跳转
    expect(buttonByText(wrapper, '去录制')).toBeTruthy()

    await buttonByText(wrapper, '重试').trigger('click')
    expect(progress.retry).toHaveBeenCalledWith('agent')
  })

  it('[×收起] 由宿主处理', async () => {
    const { wrapper } = await mountCard(makeProgress())

    await wrapper.find('.guide-dismiss').trigger('click')

    expect(wrapper.emitted('dismiss')).toHaveLength(1)
  })
})
