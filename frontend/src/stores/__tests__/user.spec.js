import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

const authMock = vi.hoisted(() => ({
  getCsrfToken: vi.fn(),
  getCurrentUser: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
}))
vi.mock('@/api/auth', () => authMock)

const messageMock = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }))
vi.mock('element-plus', () => ({ ElMessage: messageMock }))

import { useUserStore } from '../user'

const loggedInUser = { id: 1, username: 'tester' }

const httpError = (status, data = { detail: '未认证' }) =>
  Object.assign(new Error(`http ${status}`), { response: { status, data } })

const networkError = () => Object.assign(new Error('Network Error'), { config: {} })

const seedLoggedIn = (store) => {
  store.user = { ...loggedInUser }
  store.isLoggedIn = true
}

describe('退出登录的服务端确认', () => {
  let store

  beforeEach(() => {
    setActivePinia(createPinia())
    store = useUserStore()
    seedLoggedIn(store)
    authMock.getCsrfToken.mockReset().mockResolvedValue({})
    authMock.logout.mockReset().mockResolvedValue({})
    messageMock.success.mockClear()
    messageMock.error.mockClear()
  })

  it.each(['令牌刷新', '退出请求'])('%s失败保留用户和会话状态，可在原页重试', async (step) => {
    const request = step === '令牌刷新' ? authMock.getCsrfToken : authMock.logout
    request.mockRejectedValueOnce(networkError())
    expect(await store.logout()).toBe(false)
    expect(store.user).toEqual(loggedInUser)
    expect(store.isLoggedIn).toBe(true)
    expect(messageMock.success).not.toHaveBeenCalled()
    expect(messageMock.error).toHaveBeenCalledTimes(1)
    expect(authMock.logout).toHaveBeenCalledTimes(step === '令牌刷新' ? 0 : 1)

    expect(await store.logout()).toBe(true)
    expect(store.user).toBeNull()
    expect(store.isLoggedIn).toBe(false)
    expect(messageMock.success).toHaveBeenCalledWith('已退出')
  })

  it('接口已经给出失败提示时仅保留原提示', async () => {
    authMock.logout.mockRejectedValueOnce(Object.assign(networkError(), { __handled: true }))
    expect(await store.logout()).toBe(false)
    expect(messageMock.error).not.toHaveBeenCalled()
    expect(store.isLoggedIn).toBe(true)
  })
})

describe('user store fetchCurrentUser 三态', () => {
  let store

  beforeEach(() => {
    setActivePinia(createPinia())
    store = useUserStore()
    authMock.getCurrentUser.mockReset()
    messageMock.success.mockClear()
  })

  it('探测成功：写入 user / isLoggedIn', async () => {
    authMock.getCurrentUser.mockResolvedValue({ data: loggedInUser })

    await store.fetchCurrentUser()

    expect(store.user).toEqual(loggedInUser)
    expect(store.isLoggedIn).toBe(true)
  })

  it.each([401, 403])('探测 %s：明确未登录，清空用户态并标记 anonymous', async (status) => {
    authMock.getCurrentUser.mockRejectedValue(httpError(status))
    seedLoggedIn(store)

    const err = await store.fetchCurrentUser().catch((e) => e)

    expect(store.user).toBeNull()
    expect(store.isLoggedIn).toBe(false)
    expect(err.__authState).toBe('anonymous')
  })

  it.each([
    ['网络错误', networkError],
    ['5xx', () => httpError(503, { message: '服务异常' })],
    ['超时', () => Object.assign(new Error('timeout'), { code: 'ECONNABORTED' })],
  ])('探测%s：无法判定，抛错但保留已登录用户态并标记 unknown', async (_label, makeError) => {
    const failure = makeError()
    authMock.getCurrentUser.mockRejectedValue(failure)
    seedLoggedIn(store)

    const err = await store.fetchCurrentUser().catch((e) => e)

    expect(err).toBe(failure)
    expect(err.__authState).toBe('unknown')
    expect(store.user).toEqual(loggedInUser)
    expect(store.isLoggedIn).toBe(true)
  })
})
