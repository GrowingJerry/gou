import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import AgentListView from '../AgentListView.vue'
import { createBindCode, listAgents, revokeAgent } from '@/api/agent'
import { downloadAgentPackage, listAgentPackages } from '@/api/uiAuto'

// US-AGENT-03：WS 状态源按替身注入（两个订阅者：导航栏状态点 + 列表页）
const wsMock = vi.hoisted(() => {
  const clients = []
  const createWsClient = vi.fn((options) => {
    const client = { options, connect: vi.fn(), close: vi.fn(), send: vi.fn() }
    clients.push(client)
    return client
  })
  return { clients, createWsClient }
})

vi.mock('@/utils/wsClient', () => ({
  createWsClient: wsMock.createWsClient,
  WS_FAIL_THRESHOLD: 3,
  WS_CLOSE_FORBIDDEN: 4403,
}))

vi.mock('@/api/agent', () => ({
  listAgents: vi.fn(),
  getAgent: vi.fn(),
  createBindCode: vi.fn(),
  revokeAgent: vi.fn(),
}))

vi.mock('@/api/uiAuto', () => ({
  listAgentPackages: vi.fn(),
  downloadAgentPackage: vi.fn(),
}))

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/agents', component: AgentListView },
    { path: '/portal', component: { template: '<div>portal</div>' } },
  ],
})

const AGENTS = [
  {
    id: 1,
    name: '本机 Agent',
    status: 'online',
    host_info: { device_name: 'DESKTOP-A', version: '1.0.0', os: 'Windows' },
    last_heartbeat_at: new Date(Date.now() - 3 * 60 * 1000).toISOString(),
    token_expires_at: '2027-01-15T10:00:00Z',
    user_name: 'alice',
  },
  {
    id: 2,
    name: '备用机',
    status: 'offline',
    host_info: {},
    last_heartbeat_at: null,
    token_expires_at: null,
    user_name: 'bob',
  },
]

const LIST_RESPONSE = { data: { results: AGENTS, count: 2 } }

const BIND_RESPONSE = {
  data: {
    bind_code: 'raw-code-123',
    command: 'start_agent.cmd --mode=agent --server=http://platform --bind=raw-code-123',
    name_hint: '',
    expires_in: 1800,
    expires_at: new Date(Date.now() + 1800 * 1000).toISOString(),
  },
}

const PACKAGE_RESPONSE = {
  data: {
    platforms: [
      {
        platform: 'windows-x64', label: 'Windows x64（预研版）', available: true,
        release_status: 'preview', description: '已在 Windows 11 验证，Windows 10 待验收。',
        agent_version: '1.0.0-preview.1', size: 1048576, filename: 'agent-windows-x64.zip',
      },
      {
        platform: 'kylin-v10-arm64', label: '麒麟 V10 ARM64（预研版）', available: true,
        release_status: 'preview', description: '已在麒麟 ARM64 真实桌面及断网环境验证。',
        filename: 'agent-kylin-v10-arm64.tar.gz', size: 2097152,
      },
    ],
  },
}

const mountView = async () => {
  testRouter.push('/ui-auto/projects/1/agents')
  await testRouter.isReady()
  const wrapper = mount(AgentListView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

const findButton = (wrapper, text) => wrapper.findAll('button').find((b) => b.text().includes(text))

const findRow = (wrapper, name) =>
  wrapper.findAll('.el-table__row').find((r) => r.text().includes(name))

const openDownloadDialog = async (wrapper) => {
  await findButton(wrapper, 'Agent 下载').trigger('click')
  await flushPromises()
  return wrapper.findAll('.el-overlay-dialog')
    .find((o) => o.attributes('aria-label') === 'Agent 下载')
}

const openBindDialog = async (wrapper) => {
  await findButton(wrapper, '添加 Agent').trigger('click')
  await flushPromises()
  return wrapper.findAll('.el-overlay-dialog')
    .find((o) => o.attributes('aria-label') === '添加 Agent')
}

// 列表页自己的 WS 客户端在子组件（导航栏状态点）之后创建，取最后一个
const pageWsClient = () => wsMock.clients[wsMock.clients.length - 1]

describe('AgentListView（US-AGENT-03 管理 UI）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.restoreAllMocks()
    vi.clearAllMocks()
    wsMock.clients.length = 0
    listAgents.mockResolvedValue(LIST_RESPONSE)
    createBindCode.mockResolvedValue(BIND_RESPONSE)
    revokeAgent.mockResolvedValue({ data: { agent_id: 1, status: 'offline' } })
    listAgentPackages.mockResolvedValue(PACKAGE_RESPONSE)
    downloadAgentPackage.mockResolvedValue(new Blob(['agent-package']))
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
    })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('列表渲染名称/状态/设备/版本/最近心跳/到期/绑定人', async () => {
    const wrapper = await mountView()
    expect(listAgents).toHaveBeenCalledWith(
      1,
      { page: 1, page_size: 10 },
      { silent: false },
    )
    const rows = wrapper.findAll('.el-table__row')
    expect(rows.length).toBe(2)
    const online = findRow(wrapper, '本机 Agent')
    expect(online.text()).toContain('在线')
    expect(online.text()).toContain('DESKTOP-A')
    expect(online.text()).toContain('1.0.0')
    expect(online.text()).toContain('3 分钟前')
    expect(online.text()).toContain('2027-01-15')
    expect(online.text()).toContain('alice')
    // 从未连接 / 无令牌记录：占位不报错
    const offline = findRow(wrapper, '备用机')
    expect(offline.text()).toContain('离线')
    expect(offline.text()).toContain('从未')
    wrapper.unmount()
  })

  it('静默刷新先完成时初始加载态仍会解除', async () => {
    let resolveInitial
    listAgents.mockImplementationOnce(() => new Promise((resolve) => { resolveInitial = resolve }))
    const wrapper = await mountView()
    expect(wrapper.vm.loading).toBe(true)

    pageWsClient().options.onOpen()
    await flushPromises()
    resolveInitial(LIST_RESPONSE)
    await flushPromises()

    expect(wrapper.vm.loading).toBe(false)
    expect(wrapper.findAll('.el-table__row')).toHaveLength(2)
    wrapper.unmount()
  })

  it('空态引导添加 Agent（无记录时不报错）', async () => {
    listAgents.mockResolvedValue({ data: { results: [], count: 0 } })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('该项目还没有绑定 Agent')
    expect(wrapper.findAll('button').filter((b) => b.text().includes('添加 Agent')).length).toBe(2)
    wrapper.unmount()
  })

  it('页面工具栏自带说明与「添加 Agent」入口（去壳后不再渲染侧栏菜单）', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.toolbar-hint').text()).toContain('绑定后该设备即可用于录制与回放')
    expect(findButton(wrapper, '添加 Agent')).toBeTruthy()
    expect(wrapper.find('.el-menu-item').exists()).toBe(false)
    wrapper.unmount()
  })

  it('Agent 下载弹窗仅开放 Windows 与麒麟 ARM64 预研版', async () => {
    const wrapper = await mountView()
    const overlay = await openDownloadDialog(wrapper)
    expect(listAgentPackages).toHaveBeenCalledWith(1)
    expect(overlay.text()).toContain('Windows x64（预研版）')
    expect(overlay.text()).toContain('Windows 10 待验收')
    await overlay.find('.el-select').trigger('click')
    await flushPromises()
    const kylin = [...document.body.querySelectorAll('.el-select-dropdown__item')]
      .find(item => item.textContent.includes('麒麟 V10 ARM64'))
    expect(kylin.textContent).not.toContain('待发布')
    expect(kylin.classList.contains('is-disabled')).toBe(false)
    const x86 = [...document.body.querySelectorAll('.el-select-dropdown__item')]
      .find(item => item.textContent.includes('麒麟 V10 x86_64'))
    expect(x86).toBeUndefined()
    wrapper.unmount()
  })

  it('Agent 下载成功保存对应平台 ZIP', async () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:agent') })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() })
    const successSpy = vi.spyOn(ElMessage, 'success')
    const wrapper = await mountView()
    const overlay = await openDownloadDialog(wrapper)
    await findButton(overlay, '下载 Agent').trigger('click')
    await flushPromises()
    expect(downloadAgentPackage).toHaveBeenCalledWith(1, 'windows-x64')
    expect(clickSpy).toHaveBeenCalledOnce()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:agent')
    expect(successSpy).toHaveBeenCalledWith('Agent 下载成功')
    wrapper.unmount()
  })

  it('麒麟 Agent 下载使用后端返回的 tar.gz 文件名', async () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
      expect(this.download).toBe('agent-kylin-v10-arm64.tar.gz')
    })
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:kylin') })
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() })
    const wrapper = await mountView()
    const overlay = await openDownloadDialog(wrapper)
    await overlay.find('.el-select').trigger('click')
    await flushPromises()
    const kylin = [...document.body.querySelectorAll('.el-select-dropdown__item')]
      .find(item => item.textContent.includes('麒麟 V10 ARM64'))
    await kylin.click()
    await findButton(overlay, '下载 Agent').trigger('click')
    await flushPromises()
    expect(downloadAgentPackage).toHaveBeenCalledWith(1, 'kylin-v10-arm64')
    expect(clickSpy).toHaveBeenCalledOnce()
    wrapper.unmount()
  })

  it('Agent 下载失败保留可读错误，不伪造成功', async () => {
    downloadAgentPackage.mockRejectedValue(new Error('下载中断'))
    const wrapper = await mountView()
    const overlay = await openDownloadDialog(wrapper)
    await findButton(overlay, '下载 Agent').trigger('click')
    await flushPromises()
    expect(overlay.text()).toContain('下载中断')
    wrapper.unmount()
  })

  it('引导带 ?download=1 时只打开下载弹窗，不生成绑定码', async () => {
    await testRouter.push('/ui-auto/projects/1/agents?download=1')
    await testRouter.isReady()
    const wrapper = mount(AgentListView, { global: { plugins: [testRouter, ElementPlus] } })
    await flushPromises()
    expect(wrapper.findAll('.el-overlay-dialog')
      .some((o) => o.attributes('aria-label') === 'Agent 下载')).toBe(true)
    expect(createBindCode).not.toHaveBeenCalled()
    expect(testRouter.currentRoute.value.query.download).toBeUndefined()
    wrapper.unmount()
  })

  it('添加弹窗打开即生成绑定码，展示完整命令与 30 分钟倒计时', async () => {
    const wrapper = await mountView()
    const overlay = await openBindDialog(wrapper)
    expect(createBindCode).toHaveBeenCalledWith(1, undefined, 'windows-x64')
    expect(overlay.text()).toContain('start_agent.cmd')
    expect(overlay.text()).toContain('--bind=raw-code-123')
    expect(overlay.text()).toMatch(/剩余 (30:00|29:5\d)/)
    expect(findButton(overlay, '复制命令')).toBeTruthy()
    expect(findButton(overlay, '重新生成')).toBeTruthy()
    wrapper.unmount()
  })

  it('切换麒麟平台显示 shell 启动器，旧 Windows 响应不覆盖新命令', async () => {
    let resolveWindows
    createBindCode.mockImplementationOnce(() => new Promise((resolve) => { resolveWindows = resolve }))
    const wrapper = await mountView()
    const overlay = await openBindDialog(wrapper)
    createBindCode.mockImplementationOnce(() => Promise.resolve({
      data: { ...BIND_RESPONSE.data, platform: 'kylin-v10-arm64', command: 'sh start_agent.sh --mode=agent' },
    }))
    await overlay.find('.el-select').trigger('click')
    await flushPromises()
    const kylin = [...document.body.querySelectorAll('.el-select-dropdown__item')]
      .find(item => item.textContent.includes('麒麟 V10 ARM64'))
    await kylin.click()
    await flushPromises()
    resolveWindows({ data: BIND_RESPONSE.data })
    await flushPromises()
    expect(createBindCode).toHaveBeenLastCalledWith(1, undefined, 'kylin-v10-arm64')
    expect(overlay.text()).toContain('sh start_agent.sh')
    expect(overlay.text()).not.toContain('start_agent.cmd')
    wrapper.unmount()
  })

  it('引导入口带 ?add=1：自动开弹窗并清掉参数，刷新不重复生成绑定码', async () => {
    await testRouter.push('/ui-auto/projects/1/agents?add=1')
    await testRouter.isReady()
    const wrapper = mount(AgentListView, {
      global: { plugins: [testRouter, ElementPlus] },
    })
    await flushPromises()

    expect(createBindCode).toHaveBeenCalledTimes(1)
    expect(testRouter.currentRoute.value.query.add).toBeUndefined()
    expect(wrapper.findAll('.el-overlay-dialog')
      .some((o) => o.attributes('aria-label') === '添加 Agent')).toBe(true)
    wrapper.unmount()
  })

  it('复制命令写入剪贴板并提示成功', async () => {
    const successSpy = vi.spyOn(ElMessage, 'success')
    const wrapper = await mountView()
    const overlay = await openBindDialog(wrapper)
    await findButton(overlay, '复制命令').trigger('click')
    await flushPromises()
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith(BIND_RESPONSE.data.command)
    expect(successSpy).toHaveBeenCalledWith('启动命令已复制')
    wrapper.unmount()
  })

  it('倒计时归零显示已过期，重新生成按名称提示重新取码', async () => {
    createBindCode.mockResolvedValueOnce({
      data: {
        ...BIND_RESPONSE.data,
        expires_in: 1,
        expires_at: new Date(Date.now() + 1200).toISOString(),
      },
    })
    const wrapper = await mountView()
    const overlay = await openBindDialog(wrapper)
    await new Promise((resolve) => setTimeout(resolve, 1300))
    await flushPromises()
    expect(overlay.text()).toContain('已过期')
    expect(findButton(overlay, '复制命令')).toBeFalsy()
    await overlay.find('input[placeholder="可选，如：录制机-A（会拼进启动命令）"]').setValue('录制机-A')
    await flushPromises()
    await findButton(overlay, '重新生成').trigger('click')
    await flushPromises()
    expect(createBindCode).toHaveBeenLastCalledWith(1, '录制机-A', 'windows-x64')
    expect(overlay.text()).toMatch(/剩余 (30:00|29:5\d)/)
    wrapper.unmount()
  })

  it('吊销需确认（文案明示后果），确认后行状态变离线', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    const row = findRow(wrapper, '本机 Agent')
    await row.findAll('button').find((b) => b.text() === '吊销').trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(
      expect.stringContaining('重新绑定'),
      '吊销 Agent',
      expect.objectContaining({ confirmButtonText: '确认吊销' }),
    )
    expect(revokeAgent).toHaveBeenCalledWith(1)
    expect(findRow(wrapper, '本机 Agent').text()).toContain('离线')
    wrapper.unmount()
  })

  it('取消吊销确认不调接口', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = await mountView()
    const row = findRow(wrapper, '本机 Agent')
    await row.findAll('button').find((b) => b.text() === '吊销').trigger('click')
    await flushPromises()
    expect(revokeAgent).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('WS agent_status 事件即时更新状态列', async () => {
    const wrapper = await mountView()
    const client = pageWsClient()
    expect(client.options.path).toBe('/ws/agents/?project=1&project_id=1')
    client.options.onMessage({ type: 'agent_status', payload: { agent_id: 1, status: 'busy' } })
    await flushPromises()
    expect(findRow(wrapper, '本机 Agent').text()).toContain('忙碌')
    wrapper.unmount()
  })

  it('WS 连续失败 3 次降级 10s 轮询拉取列表', async () => {
    const wrapper = await mountView()
    const client = pageWsClient()
    const baseCalls = listAgents.mock.calls.length
    client.options.onClose({ failCount: 1 })
    await flushPromises()
    expect(listAgents).toHaveBeenCalledTimes(baseCalls)
    client.options.onClose({ failCount: 3 })
    await flushPromises()
    expect(listAgents).toHaveBeenCalledTimes(baseCalls + 1)
    wrapper.unmount()
  })

  // US-NAV-01 P2c：4403 鉴权拒绝优先于降级阈值，不复用 HTTP 轮询兜底
  it('4403：已累计 3 次失败后收到鉴权拒绝，不启动降级轮询', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const client = pageWsClient()
    const baseCalls = listAgents.mock.calls.length

    client.options.onClose({ code: 4403, failCount: 3, willRetry: false })
    await flushPromises()
    expect(listAgents).toHaveBeenCalledTimes(baseCalls)

    vi.advanceTimersByTime(30000)
    await flushPromises()
    expect(listAgents).toHaveBeenCalledTimes(baseCalls)
    expect(wrapper.text()).toContain('实时状态订阅被拒绝')
    wrapper.unmount()
  })

  it('4403：已在降级轮询中收到鉴权拒绝，轮询立即停止', async () => {
    vi.useFakeTimers()
    const wrapper = await mountView()
    const client = pageWsClient()
    const baseCalls = listAgents.mock.calls.length

    client.options.onClose({ code: 1006, failCount: 3 })
    await flushPromises()
    expect(listAgents).toHaveBeenCalledTimes(baseCalls + 1)   // 降级立即拉一次
    vi.advanceTimersByTime(10000)
    await flushPromises()
    expect(listAgents).toHaveBeenCalledTimes(baseCalls + 2)   // 之后按 10s 定时刷新

    client.options.onClose({ code: 4403, failCount: 3, willRetry: false })
    await flushPromises()
    const deniedCalls = listAgents.mock.calls.length
    vi.advanceTimersByTime(30000)
    await flushPromises()
    expect(listAgents).toHaveBeenCalledTimes(deniedCalls)
    expect(wrapper.text()).toContain('实时状态订阅被拒绝')
    wrapper.unmount()
  })

  // US-NAV-01 E8：卸载即关 WS + 停降级轮询，回包/回调不得越界拉起请求
  it('卸载后关闭 WS，且迟到的 onClose 不再拉起降级轮询', async () => {
    const wrapper = await mountView()
    const client = pageWsClient()
    const baseCalls = listAgents.mock.calls.length

    wrapper.unmount()
    expect(client.close).toHaveBeenCalled()

    client.options.onClose({ failCount: 3 })
    client.options.onMessage({ type: 'agent_status', payload: { agent_id: 1, status: 'busy' } })
    await flushPromises()
    expect(listAgents).toHaveBeenCalledTimes(baseCalls)
  })

  it('api/agent 封装：共享 request 并覆盖 baseURL 指向 /api/agent/', async () => {
    // 组件测试 mock 了 @/api/agent；这里取真实模块验证请求路径/参数口径
    const request = (await import('@/api/request')).default
    const getSpy = vi.spyOn(request, 'get').mockResolvedValue({ data: {} })
    const postSpy = vi.spyOn(request, 'post').mockResolvedValue({ data: {} })
    const api = await vi.importActual('@/api/agent')

    await api.listAgents(3, { page_size: 100 }, { silent: true })
    expect(getSpy).toHaveBeenCalledWith('/api/agent/', {
      baseURL: '', silent: true, params: { project_id: 3, page_size: 100 },
    })

    await api.getAgent(9)
    expect(getSpy).toHaveBeenLastCalledWith('/api/agent/9/', { baseURL: '' })

    await api.createBindCode(3, '录制机-A')
    expect(postSpy).toHaveBeenCalledWith(
      '/api/agent/bind-code/',
      { project_id: 3, platform: 'windows-x64', name_hint: '录制机-A' },
      { baseURL: '' },
    )

    await api.createBindCode(3, undefined, 'kylin-v10-arm64')
    expect(postSpy).toHaveBeenLastCalledWith(
      '/api/agent/bind-code/', { project_id: 3, platform: 'kylin-v10-arm64' }, { baseURL: '' },
    )

    await api.revokeAgent(9)
    expect(postSpy).toHaveBeenLastCalledWith('/api/agent/9/revoke/', null, { baseURL: '' })
  })
})
