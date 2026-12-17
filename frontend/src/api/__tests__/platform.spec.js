import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../request', () => ({ default: { get: vi.fn(), patch: vi.fn(), post: vi.fn() } }))

it('通知偏好通过现有请求通道读取和保存，局部处理失败', async () => {
  const { default: request } = await import('../request')
  const { getNotificationPreferences, saveNotificationPreferences } = await import('../platform')
  request.get.mockResolvedValue({data:{mode:'all'}})
  request.patch.mockResolvedValue({data:{mode:'important'}})
  await expect(getNotificationPreferences()).resolves.toEqual({mode:'all'})
  expect(request.get).toHaveBeenCalledWith('/mgmt/notification-preferences/', {silent:true})
  await expect(saveNotificationPreferences('important')).resolves.toEqual({mode:'important'})
  expect(request.patch).toHaveBeenCalledWith('/mgmt/notification-preferences/', {mode:'important'}, {silent:true})
  request.patch.mockRejectedValue(new Error('保存失败'))
  await expect(saveNotificationPreferences('off')).rejects.toThrow('保存失败')
})

describe('平台动作回执', () => {
  beforeEach(() => {
    vi.resetModules()
    sessionStorage.clear()
  })

  it('断线与页面重载后复用原提交标识，收到确定回执后才开启新操作', async () => {
    const { default: request } = await import('../request')
    request.post.mockReset()
    const body = { id: 7 }
    let { run } = await import('../platform')
    request.post.mockRejectedValueOnce(new Error('disconnected'))
    await expect(run(1, 'plan', body)).rejects.toThrow('disconnected')
    const key = request.post.mock.calls[0][2].headers['Idempotency-Key']
    vi.resetModules()
    ;({ run } = await import('../platform'))
    request.post.mockResolvedValue({ data: { report_id: 8 } })
    await run(1, 'plan', body)
    expect(request.post.mock.calls[1][2].headers['Idempotency-Key']).toBe(key)
    await run(1, 'plan', body)
    expect(request.post.mock.calls[2][2].headers['Idempotency-Key']).not.toBe(key)
  })
})
