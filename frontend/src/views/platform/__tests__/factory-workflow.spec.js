import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import DataFactory from '../DataFactory.vue'
import * as factory from '@/api/factory'
import { loadDelivery } from '@/api/delivery'

vi.mock('@/api/platform', () => ({
  list: vi.fn(async () => ({ results: [], total: 0 })),
  optionsAll: vi.fn(async () => []),
  getRecord: vi.fn(), save: vi.fn(), remove: vi.fn(),
  newRequestKey: () => '872f596b-6804-4fdd-b4d6-2a658ca1987f',
}))
vi.mock('@/api/delivery', () => ({ loadDelivery: vi.fn(), getSubmission: vi.fn() }))
vi.mock('@/api/factory', () => ({
  listTemplates: vi.fn(), listVersions: vi.fn(), getVersion: vi.fn(), generateSamples: vi.fn(),
  saveTemplate: vi.fn(), listRecipes: vi.fn(), listPresets: vi.fn(), getRecipe: vi.fn(),
  saveRecipe: vi.fn(), previewInputs: vi.fn(), listRuns: vi.fn(), getRun: vi.fn(),
  createRun: vi.fn(), changeRun: vi.fn(),
}))

const click = (wrapper, text) => wrapper.findAll('button').find(button => button.text() === text).trigger('click')
const list = (results = [], editable = true) => ({ results, total: results.length, editable })
const stubs = { ExpertRecommendations: { props: ['context', 'project'], emits: ['select-recipe'],
  template: '<div>推荐：{{ context }} {{ project }} <button @click="$emit(\'select-recipe\', { recipe_id: 21 })">选择推荐</button></div>' } }

describe('versioned sample and scenario recipe normal entry', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    factory.listTemplates.mockResolvedValue(list())
    factory.listPresets.mockResolvedValue([])
    factory.listRecipes.mockResolvedValue(list())
    factory.listRuns.mockResolvedValue(list())
    loadDelivery.mockResolvedValue({ environments: [{ id: 4, name: '订单 QA', current_submission_id: 12 }], submissions: [
      { id: 12, environment_id: 4, title: '订单回归', status: 'ready', requested_sha: 'sha', actual_sha: 'sha' },
    ] })
  })

  it('opens sample templates and saves an explicit field omission with the sample intent', async () => {
    const row = { row_id: null, values: { order_no: 'T-0001', amount: '1.02', payment_state: 'pending', order_date: '2026-11-01' },
      missing_fields: [], invalid_fields: [], intent: '', expected: '' }
    const wrapper = mount(DataFactory, { props: { project: 9, manage: true }, global: { stubs } })
    await click(wrapper, '样本模板')
    await flushPromises()
    expect(wrapper.text()).toContain('推荐：recipe 9')
    await wrapper.get('[aria-label="样本模板名称"]').setValue('订单错误数据')
    factory.generateSamples.mockResolvedValue({ rows: [row] })
    await click(wrapper, '生成样本行')
    await flushPromises()
    await wrapper.get('[aria-label="样本行 1 amount 状态"]').setValue('missing')
    await wrapper.get('[aria-label="样本行 1 测试意图"]').setValue('验证必填')
    const saved = { id: 40, template_id: 33, version: 1, name: '订单错误数据', rules: [], rows: [row] }
    factory.saveTemplate.mockResolvedValue(saved)
    factory.listVersions.mockResolvedValue(list([saved]))
    await click(wrapper, '保存模板版本')
    await flushPromises()
    const body = factory.saveTemplate.mock.calls[0][2]
    expect(body.rows[0]).toMatchObject({ intent: '验证必填', missing_fields: ['amount'] })
    expect(body.rows[0].values).not.toHaveProperty('amount')
    expect(wrapper.text()).toContain('已保存 v1')
    wrapper.unmount()
  })

  it('re-previews a reduced batch and prepares it with an approved delivery record', async () => {
    const recipe = { id: 21, name: '重复取消', steps: [{ name: '创建订单' }], expected: '不重复退款' }
    factory.listRecipes.mockResolvedValue(list([recipe]))
    factory.getRecipe.mockResolvedValue(recipe)
    const rows = ['r-1', 'r-2'].map(row_id => ({ row_id, values: {}, intent: '', expected: '', missing_fields: [], invalid_fields: [] }))
    const over = { rows, selection: { recipe_id: 21 }, prepare_calls: 2, case_calls: 20, total_calls: 22, call_limit: 20, within_budget: false }
    factory.previewInputs.mockResolvedValueOnce(over).mockResolvedValue({ ...over, rows: rows.slice(0, 1),
      selection: { recipe_id: 21, row_ids: ['r-1'], request_count: 10 }, prepare_calls: 1, case_calls: 10, total_calls: 11, within_budget: true })
    factory.createRun.mockResolvedValue({ id: 41, recipe_name: recipe.name, status: 'ready', hold: false, objects: [], progress: {} })
    const wrapper = mount(DataFactory, { props: { project: 9, manage: true }, global: { stubs } })
    expect(wrapper.text()).toContain('按列名追加占位数据已停用')
    await click(wrapper, '前往场景配方')
    await flushPromises()
    await click(wrapper, '重复取消')
    await flushPromises()
    await wrapper.get('[aria-label="送测单"]').setValue('12')
    await wrapper.get('[aria-label="每行预计 API 请求数"]').setValue('10')
    await click(wrapper, '预览所选行')
    await flushPromises()
    expect(wrapper.text()).toContain('22 / 20')
    expect(wrapper.findAll('button').find(button => button.text() === '准备所选样本').element.disabled).toBe(true)
    await wrapper.get('[aria-label="选择样本行 r-2"]').setValue(false)
    await click(wrapper, '预览所选行')
    await flushPromises()
    await click(wrapper, '准备所选样本')
    await flushPromises()
    expect(factory.createRun).toHaveBeenCalledWith(9, { submission_id: 12, selection: {
      recipe_id: 21, row_ids: ['r-1'], request_count: 10, run_key: '872f596b-6804-4fdd-b4d6-2a658ca1987f',
    } })
    expect(wrapper.text()).toContain('已准备')
    wrapper.unmount()
  })

  it('preselects a ready submission from the current project and shows linked recipe recommendations', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/data-factory', component: DataFactory }] })
    await router.push('/data-factory?project=9&submission=12')
    const wrapper = mount(DataFactory, { props: { project: 9, manage: true }, global: { plugins: [router], stubs } })
    await flushPromises()
    expect(wrapper.get('[aria-label="送测单"]').element.value).toBe('12')
    expect(wrapper.text()).toContain('推荐：recipe 9')
    await router.push('/data-factory?project=10&submission=99')
    await wrapper.setProps({ project: 10 })
    await flushPromises()
    expect(wrapper.get('[aria-label="送测单"]').element.value).toBe('')
    expect(wrapper.text()).toContain('送测单 #99 未就绪')
    wrapper.unmount()
  })

  it('resolves recipe recommendations against the active project', async () => {
    factory.getRecipe.mockResolvedValue({ id: 21, name: '建议配方', steps: [] })
    const wrapper = mount(DataFactory, { props: { project: 9, manage: true }, global: { stubs } })
    await click(wrapper, '样本模板')
    await flushPromises()
    await click(wrapper, '选择推荐')
    await flushPromises()
    expect(factory.getRecipe).toHaveBeenCalledWith(9, 21)
    expect(wrapper.get('h3').text()).toBe('建议配方')
    wrapper.unmount()
  })

  it('opens the linked run and locates a failed row at zero-based step 0', async () => {
    const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/data-factory', component: DataFactory }] })
    await router.push('/data-factory?project=9&run=41&step=0&row=r-2')
    factory.getRun.mockResolvedValue({ id: 41, recipe_name: '准备订单', status: 'unconfirmed', hold: true,
      steps: ['创建用户', '创建订单'], progress: {
        'r-1': { 0: { state: 'done' } }, 'r-2': { 0: { state: 'unconfirmed' } },
      } })
    const wrapper = mount(DataFactory, { props: { project: 9, manage: true }, global: { plugins: [router], stubs } })
    await flushPromises()
    expect(factory.getRun).toHaveBeenCalledWith(9, 41)
    expect(wrapper.get('[data-linked-step="true"]').text()).toMatch(/r-2.*创建用户.*待核对/)
    await router.push('/data-factory?project=10&run=99&step=1&row=r-3')
    await flushPromises()
    expect(factory.getRun).not.toHaveBeenCalledWith(9, 99)
    wrapper.unmount()
  })
})
