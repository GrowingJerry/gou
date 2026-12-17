import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import PlanDetailView from '../PlanDetailView.vue'
import {
  activatePlan, addPlanStage, archivePlan, deletePlanStage, duplicatePlan, getPlan, getPlanRuns,
  getSuites, reorderPlanStages, startPlan, updatePlan, updatePlanStage,
} from '@/api/uiAuto'

// jsdom 无真实拖拽：sortablejs 替身捕获 create 的 options，用例直接调 onEnd 模拟一次拖动
const { sortableCreate } = vi.hoisted(() => ({ sortableCreate: vi.fn() }))
vi.mock('sortablejs', () => ({ default: { create: sortableCreate } }))

// US-PLAN-01：API 层整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getPlan: vi.fn(),
  updatePlan: vi.fn(),
  activatePlan: vi.fn(),
  archivePlan: vi.fn(),
  duplicatePlan: vi.fn(),
  addPlanStage: vi.fn(),
  updatePlanStage: vi.fn(),
  deletePlanStage: vi.fn(),
  reorderPlanStages: vi.fn(),
  getPlanRuns: vi.fn(),
  getSuites: vi.fn(),
  startPlan: vi.fn(),
}))

const STAGES = [
  {
    id: 31, plan: 7, stage_no: 1, name: '登录冒烟', suite: 5,
    suite_name: '登录冒烟集', suite_case_count: 2,
    gate_rule: 'strict', gate_rule_display: '严格阻断',
  },
  {
    id: 32, plan: 7, stage_no: 2, name: '下单回归', suite: 6,
    suite_name: '下单回归集', suite_case_count: 3,
    gate_rule: 'manual', gate_rule_display: '人工确认',
  },
]

const PLAN = {
  id: 7, project: 1, name: '夜间回归计划', goal: '每晚验证核心链路',
  status: 'draft', status_display: '草稿', stage_count: 2,
  last_run_status: null, last_run_id: null, last_run_at: null,
  created_by_name: 'admin', updated_at: '2026-09-20T10:00:00',
  stages: structuredClone(STAGES),
}

const RUNS = [
  {
    id: 41, plan: 7, run_no: 2, status: 'failed', status_display: '未通过',
    current_stage_no: 2, trigger_by_name: 'admin',
    started_at: '2026-09-21T10:00:00', finished_at: '2026-09-21T10:05:05',
    duration_seconds: 305,
  },
  {
    id: 40, plan: 7, run_no: 1, status: 'passed', status_display: '已通过',
    current_stage_no: null, trigger_by_name: '',
    started_at: '2026-09-20T10:00:00', finished_at: null,
    duration_seconds: 0,
  },
]

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/plans', component: { template: '<div>plan-list</div>' } },
    // US-PLAN-02：启动/查看进度进入的单轮进度页（桩组件仅校验导航）
    { path: '/ui-auto/projects/:projectId/plans/:planId/runs/:planRunId', component: { template: '<div>plan-run</div>' } },
    { path: '/ui-auto/projects/:projectId/plans/:planId', component: PlanDetailView },
  ],
})

const mountView = async (path = '/ui-auto/projects/1/plans/7') => {
  await testRouter.push(path)
  await testRouter.isReady()
  const wrapper = mount(PlanDetailView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

const findButton = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const findTab = (wrapper, text) => wrapper.findAll('.el-tabs__item').find((t) => t.text() === text)
const overlayByTitle = (wrapper, title) =>
  wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === title)
const stageCards = (wrapper) => wrapper.findAll('.stage-card')

describe('PlanDetailView（US-PLAN-01 计划编排）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    sortableCreate.mockImplementation((el, options) => ({ el, options, destroy: vi.fn() }))
    getPlan.mockResolvedValue({ data: structuredClone(PLAN) })
    getPlanRuns.mockResolvedValue({ data: { results: structuredClone(RUNS), total: RUNS.length } })
    getSuites.mockResolvedValue({
      data: { results: [{ id: 5, name: '登录冒烟集' }, { id: 6, name: '下单回归集' }], total: 2 },
    })
    updatePlan.mockResolvedValue({ data: { ...structuredClone(PLAN), name: '夜间回归计划v2' } })
    activatePlan.mockResolvedValue({ data: { ...structuredClone(PLAN), status: 'active' } })
    archivePlan.mockResolvedValue({ data: { ...structuredClone(PLAN), status: 'archived' } })
    duplicatePlan.mockResolvedValue({ data: { id: 21, name: '夜间回归计划（副本）', status: 'draft' } })
    addPlanStage.mockResolvedValue({
      data: {
        id: 33, plan: 7, stage_no: 3, name: '登录冒烟集', suite: 5,
        suite_name: '登录冒烟集', suite_case_count: 2,
        gate_rule: 'strict', gate_rule_display: '严格阻断',
      },
    })
    updatePlanStage.mockResolvedValue({ data: { ...structuredClone(STAGES[0]), gate_rule: 'auto' } })
    deletePlanStage.mockResolvedValue({ message: '已删除' })
    reorderPlanStages.mockResolvedValue({ data: { stages: structuredClone(STAGES) } })
    startPlan.mockResolvedValue({
      data: {
        plan_run: { id: 55, plan: 7, run_no: 1, status: 'running' },
        suite_run_id: 41,
        status: 'running',
      },
    })
  })

  it('头部与阶段卡片：名称/状态/目标/阶段数/创建人 + 序号/阶段名/集名/用例数/门禁', async () => {
    const wrapper = await mountView()
    // US-NAV-01：挂载拉取带 AbortController 的 signal，路由离开即取消
    expect(getPlan).toHaveBeenCalledWith(7, expect.objectContaining({ signal: expect.any(AbortSignal) }))
    expect(wrapper.text()).toContain('夜间回归计划')
    expect(wrapper.text()).toContain('草稿')
    expect(wrapper.text()).toContain('每晚验证核心链路')
    expect(wrapper.text()).toContain('阶段数：2')
    expect(wrapper.text()).toContain('创建人：admin')

    const cards = stageCards(wrapper)
    expect(cards.length).toBe(2)
    expect(cards[0].find('.stage-no').text()).toBe('1')
    expect(cards[0].text()).toContain('登录冒烟')
    expect(cards[0].text()).toContain('登录冒烟集')
    expect(cards[0].text()).toContain('用例数：2')
    expect(cards[0].text()).toContain('严格阻断')
    expect(cards[1].find('.stage-no').text()).toBe('2')
    expect(cards[1].text()).toContain('人工确认')

    // 默认 Tab 为编排；draft 可编辑：有添加阶段与拖拽把手
    expect(wrapper.find('.el-tabs__item.is-active').text()).toBe('编排')
    expect(findButton(wrapper, '添加阶段')).toBeTruthy()
    expect(cards[0].find('.stage-drag').exists()).toBe(true)
    expect(getPlanRuns).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('添加阶段：搜索测试集、名称默认集名、门禁默认严格阻断，提交后追加卡片', async () => {
    const wrapper = await mountView()
    await findButton(wrapper, '添加阶段').trigger('click')
    await flushPromises()

    const overlay = overlayByTitle(wrapper, '添加阶段')
    expect(overlay).toBeTruthy()
    expect(getSuites).toHaveBeenCalledWith(1, expect.objectContaining({ page_size: 100 }))

    const selects = overlay.findAllComponents({ name: 'ElSelect' })
    selects[0].vm.$emit('update:modelValue', 5)
    selects[0].vm.$emit('change', 5)
    await flushPromises()
    // 名称默认取测试集名，可改
    expect(overlay.find('input[placeholder="默认取测试集名称"]').element.value).toBe('登录冒烟集')

    await findButton(overlay, '确定').trigger('click')
    await flushPromises()

    expect(addPlanStage).toHaveBeenCalledWith(7, { suite_id: 5, gate_rule: 'strict', name: '登录冒烟集' })
    expect(stageCards(wrapper).length).toBe(3)
    wrapper.unmount()
  })

  it('添加阶段：远程搜索与目的标签过滤都生效', async () => {
    const wrapper = await mountView()
    await findButton(wrapper, '添加阶段').trigger('click')
    await flushPromises()
    const overlay = overlayByTitle(wrapper, '添加阶段')
    const selects = overlay.findAllComponents({ name: 'ElSelect' })

    // 目的标签变化 → 带 purpose_tag 重拉
    selects[1].vm.$emit('update:modelValue', 'regression')
    selects[1].vm.$emit('change', 'regression')
    await flushPromises()
    expect(getSuites).toHaveBeenLastCalledWith(1, expect.objectContaining({ purpose_tag: 'regression' }))

    // 远程搜索关键词 → keyword + 当前目的标签
    const remoteMethod = selects[0].props('remoteMethod')
    remoteMethod('登录')
    await flushPromises()
    expect(getSuites).toHaveBeenLastCalledWith(
      1, expect.objectContaining({ keyword: '登录', purpose_tag: 'regression' }))
    wrapper.unmount()
  })

  it('测试集被删除：卡片文字标红提示', async () => {
    getPlan.mockResolvedValue({
      data: { ...structuredClone(PLAN), stages: [{ ...STAGES[0], suite: null, suite_name: '' }] },
    })
    const wrapper = await mountView()
    const missing = wrapper.find('.stage-suite--missing')
    expect(missing.exists()).toBe(true)
    expect(missing.text()).toContain('测试集已删除')
    wrapper.unmount()
  })

  it('门禁切换：下拉改值即调接口保存', async () => {
    const wrapper = await mountView()
    const card = stageCards(wrapper)[0]
    const gateSelect = card.findComponent({ name: 'ElSelect' })

    gateSelect.vm.$emit('change', 'auto')
    await flushPromises()

    expect(updatePlanStage).toHaveBeenCalledWith(7, 31, { gate_rule: 'auto' })
    expect(card.findComponent({ name: 'ElSelect' }).props('modelValue')).toBe('auto')
    wrapper.unmount()
  })

  it('门禁保存失败：回滚本地值并提示', async () => {
    const errSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    updatePlanStage.mockRejectedValueOnce(new Error('网络异常'))
    const wrapper = await mountView()
    const card = stageCards(wrapper)[0]

    card.findComponent({ name: 'ElSelect' }).vm.$emit('change', 'auto')
    await flushPromises()

    expect(card.findComponent({ name: 'ElSelect' }).props('modelValue')).toBe('strict')
    expect(errSpy).toHaveBeenCalledWith(expect.stringContaining('已回滚'))
    wrapper.unmount()
  })

  it('拖拽排序：handle 限定 .stage-drag，onEnd 按新顺序调 reorder，卸载时 destroy', async () => {
    const wrapper = await mountView()
    expect(sortableCreate).toHaveBeenCalledTimes(1)
    const options = sortableCreate.mock.calls[0][1]
    expect(options.handle).toBe('.stage-drag')

    // 后端按新顺序重排 stage_no 返回，前端以后端结果为准
    reorderPlanStages.mockResolvedValue({
      data: {
        stages: [
          { ...structuredClone(STAGES[1]), stage_no: 1 },
          { ...structuredClone(STAGES[0]), stage_no: 2 },
        ],
      },
    })
    await options.onEnd({ oldIndex: 0, newIndex: 1 })
    await flushPromises()

    expect(reorderPlanStages).toHaveBeenCalledWith(7, [32, 31])
    expect(stageCards(wrapper)[0].text()).toContain('下单回归')
    expect(stageCards(wrapper)[0].find('.stage-no').text()).toBe('1')

    const instance = sortableCreate.mock.results[0].value
    wrapper.unmount()
    expect(instance.destroy).toHaveBeenCalled()
  })

  it('拖拽保存失败：回滚本地顺序并 ElMessage.error', async () => {
    const errSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    reorderPlanStages.mockRejectedValueOnce(new Error('服务器异常'))
    const wrapper = await mountView()
    const options = sortableCreate.mock.calls[0][1]

    await options.onEnd({ oldIndex: 0, newIndex: 1 })
    await flushPromises()

    expect(reorderPlanStages).toHaveBeenCalledWith(7, [32, 31])
    expect(stageCards(wrapper)[0].text()).toContain('登录冒烟')
    expect(errSpy).toHaveBeenCalledWith(expect.stringContaining('已回滚'))
    wrapper.unmount()
  })

  it('US-NAV-01 卸载即取消在途详情请求（AbortController abort）', async () => {
    getPlan.mockImplementation(() => new Promise(() => {}))
    const wrapper = await mountView()
    const { signal } = getPlan.mock.calls[0][1]
    expect(signal.aborted).toBe(false)

    wrapper.unmount()
    expect(signal.aborted).toBe(true)
  })

  it('激活失败：逐项列出后端 data.errors', async () => {
    const alertSpy = vi.spyOn(ElMessageBox, 'alert').mockResolvedValue('confirm')
    activatePlan.mockRejectedValueOnce({
      response: {
        status: 400,
        data: {
          code: 400,
          message: '计划校验未通过',
          data: { errors: ['计划至少需要一个阶段', '阶段 2 的测试集已删除'] },
        },
      },
    })
    const wrapper = await mountView()

    await findButton(wrapper, '激活').trigger('click')
    await flushPromises()

    expect(alertSpy).toHaveBeenCalledTimes(1)
    const [message, title] = alertSpy.mock.calls[0]
    expect(title).toBe('无法激活计划')
    expect(message).toContain('计划至少需要一个阶段')
    expect(message).toContain('阶段 2 的测试集已删除')
    wrapper.unmount()
  })

  it('激活成功：刷新详情并提示', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountView()

    await findButton(wrapper, '激活').trigger('click')
    await flushPromises()

    expect(activatePlan).toHaveBeenCalledWith(7)
    expect(getPlan).toHaveBeenCalledTimes(2)
    expect(successSpy.mock.calls[0][0]).toContain('已激活')
    wrapper.unmount()
  })

  it('active 计划只读：提示复制为新草稿，无增删改入口、门禁禁用且不挂拖拽', async () => {
    getPlan.mockResolvedValue({
      data: { ...structuredClone(PLAN), status: 'active', status_display: '进行中' },
    })
    const wrapper = await mountView()

    expect(wrapper.text()).toContain('进行中计划只读，可复制为新草稿')
    expect(findButton(wrapper, '添加阶段')).toBeFalsy()
    expect(findButton(wrapper, '激活')).toBeFalsy()
    expect(findButton(wrapper, '编辑信息')).toBeFalsy()
    expect(findButton(wrapper, '复制为新草稿')).toBeTruthy()
    expect(stageCards(wrapper)[0].findAll('button').length).toBe(0)
    expect(stageCards(wrapper)[0].findComponent({ name: 'ElSelect' }).props('disabled')).toBe(true)
    expect(sortableCreate).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('运行历史：默认不拉取，切 Tab 后只读表格展示轮次/状态/当前阶段/触发者', async () => {
    const wrapper = await mountView()
    await findTab(wrapper, '运行历史').trigger('click')
    await flushPromises()

    expect(getPlanRuns).toHaveBeenCalledWith(7, { page: 1, page_size: 20 })
    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(2)

    const failed = rows.find((r) => r.text().includes('第 2 轮'))
    expect(failed.text()).toContain('未通过')
    expect(failed.text()).toContain('第 2 阶段')
    expect(failed.text()).toContain('admin')
    expect(failed.text()).toMatch(/2026/)

    // 无当前阶段/触发者/结束时间：占位「—」不报错
    const passed = rows.find((r) => r.text().includes('第 1 轮'))
    expect(passed.text()).toContain('已通过')
    expect(passed.text()).toContain('—')
    wrapper.unmount()
  })

  it('运行历史空态：?tab=runs 直达并提示暂无运行记录', async () => {
    getPlanRuns.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView('/ui-auto/projects/1/plans/7?tab=runs')

    expect(getPlanRuns).toHaveBeenCalledWith(7, { page: 1, page_size: 20 })
    expect(wrapper.find('.el-tabs__item.is-active').text()).toBe('运行历史')
    expect(wrapper.text()).toContain('暂无运行记录')
    wrapper.unmount()
  })

  it('删除阶段：二次确认后调接口并重新拉详情', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()

    await stageCards(wrapper)[0].findAll('button').find((b) => b.text() === '删除').trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('确定删除阶段「登录冒烟」'),
      '删除阶段',
      expect.objectContaining({ confirmButtonText: '确定删除' }),
    )
    expect(deletePlanStage).toHaveBeenCalledWith(7, 31)
    expect(getPlan).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('归档仅 active 计划可点；复制为新草稿后进入新计划', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    // 草稿不可归档（后端要求先激活）：无归档入口
    expect(findButton(wrapper, '归档')).toBeFalsy()
    wrapper.unmount()

    getPlan.mockResolvedValue({
      data: { ...structuredClone(PLAN), status: 'active', status_display: '进行中' },
    })
    const activeWrapper = await mountView()
    await findButton(activeWrapper, '归档').trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('确定归档计划「夜间回归计划」'),
      '归档计划',
      expect.objectContaining({ confirmButtonText: '确定归档' }),
    )
    expect(archivePlan).toHaveBeenCalledWith(7)
    // 归档后重拉详情（草稿挂载 1 次 + active 挂载 1 次 + 归档后 1 次）
    expect(getPlan).toHaveBeenCalledTimes(3)

    await findButton(activeWrapper, '复制为新草稿').trigger('click')
    await flushPromises()
    expect(duplicatePlan).toHaveBeenCalledWith(7)
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/plans/21')
    // 同一路由换 planId：组件复用必须按新 id 重拉详情，不能停留在旧计划
    expect(getPlan).toHaveBeenCalledWith(21, expect.objectContaining({ signal: expect.any(AbortSignal) }))
    activeWrapper.unmount()
  })

  it('编辑信息：弹窗预填当前值，保存后刷新详情', async () => {
    const wrapper = await mountView()
    await findButton(wrapper, '编辑信息').trigger('click')
    await flushPromises()

    const overlay = overlayByTitle(wrapper, '编辑计划信息')
    const nameInput = overlay.find('input[placeholder="如：夜间回归计划"]')
    expect(nameInput.element.value).toBe('夜间回归计划')
    await nameInput.setValue('夜间回归计划v2')
    await findButton(overlay, '确定').trigger('click')
    await flushPromises()

    expect(updatePlan).toHaveBeenCalledWith(7, { name: '夜间回归计划v2', goal: '每晚验证核心链路' })
    expect(getPlan).toHaveBeenCalledTimes(2)
    wrapper.unmount()
  })

  it('US-PLAN-02 启动计划：确认弹窗展示阶段数/用例总数，确认后调 startPlan 并跳进度页', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    getPlan.mockResolvedValue({
      data: { ...structuredClone(PLAN), status: 'active', status_display: '进行中' },
    })
    const wrapper = await mountView()

    expect(findButton(wrapper, '启动计划')).toBeTruthy()
    await findButton(wrapper, '启动计划').trigger('click')
    await flushPromises()

    expect(confirmSpy).toHaveBeenCalledTimes(1)
    const [message, title] = confirmSpy.mock.calls[0]
    expect(title).toBe('启动计划')
    expect(message).toContain('夜间回归计划')
    expect(message).toContain('2 个阶段')
    // 用例总数取各阶段 suite_case_count 之和（2 + 3）
    expect(message).toContain('5 条用例')

    expect(startPlan).toHaveBeenCalledWith(7)
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/plans/7/runs/55')
    wrapper.unmount()
  })

  it('US-PLAN-02 运行中/暂停中：头部改显「查看进度」并进入该轮进度页', async () => {
    getPlan.mockResolvedValue({
      data: {
        ...structuredClone(PLAN),
        status: 'active',
        status_display: '进行中',
        last_run_status: 'paused',
        last_run_id: 41,
        last_run_at: '2026-09-21T10:00:00',
      },
    })
    const wrapper = await mountView()

    expect(findButton(wrapper, '启动计划')).toBeFalsy()
    await findButton(wrapper, '查看进度').trigger('click')
    await flushPromises()

    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/plans/7/runs/41')
    wrapper.unmount()
  })

  it('US-PLAN-02 运行历史：耗时列按 duration_seconds 格式化，「进度」进入该轮进度页', async () => {
    const wrapper = await mountView()
    await findTab(wrapper, '运行历史').trigger('click')
    await flushPromises()

    const failed = wrapper.findAll('.el-table__row').find((r) => r.text().includes('第 2 轮'))
    const passed = wrapper.findAll('.el-table__row').find((r) => r.text().includes('第 1 轮'))
    expect(failed.text()).toContain('5 分 5 秒')
    // 0 秒完成的轮次不显示成占位符
    expect(passed.text()).toContain('不足 1 秒')

    await failed.findAll('button').find((b) => b.text() === '进度').trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/plans/7/runs/41')
    wrapper.unmount()
  })
})
