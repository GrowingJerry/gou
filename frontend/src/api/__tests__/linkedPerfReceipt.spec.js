import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../request', () => ({ default: { post: vi.fn() } }))
const body = { id: 21, upstream: { kind: 'manual', id: 14 } }
const receipt = { data: { status: 'failed', report_id: 78 } }

beforeEach(() => { vi.resetModules(); sessionStorage.clear() })

describe('联动压测的提交标识', () => {
  it('同项目同来源同场景并发只发一次；重开后由服务端核对原回执', async () => {
    const { default: request } = await import('../request')
    const { run } = await import('../platform')
    let finish
    request.post.mockReset().mockReturnValueOnce(new Promise(resolve => { finish = resolve })).mockResolvedValue(receipt)
    const first = run(1, 'perf', body), second = run(1, 'perf', body)
    expect(request.post).toHaveBeenCalledTimes(1)
    const key = request.post.mock.calls[0][2].headers['Idempotency-Key']
    finish(receipt)
    expect(await Promise.all([first, second])).toEqual([receipt, receipt])
    vi.resetModules()
    const reopened = (await import('../platform')).run
    await reopened(1, 'perf', body)
    expect(request.post.mock.calls[1][2].headers['Idempotency-Key']).toBe(key)
    await reopened(2, 'perf', body)
    await reopened(1, 'perf', { ...body, id: 22 })
    await reopened(1, 'perf', { ...body, upstream: { kind: 'contract', id: 14 } })
    await reopened(1, 'perf', { ...body, upstream: { kind: 'manual', id: 15 } })
    await reopened(1, 'perf', { id: 21 })
    await reopened(1, 'perf', { id: 21 })
    expect(new Set(request.post.mock.calls.slice(1).map(call => call[2].headers['Idempotency-Key'])).size).toBe(7)
  })

  it('未确认的网关回执不换标识；确定拒绝后可更正再发起', async () => {
    const { default: request } = await import('../request')
    const { run } = await import('../platform')
    const fail = status => ({ response: { status, data: { code: status } } })
    request.post.mockReset().mockRejectedValueOnce(fail(502)).mockRejectedValueOnce(fail(403)).mockResolvedValue(receipt)
    await expect(run(1, 'perf', body)).rejects.toMatchObject(fail(502))
    await expect(run(1, 'perf', body)).rejects.toMatchObject(fail(403))
    await run(1, 'perf', body)
    const [first, second, third] = request.post.mock.calls.map(call => call[2].headers['Idempotency-Key'])
    expect(second).toBe(first)
    expect(third).not.toBe(first)
  })
})
