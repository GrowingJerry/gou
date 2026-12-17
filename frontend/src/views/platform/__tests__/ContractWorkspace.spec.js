import { getRecommendations } from '@/api/expert'
// @vitest-environment jsdom
import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import ToolWorkspace from '../ToolWorkspace.vue'
import ContractWorkspace from '../ContractWorkspace.vue'
import * as api from '@/api/contracts'
import { loadDelivery } from '@/api/delivery'

vi.mock('@/api/contracts', () => ({
  catalog: vi.fn(), listImports: vi.fn(), previewImport: vi.fn(), getImport: vi.fn(), applyImport: vi.fn(),
  operationSamples: vi.fn(), listScenarios: vi.fn(), saveScenario: vi.fn(), previewRun: vi.fn(), executeRun: vi.fn(),
  listRuns: vi.fn(), getRun: vi.fn(),
}))
vi.mock('@/api/delivery', () => ({ loadDelivery: vi.fn(), getSubmission: vi.fn() }))
vi.mock('@/api/platform', () => ({ list: vi.fn(async () => ({ results: [] })), newRequestKey: () => 'contract-idem' }))
vi.mock('@/api/expert', () => ({ getRecommendations: vi.fn(async () => ({ results: [] })) }))
vi.mock('@/api/factory', () => ({ listTemplates: vi.fn(async () => ({ results: [] })), listRecipes: vi.fn(async () => ({ results: [] })),
  listVersions: vi.fn(), getVersion: vi.fn() }))

const revision = { id: 5, version: 2, submission_id: 42, source: 'repository', commit_sha: '1234' }
const draft = { id: 7, submission_id: 42, version: null, diff: {
  added: [{ key: 'POST /v2/orders', method: 'POST' }],
  removed: [{ key: 'POST /orders', method: 'POST', affected: [{ id: 9, case_id: 12, name: '订单取消' }] }],
  changed: [], renamed: [],
} }
const button = (wrapper, title) => wrapper.findAll('button').find(row => row.text().trim() === title)

async function render(component = ContractWorkspace, query = '?submission=42') {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/api-test', component }, { path: '/test-reports', component }] })
  await router.push(`/api-test${query}`)
  const wrapper = mount(component, { props: { manage: true, project: 1, initialSubmission: '42', mode: 'api' },
    global: { plugins: [router], stubs: { Records: true } } })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  vi.clearAllMocks()
  api.catalog.mockResolvedValue({ revision, operations: [{ id: 3, key: 'POST /orders' }], cases: [{ id: 12, case_id: 'CT-12', name: '取消订单' }] })
  api.listImports.mockResolvedValue({ results: [] })
  api.listRuns.mockResolvedValue({ results: [] })
  api.listScenarios.mockResolvedValue({ results: [{ id: 9, version: 1, case_id: 12, name: '订单取消', steps: [{ key: 'cancel', operation_id: 3 }] }] })
  loadDelivery.mockResolvedValue({ submissions: [{ id: 42, title: '订单版本', status: 'ready' }] })
})

describe('送测契约工作区', () => {
  it('opens from the submission link and keeps legacy configuration accessible', async () => {
    const wrapper = await render(ToolWorkspace, '?project=1&submission=42')
    expect(api.catalog).toHaveBeenCalledWith(1, 42)
    expect(wrapper.find('[role="tab"][aria-selected="true"]').text()).toBe('送测契约与执行')
    await button(wrapper, '场景与配置').trigger('click')
    await flushPromises()
    expect(wrapper.findComponent({ name: 'Records' }).exists()).toBe(true)
    wrapper.unmount()
  })

  it('shows dependent scenario and submits only a confirmed rename mapping', async () => {
    api.previewImport.mockResolvedValue(draft)
    api.applyImport.mockResolvedValue({ ...draft, version: 3 })
    const wrapper = await render()
    await wrapper.get('.contract-import form').trigger('submit')
    await flushPromises()
    expect(api.previewImport).toHaveBeenCalledWith(1, { submission_id: 42, source: 'repository' })
    expect(wrapper.text()).toContain('订单取消')
    await wrapper.get('select[aria-label="更名 POST /orders"]').setValue('POST /v2/orders')
    expect(button(wrapper, '确认应用契约').attributes('disabled')).toBeDefined()
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await button(wrapper, '确认应用契约').trigger('click')
    await flushPromises()
    expect(api.applyImport).toHaveBeenCalledWith(1, 7, { renames: [{ from: 'POST /orders', to: 'POST /v2/orders' }] })
    wrapper.unmount()
  })

  it('previews inputs and displays the frozen first business failure', async () => {
    api.previewRun.mockResolvedValue({ revision_id: 5, scenario_version: 1, total_calls: 2, case_calls: 1, prepare_calls: 0, health_calls: 1, rows: [{ row_id: 'default' }], environment: { name: 'QA', actual_sha: '1234' } })
    api.executeRun.mockResolvedValue({ id: 18, report_id: 23, status: 'failed', summary: {
      steps: [{ step: 'cancel', row: 1, outcome: 'failed', reason: 'business_assertion' }], first_failure: { row: 1, step: 'cancel', reason: 'business_assertion' },
    } })
    const wrapper = await render()
    await button(wrapper, '业务场景与执行').trigger('click')
    await wrapper.get('select[aria-label="已有接口场景"]').setValue('9')
    await button(wrapper, '预检与调用预算').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('共 2 次')
    expect(wrapper.text()).toContain('环境就绪检查 1 次')
    expect(wrapper.text()).toContain('用例 1 次')
    await button(wrapper, '执行并生成报告').trigger('click')
    await flushPromises()
    expect(api.executeRun).toHaveBeenCalledWith(1, 9, { submission_id: 42, selection: {}, revision_id: 5, scenario_version: 1 }, 'contract-idem')
    expect(wrapper.text()).toContain('首次失败')
    expect(wrapper.text()).toContain('业务断言未通过')
    expect(wrapper.find('a[href="/test-reports?project=1&record=23"]').exists()).toBe(true)
    wrapper.unmount()
  })

  it.each([
    ['data_failed', 'data_preparation', '配方数据准备失败'],
    ['unconfirmed', 'recipe_unconfirmed', '配方写入待核对'],
  ])('renders the %s report with the failed sample row and first recipe step', async (status, reason, label) => {
    api.listRuns.mockResolvedValue({ results: [{ id: 18, scenario_id: 9, scenario_version: 1, status }] })
    api.getRun.mockResolvedValue({ id: 18, report_id: 23, status, summary: {
      module: '订单', first_failure: { reason, row_id: 'sample-a', recipe_step: 0 }, recipe: { id: 7, run_id: 21 }, steps: [],
      data: { rows: [{ row_id: 'sample-a', intent: '重复取消', expected: '退款一次', inputs: { details: '[已隐藏]' } }] },
    } })
    const wrapper = await render()
    await button(wrapper, '执行报告').trigger('click')
    await flushPromises()
    await button(wrapper, '#18').trigger('click')
    await flushPromises()
    const report = wrapper.get('[aria-label="接口执行结果"]')
    expect(report.get('.contract-failure').text()).toContain('sample-a · 配方步骤 #1')
    expect(report.get('.contract-failure').text()).toContain(label)
    expect(report.text()).toContain('运行 #21')
    expect(report.text()).toContain('重复取消')
    expect(report.text()).toContain('预期：退款一次')
    expect(getRecommendations).toHaveBeenCalledWith(1, 'deployment', expect.objectContaining({ module: '订单' }), expect.anything())
    expect(report.text()).toContain('[已隐藏]')
    expect(report.find('table').exists()).toBe(false)
    wrapper.unmount()
  })

  it('offers a retry when a report cannot be read and renders skipped dependencies after success', async () => {
    api.listRuns.mockResolvedValue({ results: [{ id: 19, scenario_id: 9, scenario_version: 1, status: 'unconfirmed' }] })
    api.getRun.mockRejectedValueOnce({ response: { data: { message: '暂时无法读取报告' } } }).mockResolvedValueOnce({
      id: 19, report_id: 24, status: 'unconfirmed', summary: {
        first_failure: { reason: 'unconfirmed', row: 1, step: 'cancel' },
        steps: [{ row: 1, step: 'cancel', outcome: 'unconfirmed', reason: 'unconfirmed' },
          { row: 1, step: 'verify', outcome: 'dependency_skipped', blocked_by: ['cancel'] },
          { row: 1, step: 'notify', outcome: 'unconfirmed_skipped' }],
      },
    })
    const wrapper = await render()
    await button(wrapper, '执行报告').trigger('click')
    await flushPromises()
    await button(wrapper, '#19').trigger('click')
    await flushPromises()
    expect(wrapper.get('.contract-history [role="alert"]').text()).toBe('暂时无法读取报告')
    await button(wrapper, '重试读取报告').trigger('click')
    await flushPromises()
    expect(wrapper.find('.contract-history [role="alert"]').exists()).toBe(false)
    expect(api.getRun.mock.calls).toEqual([[1, 19], [1, 19]])
    const report = wrapper.get('[aria-label="接口执行结果"]')
    expect(report.get('.contract-failure').text()).toContain('写入结果未知')
    expect(report.text()).toContain('依赖未通过')
    expect(report.text()).toContain('写入待核对，已停止')
    wrapper.unmount()
  })
})
