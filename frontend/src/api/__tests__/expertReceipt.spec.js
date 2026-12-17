import { beforeEach, expect, it, vi } from 'vitest'
import request from '../request'
import { createOpinion } from '../expert'

vi.mock('../request', () => ({ default: { post: vi.fn(), get: vi.fn() } }))
beforeEach(() => vi.resetAllMocks())

it('reads a confirmed expert write after a lost response', async () => {
  request.post.mockRejectedValueOnce(new Error('connection closed'))
  request.get.mockResolvedValueOnce({ data: { confirmed: true } })
  await expect(createOpinion(7, { title: '有回执的意见' })).resolves.toEqual({ already_saved: true })
  const key = request.post.mock.calls[0][2].headers['Idempotency-Key']
  expect(request.get.mock.calls[0][0]).toBe(`/mgmt/7/expert/receipts/${key}/`)
  expect(request.post).toHaveBeenCalledTimes(1)
})

it('checks the original receipt before retrying with the same key', async () => {
  request.post.mockRejectedValueOnce(new Error('timeout')).mockResolvedValueOnce({ data: { id: 2 } })
  request.get.mockResolvedValue({ data: { confirmed: false } })
  const data = { title: '未收到回执的意见' }
  await expect(createOpinion(8, data)).rejects.toThrow()
  await expect(createOpinion(8, data)).resolves.toEqual({ id: 2 })
  expect(request.get).toHaveBeenCalledTimes(2)
  expect(request.post.mock.calls[1][2].headers).toEqual(request.post.mock.calls[0][2].headers)
})
