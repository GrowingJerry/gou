import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import AIScriptDiffDialog from '../AIScriptDiffDialog.vue'
import { applyScript, dryRunSession, getCases, getDryRunStatus, saveAsCase } from '@/api/uiAuto'

vi.mock('@/api/uiAuto', () => ({
  getCases: vi.fn().mockResolvedValue({
    data: { results: [{ id: 42, name: '登录流程', script_name: '' }], total: 1 },
  }),
  applyScript: vi.fn().mockResolvedValue({
    data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py' },
  }),
  saveAsCase: vi.fn().mockResolvedValue({
    data: { case_id: 42, case_name: '登录流程', script_name: 'recorded_1_42.py' },
  }),
  dryRunSession: vi.fn().mockResolvedValue({ data: { run_id: 555 } }),
  getDryRunStatus: vi.fn().mockResolvedValue({
    data: { run_id: 555, status: 'success', total: 1, passed: 1, failed: 0,
            steps: [{ seq: 1, action: 'open', target: 'https://example.com', result: '成功', ok: true, screenshot: '', time: '10:00:00' }],
            error: '', failure_screenshot: '' },
  }),
}))

const GENERATED = 'def run(page):\n    return True\n'

const defaultProps = {
  visible: true,
  sessionId: 1,
  projectId: 1,
  steps: [
    { seq: 1, action: 'open', value: 'https://example.com' },
    { seq: 2, action: 'click', value: '#btn' },
  ],
  generatedScript: GENERATED,
  attempts: 1,
}

const mountDialog = (props = {}) =>
  mount(AIScriptDiffDialog, {
    props: { ...defaultProps, ...props },
    global: { plugins: [ElementPlus] },
  })

// EP select 在 jsdom 中选中走 emit（既定手法）
const selectCaseByEmit = async (wrapper, caseId) => {
  wrapper.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', caseId)
  await flushPromises()
}

const findApplyBtn = (wrapper) =>
  wrapper.findAll('button').find((b) => b.text().includes('回填到「'))

const findSaveBtn = (wrapper) =>
  wrapper.findAll('button').find((b) => b.text() === '保存为用例')

describe('AIScriptDiffDialog（2.5.2）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('左侧只读面板展示步骤 JSON', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    const left = wrapper.find('.diff-textarea.readonly textarea')
    expect(left.exists()).toBe(true)
    expect(left.attributes('readonly')).toBeDefined()
    expect(left.element.value).toContain('"seq": 1')
    expect(left.element.value).toContain('"action": "open"')
  })

  it('右侧脚本面板可编辑且初始为生成内容', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    const right = wrapper.find('.diff-textarea.editable textarea')
    expect(right.exists()).toBe(true)
    expect(right.attributes('readonly')).toBeUndefined()
    expect(right.element.value).toBe(GENERATED)
  })

  it('打开时加载用例列表', async () => {
    mountDialog()
    await flushPromises()
    expect(getCases).toHaveBeenCalledWith(1, { page: 1, page_size: 100 })
  })

  it('编辑后出现「重置为原始生成」，点击恢复原始内容', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    const right = wrapper.find('.diff-textarea.editable textarea')
    // 未编辑时无重置按钮
    expect(wrapper.findAll('button').some((b) => b.text().includes('重置为原始生成'))).toBe(false)
    await right.setValue('def run(page):\n    return False\n')
    await flushPromises()
    const resetBtn = wrapper.findAll('button').find((b) => b.text().includes('重置为原始生成'))
    expect(resetBtn).toBeTruthy()
    await resetBtn.trigger('click')
    await flushPromises()
    expect(wrapper.find('.diff-textarea.editable textarea').element.value).toBe(GENERATED)
  })

  it('未选择用例时主按钮为「保存为用例」（默认名=录制会话 #id，脚本非空即可点）', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    const btn = findSaveBtn(wrapper)
    expect(btn).toBeTruthy()
    // US-VERIFY-01 D8 门禁：试跑通过前禁用；通过后默认名有值 + 脚本非空 → 可点
    expect(btn.attributes('disabled')).toBeDefined()
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    expect(findSaveBtn(wrapper).attributes('disabled')).toBeUndefined()
  })

  it('保存为用例：saveAsCase 携带默认名与当前脚本（US-ENTRY-01 主路径）', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    // US-VERIFY-01 D8 门禁：先触发试跑通过再保存
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await findSaveBtn(wrapper).trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledWith(1, { name: '录制会话 1', script: GENERATED })
    expect(wrapper.emitted('applied')).toBeTruthy()
    expect(wrapper.emitted('update:visible').at(-1)).toEqual([false])
  })

  it('选择用例后回填：applyScript 携带当前脚本内容（高级回填项优先）', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    await selectCaseByEmit(wrapper, 42)
    const btn = findApplyBtn(wrapper)
    expect(btn.text()).toContain('登录流程')
    // US-VERIFY-01 D8 门禁：先触发试跑通过再回填
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await btn.trigger('click')
    await flushPromises()
    expect(applyScript).toHaveBeenCalledWith(1, { case_id: 42, script: GENERATED })
  })

  it('回填成功后 emit applied 并关闭对话框', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    await selectCaseByEmit(wrapper, 42)
    // US-VERIFY-01 D8 门禁：先触发试跑通过再保存
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await findApplyBtn(wrapper).trigger('click')
    await flushPromises()
    expect(wrapper.emitted('applied')).toBeTruthy()
    expect(wrapper.emitted('applied')[0][0].case_name).toBe('登录流程')
    expect(wrapper.emitted('update:visible')).toBeTruthy()
    expect(wrapper.emitted('update:visible').at(-1)).toEqual([false])
  })

  it('用户编辑后的脚本被正确回填（非原始内容）', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    const edited = 'def run(page):\n    # edited\n    return True\n'
    await wrapper.find('.diff-textarea.editable textarea').setValue(edited)
    await selectCaseByEmit(wrapper, 42)
    // US-VERIFY-01 D8 门禁：先触发试跑通过再保存
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await findApplyBtn(wrapper).trigger('click')
    await flushPromises()
    expect(applyScript).toHaveBeenCalledWith(1, { case_id: 42, script: edited })
  })

  it('编辑稿记忆按 taskId 隔离（BUG-033）：新任务不恢复旧任务的编辑稿', async () => {
    // 任务 44 回填过编辑稿 → 存 sessionStorage（键含 taskId）
    const wrapper44 = mountDialog({ taskId: 44 })
    await flushPromises()
    const edited = 'def run(page):\n    # task44 edited\n    return True\n'
    await wrapper44.find('.diff-textarea.editable textarea').setValue(edited)
    await selectCaseByEmit(wrapper44, 42)
    // US-VERIFY-01 D8 门禁：先触发试跑通过再保存
    await wrapper44.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await findApplyBtn(wrapper44).trigger('click')
    await flushPromises()
    wrapper44.unmount()

    // 同会话重开同任务（44）→ 恢复编辑稿
    const reopen44 = mountDialog({ taskId: 44 })
    await flushPromises()
    expect(reopen44.find('.diff-textarea.editable textarea').element.value).toBe(edited)
    reopen44.unmount()

    // 同会话新任务（45）→ 不恢复旧稿，显示新 AI 原稿
    const NEW_GENERATED = 'def run(page):\n    # task45 fresh\n    return True\n'
    const open45 = mountDialog({ taskId: 45, generatedScript: NEW_GENERATED })
    await flushPromises()
    expect(open45.find('.diff-textarea.editable textarea').element.value).toBe(NEW_GENERATED)
    open45.unmount()
    sessionStorage.clear()
  })
})

describe('AIScriptDiffDialog 绑定会话覆盖模式（US-ENTRY-02）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()  // 编辑稿记忆跨用例污染隔离（VERIFY-01 门禁改动后暴露）
  })

  const mountBound = () =>
    mountDialog({ boundCaseId: 42, boundCaseName: '登录流程' })

  it('传入 boundCaseId：隐藏命名输入与高级折叠，显示覆盖警告', async () => {
    const wrapper = mountBound()
    await flushPromises()
    expect(wrapper.find('input[placeholder*="默认取会话名称"]').exists()).toBe(false)
    expect(wrapper.find('.advanced-collapse').exists()).toBe(false)
    expect(wrapper.text()).toContain('保存将覆盖该用例脚本')
    expect(wrapper.text()).toContain('登录流程')
  })

  it('页脚为「保存并覆盖」按钮；确认后 applyScript 携带 boundCaseId 与当前脚本', async () => {
    const { ElMessageBox } = await import('element-plus')
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = mountBound()
    await flushPromises()
    expect(findSaveBtn(wrapper)).toBeUndefined()
    const overwriteBtn = wrapper.findAll('button').find((b) => b.text().includes('保存并覆盖用例'))
    expect(overwriteBtn.text()).toContain('登录流程')
    // US-VERIFY-01 D8 门禁：先触发试跑通过再保存
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await overwriteBtn.trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalled()
    expect(applyScript).toHaveBeenCalledWith(1, {
      case_id: 42,
      script: GENERATED,
    })
    expect(wrapper.emitted('applied')).toBeTruthy()
  })

  it('二次确认取消时不调 applyScript（AC-边界 5）', async () => {
    const { ElMessageBox } = await import('element-plus')
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = mountBound()
    await flushPromises()
    // US-VERIFY-01 D8 门禁：先触发试跑通过再保存
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text().includes('保存并覆盖用例')).trigger('click')
    await flushPromises()
    expect(applyScript).not.toHaveBeenCalled()
  })
})

describe('AIScriptDiffDialog 敏感值填写区（US-SECRET-01）', () => {
  const SENSITIVE_SCRIPT = 'def run(page, client=None):\n'
    + "    find_element(page, {'method': 'css selector', 'value': '#p'}).fill('***')  # TODO: 录制时已脱敏（掩码为 ***），请手工填入真实密码\n"
    + '    return True\n'

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  it('检测到密码行时展示敏感值填写区', async () => {
    const wrapper = mountDialog({ generatedScript: SENSITIVE_SCRIPT })
    await flushPromises()
    expect(wrapper.find('.secret-section').exists()).toBe(true)
    const hint = wrapper.get('.secret-hint').text()
    expect(hint).toContain('检测到 1 处密码输入行')
    expect(hint).toContain('本机')
    expect(hint).toContain('提交到平台用例')
    expect(hint).toContain('占位符')
  })

  it('删除密码输入行后试跑与保存均丢弃之前填写的值', async () => {
    const wrapper = mountDialog({ generatedScript: SENSITIVE_SCRIPT })
    await flushPromises()
    await wrapper.get('.secret-section input').setValue('fixture-only-removed-input')
    await wrapper.get('.diff-textarea.editable textarea').setValue(GENERATED)
    expect(wrapper.find('.secret-section').exists()).toBe(false)
    await wrapper.findAll('button').find(b => b.text() === '试跑').trigger('click')
    await flushPromises()
    await findSaveBtn(wrapper).trigger('click')
    await flushPromises()
    expect.soft(dryRunSession).toHaveBeenCalledWith(1, { script: GENERATED })
    expect(saveAsCase).toHaveBeenCalledWith(1, { name: '录制会话 1', script: GENERATED })
    wrapper.unmount()
  })

  it('填写真实密码后保存：payload 带 secrets，保存成功清空暂存', async () => {
    const wrapper = mountDialog({ generatedScript: SENSITIVE_SCRIPT })
    await flushPromises()
    await wrapper.find('.secret-section input').setValue('Admin@123456')
    await flushPromises()
    // US-VERIFY-01 D8 门禁：先触发试跑通过再保存
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text() === '保存为用例').trigger('click')
    await flushPromises()
    expect(saveAsCase).toHaveBeenCalledWith(1, expect.objectContaining({
      secrets: { 登录密码: 'Admin@123456' },
    }))
    expect(sessionStorage.getItem('case_secret_1_0')).toBeNull()
  })

  it('未填写时保存：payload 不带 secrets（AC-1）', async () => {
    const wrapper = mountDialog({ generatedScript: SENSITIVE_SCRIPT })
    await flushPromises()
    // US-VERIFY-01 D8 门禁：先触发试跑通过再保存
    await wrapper.findAll('button').find((b) => b.text() === '试跑').trigger('click')
    await flushPromises()
    await wrapper.findAll('button').find((b) => b.text() === '保存为用例').trigger('click')
    await flushPromises()
    expect(saveAsCase.mock.calls[0][1].secrets).toBeUndefined()
  })
})

describe('AIScriptDiffDialog 试跑与保存门禁（US-VERIFY-01）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
  })

  const findSaveBtnIn = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text() === '保存为用例')
  const findDryRunBtnIn = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text() === '试跑')

  it('试跑按钮渲染；试跑通过前保存按钮禁用（D8 门禁）', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    expect(findDryRunBtnIn(wrapper)).toBeTruthy()
    expect(findSaveBtnIn(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('试跑触发并轮询成功：保存解禁 + 步骤流展示', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    await findDryRunBtnIn(wrapper).trigger('click')
    await flushPromises()
    expect(dryRunSession).toHaveBeenCalledWith(1, expect.objectContaining({ script: GENERATED }))
    expect(getDryRunStatus).toHaveBeenCalledWith(555, { silent: true })  // #57：轮询带 silent 配置
    expect(findSaveBtnIn(wrapper).attributes('disabled')).toBeUndefined()
    expect(wrapper.find('.dryrun-panel').exists()).toBe(true)
    expect(wrapper.text()).toContain('试跑通过')
    wrapper.unmount()
  })

  it('通过后编辑脚本：保存按钮重新禁用（BR-7 修改失效）', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    await findDryRunBtnIn(wrapper).trigger('click')
    await flushPromises()
    expect(findSaveBtnIn(wrapper).attributes('disabled')).toBeUndefined()
    await wrapper.find('.diff-textarea.editable textarea').setValue('def run(page):\n    return False\n')
    await flushPromises()
    expect(findSaveBtnIn(wrapper).attributes('disabled')).toBeDefined()
    wrapper.unmount()
  })

  it('绑定会话模式：覆盖保存按钮同样挂门禁', async () => {
    const wrapper = mountDialog({ boundCaseId: 42, boundCaseName: '登录流程' })
    await flushPromises()
    const overwriteBtn = () => wrapper.findAll('button').find((b) => b.text().includes('保存并覆盖用例'))
    expect(overwriteBtn().attributes('disabled')).toBeDefined()
    await findDryRunBtnIn(wrapper).trigger('click')
    await flushPromises()
    expect(overwriteBtn().attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })
})

describe('AIScriptDiffDialog 试跑轮询容错（#57）', () => {
  const dryRunSuccess = {
    data: { run_id: 555, status: 'success', total: 1, passed: 1, failed: 0,
            steps: [{ seq: 1, action: 'open', target: 'https://example.com', result: '成功', ok: true, screenshot: '', time: '10:00:00' }],
            error: '', failure_screenshot: '' },
  }
  const dryRunRunning = {
    data: { run_id: 555, status: 'running', total: 1, passed: 0, failed: 0,
            steps: [], error: '', failure_screenshot: '' },
  }

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    // clearAllMocks 不清实现：显式重建默认，隔离前序用例的 mockRejectedValue 残留
    dryRunSession.mockResolvedValue({ data: { run_id: 555 } })
    getDryRunStatus.mockResolvedValue(structuredClone(dryRunSuccess))
  })

  // 本组用 fake timers 驱动 2s 轮询节拍（弹窗打开在真钟下完成，避免 EP 过渡干扰；同 #32 手法）
  afterEach(() => vi.useRealTimers())

  const findDryRunBtn = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text() === '试跑')
  const findRetryBtn = (wrapper) =>
    wrapper.findAll('button').find((b) => b.text() === '再次试跑')

  it('轮询请求携带 { silent: true } 配置（抖动不弹全局 toast）', async () => {
    const wrapper = mountDialog()
    await flushPromises()
    vi.useFakeTimers()
    await findDryRunBtn(wrapper).trigger('click')
    await flushPromises()
    expect(getDryRunStatus).toHaveBeenCalledWith(555, { silent: true })
    wrapper.unmount()
  })

  it('单次网络抖动不终止轮询：下一趟恢复并试跑通过（成功一次计数清零）', async () => {
    const { ElMessage } = await import('element-plus')
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    getDryRunStatus.mockRejectedValueOnce(new Error('Network Error'))
    const wrapper = mountDialog()
    await flushPromises()
    vi.useFakeTimers()
    await findDryRunBtn(wrapper).trigger('click')
    await flushPromises()  // 首趟轮询失败（连续失败计数 1）
    expect(getDryRunStatus).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).not.toContain('状态追踪中断')
    await vi.advanceTimersByTimeAsync(2100)  // 下一趟成功
    await flushPromises()
    expect(getDryRunStatus).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('试跑通过')
    expect(wrapper.text()).not.toContain('状态追踪中断')
    expect(errorSpy).not.toHaveBeenCalled()  // 抖动静默：全程无错误提示
    wrapper.unmount()
  })

  it('连续 3 次接口失败才终止轮询：状态落 failed + 提示状态追踪中断 + 「再次试跑」可重试', async () => {
    const { ElMessage } = await import('element-plus')
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    getDryRunStatus.mockRejectedValue(new Error('Network Error'))
    const wrapper = mountDialog()
    await flushPromises()
    vi.useFakeTimers()
    await findDryRunBtn(wrapper).trigger('click')
    await flushPromises()                    // 失败 1
    await vi.advanceTimersByTimeAsync(2100)  // 失败 2
    await flushPromises()
    // 未达 3 次：轮询继续，不落 failed 态、不露重试入口
    expect(getDryRunStatus).toHaveBeenCalledTimes(2)
    expect(findRetryBtn(wrapper)).toBeUndefined()
    expect(wrapper.text()).not.toContain('状态追踪中断')
    await vi.advanceTimersByTimeAsync(2100)  // 失败 3 → 终止
    await flushPromises()
    expect(getDryRunStatus).toHaveBeenCalledTimes(3)
    // 状态落地：failed 标签（#57 P3：tag 与 alert 同源显示「追踪中断」）+ 错误提示 + loading 锁解除
    expect(wrapper.text()).toContain('追踪中断')
    expect(wrapper.text()).toContain('试跑状态追踪中断')
    expect(errorSpy).toHaveBeenCalledWith(expect.stringContaining('状态追踪中断'))
    expect(findDryRunBtn(wrapper).classes()).not.toContain('is-loading')
    // 轮询已停：再推时间不再调用
    await vi.advanceTimersByTimeAsync(4200)
    expect(getDryRunStatus).toHaveBeenCalledTimes(3)
    // 「再次试跑」入口露出，点击重新发起完整试跑链路
    const retryBtn = findRetryBtn(wrapper)
    expect(retryBtn).toBeTruthy()
    dryRunSession.mockClear()
    await retryBtn.trigger('click')
    await flushPromises()
    expect(dryRunSession).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).not.toContain('状态追踪中断')  // 错误态已重置
    wrapper.unmount()
  })

  it('404 终态立即停轮且不计数：连续 2 次抖动后 404 直接收口（不等到第 3 次）', async () => {
    const { ElMessage } = await import('element-plus')
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    getDryRunStatus
      .mockRejectedValueOnce(new Error('Network Error'))
      .mockRejectedValueOnce(new Error('Network Error'))
      .mockRejectedValue(Object.assign(new Error('Not Found'), { response: { status: 404 } }))
    const wrapper = mountDialog()
    await flushPromises()
    vi.useFakeTimers()
    await findDryRunBtn(wrapper).trigger('click')
    await flushPromises()                    // 失败 1（计数 1）
    await vi.advanceTimersByTimeAsync(2100)  // 失败 2（计数 2）
    await flushPromises()
    await vi.advanceTimersByTimeAsync(2100)  // 404 → 立即停（不消费失败计数、不等第 3 次抖动）
    await flushPromises()
    expect(getDryRunStatus).toHaveBeenCalledTimes(3)
    expect(wrapper.text()).toContain('试跑失败')
    expect(wrapper.text()).toContain('试跑任务不存在或已被清理')
    expect(wrapper.text()).not.toContain('状态追踪中断')  // 404 专属文案，非追踪中断
    expect(errorSpy).not.toHaveBeenCalled()  // 404 静默：inline 提示，不弹全局 toast
    // 轮询已停：再推 3 拍不再调用
    await vi.advanceTimersByTimeAsync(6300)
    expect(getDryRunStatus).toHaveBeenCalledTimes(3)
    expect(findRetryBtn(wrapper)).toBeTruthy()  // 重试出口仍在
    wrapper.unmount()
  })

  it('弹窗卸载清理定时器：unmount 后不再轮询', async () => {
    getDryRunStatus.mockResolvedValue(structuredClone(dryRunRunning))  // 非终态持续轮询
    const wrapper = mountDialog()
    await flushPromises()
    vi.useFakeTimers()
    await findDryRunBtn(wrapper).trigger('click')
    await flushPromises()
    expect(getDryRunStatus).toHaveBeenCalledTimes(1)
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(6300)
    expect(getDryRunStatus).toHaveBeenCalledTimes(1)
  })

  it('弹窗关闭（visible 翻 false）即停轮询', async () => {
    getDryRunStatus.mockResolvedValue(structuredClone(dryRunRunning))
    const wrapper = mountDialog()
    await flushPromises()
    vi.useFakeTimers()
    await findDryRunBtn(wrapper).trigger('click')
    await flushPromises()
    expect(getDryRunStatus).toHaveBeenCalledTimes(1)
    await wrapper.setProps({ visible: false })
    await flushPromises()
    await vi.advanceTimersByTimeAsync(6300)
    expect(getDryRunStatus).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })
})
