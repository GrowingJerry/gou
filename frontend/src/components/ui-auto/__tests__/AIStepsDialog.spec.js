import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import AIStepsDialog from '@/components/ui-auto/AIStepsDialog.vue'
import { confirmAISteps, getAITask, submitAIStepsTask } from '@/api/uiAuto'

// Mock API 层（不触网）
vi.mock('@/api/uiAuto', () => ({
  submitAIStepsTask: vi.fn().mockResolvedValue({ data: { task_id: 77, status: 'queued' } }),
  getAITask: vi.fn().mockResolvedValue({ data: { status: 'running' } }),
  confirmAISteps: vi.fn().mockResolvedValue({
    data: { session_id: 555, session_name: 'AI 会话', step_count: 2, matched: 1, unmatched: 1, warnings: [] },
  }),
}))

enableAutoUnmount(afterEach)

// 轮询窗口内渲染出的元素，点击前不能先 useRealTimers()：VTU trigger 盖 _vts=Date.now()+1，
// 真实时钟回拨 ~2.1s 后会被 Vue stale-event guard（e._vts <= invoker.attached）拦掉。
// 因此 toReviewPhase/失败态推进保持 fake timers，调用方在 finally 里恢复（同 RecordSessionView.spec 手法）。
const withRealTimers = () => vi.useRealTimers()

const ENVS = ['https://dev.example.com', 'https://test.example.com']

const mockSteps = [
  { action: 'open', value: 'https://dev.example.com/login', input_value: '', target_desc: '打开登录页' },
  { action: 'input', value: '#username', input_value: 'admin', target_desc: '用户名输入框' },
  { action: 'click', value: '#submit', input_value: '', target_desc: '登录按钮' },
]

const mockSuccessOutput = (overrides = {}) => ({
  steps: structuredClone(mockSteps),
  confidence: 0.92,
  notes: '',
  warnings: [],
  ...overrides,
})

// el-dialog 内容在 onMounted 后才渲染（use-dialog rendered 标记），挂载后须 flushPromises
const mountDialog = async (props) => {
  const wrapper = mount(AIStepsDialog, {
    props: { visible: true, projectId: 1, environments: ENVS, ...props },
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

const findBtn = (wrapper, text) =>
  wrapper.findAll('button').find((b) => b.text().includes(text))

const selectFirstEnv = async (wrapper) => {
  await wrapper.find('.el-dialog .el-select').trigger('click')
  await flushPromises()
  // el-select 下拉 teleport 到 body；取最新渲染的匹配项（历史用例残留 popper 在前）
  const items = Array.from(document.body.querySelectorAll('.el-select-dropdown__item'))
    .filter((el) => el.textContent.includes(ENVS[0]))
  items[items.length - 1].click()
  await flushPromises()
}

// 填意图（+可选会话名称）+ 选目标环境
const fillInputForm = async (wrapper, { intent = '登录系统并新建项目', name = '' } = {}) => {
  await wrapper.find('textarea').setValue(intent)
  if (name) await wrapper.find('input[placeholder="默认取意图前 20 字"]').setValue(name)
  await selectFirstEnv(wrapper)
}

// 输入 → 提交 → 2s 轮询到 success → 审阅态（返回时 fake timers 仍生效，见文件头注释）
const toReviewPhase = async (wrapper, outputOverrides = {}, formOverrides = {}) => {
  await fillInputForm(wrapper, formOverrides)
  getAITask.mockResolvedValue({
    data: { status: 'success', output_json: mockSuccessOutput(outputOverrides) },
  })
  vi.useFakeTimers()
  await findBtn(wrapper, '生成步骤').trigger('click')
  await flushPromises()
  await vi.advanceTimersByTimeAsync(2100)
  await flushPromises()
}

const rowOpBtn = (row, text) => row.findAll('button').find((b) => b.text() === text)

describe('AIStepsDialog 输入态（US-AI-01）', () => {
  beforeEach(() => vi.clearAllMocks())

  it('渲染会话名称/目标环境/意图输入与敏感信息提示', async () => {
    const wrapper = await mountDialog()
    expect(wrapper.find('.el-overlay-dialog').attributes('aria-label')).toBe('AI 生成步骤')
    expect(wrapper.find('input[placeholder="默认取意图前 20 字"]').exists()).toBe(true)
    expect(wrapper.find('.el-dialog .el-select').exists()).toBe(true)
    const textarea = wrapper.find('textarea')
    expect(textarea.attributes('placeholder')).toBe('登录系统并新建一个名为xx的项目')
    expect(textarea.attributes('maxlength')).toBe('2000')
    expect(wrapper.text()).toContain('勿输入真实密码等敏感信息；步骤中的密码请用占位符')
    expect(findBtn(wrapper, '生成步骤')).toBeTruthy()
  })

  it('空意图：警告提示且不提交', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning').mockImplementation(() => {})
    const wrapper = await mountDialog()
    await selectFirstEnv(wrapper)
    await findBtn(wrapper, '生成步骤').trigger('click')
    await flushPromises()
    expect(warnSpy).toHaveBeenCalledWith('请输入意图描述')
    expect(submitAIStepsTask).not.toHaveBeenCalled()
    warnSpy.mockRestore()
  })

  it('空目标环境：警告提示且不提交', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning').mockImplementation(() => {})
    const wrapper = await mountDialog()
    await wrapper.find('textarea').setValue('登录系统')
    await findBtn(wrapper, '生成步骤').trigger('click')
    await flushPromises()
    expect(warnSpy).toHaveBeenCalledWith('请选择目标环境')
    expect(submitAIStepsTask).not.toHaveBeenCalled()
    warnSpy.mockRestore()
  })
})

describe('AIStepsDialog 提交与轮询', () => {
  beforeEach(() => vi.clearAllMocks())

  it('提交参数形态：project_id + task_type=intent_to_steps + input_payload{intent,host,name}', async () => {
    const wrapper = await mountDialog()
    await fillInputForm(wrapper, { intent: '登录系统并新建项目', name: 'AI 登录会话' })
    await findBtn(wrapper, '生成步骤').trigger('click')
    await flushPromises()
    expect(submitAIStepsTask).toHaveBeenCalledWith({
      project_id: 1,
      task_type: 'intent_to_steps',
      input_payload: { intent: '登录系统并新建项目', host: ENVS[0], name: 'AI 登录会话' },
    })
    // 提交后进入生成中（轮询文案）
    expect(wrapper.text()).toContain('AI 正在生成步骤草稿')
  })

  it('提交失败（429 排队等 __handled 错误）：停留输入态且组件不重复弹错', async () => {
    const errSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    submitAIStepsTask.mockRejectedValueOnce(Object.assign(new Error('生成任务排队中'), { __handled: true }))
    const wrapper = await mountDialog()
    await fillInputForm(wrapper)
    await findBtn(wrapper, '生成步骤').trigger('click')
    await flushPromises()
    expect(errSpy).not.toHaveBeenCalled()  // 拦截器已提示
    expect(findBtn(wrapper, '生成步骤')).toBeTruthy()  // 仍在输入态
    expect(wrapper.text()).not.toContain('AI 正在生成步骤草稿')
    errSpy.mockRestore()
  })

  it('轮询到 success：进入审阅态，渲染步骤列表（seq + 动作中文 tag + target_desc）', async () => {
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper)
    try {
      expect(getAITask).toHaveBeenCalledWith(77)
      const rows = wrapper.findAll('.step-row')
      expect(rows.length).toBe(3)
      expect(rows[0].find('.step-seq').text()).toBe('1')
      expect(rows[0].find('.step-action').text()).toBe('打开')
      expect(rows[1].find('.step-action').text()).toBe('输入')
      expect(rows[2].find('.step-action').text()).toBe('点击')
      expect(rows[0].find('.step-target').text()).toBe('打开登录页')
      expect(rows[0].find('.step-value input').element.value).toBe('https://dev.example.com/login')
      expect(rows[1].find('.step-input-value input').element.value).toBe('admin')
      expect(findBtn(wrapper, '确认生成会话')).toBeTruthy()
      expect(findBtn(wrapper, '放弃')).toBeTruthy()
    } finally {
      withRealTimers()
    }
  })

  it('confidence 0.4：显示低置信度黄条；warnings 逐条渲染', async () => {
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper, {
      confidence: 0.4,
      warnings: ['步骤 2 的定位可能不稳定', '密码字段使用了占位符'],
    })
    try {
      const alert = wrapper.find('.el-alert--warning')
      expect(alert.exists()).toBe(true)
      expect(alert.text()).toContain('AI 置信度较低，请逐条审阅')
      const items = wrapper.findAll('.warning-item')
      expect(items.length).toBe(2)
      expect(items[0].text()).toBe('步骤 2 的定位可能不稳定')
      expect(items[1].text()).toBe('密码字段使用了占位符')
    } finally {
      withRealTimers()
    }
  })

  it('confidence 0.92：不显示低置信度黄条', async () => {
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper)
    try {
      expect(wrapper.find('.el-alert--warning').exists()).toBe(false)
    } finally {
      withRealTimers()
    }
  })

  it('任务 failed：错误态显示 error 文案，「重新编辑意图」回输入态且保留原意图', async () => {
    const wrapper = await mountDialog()
    await fillInputForm(wrapper, { intent: '登录系统并新建项目' })
    getAITask.mockResolvedValue({ data: { status: 'failed', error: 'Provider 调用失败：模型超时' } })
    vi.useFakeTimers()
    try {
      await findBtn(wrapper, '生成步骤').trigger('click')
      await flushPromises()
      await vi.advanceTimersByTimeAsync(2100)
      await flushPromises()
      const alert = wrapper.find('.el-alert--error')
      expect(alert.exists()).toBe(true)
      expect(alert.text()).toContain('Provider 调用失败：模型超时')
      await findBtn(wrapper, '重新编辑意图').trigger('click')
      await flushPromises()
    } finally {
      withRealTimers()
    }
    expect(wrapper.find('textarea').element.value).toBe('登录系统并新建项目')  // 原文保留
    expect(findBtn(wrapper, '生成步骤')).toBeTruthy()
  })
})

describe('AIStepsDialog 审阅态编辑', () => {
  beforeEach(() => vi.clearAllMocks())

  it('编辑 value/input_value 后确认，payload 携带编辑后 steps', async () => {
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper, {}, { name: 'AI 登录会话' })
    try {
      const rows = wrapper.findAll('.step-row')
      await rows[0].find('.step-value input').setValue('https://dev.example.com/login-v2')
      await rows[1].find('.step-input-value input').setValue('{{param.user}}')
      await findBtn(wrapper, '确认生成会话').trigger('click')
      await flushPromises()
    } finally {
      withRealTimers()
    }
    expect(confirmAISteps).toHaveBeenCalledWith(1, 77, {
      host: ENVS[0],
      name: 'AI 登录会话',
      steps: [
        { action: 'open', value: 'https://dev.example.com/login-v2', input_value: '', target_desc: '打开登录页' },
        { action: 'input', value: '#username', input_value: '{{param.user}}', target_desc: '用户名输入框' },
        { action: 'click', value: '#submit', input_value: '', target_desc: '登录按钮' },
      ],
    })
    expect(wrapper.emitted('confirmed')).toHaveLength(1)
    expect(wrapper.emitted('confirmed')[0][0]).toBe(555)
  })

  it('确认响应带 warnings：先弹警告提示（首条+计数）再弹成功', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning').mockImplementation(() => {})
    const okSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    confirmAISteps.mockResolvedValueOnce({
      data: { session_id: 555, session_name: 'AI 会话', step_count: 2, matched: 1,
              unmatched: 1, warnings: ['第 2 步动作 drag 不在白名单，已丢弃', '提示二'] },
    })
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper)
    try {
      await findBtn(wrapper, '确认生成会话').trigger('click')
      await flushPromises()
    } finally {
      withRealTimers()
    }
    expect(warnSpy).toHaveBeenCalledWith(
      expect.stringContaining('已转正，但有 2 条提示：第 2 步动作 drag 不在白名单，已丢弃'))
    expect(okSpy).toHaveBeenCalled()  // 成功提示照常
    expect(wrapper.emitted('confirmed')).toHaveLength(1)
    warnSpy.mockRestore()
    okSpy.mockRestore()
  })

  it('删除步骤：行数减一，确认 payload 同步', async () => {
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper)
    try {
      await rowOpBtn(wrapper.findAll('.step-row')[0], '删除').trigger('click')
      await flushPromises()
      expect(wrapper.findAll('.step-row').length).toBe(2)
      expect(wrapper.findAll('.step-row')[0].find('.step-target').text()).toBe('用户名输入框')
      await findBtn(wrapper, '确认生成会话').trigger('click')
      await flushPromises()
    } finally {
      withRealTimers()
    }
    const payload = confirmAISteps.mock.calls[0][2]
    expect(payload.steps.length).toBe(2)
    expect(payload.steps[0].target_desc).toBe('用户名输入框')
    expect(payload.name).toBeUndefined()  // 未填名称时不传 name（后端默认取意图前 20 字）
  })

  it('上移/下移调序：首行上移与末行下移禁用', async () => {
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper)
    try {
      const rows = wrapper.findAll('.step-row')
      // 首末禁用
      expect(rowOpBtn(rows[0], '上移').attributes('disabled')).toBeDefined()
      expect(rowOpBtn(rows[2], '下移').attributes('disabled')).toBeDefined()
      expect(rowOpBtn(rows[0], '下移').attributes('disabled')).toBeUndefined()
      // 首行下移 → 顺序变为 输入/open/click
      await rowOpBtn(rows[0], '下移').trigger('click')
      await flushPromises()
      const after = wrapper.findAll('.step-row')
      expect(after[0].find('.step-target').text()).toBe('用户名输入框')
      expect(after[1].find('.step-target').text()).toBe('打开登录页')
      expect(after[0].find('.step-seq').text()).toBe('1')  // seq 号随位置重排
      // 再上移回去
      await rowOpBtn(after[1], '上移').trigger('click')
      await flushPromises()
      expect(wrapper.findAll('.step-row')[0].find('.step-target').text()).toBe('打开登录页')
    } finally {
      withRealTimers()
    }
  })

  it('放弃：二次确认后关闭对话框（emit update:visible false）', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper)
    try {
      await findBtn(wrapper, '放弃').trigger('click')
      await flushPromises()
    } finally {
      withRealTimers()
    }
    expect(confirmSpy).toHaveBeenCalled()
    expect(wrapper.emitted('update:visible')[0][0]).toBe(false)
    confirmSpy.mockRestore()
  })

  it('放弃取消：停留在审阅态', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = await mountDialog()
    await toReviewPhase(wrapper)
    try {
      await findBtn(wrapper, '放弃').trigger('click')
      await flushPromises()
      expect(wrapper.emitted('update:visible')).toBeUndefined()
      expect(wrapper.findAll('.step-row').length).toBe(3)
    } finally {
      withRealTimers()
    }
  })
})

describe('AIStepsDialog 轮询生命周期', () => {
  beforeEach(() => vi.clearAllMocks())

  it('关闭对话框（visible→false）停止轮询', async () => {
    const wrapper = await mountDialog()
    await fillInputForm(wrapper)
    vi.useFakeTimers()
    try {
      await findBtn(wrapper, '生成步骤').trigger('click')
      await flushPromises()
      await wrapper.setProps({ visible: false })
      await flushPromises()
      const calls = getAITask.mock.calls.length
      await vi.advanceTimersByTimeAsync(4200)
      await flushPromises()
      expect(getAITask.mock.calls.length).toBe(calls)  // 关闭后不再轮询
    } finally {
      withRealTimers()
    }
  })

  it('轮询超 5 分钟上限：转失败态显示服务不可用提示（不再无限转）', async () => {
    const wrapper = await mountDialog()
    await fillInputForm(wrapper)
    getAITask.mockResolvedValue({ data: { status: 'running' } })  // 永远 running
    vi.useFakeTimers()
    try {
      await findBtn(wrapper, '生成步骤').trigger('click')
      await flushPromises()
      await vi.advanceTimersByTimeAsync(302 * 1000)  // 151 趟 × 2s 越过上限
      await flushPromises()
      expect(wrapper.text()).toContain('生成超时（超过 5 分钟未返回')
      expect(findBtn(wrapper, '重新编辑意图')).toBeTruthy()
      const calls = getAITask.mock.calls.length
      await vi.advanceTimersByTimeAsync(5000)
      expect(getAITask.mock.calls.length).toBe(calls)  // 上限后已停轮询
    } finally {
      withRealTimers()
    }
  })
})
