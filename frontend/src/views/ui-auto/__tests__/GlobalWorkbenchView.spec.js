import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

const apiMock = vi.hoisted(() => ({ getMyRecentRuns: vi.fn() }))
vi.mock('@/api/uiAuto', () => apiMock)

import GlobalWorkbenchView from '../GlobalWorkbenchView.vue'
import workbenchSource from '../GlobalWorkbenchView.vue?raw'

const NOTE_HINT = '含手动单跑、批量执行与历史集运行/前置产生的报告'

// 时间故意不带时区：格式化断言与运行机时区无关（后端 ISO 串由 dayjs 解析）
const PLANNED = {
  type: 'plan',
  title: '夜间回归计划',
  status: 'running',
  occurred_at: '2026-10-24 22:13:00',
  url: '/ui-auto/projects/9/plans/3/runs/12',
  project: { id: 9, name: '项目甲' },
}
const SUITE_ROW = {
  type: 'suite',
  title: '冒烟测试集',
  status: 'partial',
  occurred_at: '2026-10-23 09:05:00',
  url: '/ui-auto/projects/5/suites/8/runs/77',
  project: { id: 5, name: '项目乙' },
}
// 后端只为 case 行加 batch（trigger_type=batch 的单跑报告），plan/suite 行永无该字段
const CASE_ROW = {
  type: 'case',
  title: '登录用例',
  status: 'failed',
  occurred_at: '2026-10-22 18:40:00',
  batch: true,
  url: '/ui-auto/projects/5/reports/321/detail',
  project: { id: 5, name: '项目乙' },
}

const makeRows = (count = 3) => {
  const head = [PLANNED, SUITE_ROW, CASE_ROW]
  const tail = Array.from({ length: Math.max(count - head.length, 0) }, (_, i) => ({
    ...CASE_ROW,
    title: `填充用例 ${i + 4}`,
    status: 'success',
    occurred_at: '2026-10-21 10:00:00',
    url: `/ui-auto/projects/5/reports/${400 + i}/detail`,
  }))
  return [...head, ...tail].slice(0, count)
}

const makeRouter = () => createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/overview', name: 'UiAutoOverview', component: { template: '<div class="overview-stub" />' } },
    { path: '/:pathMatch(.*)*', component: { template: '<div class="target-stub" />' } },
  ],
})

const mounted = []

const mountView = async () => {
  const router = makeRouter()
  await router.push('/start')
  await router.isReady()
  const wrapper = mount(GlobalWorkbenchView, {
    global: { plugins: [router, ElementPlus] },
  })
  mounted.push(wrapper)
  await flushPromises()
  return { router, wrapper }
}

const rowsOf = (wrapper) => wrapper.findAll('.run-row')
// case 行可能同时有「批量」tag，状态 tag 取不在批量 tag 内的那枚
const statusTagOf = (row) => row.findAll('.el-tag').find((tag) => !tag.element.closest('.batch-tag'))

describe('GlobalWorkbenchView（全局工作台：我的最近执行）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    apiMock.getMyRecentRuns.mockReset()
    apiMock.getMyRecentRuns.mockResolvedValue({ data: { note_hint: NOTE_HINT, results: makeRows(3) } })
  })

  afterEach(() => {
    mounted.splice(0).forEach((wrapper) => wrapper.unmount())
  })

  it('工作台内容使用可用全宽，不再限制为 1080px', () => {
    expect(workbenchSource).toContain('width: 100%')
    expect(workbenchSource).not.toContain('max-width: 1080px')
  })

  it('渲染 20 行记录：类型图标/标题/状态/时间/项目名', async () => {
    apiMock.getMyRecentRuns.mockResolvedValue({ data: { note_hint: NOTE_HINT, results: makeRows(20) } })
    const { wrapper } = await mountView()

    const rows = rowsOf(wrapper)
    expect(rows).toHaveLength(20)
    expect(rows.map((row) => row.attributes('data-type')).slice(0, 3)).toEqual(['plan', 'suite', 'case'])
    expect(rows[0].find('.row-title').text()).toBe('夜间回归计划')
    expect(rows[0].find('.row-time').text()).toBe('10-24 22:13')
    expect(rows[0].find('.row-project').text()).toBe('项目甲')
    expect(rows[1].find('.row-time').text()).toBe('10-23 09:05')
    expect(rows[2].find('.row-project').text()).toBe('项目乙')

    // 三种类型图标各不相同（svg path 互异），且每行都有图标
    const iconHtml = rows.slice(0, 3).map((row) => row.find('.row-type').html())
    iconHtml.forEach((html) => expect(html).toContain('<svg'))
    expect(new Set(iconHtml).size).toBe(3)
  })

  it('「批量」tag 只出现在 case 行', async () => {
    const { wrapper } = await mountView()

    const rows = rowsOf(wrapper)
    expect(rows.map((row) => row.attributes('data-type')).slice(0, 3)).toEqual(['plan', 'suite', 'case'])
    expect(rows.filter((row) => row.find('.batch-tag').exists()).map((row) => row.attributes('data-type')))
      .toEqual(['case'])
    expect(rows[2].find('.batch-tag').text()).toBe('批量')
    expect(rows[1].find('.batch-tag').exists()).toBe(false)
  })

  it('状态文案按类型区分：plan failed=未通过、suite success/failed=全部通过/全部失败', async () => {
    apiMock.getMyRecentRuns.mockResolvedValue({
      data: {
        note_hint: NOTE_HINT,
        results: [
          { ...PLANNED, status: 'failed' },
          { ...SUITE_ROW, status: 'success' },
          { ...SUITE_ROW, status: 'failed' },
          { ...CASE_ROW, status: 'success' },
          { ...CASE_ROW, status: 'failed' },
        ],
      },
    })
    const { wrapper } = await mountView()

    const tags = rowsOf(wrapper).map((row) => statusTagOf(row))
    expect(tags.map((tag) => tag.text())).toEqual(['未通过', '全部通过', '全部失败', '通过', '失败'])
    // tag 类型随文案语义：未通过 / 全部失败为 danger，全部通过 / 通过为 success
    expect(tags.map((tag) => tag.classes().find((name) => name.startsWith('el-tag--'))))
      .toEqual(['el-tag--danger', 'el-tag--success', 'el-tag--danger', 'el-tag--success', 'el-tag--danger'])
  })

  it('状态 tag 沿用既有文案映射，未知状态原样展示', async () => {
    apiMock.getMyRecentRuns.mockResolvedValue({
      data: {
        note_hint: NOTE_HINT,
        results: [
          { ...CASE_ROW, status: 'success' },
          { ...CASE_ROW, status: 'blocked' },
          { ...CASE_ROW, status: 'mystery-state' },
        ],
      },
    })
    const { wrapper } = await mountView()

    const rows = rowsOf(wrapper)
    expect(statusTagOf(rows[0]).text()).toBe('通过')
    expect(statusTagOf(rows[1]).text()).toBe('前置失败')
    expect(statusTagOf(rows[2]).text()).toBe('mystery-state')
  })

  it('行点击直接跳后端返回的 url（不在前端拼路径）', async () => {
    const { router, wrapper } = await mountView()
    const pushSpy = vi.spyOn(router, 'push')

    await rowsOf(wrapper)[1].trigger('click')
    await flushPromises()

    expect(pushSpy).toHaveBeenCalledTimes(1)
    expect(pushSpy).toHaveBeenCalledWith(SUITE_ROW.url)
    expect(router.currentRoute.value.fullPath).toBe(SUITE_ROW.url)
  })

  it('空态「还没有执行记录」+〔去汇总〕回落大屏概览', async () => {
    apiMock.getMyRecentRuns.mockResolvedValue({ data: { note_hint: NOTE_HINT, results: [] } })
    const { router, wrapper } = await mountView()
    const pushSpy = vi.spyOn(router, 'push')

    const empty = wrapper.find('.workbench-empty')
    expect(empty.exists()).toBe(true)
    expect(empty.text()).toContain('还没有执行记录')
    expect(rowsOf(wrapper)).toHaveLength(0)

    await empty.find('.empty-action').trigger('click')
    await flushPromises()

    expect(pushSpy).toHaveBeenCalledWith('/ui-auto/overview')
  })

  it('尾注声明仅展示可访问项目，note_hint 落在 tooltip', async () => {
    const { wrapper } = await mountView()

    expect(wrapper.find('.workbench-foot .foot-note').text()).toBe('仅显示你可访问项目的记录')
    const tips = wrapper.findAllComponents({ name: 'ElTooltip' }).map((tip) => tip.props('content'))
    expect(tips).toContain(NOTE_HINT)
  })

  it('首屏请求未回时展示骨架，不回显空态', async () => {
    let resolveRuns
    apiMock.getMyRecentRuns.mockReturnValue(new Promise((resolve) => { resolveRuns = resolve }))
    const { wrapper } = await mountView()

    expect(wrapper.find('.workbench-skeleton').exists()).toBe(true)
    expect(wrapper.find('.workbench-empty').exists()).toBe(false)
    expect(rowsOf(wrapper)).toHaveLength(0)

    resolveRuns({ data: { note_hint: NOTE_HINT, results: makeRows(3) } })
    await flushPromises()

    expect(wrapper.find('.workbench-skeleton').exists()).toBe(false)
    expect(rowsOf(wrapper)).toHaveLength(3)
  })

  it('加载失败展示重试（壳不受影响），重试成功渲染列表', async () => {
    apiMock.getMyRecentRuns.mockRejectedValueOnce(new Error('boom'))
    const { wrapper } = await mountView()

    const error = wrapper.find('.workbench-error')
    expect(error.exists()).toBe(true)
    expect(error.text()).toContain('加载失败')
    expect(rowsOf(wrapper)).toHaveLength(0)

    await error.find('.el-button').trigger('click')
    await flushPromises()

    expect(apiMock.getMyRecentRuns).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.workbench-error').exists()).toBe(false)
    expect(rowsOf(wrapper)).toHaveLength(3)
  })

  it('卸载时取消在途请求（代次 + signal）', async () => {
    let resolveRuns
    apiMock.getMyRecentRuns.mockReturnValue(new Promise((resolve) => { resolveRuns = resolve }))
    const { wrapper } = await mountView()

    const config = apiMock.getMyRecentRuns.mock.calls[0][0]
    expect(config?.signal).toBeInstanceOf(AbortSignal)
    expect(config.signal.aborted).toBe(false)

    wrapper.unmount()
    mounted.splice(mounted.indexOf(wrapper), 1)

    expect(config.signal.aborted).toBe(true)
    resolveRuns({ data: { note_hint: NOTE_HINT, results: makeRows(3) } })
    await flushPromises()
  })
})
