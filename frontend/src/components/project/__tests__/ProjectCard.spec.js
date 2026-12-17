import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import ProjectCard from '../ProjectCard.vue'

const card = (overrides = {}) => ({
  id: 7,
  name: '项目甲',
  canManage: true,
  canDownload: true,
  hasMetrics: true,
  passCount: 1,
  totalCount: 2,
  activityCount: 2,
  lastActivityAt: '2026-10-25T09:00:00',
  lastActivityStatus: 'success',
  trend: [{ date: '2026-10-24', pass_count: 1, total_count: 1, activity_count: 1 }],
  trendOmitted: false,
  ...overrides,
})

const mountCard = () => mount(ProjectCard, {
  props: { project: card() },
  global: { plugins: [ElementPlus] },
})

describe('ProjectCard 卡片动作', () => {
  it('点 ⋯ 菜单项「编辑」只发 edit，不触发进入项目（真实浏览器会冒泡到卡片）', async () => {
    const wrapper = mountCard()
    await wrapper.find('.card-menu-trigger').trigger('click')
    const item = wrapper.findAll('.el-dropdown-menu__item').find((node) => node.text() === '编辑')
    expect(item).toBeTruthy()
    await item.trigger('click')

    expect(wrapper.emitted('edit')).toHaveLength(1)
    expect(wrapper.emitted('open')).toBeUndefined()
  })

  it('点 ⋯ 菜单项「删除」只发 delete，不触发进入项目', async () => {
    const wrapper = mountCard()
    await wrapper.find('.card-menu-trigger').trigger('click')
    const item = wrapper.findAll('.el-dropdown-menu__item').find((node) => node.text() === '删除')
    expect(item).toBeTruthy()
    await item.trigger('click')

    expect(wrapper.emitted('delete')).toHaveLength(1)
    expect(wrapper.emitted('open')).toBeUndefined()
  })

  it('无 canManage 时不渲染 ⋯，仍有下载动作', async () => {
    const wrapper = mount(ProjectCard, {
      props: { project: card({ canManage: false }) },
      global: { plugins: [ElementPlus] },
    })
    expect(wrapper.find('.card-menu-trigger').exists()).toBe(false)
    await wrapper.find('.card-download').trigger('click')
    expect(wrapper.emitted('download')).toHaveLength(1)
    expect(wrapper.emitted('open')).toBeUndefined()
  })
})

describe('ProjectCard 指标态', () => {
  const mountWith = (project, extra = {}) => mount(ProjectCard, {
    props: { project, ...extra },
    global: { plugins: [ElementPlus] },
  })

  it('无指标且指标请求仍在途：页脚显示数据加载中', () => {
    const wrapper = mountWith(card({ hasMetrics: false }), { metricsPending: true })
    expect(wrapper.find('.card-foot-note').text()).toBe('数据加载中')
    expect(wrapper.text()).toContain('指标暂不可用')
  })

  it('无指标且指标请求已结束：页脚显示指标暂不可用而不是加载中', () => {
    const wrapper = mountWith(card({ hasMetrics: false }), { metricsPending: false })
    expect(wrapper.find('.card-foot-note').text()).toBe('指标暂不可用')
    expect(wrapper.find('.card-foot-note').text()).not.toBe('数据加载中')
  })

  it('⋯ 触发器由 el-dropdown 注入 tabindex，可键盘聚焦', () => {
    const wrapper = mountWith(card())
    expect(wrapper.find('.card-menu-trigger').attributes('tabindex')).toBe('0')
  })
})
