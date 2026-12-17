import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessage } from 'element-plus'

import ElementScanDialog from '@/components/ui-auto/ElementScanDialog.vue'
import {
  cancelElementScan, confirmElementScan, getAuthProfiles, getElementScan,
  startElementScan, updateElementScan,
} from '@/api/uiAuto'

// US-ELEM-03：API 层整体替身，不触网
vi.mock('@/api/uiAuto', () => ({
  getAuthProfiles: vi.fn(),
  startElementScan: vi.fn(),
  getElementScan: vi.fn(),
  updateElementScan: vi.fn(),
  confirmElementScan: vi.fn(),
  cancelElementScan: vi.fn(),
}))

enableAutoUnmount(afterEach)
afterEach(() => vi.useRealTimers())

const SCAN_URL = 'https://dev.example.com/login'

// 暂存项契约：{key, name, method, value, elem_index, tag, role, naming_source}
const ITEMS = [
  {
    key: 0, name: '登录按钮', method: 'css selector', value: '#login', elem_index: 0,
    tag: 'button', role: 'button', naming_source: 'ai',
  },
  {
    key: 1, name: '用户名输入框', method: 'css selector', value: '#username', elem_index: 0,
    tag: 'input', role: 'textbox', naming_source: 'rule',
  },
  {
    key: 2, name: '提交按钮', method: 'css selector', value: '#submit', elem_index: 0,
    tag: 'button', role: 'button', naming_source: 'rule',
  },
]

const readySnapshot = (overrides = {}) => ({
  scan_id: 's1',
  status: 'ready',
  url: SCAN_URL,
  page_title: '登录页',
  naming_source: 'ai',
  truncated: false,
  total: ITEMS.length,
  items: structuredClone(ITEMS),
  ...overrides,
})

const mountDialog = async () => {
  const wrapper = mount(ElementScanDialog, {
    props: { modelValue: true, projectId: 1 },
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

const findBtn = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))
const tableRows = (wrapper) => wrapper.findAll('.scan-panel .el-table__row')
// 行内名称输入框（行内还有勾选框的隐藏 input，须按 el-input 内层类名取）
const nameInput = (row) => row.find('.el-input__inner')

const startScan = async (wrapper, url = SCAN_URL) => {
  await wrapper.findAll('.scan-form input')[0].setValue(url)
  await findBtn(wrapper, '开始扫描').trigger('click')
  await flushPromises()
}

// 走完 开始扫描 → 1s 轮询 → ready（调用方负责切到 fake timers）
const readyDialog = async () => {
  const wrapper = await mountDialog()
  await startScan(wrapper)
  await vi.advanceTimersByTimeAsync(1100)
  await flushPromises()
  return wrapper
}

describe('ElementScanDialog 扫描建库', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    getAuthProfiles.mockResolvedValue({ data: { results: [], total: 0 } })
    startElementScan.mockResolvedValue({ data: { scan_id: 's1', status: 'scanning' } })
    getElementScan.mockResolvedValue({ data: readySnapshot() })
    updateElementScan.mockResolvedValue({ data: {} })
    confirmElementScan.mockResolvedValue({
      data: { created: [], skipped: [], failed: [], idempotent: false },
    })
    cancelElementScan.mockResolvedValue({ data: { cancelled: true } })
  })

  it('阶段一：拉取项目登录态，地址与登录态随开始扫描提交', async () => {
    getAuthProfiles.mockResolvedValue({
      data: { results: [{ id: 7, name: 'admin', host: 'dev.example.com', is_default: true }] },
    })
    const wrapper = await mountDialog()

    expect(getAuthProfiles).toHaveBeenCalledWith(1, { page_size: 100 })
    const select = wrapper.findComponent({ name: 'ElSelect' })
    expect(select.exists()).toBe(true)
    expect(select.props('placeholder')).toBe('不使用登录态')
    // 下拉选项在 popper 内，直接驱动 v-model 比点击选项稳定
    select.vm.$emit('update:modelValue', 7)
    await flushPromises()

    vi.useFakeTimers()
    try {
      await startScan(wrapper)
      expect(startElementScan).toHaveBeenCalledWith(1, {
        url: SCAN_URL, auth_profile_id: 7,
      })
      expect(wrapper.find('.scan-running').text()).toContain('正在扫描页面元素')
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段一：未填地址时不发起扫描并提示', async () => {
    const warnSpy = vi.spyOn(ElMessage, 'warning').mockImplementation(() => {})
    const wrapper = await mountDialog()

    await findBtn(wrapper, '开始扫描').trigger('click')
    await flushPromises()

    expect(warnSpy).toHaveBeenCalledWith('请输入要扫描的页面地址')
    expect(startElementScan).not.toHaveBeenCalled()
    warnSpy.mockRestore()
  })

  it('阶段二：1s 轮询到 ready 渲染暂存表（默认全选、命名来源、页面标题）', async () => {
    const wrapper = await mountDialog()

    vi.useFakeTimers()
    try {
      await startScan(wrapper)
      expect(startElementScan).toHaveBeenCalledWith(1, { url: SCAN_URL })
      expect(getElementScan).not.toHaveBeenCalled()

      await vi.advanceTimersByTimeAsync(1100)
      await flushPromises()

      expect(getElementScan).toHaveBeenCalledWith(1, 's1', { silent: true })
      expect(wrapper.find('.scan-running').exists()).toBe(false)
      expect(wrapper.find('.scan-head').text()).toContain('登录页')

      const rows = tableRows(wrapper)
      expect(rows.length).toBe(3)
      expect(nameInput(rows[0]).element.value).toBe('登录按钮')
      expect(rows[0].text()).toContain('css selector=#login')
      expect(rows[0].text()).toContain('AI 命名')
      expect(rows[1].text()).toContain('规则命名')
      expect(wrapper.find('.scan-selected').text()).toContain('已选 3 / 共 3 项')
      expect(findBtn(wrapper, '确认入库（3）')).toBeTruthy()
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段二：truncated 时提示已达上限', async () => {
    getElementScan.mockResolvedValue({ data: readySnapshot({ truncated: true }) })
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      expect(wrapper.text()).toContain('结果已达扫描上限')
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段二：ready 空结果提示「未扫到可交互元素」且无确认按钮', async () => {
    getElementScan.mockResolvedValue({ data: readySnapshot({ items: [], total: 0 }) })
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      expect(wrapper.text()).toContain('未扫到可交互元素')
      expect(findBtn(wrapper, '确认入库')).toBeUndefined()
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段二：勾选/改名/删除后确认，先回写暂存再入库并展示摘要', async () => {
    confirmElementScan.mockResolvedValue({
      data: {
        created: [{ id: 11, name: '登录按钮（首页）' }],
        skipped: [{ key: 2, name: '提交按钮', existing_id: 9, existing_name: '提交按钮（既有）' }],
        failed: [{ key: 3, name: '邮箱输入框', error: '同名冲突' }],
        idempotent: false,
      },
    })
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      let rows = tableRows(wrapper)

      // 取消勾选第二行
      rows[1].findAllComponents({ name: 'ElCheckbox' })[0].vm.$emit('update:modelValue', false)
      await flushPromises()
      // 行内改名第一行
      await nameInput(rows[0]).setValue('登录按钮（首页）')
      // 删除第三行
      await rows[2].findAll('button').find((b) => b.text() === '删除').trigger('click')
      await flushPromises()

      rows = tableRows(wrapper)
      expect(rows.length).toBe(2)
      expect(wrapper.find('.scan-selected').text()).toContain('已选 1 / 共 2 项')

      await findBtn(wrapper, '确认入库（1）').trigger('click')
      await flushPromises()

      expect(updateElementScan).toHaveBeenCalledTimes(1)
      const [projectIdArg, scanIdArg, payload] = updateElementScan.mock.calls[0]
      expect(projectIdArg).toBe(1)
      expect(scanIdArg).toBe('s1')
      expect(payload.items).toEqual([
        { key: 0, selected: true, name: '登录按钮（首页）', deleted: false },
        { key: 1, selected: false, name: '用户名输入框', deleted: false },
        { key: 2, selected: false, name: '提交按钮', deleted: true },
      ])
      expect(confirmElementScan).toHaveBeenCalledWith(1, 's1')

      const summary = wrapper.find('.result-summary').text().replace(/\s+/g, '')
      expect(summary).toContain('新建元素1')
      expect(summary).toContain('已存在跳过1')
      expect(summary).toContain('写入失败1')
      // 已存在项列出指向的元素库元素名
      expect(wrapper.find('.result-section').text()).toContain('已存在元素「提交按钮（既有）」')
      expect(wrapper.text()).toContain('同名冲突')
      expect(wrapper.emitted('confirmed')[0][0].created).toHaveLength(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段二：全选/取消全选作用到暂存勾选', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      const allCheckbox = wrapper.find('.scan-toolbar').findComponent({ name: 'ElCheckbox' })
      allCheckbox.vm.$emit('update:modelValue', false)
      await flushPromises()
      expect(wrapper.find('.scan-selected').text()).toContain('已选 0 / 共 3 项')

      allCheckbox.vm.$emit('update:modelValue', true)
      await flushPromises()
      expect(wrapper.find('.scan-selected').text()).toContain('已选 3 / 共 3 项')
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段二：暂存表前端分页 20 条/页', async () => {
    const manyItems = Array.from({ length: 25 }, (_, i) => ({
      key: i, name: `元素 ${i}`, method: 'css selector', value: `#e${i}`, elem_index: 0, tag: 'button',
    }))
    getElementScan.mockResolvedValue({ data: readySnapshot({ items: manyItems, total: 25 }) })
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      expect(tableRows(wrapper).length).toBe(20)

      wrapper.findComponent({ name: 'ElPagination' }).vm.$emit('update:current-page', 2)
      await flushPromises()
      expect(tableRows(wrapper).length).toBe(5)
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段二：扫描失败展示原因，重试按当前地址重新发起扫描', async () => {
    startElementScan
      .mockResolvedValueOnce({ data: { scan_id: 's1', status: 'scanning' } })
      .mockResolvedValueOnce({ data: { scan_id: 's2', status: 'scanning' } })
    getElementScan.mockResolvedValue({
      data: { scan_id: 's1', status: 'failed', error: '页面无法访问' },
    })
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      expect(wrapper.text()).toContain('扫描失败')
      expect(wrapper.text()).toContain('页面无法访问')

      await findBtn(wrapper, '重试').trigger('click')
      await flushPromises()

      expect(startElementScan).toHaveBeenCalledTimes(2)
      expect(wrapper.find('.scan-running').exists()).toBe(true)
      expect(wrapper.text()).not.toContain('页面无法访问')
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段二：轮询连续 3 次失败后停止查询并提示', async () => {
    getElementScan.mockRejectedValue(new Error('网络异常'))
    const wrapper = await mountDialog()

    vi.useFakeTimers()
    try {
      await startScan(wrapper)
      for (let i = 0; i < 3; i += 1) {
        await vi.advanceTimersByTimeAsync(1100)
        await flushPromises()
      }
      expect(getElementScan).toHaveBeenCalledTimes(3)
      expect(wrapper.text()).toContain('扫描状态查询失败')
      expect(findBtn(wrapper, '重试')).toBeTruthy()

      await vi.advanceTimersByTimeAsync(3000)
      await flushPromises()
      expect(getElementScan).toHaveBeenCalledTimes(3)

      // 轮询中断的重试只继续查询同一扫描，不新建扫描（避免撞项目级扫描锁）
      await findBtn(wrapper, '重试').trigger('click')
      await flushPromises()
      expect(getElementScan).toHaveBeenCalledTimes(4)
      expect(startElementScan).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段三：重复确认按 idempotent 结果展示，不重复入库', async () => {
    confirmElementScan.mockResolvedValue({
      data: {
        created: [],
        skipped: [{ key: 0, name: '登录按钮', existing_name: '登录按钮' }],
        failed: [],
        idempotent: true,
      },
    })
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      await findBtn(wrapper, '确认入库（3）').trigger('click')
      await flushPromises()

      expect(wrapper.text()).toContain('该扫描已确认过，以下为首次确认结果')
      expect(wrapper.find('.result-summary').text().replace(/\s+/g, '')).toContain('已存在跳过1')
    } finally {
      vi.useRealTimers()
    }
  })

  it('阶段三：已存在项可「在元素库查看」并关闭弹窗', async () => {
    confirmElementScan.mockResolvedValue({
      data: {
        created: [],
        skipped: [{ key: 0, name: '登录按钮', existing_id: 9, existing_name: '登录按钮' }],
        failed: [],
        idempotent: false,
      },
    })
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      await findBtn(wrapper, '确认入库（3）').trigger('click')
      await flushPromises()

      const locate = wrapper.findAll('button').find((b) => b.text() === '在元素库查看')
      expect(locate).toBeTruthy()
      await locate.trigger('click')
      await flushPromises()

      expect(wrapper.emitted('locate')[0][0]).toEqual({ id: 9, name: '登录按钮' })
      expect(wrapper.emitted('update:modelValue').at(-1)).toEqual([false])
      expect(cancelElementScan).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('扫描中取消：调 cancel 丢弃暂存并关闭弹窗', async () => {
    const wrapper = await mountDialog()

    vi.useFakeTimers()
    try {
      await startScan(wrapper)
      await findBtn(wrapper, '取消扫描').trigger('click')
      await flushPromises()

      expect(cancelElementScan).toHaveBeenCalledWith(1, 's1')
      expect(wrapper.emitted('update:modelValue')[0]).toEqual([false])
    } finally {
      vi.useRealTimers()
    }
  })

  it('ready 后关闭同样丢弃暂存，不触发确认', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      await findBtn(wrapper, '关闭').trigger('click')
      await flushPromises()

      expect(cancelElementScan).toHaveBeenCalledWith(1, 's1')
      expect(confirmElementScan).not.toHaveBeenCalled()
      expect(wrapper.emitted('update:modelValue')[0]).toEqual([false])
    } finally {
      vi.useRealTimers()
    }
  })

  it('入库后完成关闭不再调用 cancel（结果已落库）', async () => {
    confirmElementScan.mockResolvedValue({
      data: { created: [{ id: 11 }], skipped: [], failed: [], idempotent: false },
    })
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      await findBtn(wrapper, '确认入库（3）').trigger('click')
      await flushPromises()

      await findBtn(wrapper, '完成').trigger('click')
      await flushPromises()
      expect(cancelElementScan).not.toHaveBeenCalled()
      expect(wrapper.emitted('update:modelValue')[0]).toEqual([false])
    } finally {
      vi.useRealTimers()
    }
  })

  it('扫描未终态卸载：补发一次 cancelElementScan 收口扫描', async () => {
    const wrapper = await mountDialog()
    vi.useFakeTimers()
    try {
      await startScan(wrapper)
      expect(cancelElementScan).not.toHaveBeenCalled()
      wrapper.unmount()
      expect(cancelElementScan).toHaveBeenCalledTimes(1)
      expect(cancelElementScan).toHaveBeenCalledWith(1, 's1')
    } finally {
      vi.useRealTimers()
    }
  })

  it('已终态（ready）卸载不再发 cancel', async () => {
    vi.useFakeTimers()
    try {
      const wrapper = await readyDialog()
      wrapper.unmount()
      expect(cancelElementScan).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
    }
  })

  it('正常关闭已取消后卸载：同一扫描不再发第二次 cancel', async () => {
    const wrapper = await mountDialog()
    vi.useFakeTimers()
    try {
      await startScan(wrapper)
      await findBtn(wrapper, '取消扫描').trigger('click')
      await flushPromises()
      expect(cancelElementScan).toHaveBeenCalledTimes(1)
      wrapper.unmount()
      expect(cancelElementScan).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })
})
