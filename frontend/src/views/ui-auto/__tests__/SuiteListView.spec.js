import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessageBox } from 'element-plus'

import SuiteListView from '../SuiteListView.vue'
import {
  createSuite, deleteSuite, getAuthProfiles, getSuiteEstimate, getSuites, runSuite,
  updateSuite,
} from '@/api/uiAuto'
import { getProjectMeta } from '@/api/project'
import { useShellStore } from '@/stores/shell'

// US-SUITE-01：API 层整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getSuites: vi.fn(),
  createSuite: vi.fn(),
  updateSuite: vi.fn(),
  deleteSuite: vi.fn(),
  runSuite: vi.fn(),
  getAuthProfiles: vi.fn(),
  getSuiteEstimate: vi.fn(),
}))

// US-NAV-01：去壳后项目上下文改取九字段 meta（无 env_vars/case_count）
vi.mock('@/api/project', () => ({
  getProjectMeta: vi.fn(),
}))

const SUITES = [
  {
    id: 11, project: 1, name: '登录冒烟集', purpose_tag: 'smoke', purpose_tag_display: '冒烟',
    environment: 'https://dev.example.com', auth_profile: 3, auth_profile_name: 'admin',
    case_count: 2, last_run_status: 'partial', last_run_id: 30,
    last_run_at: '2026-09-20T10:00:00', created_at: '2026-09-01T10:00:00',
  },
  {
    id: 13, project: 1, name: '无环境回归集', purpose_tag: 'regression', purpose_tag_display: '回归',
    environment: '', auth_profile: null, auth_profile_name: '',
    case_count: 3, last_run_status: null, last_run_id: null,
    last_run_at: null, created_at: '2026-09-02T10:00:00',
  },
  {
    id: 12, project: 1, name: '空集', purpose_tag: 'custom', purpose_tag_display: '自定义',
    environment: '', auth_profile: null, auth_profile_name: '',
    case_count: 0, last_run_status: null, last_run_id: null,
    last_run_at: null, created_at: '2026-09-03T10:00:00',
  },
]

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/suites', component: SuiteListView },
    { path: '/ui-auto/projects/:projectId/suites/:suiteId', component: { template: '<div>suite-detail</div>' } },
  ],
})

const mountView = async () => {
  await testRouter.push('/ui-auto/projects/1/suites')
  await testRouter.isReady()
  const wrapper = mount(SuiteListView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

const findButton = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const findRow = (wrapper, name) =>
  wrapper.findAll('.el-table__row').find((r) => r.text().includes(name))
const overlayByTitle = (wrapper, title) =>
  wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === title)

const openCreateDialog = async (wrapper) => {
  await findButton(wrapper, '新建测试集').trigger('click')
  await flushPromises()
  return overlayByTitle(wrapper, '新建测试集')
}

describe('SuiteListView（US-SUITE-01 测试集列表）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getSuites.mockResolvedValue({ data: { results: structuredClone(SUITES), total: SUITES.length } })
    getAuthProfiles.mockResolvedValue({ data: { results: [{ id: 3, name: 'admin' }] } })
    getProjectMeta.mockResolvedValue({ data: { environments: ['https://dev.example.com'] } })
    createSuite.mockResolvedValue({ message: '创建成功', data: { id: 20 } })
    updateSuite.mockResolvedValue({ message: '保存成功', data: {} })
    deleteSuite.mockResolvedValue({ message: '删除成功' })
    runSuite.mockResolvedValue({
      message: '任务已提交',
      data: { suite_run_id: 31, run_ids: [301, 302], run_no: 2, total: 2 },
    })
    getSuiteEstimate.mockResolvedValue({
      data: { total: 2, sampled: 1, estimated_seconds: 30 },
    })
  })

  it('列表渲染名称/目的标签/用例数/最近运行状态与时间', async () => {
    const wrapper = await mountView()
    expect(getSuites).toHaveBeenCalledWith(
      1, { page: 1, page_size: 10 }, expect.objectContaining({ signal: expect.any(AbortSignal) }),
    )

    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(3)

    const smoke = findRow(wrapper, '登录冒烟集')
    const cells = smoke.findAll('td')
    expect(cells[1].text()).toBe('冒烟')
    expect(cells[2].text()).toBe('2')
    expect(cells[3].text()).toContain('部分通过')
    expect(cells[4].text()).toMatch(/2026/)

    // 从未运行：占位不报错
    const never = findRow(wrapper, '无环境回归集')
    expect(never.text()).toContain('未运行')
    expect(never.text()).toContain('-')
    wrapper.unmount()
  })

  it('空态引导新建测试集', async () => {
    getSuites.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('测试集把相关用例打包成一组')
    expect(wrapper.findAll('button').filter((b) => b.text().includes('新建测试集')).length).toBe(2)
    wrapper.unmount()
  })

  it('卸载即 abort 在途列表请求（页面级 AbortController，ERR_CANCELED 由拦截器静默）', async () => {
    let captured = null
    getSuites.mockImplementation((id, params, config) => {
      captured = config?.signal
      return new Promise(() => {})  // 保持在途：模拟路由快速离开
    })
    const wrapper = await mountView()
    expect(captured).toBeInstanceOf(AbortSignal)
    expect(captured.aborted).toBe(false)

    wrapper.unmount()
    expect(captured.aborted).toBe(true)
  })

  it('新建弹窗：名称为空时不提交并提示必填', async () => {
    const wrapper = await mountView()
    const overlay = await openCreateDialog(wrapper)

    // 目的标签默认自定义（与后端模型默认一致），环境留空提示沿用运行时环境
    expect(overlay.text()).toContain('自定义')
    expect(overlay.text()).toContain('留空则沿用运行时选择的环境')

    await findButton(overlay, '确定').trigger('click')
    await flushPromises()

    expect(createSuite).not.toHaveBeenCalled()
    expect(overlay.text()).toContain('请输入测试集名称')
    wrapper.unmount()
  })

  it('新建提交：名称/目的标签/环境/登录态按弹窗输入落库', async () => {
    const wrapper = await mountView()
    const overlay = await openCreateDialog(wrapper)

    await overlay.find('input[placeholder="如：登录冒烟集"]').setValue('下单冒烟集')
    await findButton(overlay, '确定').trigger('click')
    await flushPromises()

    expect(createSuite).toHaveBeenCalledWith(1, {
      name: '下单冒烟集',
      purpose_tag: 'custom',
      environment: '',
      auth_profile: null,
    })
    wrapper.unmount()
  })

  it('同项目重名 400：弹窗内展示后端 message 且不关闭', async () => {
    createSuite.mockRejectedValueOnce({
      response: { status: 400, data: { code: 400, message: '同名测试集已存在' } },
    })
    const wrapper = await mountView()
    const overlay = await openCreateDialog(wrapper)

    await overlay.find('input[placeholder="如：登录冒烟集"]').setValue('登录冒烟集')
    await findButton(overlay, '确定').trigger('click')
    await flushPromises()

    expect(overlay.text()).toContain('同名测试集已存在')
    expect(overlayByTitle(wrapper, '新建测试集')).toBeTruthy()
    wrapper.unmount()
  })

  it('空集「运行」置灰且点击不发起运行', async () => {
    const wrapper = await mountView()
    const row = findRow(wrapper, '空集')
    const runBtn = row.findAll('button').find((b) => b.text().includes('运行'))
    expect(runBtn.attributes('disabled')).toBeDefined()

    await runBtn.trigger('click')
    await flushPromises()
    expect(runSuite).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('删除需二次确认，确认后调接口并刷新列表', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    const row = findRow(wrapper, '登录冒烟集')

    await row.findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('确定删除测试集「登录冒烟集」'),
      '删除测试集',
      expect.objectContaining({ confirmButtonText: '确定删除' }),
    )
    expect(deleteSuite).toHaveBeenCalledWith(11)
    expect(getSuites).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('取消删除不调接口', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = await mountView()
    const row = findRow(wrapper, '登录冒烟集')

    await row.findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()
    expect(deleteSuite).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('集已设置环境：确认文案含「N 条用例，将并发执行（受项目并发上限约束）」，提交后跳运行历史', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    const row = findRow(wrapper, '登录冒烟集')

    await row.findAll('button').find((b) => b.text().includes('运行')).trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('2 条用例，将并发执行（受项目并发上限约束）'),
      '运行测试集：登录冒烟集',
      expect.objectContaining({ confirmButtonText: '确认运行' }),
    )
    expect(runSuite).toHaveBeenCalledWith(11, '')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/suites/11')
    expect(testRouter.currentRoute.value.query.tab).toBe('runs')
    wrapper.unmount()
  })

  it('集未设置环境：项目 meta 的环境候选填入弹框，按所选环境发起运行', async () => {
    const wrapper = await mountView()
    expect(getProjectMeta).toHaveBeenCalledWith(1)
    const row = findRow(wrapper, '无环境回归集')

    await row.findAll('button').find((b) => b.text().includes('运行')).trigger('click')
    await flushPromises()

    const overlay = overlayByTitle(wrapper, '运行测试集：无环境回归集')
    expect(overlay.text()).toContain('3 条用例，将并发执行（受项目并发上限约束）')

    await findButton(overlay, '确认运行').trigger('click')
    await flushPromises()
    expect(runSuite).toHaveBeenCalledWith(13, 'https://dev.example.com')
    wrapper.unmount()
  })

  it('壳已缓存项目 meta 时环境候选直接复用，不再发 meta 请求', async () => {
    useShellStore().setMeta(1, { environments: ['https://shell.example.com'] })
    const wrapper = await mountView()
    expect(getProjectMeta).not.toHaveBeenCalled()
    expect(wrapper.vm.$.setupState.projectEnvs).toEqual(['https://shell.example.com'])
    wrapper.unmount()
  })

  it('关键词按当前页本地过滤（不重复请求后端）', async () => {
    const wrapper = await mountView()
    expect(getSuites).toHaveBeenCalledTimes(1)

    await wrapper.find('.search-input input').setValue('空集')
    await flushPromises()
    expect(wrapper.findAll('.el-table__row').length).toBe(1)
    expect(getSuites).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('AC3 预计耗时：确认文案带历史耗时（仅参考），无历史不编造', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    const row = findRow(wrapper, '登录冒烟集')

    await row.findAll('button').find((b) => b.text().includes('运行')).trigger('click')
    await flushPromises()

    expect(getSuiteEstimate).toHaveBeenCalledWith(11)
    expect(confirmSpy.mock.calls[0][0]).toContain('预计耗时约 30 秒')
    expect(confirmSpy.mock.calls[0][0]).toContain('基于 1/2 条用例历史')

    // 无历史：明确「无法预估」，不出现数字
    getSuiteEstimate.mockResolvedValue({
      data: { total: 2, sampled: 0, estimated_seconds: null },
    })
    confirmSpy.mockClear()
    await row.findAll('button').find((b) => b.text().includes('运行')).trigger('click')
    await flushPromises()
    expect(confirmSpy.mock.calls[0][0]).toContain('暂无历史执行数据，无法预估')
    expect(confirmSpy.mock.calls[0][0]).not.toMatch(/预计耗时约 \d/)
    wrapper.unmount()
  })

  it('全部 blocked 的轮次显示「全部阻断」而不是「全部失败」', async () => {
    getSuites.mockResolvedValue({
      data: {
        results: [{
          ...structuredClone(SUITES[0]),
          last_run_status: 'failed',
          last_run_pass: 0, last_run_fail: 0, last_run_blocked: 2,
        }],
        total: 1,
      },
    })
    const wrapper = await mountView()
    const row = findRow(wrapper, '登录冒烟集')
    expect(row.text()).toContain('全部阻断')
    expect(row.text()).not.toContain('全部失败')
    wrapper.unmount()
  })

  it('运行对话框：非法环境禁用「确认运行」', async () => {
    const wrapper = await mountView()
    const row = findRow(wrapper, '无环境回归集')

    await row.findAll('button').find((b) => b.text().includes('运行')).trigger('click')
    await flushPromises()
    const overlay = overlayByTitle(wrapper, '运行测试集：无环境回归集')
    const select = overlay.findComponent({ name: 'ElSelect' })
    select.vm.$emit('update:modelValue', 'example.com')
    await flushPromises()

    // 非法地址：确认按钮禁用（错误提示文案由 el-form-item 渲染，jsdom 下由 EP 内部校验态控制）
    const confirmBtn = findButton(overlay, '确认运行')
    expect(confirmBtn.attributes('disabled')).toBeDefined()

    select.vm.$emit('update:modelValue', 'https://ok.example.com')
    await flushPromises()
    expect(findButton(overlay, '确认运行').attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('删除被测试计划引用（409）：弹计划清单阻断，确认后跳归档入口', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const alertSpy = vi.spyOn(ElMessageBox, 'alert').mockResolvedValue('confirm')
    deleteSuite.mockRejectedValueOnce({
      response: {
        status: 409,
        data: {
          code: 409,
          message: '测试集被测试计划引用，无法删除',
          data: {
            blocking_plans: [
              { plan_id: 7, plan_name: '夜间回归计划', status: 'enabled' },
              { plan_id: 8, plan_name: '发版验收计划', status: 'enabled' },
            ],
            archive_url: '/ui-auto/projects/1/suites/11',
          },
        },
      },
    })
    const wrapper = await mountView()
    const row = findRow(wrapper, '登录冒烟集')

    await row.findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()

    expect(alertSpy).toHaveBeenCalledWith(
      expect.stringContaining('夜间回归计划、发版验收计划'),
      '无法删除测试集',
      expect.objectContaining({ confirmButtonText: '去归档' }),
    )
    expect(getSuites).toHaveBeenCalledTimes(1)  // 阻断：不刷新列表
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/suites/11')
    wrapper.unmount()
  })

  it('删除失败非 409：不弹计划清单阻断，交由全局拦截器', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const alertSpy = vi.spyOn(ElMessageBox, 'alert').mockResolvedValue('confirm')
    deleteSuite.mockRejectedValueOnce({
      response: { status: 500, data: { code: 500, message: '服务器异常' } },
    })
    const wrapper = await mountView()
    const row = findRow(wrapper, '登录冒烟集')

    await row.findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()

    expect(alertSpy).not.toHaveBeenCalled()
    expect(getSuites).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
