import { afterEach, describe, expect, it, vi } from 'vitest'

import { buildWsUrl, createWsClient, WS_BACKOFF_BASE, WS_BACKOFF_MAX, WS_CLOSE_FORBIDDEN } from '../wsClient'

// 测试替身：不触网，手工驱动 open/message/close 事件
class FakeSocket {
  static instances = []

  constructor(url) {
    this.url = url
    this.readyState = 0
    this.sent = []
    this.closed = false
    this.onopen = null
    this.onmessage = null
    this.onerror = null
    this.onclose = null
    FakeSocket.instances.push(this)
  }

  open() {
    this.readyState = 1
    this.onopen?.({ type: 'open' })
  }

  emit(data) {
    this.onmessage?.({ data: typeof data === 'string' ? data : JSON.stringify(data) })
  }

  fail(code = 1006) {
    this.readyState = 3
    this.onclose?.({ code, reason: '' })
  }

  send(payload) {
    this.sent.push(payload)
  }

  close() {
    this.readyState = 3
    this.closed = true
  }
}

const lastSocket = () => FakeSocket.instances[FakeSocket.instances.length - 1]

const create = (options = {}) => createWsClient({
  url: 'ws://test.local/ws/',
  WebSocketImpl: FakeSocket,
  ...options,
})

afterEach(() => {
  vi.useRealTimers()
  FakeSocket.instances = []
})

describe('wsClient 连接与消息分发', () => {
  it('onopen 回调生效，onmessage 解析 JSON、非 JSON 原文返回', () => {
    const onOpen = vi.fn()
    const onMessage = vi.fn()
    const client = create({ onOpen, onMessage })

    client.connect()
    expect(FakeSocket.instances).toHaveLength(1)
    expect(lastSocket().url).toBe('ws://test.local/ws/')
    expect(client.readyState).toBe(0)

    lastSocket().open()
    expect(onOpen).toHaveBeenCalledTimes(1)
    expect(client.isOpen).toBe(true)

    lastSocket().emit({ type: 'session_step', payload: { seq: 1 } })
    expect(onMessage).toHaveBeenCalledWith({ type: 'session_step', payload: { seq: 1 } }, expect.anything())

    lastSocket().emit('not-json')
    expect(onMessage).toHaveBeenLastCalledWith('not-json', expect.anything())
  })

  it('仅连接就绪时发送，对象自动 JSON 化', () => {
    const client = create()
    client.connect()
    expect(client.send({ type: 'auth' })).toBe(false)

    lastSocket().open()
    expect(client.send({ type: 'auth' })).toBe(true)
    expect(client.send('raw')).toBe(true)
    expect(lastSocket().sent).toEqual(['{"type":"auth"}', 'raw'])
  })

  it('重复 connect 不重复建连', () => {
    const client = create()
    client.connect()
    client.connect()
    expect(FakeSocket.instances).toHaveLength(1)
  })
})

describe('wsClient 重连退避与失败计数', () => {
  it('连续失败按 1s→60s 指数退避封顶重连', () => {
    vi.useFakeTimers()
    const client = create()
    client.connect()

    const delays = []
    for (let i = 0; i < 8; i += 1) {
      lastSocket().fail()
      const expected = Math.min(WS_BACKOFF_BASE * (2 ** i), WS_BACKOFF_MAX)
      delays.push(expected)
      const before = FakeSocket.instances.length
      vi.advanceTimersByTime(expected - 1)
      expect(FakeSocket.instances.length, `第 ${i + 1} 次失败延迟 ${expected}ms`).toBe(before)
      vi.advanceTimersByTime(1)
      expect(FakeSocket.instances.length).toBe(before + 1)
    }

    expect(delays).toEqual([1000, 2000, 4000, 8000, 16000, 32000, 60000, 60000])
    expect(client.failCount).toBe(8)
  })

  it('连接成功归零连续失败计数', () => {
    vi.useFakeTimers()
    const client = create()
    client.connect()

    lastSocket().fail()
    expect(client.failCount).toBe(1)
    vi.advanceTimersByTime(WS_BACKOFF_BASE)
    lastSocket().open()
    expect(client.failCount).toBe(0)
  })

  it('正常关闭（1000）不计失败且继续重连', () => {
    vi.useFakeTimers()
    const onClose = vi.fn()
    const client = create({ onClose })
    client.connect()

    lastSocket().open()
    lastSocket().fail(1000)
    expect(client.failCount).toBe(0)
    expect(onClose).toHaveBeenLastCalledWith(
      expect.objectContaining({ code: 1000, failCount: 0, willRetry: true }),
    )

    vi.advanceTimersByTime(WS_BACKOFF_BASE)
    expect(FakeSocket.instances).toHaveLength(2)
  })

  it('4403 鉴权拒绝：该关闭码不重连、不计失败，willRetry=false', () => {
    vi.useFakeTimers()
    const onClose = vi.fn()
    const client = create({ onClose })
    client.connect()

    lastSocket().open()
    lastSocket().fail(WS_CLOSE_FORBIDDEN)
    expect(client.failCount).toBe(0)
    expect(onClose).toHaveBeenLastCalledWith(
      expect.objectContaining({ code: WS_CLOSE_FORBIDDEN, failCount: 0, willRetry: false }),
    )

    vi.advanceTimersByTime(WS_BACKOFF_MAX * 3)
    expect(FakeSocket.instances).toHaveLength(1)
    expect(client.isOpen).toBe(false)
  })

  it('手动 close 后不重连且不再回调 onClose', () => {
    vi.useFakeTimers()
    const onClose = vi.fn()
    const client = create({ onClose })
    client.connect()

    const socket = lastSocket()
    client.close()
    expect(socket.closed).toBe(true)
    expect(socket.onclose).toBeNull()

    vi.advanceTimersByTime(WS_BACKOFF_MAX * 3)
    expect(FakeSocket.instances).toHaveLength(1)
    expect(onClose).not.toHaveBeenCalled()
    expect(client.isOpen).toBe(false)
  })

  it('建连抛异常计入连续失败并回调 onClose，退避后继续重试', () => {
    vi.useFakeTimers()
    const onClose = vi.fn()

    class ThrowingSocket {
      constructor() {
        throw new Error('invalid url')
      }
    }

    const client = createWsClient({ url: 'ws://test.local/ws/', WebSocketImpl: ThrowingSocket, onClose })
    client.connect()
    expect(client.failCount).toBe(1)
    expect(onClose).toHaveBeenCalledWith(expect.objectContaining({ failCount: 1, willRetry: true }))

    vi.advanceTimersByTime(WS_BACKOFF_BASE)
    expect(client.failCount).toBe(2)
  })
})

describe('wsClient 地址拼接', () => {
  it('buildWsUrl 按同源协议拼地址并补前导斜杠', () => {
    expect(buildWsUrl('/ws/record/1/')).toBe(`ws://${window.location.host}/ws/record/1/`)
    expect(buildWsUrl('ws/agents/?project=7')).toBe(`ws://${window.location.host}/ws/agents/?project=7`)
  })
})
