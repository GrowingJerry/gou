import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import AgentStatusIndicator from '@/components/AgentStatusIndicator.vue'

// US-AGENT-03 PBI-05：状态点的外部边界（WS 封装 / 降级轮询接口）全部替身化，不触网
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

const requestMock = vi.hoisted(() => ({
  get: vi.fn(() => Promise.resolve({ data: { results: [] } })),
}))

vi.mock('@/api/request', () => ({ default: requestMock, setCsrfToken: vi.fn() }))

const mountIndicator = () => mount(AgentStatusIndicator, {
  props: { projectId: 7 },
  global: { plugins: [ElementPlus] },
})

describe('AgentStatusIndicator（US-NAV-01 P2c：4403 停轮询）', () => {
  beforeEach(() => {
    wsMock.clients.length = 0
    wsMock.createWsClient.mockClear()
    requestMock.get.mockReset()
    requestMock.get.mockResolvedValue({ data: { results: [] } })
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('已累计 3 次失败后收到 4403：不启动 HTTP 轮询，状态点转错误态', async () => {
    vi.useFakeTimers()
    const wrapper = mountIndicator()
    await flushPromises()
    const { onClose } = wsMock.createWsClient.mock.calls[0][0]
    const baseCalls = requestMock.get.mock.calls.length

    onClose({ code: 4403, failCount: 3, willRetry: false })
    await flushPromises()
    expect(requestMock.get).toHaveBeenCalledTimes(baseCalls)

    vi.advanceTimersByTime(30000)
    await flushPromises()
    expect(requestMock.get).toHaveBeenCalledTimes(baseCalls)
    expect(wrapper.find('.agent-status').classes()).toContain('is-error')
    wrapper.unmount()
  })

  it('降级轮询中收到 4403：轮询被清除，30s 内不再发请求', async () => {
    vi.useFakeTimers()
    const wrapper = mountIndicator()
    await flushPromises()
    const { onClose } = wsMock.createWsClient.mock.calls[0][0]
    const baseCalls = requestMock.get.mock.calls.length

    onClose({ code: 1006, failCount: 3 })
    await flushPromises()
    expect(requestMock.get).toHaveBeenCalledTimes(baseCalls + 1)   // 降级立即拉一次
    vi.advanceTimersByTime(10000)
    await flushPromises()
    expect(requestMock.get).toHaveBeenCalledTimes(baseCalls + 2)   // 之后按 10s 定时刷新

    onClose({ code: 4403, failCount: 3, willRetry: false })
    await flushPromises()
    const deniedCalls = requestMock.get.mock.calls.length
    vi.advanceTimersByTime(30000)
    await flushPromises()
    expect(requestMock.get).toHaveBeenCalledTimes(deniedCalls)
    expect(wrapper.find('.agent-status').classes()).toContain('is-error')
    wrapper.unmount()
  })
})
