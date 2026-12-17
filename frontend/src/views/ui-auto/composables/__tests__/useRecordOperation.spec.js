// #128 D1 批二：useRecordOperation 单元测试（指纹 409 换 id 重交 / 离页补偿三态 /
// 重复卸载单次补偿 / 退避上界）。组件接线见 CaseListView.spec.js。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const { stopRecordSession } = vi.hoisted(() => ({ stopRecordSession: vi.fn() }))
vi.mock('@/api/uiAuto', () => ({ stopRecordSession }))

import { COMPENSATE_MAX_ATTEMPTS, useRecordOperation } from '../useRecordOperation'

const flush = () => new Promise((resolve) => setTimeout(resolve, 0))

describe('useRecordOperation', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  const rejectWith = (status) =>
    Object.assign(new Error(`http-${status}`), { response: { status } })

  it('提交携带当前 operation_id；非 409 失败原样抛出且 id 不变', async () => {
    const op = useRecordOperation()
    const seen = []
    await expect(op.submitWithOperation(async (id) => {
      seen.push(id)
      throw rejectWith(500)
    })).rejects.toThrow('http-500')
    expect(seen).toEqual([op.operationId.value])
    expect(op.settled.value).toBe(true)
  })

  it('同 id 异参数 409（指纹冲突）：自动换新 id 重交一次（两 id 必不相同）', async () => {
    const op = useRecordOperation()
    const seen = []
    const fingerprintConflict = Object.assign(new Error('http-409'), {
      response: { status: 409, data: { code: 409, data: { reason: 'fingerprint' } } },
    })
    const result = await op.submitWithOperation(async (id) => {
      seen.push(id)
      if (seen.length === 1) throw fingerprintConflict
      return 'ok'
    })
    expect(result).toBe('ok')
    expect(seen.length).toBe(2)
    expect(seen[0]).not.toBe(seen[1])
    expect(op.operationId.value).toBe(seen[1])
  })

  it('非指纹冲突 409（如 Agent 忙/离线）：不换 id、不重交，原样抛出', async () => {
    const op = useRecordOperation()
    const seen = []
    const busy = Object.assign(new Error('http-409'), {
      response: { status: 409, data: { code: 409, message: 'Agent 忙' } },
    })
    await expect(op.submitWithOperation(async (id) => {
      seen.push(id)
      throw busy
    })).rejects.toThrow('http-409')
    expect(seen).toEqual([op.operationId.value])  // 仅一次，无重交
    expect(op.settled.value).toBe(true)
  })

  it('local 已回包离页：补偿停止一次；重复触发不重发（幂等防抖）', async () => {
    const op = useRecordOperation()
    op.markCreated(31, 'local')
    stopRecordSession.mockResolvedValue({})
    await op.maybeCompensate()
    await op.maybeCompensate()
    expect(stopRecordSession).toHaveBeenCalledTimes(1)
    expect(stopRecordSession).toHaveBeenCalledWith(31)
  })

  it('创建成功正常交接进入会话页：local 不执行离页补偿', () => {
    const op = useRecordOperation()
    op.markCreated(31, 'local')
    op.markHandedOff()
    op.handleLeave()
    expect(stopRecordSession).not.toHaveBeenCalled()
  })

  it('agent 路径离页不补偿（D-2 可恢复）；未回包不盲发', async () => {
    const op = useRecordOperation()
    op.markCreated(32, 'agent')
    await op.maybeCompensate()
    expect(stopRecordSession).not.toHaveBeenCalled()
    const idle = useRecordOperation()
    idle.handleLeave()  // 未回包：handleLeave 不触发补偿（同步短路，无需 flush）
    expect(stopRecordSession).not.toHaveBeenCalled()
  })

  it('补偿停止 404/409 视为已收口：不重试', async () => {
    for (const status of [404, 409]) {
      stopRecordSession.mockReset()
      const op = useRecordOperation()
      op.markCreated(33, 'local')
      stopRecordSession.mockRejectedValue(rejectWith(status))
      await op.maybeCompensate()
      expect(stopRecordSession).toHaveBeenCalledTimes(1)
    }
  })

  it(`5xx 退避重试至多 ${COMPENSATE_MAX_ATTEMPTS} 次，之后交服务端扫描（不无限重试）`, async () => {
    stopRecordSession.mockRejectedValue(rejectWith(502))
    const op = useRecordOperation()
    op.markCreated(34, 'local')
    const pending = op.maybeCompensate()
    // 退避序列 300/600/1200ms；推进到底
    await vi.advanceTimersByTimeAsync(300)
    await vi.advanceTimersByTimeAsync(600)
    await vi.advanceTimersByTimeAsync(1200)
    await pending
    expect(stopRecordSession).toHaveBeenCalledTimes(COMPENSATE_MAX_ATTEMPTS)
  })

  it('handleLeave 置离页标记（迟到响应禁导航依据）', () => {
    const op = useRecordOperation()
    expect(op.pageLeft.value).toBe(false)
    op.handleLeave()
    expect(op.pageLeft.value).toBe(true)
  })
})
