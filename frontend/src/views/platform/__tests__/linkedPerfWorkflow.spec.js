import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import ElementPlus, { ElMessageBox } from 'element-plus'
import ToolWorkspace from '../ToolWorkspace.vue'
import ContractWorkspace from '../ContractWorkspace.vue'
import DataFactory from '../DataFactory.vue'
import ContentRecordDetail from '../ContentRecordDetail.vue'
import * as platform from '@/api/platform'
import * as contracts from '@/api/contracts'
import * as factory from '@/api/factory'
import { loadDelivery } from '@/api/delivery'

vi.mock('@/api/platform', () => ({ __v_isRef: false, list: vi.fn(), getRecord: vi.fn(), optionsAll: vi.fn(), run: vi.fn(), newRequestKey: () => 'contract-key' }))
vi.mock('@/api/contracts', () => ({ catalog: vi.fn(), listImports: vi.fn(), listScenarios: vi.fn(), listRuns: vi.fn(), getRun: vi.fn(), previewRun: vi.fn(), executeRun: vi.fn() }))
vi.mock('@/api/delivery', () => ({ loadDelivery: vi.fn() }))
vi.mock('@/api/factory', () => ({ listTemplates: vi.fn(async () => ({ results: [] })), listRecipes: vi.fn(async () => ({ results: [] })), listVersions: vi.fn(), getVersion: vi.fn() }))
const eligible = { id: '14', collection_id: 4, status: 'passed', perf_eligible: true, passed: 3, report_id: 140 }
const scenario = { id: 21, name: '订单查询', users: 1, duration_seconds: 2 }
const pages = [], scenarios = [scenario, { ...scenario, id: 22, name: '目录查询' }]
const rows = results => ({ results, total: results.length })
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b }); return { resolve, reject, promise } }
const buttons = (el, text) => el.findAll('button').filter(b => b.text() === text)
const click = async (el, text) => { const found = buttons(el, text); expect(found, text).toHaveLength(1); await found[0].trigger('click'); await flushPromises() }
const open = '选择冒烟负载场景', start = '启动冒烟负载', select = 'select[aria-label="当前项目冒烟负载场景"]'
async function page(component = ToolWorkspace, props = {}, path = '/api-test?project=1') {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }] })
  await router.push(path)
  const wrapper = mount(component, { props: { project: 1, manage: true, ...(component === ToolWorkspace ? { mode: 'api' } : {}), ...props },
    global: { plugins: [router, ElementPlus], stubs: { ExpertRecommendations: true, ContractImport: true, FactoryTemplates: true, FactoryRecipes: true,
      ElDialog: { props: ['modelValue'], template: '<section v-if="modelValue"><slot /><slot name="footer" /></section>' },
      ElSelect: { props: ['modelValue'], emits: ['update:modelValue'], template: '<select :value="modelValue" @change="$emit(\'update:modelValue\', Number($event.target.value))"><slot /></select>' },
      ElOption: { props: ['label', 'value'], template: '<option :value="value">{{ label }}</option>' },
      ElDrawer: { props: ['modelValue'], template: '<section v-if="modelValue"><slot /></section>' } } } })
  pages.push(wrapper); await flushPromises(); return wrapper
}
async function choose(wrapper) { await click(wrapper, open); await wrapper.get(select).setValue('21') }
const receipt = { data: { status: 'failed', report_id: 841 } }
beforeEach(() => {
  vi.resetAllMocks()
  platform.list.mockResolvedValue(rows([eligible]))
  platform.optionsAll.mockResolvedValue(scenarios)
  platform.run.mockResolvedValue(receipt)
  loadDelivery.mockResolvedValue({ submissions: [{ id: 42, title: '订单送测', status: 'ready' }] })
  contracts.catalog.mockResolvedValue({ revision: { id: 1, version: 3 }, operations: [], cases: [] })
  contracts.listScenarios.mockResolvedValue(rows([])); contracts.listImports.mockResolvedValue(rows([])); contracts.listRuns.mockResolvedValue(rows([]))
})
afterEach(() => { while (pages.length) pages.pop().unmount(); vi.restoreAllMocks() })

describe('接口运行 → 冒烟负载场景', () => {
  it('只由管理权限、后台 passed 状态和显式布尔资格开放；计数、显示名、报告号不能代替', async () => {
    const ineligible = [{ status: 'failed' }, { status: 'cancelled' }, { status: 'unconfirmed' }, { status: 'running' },
      { status: null, status_label: '通过' }, { perf_eligible: false }, { perf_eligible: 'true' }, { perf_eligible: 1 },
      { perf_eligible: undefined, summary: { perf_eligible: true } }, { id: 'unknown' }]
    platform.list.mockResolvedValue(rows([eligible, ...ineligible.map((patch, i) => ({ ...eligible, id: 100 + i, ...patch }))]))
    const wrapper = await page()
    expect(buttons(wrapper, open)).toHaveLength(1)
    expect(buttons(wrapper.findAll('tbody tr')[0], open)).toHaveLength(1)
    expect(platform.optionsAll).not.toHaveBeenCalled()
    await wrapper.setProps({ manage: false })
    expect(buttons(wrapper, open)).toHaveLength(0)
    expect(platform.run).not.toHaveBeenCalled()
  })
  it('显式选定当前项目的冒烟负载场景后才提交；快速点击只发一次并显示后台失败报告', async () => {
    const pending = deferred(); platform.run.mockReturnValueOnce(pending.promise)
    const wrapper = await page(); await click(wrapper, open)
    expect(platform.optionsAll).toHaveBeenCalledWith(1, 'scenarios')
    expect(wrapper.get(select).text()).toContain('目录查询')
    expect(wrapper.get(select).element.value).toBe('')
    expect(buttons(wrapper, start)[0].element.disabled).toBe(true)
    await wrapper.get(select).setValue('21'); expect(platform.run).not.toHaveBeenCalled()
    const submit = buttons(wrapper, start)[0].element; submit.click(); submit.click(); await flushPromises()
    expect(platform.run.mock.calls).toEqual([[1, 'perf', { id: 21, upstream: { kind: 'manual', id: 14 } }]])
    pending.resolve(receipt); await flushPromises()
    expect(wrapper.get('[aria-label="冒烟负载回执"]').text()).toContain('失败')
    expect(wrapper.get('a[href="/test-reports?project=1&record=841"]').text()).toContain('841')
    expect(buttons(wrapper, start).some(b => !b.element.disabled)).toBe(false)
  })
  it('区分场景列表失败和确实没有场景；空列表可到当前项目配置', async () => {
    platform.optionsAll.mockRejectedValueOnce({ response: { status: 403, data: { message: '无权读取本项目场景' } } }).mockResolvedValueOnce([])
    const wrapper = await page(); await click(wrapper, open)
    expect(wrapper.get('[role="alert"]').text()).toContain('无权读取本项目场景')
    expect(wrapper.text()).not.toContain('当前项目暂无冒烟负载场景')
    await click(wrapper, '重新读取场景')
    expect(wrapper.text()).toContain('当前项目暂无冒烟负载场景')
    expect(wrapper.find('a[href*="/perf-test?project=1&section=config"]').exists()).toBe(true)
    expect(platform.run).not.toHaveBeenCalled()
  })
  it.each([[403, {}, '当前账号无权执行此项目'], [409, {}, '场景目标不属于上游环境'], [409, { state: 'unconfirmed', run_id: 55 }, '原操作结果未确认']])(
    '显示后端拒绝或未知回执 %s，不显示假的通过或报告', async (status, data, reason) => {
      platform.run.mockRejectedValue({ response: { status, data: { message: reason, data } } })
      const wrapper = await page(); await choose(wrapper); await click(wrapper, start)
      expect(wrapper.get('[role="alert"]').text()).toContain(reason)
      expect(wrapper.find('[aria-label="冒烟负载回执"]').exists()).toBe(false)
      if (data.state) {
        expect(buttons(wrapper, start).some(b => !b.element.disabled)).toBe(false)
        expect(wrapper.find('a[href="/perf-test?project=1&section=runs&record=55"]').exists()).toBe(true)
      }
      expect(platform.run).toHaveBeenCalledTimes(1)
    })
  it('跨项目同编号的运行不会沿用选项、延迟回执或错误', async () => {
    const oldOptions = deferred(), oldRun = deferred()
    platform.optionsAll.mockReturnValueOnce(oldOptions.promise); platform.run.mockReturnValueOnce(oldRun.promise)
    const wrapper = await page(); await click(wrapper, open)
    await wrapper.setProps({ project: 2 }); await flushPromises()
    oldOptions.resolve([{ id: 99, name: '旧项目场景' }]); await flushPromises()
    expect(wrapper.text()).not.toContain('旧项目场景'); expect(wrapper.find(select).exists()).toBe(false)
    await choose(wrapper); await click(wrapper, start)
    expect(platform.run).toHaveBeenCalledWith(2, 'perf', { id: 21, upstream: { kind: 'manual', id: 14 } })
    await wrapper.setProps({ project: 1 }); await flushPromises(); oldRun.resolve(receipt); await flushPromises()
    expect(wrapper.find('a[href*="record=841"]').exists()).toBe(false)
    expect(wrapper.find(select).exists()).toBe(false)
  })
  it('回执缺少状态时只引导核对，不能把 HTTP 成功当作性能通过', async () => {
    platform.run.mockResolvedValue({ message: 'ok', data: { report_id: 841 } })
    const wrapper = await page(); await choose(wrapper); await click(wrapper, start)
    expect(wrapper.get('[role="alert"]').text()).toContain('未提供性能运行状态')
    expect(wrapper.find('[aria-label="冒烟负载回执"]').exists()).toBe(false)
    expect(buttons(wrapper, start)).toHaveLength(0)
  })
  it('同一集合快速打开两次只读取一组选项，权限撤销后不能打开旧窗口', async () => {
    platform.list.mockResolvedValue({ ...rows([{ id: 2, name: '接口集合' }]), editable: true })
    const request = deferred(); platform.optionsAll.mockReturnValue(request.promise)
    const api = await page(ToolWorkspace, {}, '/api-test?project=1&section=config&tab=collections')
    const perform = buttons(api, '执行集合')[0].element; perform.click(); perform.click(); await flushPromises()
    expect(platform.optionsAll).toHaveBeenCalledTimes(2)
    await api.setProps({ manage: false }); request.resolve([{ id: 6, name: 'QA', enabled: true }]); await flushPromises()
    expect(buttons(api, '开始执行')).toHaveLength(0); expect(platform.run).not.toHaveBeenCalled()
  })
  it('独立接口执行时展示业务错误原文，区分后台拒绝和未确认回执', async () => {
    platform.list.mockResolvedValue({ ...rows([{ id: 2, name: '接口集合' }]), editable: true })
    platform.optionsAll.mockImplementation(async (_, key) => key === 'environments' ? [{ id: 6, name: 'QA', enabled: true }] : [])
    platform.run.mockRejectedValue(Object.assign(new Error('当前接口目标没有授权'), { code: 403 }))
    const api = await page(ToolWorkspace, {}, '/api-test?project=1&section=config&tab=collections')
    await click(api, '执行集合'); await api.get('select[aria-label="测试环境"]').setValue('6'); await click(api, '开始执行')
    expect(api.get('[role="alert"]').text()).toContain('当前接口目标没有授权')
    expect(api.find('[aria-label="冒烟负载回执"]').exists()).toBe(false)
  })
  it('普通集合读取环境或数据集遭拒时显示后台原因，不打开空的执行窗口', async () => {
    platform.list.mockResolvedValue({ ...rows([{ id: 2, name: '接口集合' }]), editable: true })
    platform.optionsAll.mockRejectedValue({ response: { status: 403, data: { message: '此项目数据集不可读取' } } })
    const api = await page(ToolWorkspace, {}, '/api-test?project=1&section=config&tab=collections')
    await click(api, '执行集合')
    expect(api.get('[role="alert"]').text()).toContain('此项目数据集不可读取')
    expect(buttons(api, '开始执行')).toHaveLength(0); expect(platform.run).not.toHaveBeenCalled()
  })
  it('切换契约项目后，上一项目的延迟运行详情不能成为当前项目的压测来源', async () => {
    const pending = deferred(); contracts.listRuns.mockResolvedValue(rows([{ id: 77 }]))
    contracts.getRun.mockReturnValue(pending.promise)
    const workspace = await page(ContractWorkspace, { initialSubmission: '42' })
    await click(workspace, '执行报告'); await click(workspace, '#77')
    await workspace.setProps({ project: 2 }); await flushPromises()
    pending.resolve({ id: 77, submission_id: 42, status: 'passed', perf_eligible: true }); await flushPromises()
    expect(contracts.catalog).toHaveBeenLastCalledWith(2, 42)
    expect(workspace.find('[aria-label="接口执行结果"]').exists()).toBe(false)
    expect(buttons(workspace, open)).toHaveLength(0)
  })
  it('归档项目可读契约报告，但不能启动或读取冒烟负载场景', async () => {
    loadDelivery.mockResolvedValue({ archived: true, submissions: [{ id: 42, status: 'ready' }] })
    contracts.listRuns.mockResolvedValue(rows([{ id: 77 }]))
    contracts.getRun.mockResolvedValue({ id: 77, submission_id: 42, status: 'passed', perf_eligible: true })
    const wrapper = await page(ToolWorkspace, {}, '/api-test?project=1&submission=42')
    await click(wrapper, '执行报告'); await click(wrapper, '#77')
    expect(wrapper.text()).toContain('运行 #77'); expect(buttons(wrapper, open)).toHaveLength(0)
    expect(platform.optionsAll).not.toHaveBeenCalled(); expect(platform.run).not.toHaveBeenCalled()
  })
  it('契约报告使用详情资格和契约运行编号，不使用列表资格、接口场景或报告编号', async () => {
    contracts.listRuns.mockResolvedValue(rows([{ id: 77, scenario_id: 91, status: 'passed', perf_eligible: true }]))
    contracts.getRun.mockResolvedValueOnce({ id: 77, report_id: 92, status: 'unconfirmed', perf_eligible: true })
      .mockResolvedValueOnce({ id: 77, report_id: 92, status: 'passed', perf_eligible: true })
    const wrapper = await page(ToolWorkspace, {}, '/api-test?project=1&submission=42')
    await click(wrapper, '执行报告'); await click(wrapper, '#77')
    expect(buttons(wrapper, open)).toHaveLength(0)
    await click(wrapper, '#77'); await choose(wrapper); await click(wrapper, start)
    expect(platform.run.mock.calls).toEqual([[1, 'perf', { id: 21, upstream: { kind: 'contract', id: 77 } }]])
    await wrapper.setProps({ manage: false }); expect(wrapper.find(select).exists()).toBe(false)
  })
})

const provenance = { upstream_kind: 'manual', upstream_id: 14, environment_id: 6, sample: { dataset_id: 5, digest: 'abcd'.repeat(16), row_ids: ['normal', 'boundary', 'missing'] } }
describe('运行来源与数据工厂入口', () => {
  it('性能运行区分两类上游、明确的独立运行和未记录来源的历史数据', async () => {
    platform.list.mockResolvedValue(rows([provenance, { upstream_kind: 'contract', upstream_id: 33 }, null, undefined].map((p, i) => ({
      id: 50 + i, scenario_id: 21, status: 'passed', provenance: p,
    }))))
    const wrapper = await page(ToolWorkspace, { mode: 'performance' }, '/perf-test?project=1')
    const runs = wrapper.findAll('tbody tr')
    expect(runs[0].text()).toContain('集合运行 #14'); expect(runs[1].text()).toContain('契约运行 #33')
    expect(runs[2].text()).toContain('无上游'); expect(runs[3].text()).toContain('未记录上游')
    expect(runs[3].find('a[href*="/api-test"]').exists()).toBe(false)
  })
  it('有报告的性能运行仍能在本页查看实际样本来源，并保留独立场景执行', async () => {
    platform.list.mockImplementation(async (_, key) => ({ ...rows(key === 'scenarios' ? [scenario] : [
      { id: 51, scenario_id: 21, status: 'passed', report_id: 501, provenance },
    ]), editable: key === 'scenarios' }))
    const perf = await page(ToolWorkspace, { mode: 'performance' }, '/perf-test?project=1')
    expect(perf.text()).toContain('并发 1–4，采样时长 1–10 秒，升压 0–5 秒且不超过采样时长')
    expect(perf.text()).toContain('每个并发用户最多采样 25 次')
    await click(perf, '查看原始记录')
    expect(perf.get('details [aria-label="性能运行来源"]').text()).toContain(provenance.sample.digest)
    await click(perf, '场景与配置'); vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    await click(perf, '运行冒烟负载'); expect(platform.run.mock.calls).toEqual([[1, 'perf', { id: 21 }]])
    await perf.setProps({ manage: false }); expect(buttons(perf, '运行冒烟负载')).toHaveLength(0)
  })
  it('性能报告从冻结的 provenance 显示来源、版本和行标识；不使用报告或场景编号充当来源', async () => {
    const row = { id: 50, source: 'perf', status: 'passed', provenance, summary: { run_id: 88 } }
    const wrapper = await page(ContentRecordDetail, { kind: 'reports', row }, '/test-reports?project=1&record=50')
    const source = wrapper.get('[aria-label="性能运行来源"]')
    expect(source.text()).toContain('集合运行 #14'); expect(source.text()).toContain(provenance.sample.digest); expect(source.text()).toContain('missing')
    expect(source.get('a').attributes('href')).toBe('/api-test?project=1&section=runs&record=14')
    await wrapper.setProps({ row: { ...row, provenance: undefined, summary: { run_id: 88, scenario_id: 14 } } })
    expect(wrapper.get('[aria-label="性能运行来源"]').text()).toContain('未记录上游')
    expect(wrapper.find('a[href*="/api-test"]').exists()).toBe(false)
  })
  it('契约来源可定位历史执行详情，即使它已不在最近的运行列表', async () => {
    const row = { id: 52, source: 'perf', status: 'passed', provenance: { upstream_kind: 'contract', upstream_id: 77, submission_id: 42,
      sample: { template_id: 5, template_version_id: 32, template_version: 3, row_ids: ['sample-2'] } } }
    const report = await page(ContentRecordDetail, { kind: 'reports', row }, '/test-reports?project=1&record=52')
    const source = report.get('[aria-label="性能运行来源"]')
    expect(source.text()).toContain('模板 #5'); expect(source.text()).toContain('v3'); expect(source.text()).toContain('模板版本 #32')
    contracts.getRun.mockResolvedValue({ id: 77, submission_id: 42, status: 'passed', perf_eligible: true })
    const href = source.get('a').attributes('href')
    expect(new URL(href, 'http://local.test').searchParams.get('record')).toBe('77')
    const api = await page(ToolWorkspace, {}, href)
    expect(contracts.getRun.mock.calls).toEqual([[1, 77]])
    expect(api.get('[aria-label="接口执行结果"]').text()).toContain('运行 #77')
    expect(buttons(api, open)).toHaveLength(1)
    expect(platform.run).not.toHaveBeenCalled()
  })
  it('报告不使用另一个送测单的记录，不允许用错详情启动', async () => {
    contracts.getRun.mockResolvedValue({ id: 77, submission_id: 43, status: 'passed', perf_eligible: true })
    const api = await page(ToolWorkspace, {}, '/api-test?project=1&section=contracts&submission=42&record=77')
    expect(contracts.getRun.mock.calls).toEqual([[1, 77]])
    expect(api.get('[role="alert"]').text()).toContain('送测单')
    expect(api.find('[aria-label="接口执行结果"]').exists()).toBe(false)
    expect(buttons(api, open)).toHaveLength(0)
  })
  it('选择模板后若版本读取失败，不得悄悄以「无样本」预检；重读成功才恢复', async () => {
    contracts.listScenarios.mockResolvedValue(rows([{ id: 4, name: '查询', version: 1, case_id: 3, steps: [] }]))
    factory.listTemplates.mockResolvedValue(rows([{ template_id: 5, name: '订单' }]))
    factory.listVersions.mockRejectedValueOnce({ response: { data: { message: '版本读取受限' } } })
      .mockResolvedValue(rows([{ id: 32, version: 2, row_count: 1 }]))
    factory.getVersion.mockResolvedValue({ rows: [{ row_id: 'boundary' }] })
    const contract = await page(ToolWorkspace, {}, '/api-test?project=1&submission=42')
    await click(contract, '业务场景与执行'); await contract.get('select[aria-label="已有接口场景"]').setValue('4')
    await contract.findAll('label').find(label => label.text().startsWith('样本模板')).get('select').setValue('5'); await flushPromises()
    expect(contract.get('[role="alert"]').text()).toContain('版本读取受限')
    expect(buttons(contract, '预检与调用预算')[0].element.disabled).toBe(true)
    expect(contracts.previewRun).not.toHaveBeenCalled()
    await click(contract, '重新读取样本'); await click(contract, '预检与调用预算')
    expect(contracts.previewRun).toHaveBeenCalledWith(1, 4, { submission_id: 42, selection: { template_version_id: 32 } })
  })
  it('从数据工厂找到已有集合数据集、契约样本版本选择；导航本身不执行测试', async () => {
    platform.list.mockResolvedValue(rows([]))
    const wrapper = await page(DataFactory, {}, '/data-factory?project=1')
    const manual = wrapper.get('a[href="/api-test?project=1&section=config&tab=collections"]')
    expect(manual.text()).toContain('集合')
    platform.list.mockImplementation(async (_, key) => ({ ...rows(key === 'collections' ? [{ id: 2, name: '订单集合' }] : []), editable: true }))
    platform.optionsAll.mockImplementation(async (_, key) => key === 'datasets' ? [{ id: 5, name: '订单样本' }] : [{ id: 6, name: 'QA', enabled: true }])
    const api = await page(ToolWorkspace, {}, manual.attributes('href')); await click(api, '执行集合')
    expect(api.get('select[aria-label="数据工厂数据集"]').text()).toContain('订单样本')
    await api.get('select[aria-label="数据工厂数据集"]').setValue('5'); await api.get('select[aria-label="测试环境"]').setValue('6')
    await click(api, '开始执行'); expect(platform.run.mock.calls).toEqual([[1, 'api', { id: 2, dataset_id: 5, environment_id: 6 }]])
    platform.run.mockClear(); platform.optionsAll.mockResolvedValue(scenarios)
    await click(wrapper, '样本模板')
    expect(wrapper.get('a[href*="/api-test?project=1&section=contracts"]').text()).toContain('契约')
    expect(wrapper.text()).toContain('模板版本')
    const contract = await page(ToolWorkspace, {}, wrapper.get('a[href*="section=contracts"]').attributes('href'))
    contracts.listScenarios.mockResolvedValue(rows([{ id: 4, name: '契约场景', version: 1, case_id: 3, steps: [] }]))
    factory.listTemplates.mockResolvedValue(rows([{ template_id: 5, name: '订单模板' }]))
    factory.listVersions.mockResolvedValue(rows([{ id: 33, version: 3, row_count: 3 }, { id: 32, version: 2, row_count: 1 }]))
    factory.getVersion.mockResolvedValue({ rows: [{ row_id: 'boundary' }] })
    await contract.get('.contract-selector select').setValue('42'); await flushPromises(); await click(contract, '业务场景与执行')
    await contract.get('select[aria-label="已有接口场景"]').setValue('4')
    const labeled = name => contract.findAll('label').find(label => label.text().startsWith(name)).get('select')
    await labeled('样本模板').setValue('5'); await flushPromises(); await labeled('模板版本').setValue('32'); await flushPromises()
    await contract.get('.contract-sample-rows input').setValue(true)
    contracts.previewRun.mockResolvedValue({ rows: ['boundary'], environment: { name: 'QA' }, revision_id: 1, scenario_version: 1 })
    contracts.executeRun.mockResolvedValue({ id: 70, submission_id: 42, status: 'passed', perf_eligible: true })
    await click(contract, '预检与调用预算')
    expect(contracts.previewRun).toHaveBeenCalledWith(1, 4, { submission_id: 42, selection: { template_version_id: 32, row_ids: ['boundary'] } })
    expect(platform.run).not.toHaveBeenCalled(); expect(contracts.executeRun).not.toHaveBeenCalled()
    await click(contract, '执行并生成报告')
    const detail = contract.get('[aria-label="接口执行结果"]'); expect(detail.text()).toContain('运行 #70')
    await choose(detail); await click(detail, start)
    expect(platform.run.mock.calls).toEqual([[1, 'perf', { id: 21, upstream: { kind: 'contract', id: 70 } }]])
  })
})
