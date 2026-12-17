// 原生 WebSocket 最小封装（US-AGENT-03 PBI-05）：连接管理、指数退避重连、消息分发与连续失败计数。
// 三处只读订阅（录制步骤流 / 调试高亮 / Agent 状态点）共用；「连续失败 3 次降级既有轮询」由调用方
// 按 onClose 回调里的 failCount 判定，本模块不做业务侧降级决策。

export const WS_BACKOFF_BASE = 1000      // 首次重连延迟（1s）
export const WS_BACKOFF_MAX = 60000      // 退避上限（60s 封顶）
export const WS_FAIL_THRESHOLD = 3       // 连续失败阈值：达到即由调用方降级轮询
// 4403：服务端鉴权拒绝（非瞬时故障），重连只会再被拒，一律不重试
export const WS_CLOSE_FORBIDDEN = 4403

// 同源 WS 地址：开发态由 vite /ws 代理转发，生产态由 nginx 反代（升级头）
export function buildWsUrl(path) {
  const { protocol, host } = window.location
  const scheme = protocol === 'https:' ? 'wss:' : 'ws:'
  const normalized = String(path || '')
  return `${scheme}//${host}${normalized.startsWith('/') ? normalized : `/${normalized}`}`
}

/**
 * 创建 WS 客户端。
 * - 回调：onOpen(event) / onMessage(data, event) / onClose({code, reason, failCount, willRetry}) / onError(event)
 * - onMessage 的 data 已按 JSON 解析，非 JSON 原文返回
 * - 手动 close() 不触发 onClose、不重连
 * - 连续失败计数：建连失败或异常关闭（非 1000）累加，onopen 归零；4403 不计失败
 * - 4403（鉴权拒绝）不重连，onClose 携带 willRetry:false
 */
export function createWsClient({
  url = '',
  path = '',
  WebSocketImpl = typeof WebSocket !== 'undefined' ? WebSocket : null,
  baseDelay = WS_BACKOFF_BASE,
  maxDelay = WS_BACKOFF_MAX,
  onOpen,
  onMessage,
  onClose,
  onError,
} = {}) {
  const target = url || (path ? buildWsUrl(path) : '')
  let socket = null
  let retryTimer = null
  let manualClosed = false
  let attempts = 0          // 连续失败次数（onopen 归零）
  let cycleFailed = false   // 本轮连接是否已计过失败（error 与 close 双事件去重）
  let cycleOpened = false   // 本轮连接是否成功建立过

  const parse = (data) => {
    if (typeof data !== 'string') return data
    try {
      return JSON.parse(data)
    } catch {
      return data
    }
  }

  const scheduleRetry = () => {
    if (manualClosed || !target) return
    const delay = Math.min(baseDelay * (2 ** Math.max(0, attempts - 1)), maxDelay)
    retryTimer = setTimeout(() => {
      retryTimer = null
      open()
    }, delay)
  }

  const markFailure = () => {
    if (cycleFailed) return
    cycleFailed = true
    attempts += 1
  }

  function open() {
    if (manualClosed || !target || !WebSocketImpl) return
    cycleFailed = false
    cycleOpened = false
    let ws
    try {
      ws = new WebSocketImpl(target)
    } catch {
      markFailure()
      onClose?.({ code: 1006, reason: 'construct-failed', failCount: attempts, willRetry: true })
      scheduleRetry()
      return
    }
    socket = ws
    ws.onopen = (event) => {
      cycleOpened = true
      attempts = 0
      onOpen?.(event)
    }
    ws.onmessage = (event) => {
      onMessage?.(parse(event?.data), event)
    }
    ws.onerror = (event) => {
      onError?.(event)
    }
    ws.onclose = (event) => {
      if (socket === ws) socket = null
      if (manualClosed) return
      const code = event?.code ?? 1006
      if (code === WS_CLOSE_FORBIDDEN) {
        // 鉴权拒绝不计入连续失败：调用方不需要降级轮询（HTTP 同样 403），也不再重连
        onClose?.({
          code,
          reason: event?.reason ?? '',
          failCount: attempts,
          willRetry: false,
        })
        return
      }
      // 未建立即关闭（建连失败）或非正常关闭都计入连续失败，供调用方判定降级
      if (!cycleOpened || code !== 1000) markFailure()
      onClose?.({
        code,
        reason: event?.reason ?? '',
        failCount: attempts,
        willRetry: true,
      })
      scheduleRetry()
    }
  }

  return {
    connect() {
      manualClosed = false
      if (retryTimer) {
        clearTimeout(retryTimer)
        retryTimer = null
      }
      if (!socket) open()
    },
    close() {
      manualClosed = true
      if (retryTimer) {
        clearTimeout(retryTimer)
        retryTimer = null
      }
      const ws = socket
      socket = null
      if (!ws) return
      ws.onopen = null
      ws.onmessage = null
      ws.onerror = null
      ws.onclose = null
      try {
        ws.close()
      } catch {
        // 已关闭按幂等处理
      }
    },
    send(payload) {
      if (!socket || socket.readyState !== 1) return false
      socket.send(typeof payload === 'string' ? payload : JSON.stringify(payload))
      return true
    },
    get url() {
      return target
    },
    get readyState() {
      return socket?.readyState ?? 3
    },
    get isOpen() {
      return socket?.readyState === 1
    },
    get failCount() {
      return attempts
    },
  }
}
