import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import PlanListView from '../PlanListView.vue'
import {
  archivePlan, createPlan, deletePlan, duplicatePlan, getPlans, updatePlan,
} from '@/api/uiAuto'
import { getListPref } from '@/utils/listPrefs'

// #64：本环境 jsdom 的 localStorage 被 Node 内建不可用实现遮蔽（sessionStorage 正常），
// listPrefs 已做缺席降级；此处按浏览器语义补内存版 stub 供偏好持久化断言（同 ElementListView.spec）
vi.stubGlobal('localStorage', (() => {
  let s = {}
  return {
    getItem: (k) => (k in s ? s[k] : null),
    setItem: (k, v) => { s[k] = String(v) },
    removeItem: (k) => { delete s[k] },
    clear: () => { s = {} },
  }
})())

// US-PLAN-01：API 层整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getPlans: vi.fn(),
  createPlan: vi.fn(),
  updatePlan: vi.fn(),
  deletePlan: vi.fn(),
  archivePlan: vi.fn(),
  duplicatePlan: vi.fn(),
}))

const PLANS = [
  {
    id: 7, project: 1, name: '夜间回归计划', goal: '每晚验证核心链路',
    status: 'draft', status_display: '草稿', stage_count: 3,
    last_run_status: null, last_run_id: null, last_run_at: null,
    last_run_current_stage_no: null, created_by_name: 'admin',
    updated_at: '2026-09-20T10:00:00',
  },
  {
    id: 8, project: 1, name: '发版验收计划', goal: '',
    status: 'active', status_display: '进行中', stage_count: 2,
    last_run_status: 'failed', last_run_id: 31, last_run_at: '2026-09-21T10:00:00',
    last_run_current_stage_no: 2, created_by_name: 'admin',
    updated_at: '2026-09-21T10:00:00',
  },
  {
    id: 9, project: 1, name: '旧版归档计划', goal: '历史版本',
    status: 'archived', status_display: '已归档', stage_count: 1,
    last_run_status: 'passed', last_run_id: 30, last_run_at: '2026-09-01T10:00:00',
    last_run_current_stage_no: null, created_by_name: '',
    updated_at: '2026-09-02T10:00:00',
  },
]

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/plans', component: PlanListView },
    { path: '/ui-auto/projects/:projectId/plans/:planId', component: { template: '<div>plan-detail</div>' } },
  ],
})

const mountView = async () => {
  await testRouter.push('/ui-auto/projects/1/plans')
  await testRouter.isReady()
  const wrapper = mount(PlanListView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

const findButton = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const findRow = (wrapper, name) =>
  wrapper.findAll('.el-table__row').find((r) => r.text().includes(name))
const overlayByTitle = (wrapper, title) =>
  wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === title)

describe('PlanListView（US-PLAN-01 计划列表）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    localStorage.clear()
    getPlans.mockResolvedValue({ data: { results: structuredClone(PLANS), total: PLANS.length } })
    createPlan.mockResolvedValue({ message: '创建成功', data: { id: 20 } })
    updatePlan.mockResolvedValue({ message: '保存成功', data: {} })
    deletePlan.mockResolvedValue({ message: '删除成功' })
    archivePlan.mockResolvedValue({ message: '已归档', data: {} })
    duplicatePlan.mockResolvedValue({ message: '已复制', data: { id: 21, name: '夜间回归计划（副本）' } })
  })

  it('列表渲染名称/目标/状态 tag/阶段数/最近运行与更新时间', async () => {
    const wrapper = await mountView()
    expect(getPlans).toHaveBeenCalledWith(
      1, { page: 1, page_size: 10 }, expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )

    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(3)

    const nightly = findRow(wrapper, '夜间回归计划')
    const cells = nightly.findAll('td')
    expect(cells[1].text()).toBe('每晚验证核心链路')
    expect(cells[2].text()).toBe('草稿')
    expect(cells[3].text()).toBe('3')
    // 无运行记录：占位「—」且不渲染状态 tag
    expect(cells[4].text()).toBe('—')
    expect(cells[5].text()).toMatch(/2026/)

    // active 计划：状态 tag + 最近运行状态与时间
    const release = findRow(wrapper, '发版验收计划')
    expect(release.text()).toContain('进行中')
    expect(release.text()).toContain('未通过')
    expect(release.text()).toContain('2026')
    // 目标为空：占位「—」
    expect(release.findAll('td')[1].text()).toBe('—')
    // 已归档 tag 走压暗样式钩子
    expect(findRow(wrapper, '旧版归档计划').find('.plan-status--archived').exists()).toBe(true)
    wrapper.unmount()
  })

  it('空态引导新建计划', async () => {
    getPlans.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('计划把多个测试集按顺序编排成一条执行流水线')
    expect(wrapper.findAll('button').filter((b) => b.text().includes('新建计划')).length).toBe(2)
    wrapper.unmount()
  })

  it('卸载即 abort 在途列表请求（页面级 AbortController，ERR_CANCELED 由拦截器静默）', async () => {
    let captured = null
    getPlans.mockImplementation((id, params, config) => {
      captured = config?.signal
      return new Promise(() => {})  // 保持在途：模拟路由快速离开
    })
    const wrapper = await mountView()
    expect(captured).toBeInstanceOf(AbortSignal)
    expect(captured.aborted).toBe(false)

    wrapper.unmount()
    expect(captured.aborted).toBe(true)
  })

  it('「进入」跳转计划详情', async () => {
    const wrapper = await mountView()
    const row = findRow(wrapper, '夜间回归计划')
    await row.findAll('button').find((b) => b.text() === '进入').trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/plans/7')
    wrapper.unmount()
  })

  it('新建计划：名称与目标按弹窗输入落库并刷新列表', async () => {
    const wrapper = await mountView()
    await findButton(wrapper, '新建计划').trigger('click')
    await flushPromises()

    const overlay = overlayByTitle(wrapper, '新建计划')
    await overlay.find('input[placeholder="如：夜间回归计划"]').setValue('冒烟计划')
    await overlay.find('textarea').setValue('上线前冒烟')
    await findButton(overlay, '确定').trigger('click')
    await flushPromises()

    expect(createPlan).toHaveBeenCalledWith(1, { name: '冒烟计划', goal: '上线前冒烟' })
    expect(getPlans).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('新建计划：名称为空时不提交并提示必填', async () => {
    const wrapper = await mountView()
    await findButton(wrapper, '新建计划').trigger('click')
    await flushPromises()

    const overlay = overlayByTitle(wrapper, '新建计划')
    await findButton(overlay, '确定').trigger('click')
    await flushPromises()

    expect(createPlan).not.toHaveBeenCalled()
    expect(overlay.text()).toContain('请输入计划名称')
    wrapper.unmount()
  })

  it('编辑仅对 draft 计划开放，保存后刷新列表', async () => {
    const wrapper = await mountView()
    // active 行不提供编辑入口
    expect(findRow(wrapper, '发版验收计划').findAll('button').some((b) => b.text() === '编辑')).toBe(false)

    const row = findRow(wrapper, '夜间回归计划')
    await row.findAll('button').find((b) => b.text() === '编辑').trigger('click')
    await flushPromises()

    const overlay = overlayByTitle(wrapper, '编辑计划')
    const nameInput = overlay.find('input[placeholder="如：夜间回归计划"]')
    expect(nameInput.element.value).toBe('夜间回归计划')
    await nameInput.setValue('夜间回归计划v2')
    await findButton(overlay, '确定').trigger('click')
    await flushPromises()

    expect(updatePlan).toHaveBeenCalledWith(7, { name: '夜间回归计划v2', goal: '每晚验证核心链路' })
    expect(getPlans).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('归档：仅 active 计划提供入口，二次确认后调接口并刷新列表', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    // 草稿需先激活、已归档无需再归档：两行都不给归档入口
    expect(findRow(wrapper, '夜间回归计划').findAll('button').some((b) => b.text() === '归档')).toBe(false)

    const row = findRow(wrapper, '发版验收计划')
    await row.findAll('button').find((b) => b.text() === '归档').trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('确定归档计划「发版验收计划」'),
      '归档计划',
      expect.objectContaining({ confirmButtonText: '确定归档' }),
    )
    expect(archivePlan).toHaveBeenCalledWith(8)
    expect(getPlans).toHaveBeenCalledTimes(2)
    expect(findRow(wrapper, '旧版归档计划').findAll('button').some((b) => b.text() === '归档')).toBe(false)
    wrapper.unmount()
  })

  it('取消归档不调接口', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = await mountView()
    await findRow(wrapper, '发版验收计划').findAll('button').find((b) => b.text() === '归档').trigger('click')
    await flushPromises()
    expect(archivePlan).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('删除需二次确认，确认后调接口并刷新列表', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    const row = findRow(wrapper, '夜间回归计划')

    await row.findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('确定删除计划「夜间回归计划」'),
      '删除计划',
      expect.objectContaining({ confirmButtonText: '确定删除' }),
    )
    expect(deletePlan).toHaveBeenCalledWith(7)
    expect(getPlans).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('取消删除不调接口', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = await mountView()
    await findRow(wrapper, '夜间回归计划').findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()
    expect(deletePlan).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('active 计划删除：提示「请先归档」且不调删除接口', async () => {
    const alertSpy = vi.spyOn(ElMessageBox, 'alert').mockResolvedValue('confirm')
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    const row = findRow(wrapper, '发版验收计划')

    await row.findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()

    expect(alertSpy).toHaveBeenCalledWith(
      expect.stringContaining('请先归档'),
      '无法删除计划',
      expect.objectContaining({ confirmButtonText: '知道了' }),
    )
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(deletePlan).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('复制为新草稿：调接口、提示并刷新列表', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountView()
    const row = findRow(wrapper, '夜间回归计划')

    await row.findAll('button').find((b) => b.text() === '复制').trigger('click')
    await flushPromises()

    expect(duplicatePlan).toHaveBeenCalledWith(7)
    expect(successSpy.mock.calls[0][0]).toContain('已复制为新草稿')
    expect(getPlans).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('名称搜索按当前页本地过滤并持久化偏好（键 plans）', async () => {
    const wrapper = await mountView()
    expect(getPlans).toHaveBeenCalledTimes(1)

    await wrapper.find('.search-input input').setValue('归档')
    await flushPromises()
    expect(wrapper.findAll('.el-table__row').length).toBe(1)
    expect(getPlans).toHaveBeenCalledTimes(1)
    expect(getListPref('plans', 'keyword:1')).toBe('归档')
    wrapper.unmount()
  })

})
