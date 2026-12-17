import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest'

const messageError = vi.fn()
const messageWarning = vi.fn()
const messageInfo = vi.fn()

vi.mock('element-plus', () => ({
  ElMessage: {
    error: (...args) => messageError(...args),
    warning: (...args) => messageWarning(...args),
    info: (...args) => messageInfo(...args),
  },
}))

const loadRequest = async () => {
  vi.resetModules()
  const mod = await import('../request')
  return mod
}

describe('request 拦截器：存储不可用与取消静默', () => {
  beforeEach(() => {
    messageError.mockClear()
    messageWarning.mockClear()
    messageInfo.mockClear()
    sessionStorage.clear()
  })

  it('存储抛错时 CSRF 缓存降级到内存，hasCsrfToken 不抛', async () => {
    const getter = vi.spyOn(window, 'sessionStorage', 'get').mockImplementation(() => {
      throw new Error('storage disabled')
    })
    try {
      const { default: request, hasCsrfToken, setCsrfToken } = await loadRequest()
      expect(() => hasCsrfToken()).not.toThrow()
      expect(hasCsrfToken()).toBe(false)
      expect(() => setCsrfToken('masked-token')).not.toThrow()
      expect(hasCsrfToken()).toBe(true)
      const token = await request.interceptors.request.handlers[0].fulfilled({ headers: {} })
      expect(token.headers['X-CSRFToken']).toBe('masked-token')
    } finally {
      getter.mockRestore()
    }
  })

  it('AbortController 取消不弹网络异常，也不打 __handled', async () => {
    const { default: request } = await loadRequest()
    const handler = request.interceptors.response.handlers[0].rejected
    const cancelError = Object.assign(new Error('canceled'), { code: 'ERR_CANCELED', name: 'CanceledError' })
    await expect(handler(cancelError)).rejects.toBe(cancelError)
    expect(messageError).not.toHaveBeenCalled()
    expect(cancelError.__handled).toBeUndefined()
  })

  it('真实网络失败仍弹「网络异常」并打 __handled', async () => {
    const { default: request } = await loadRequest()
    const handler = request.interceptors.response.handlers[0].rejected
    const netError = Object.assign(new Error('Network Error'), { config: {} })
    await expect(handler(netError)).rejects.toBe(netError)
    expect(messageError).toHaveBeenCalledWith('网络异常，请检查连接')
    expect(netError.__handled).toBe(true)
  })
})

// US-NAV-01 E6：401/403 双判——探测 /auth/me/ 区分「未登录」与「已登录但无权限」，且回登录页带原地址
describe('request 401/403 认证双判与回跳带原地址', () => {
  const SELF = '/ui-auto/projects/1/cases'
  const QUERY = '?kw=x'
  const HASH = '#h'

  // jsdom 的 location 不可删除，改由 vi.stubGlobal 覆盖（vitest jsdom 下 window === globalThis）
  const stubLocation = () => {
    const loc = { pathname: SELF, search: QUERY, hash: HASH, href: '' }
    vi.stubGlobal('location', loc)
    return loc
  }

  const authError = (status, config = {}) => Object.assign(new Error(`auth ${status}`), {
    config: { ...config },
    response: { status, data: { detail: '无权限' } },
  })

  const rejectHandlerOf = (request) => request.interceptors.response.handlers[0].rejected

  const expectedTarget = `/login?redirect=${encodeURIComponent(`${SELF}${QUERY}${HASH}`)}`

  beforeEach(() => {
    messageError.mockClear()
    messageWarning.mockClear()
    messageInfo.mockClear()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it.each([401, 403])('%s 且 /auth/me/ 探测失败 → 判定未登录，回登录页并带原 path+search+hash', async (status) => {
    const { default: request } = await loadRequest()
    const loc = stubLocation()
    const probe = vi.spyOn(request, 'get')
      .mockRejectedValue(authError(403, { skipAuthRedirect: true }))

    const err = authError(status)
    await expect(rejectHandlerOf(request)(err)).rejects.toBe(err)

    expect(probe).toHaveBeenCalledWith('/auth/me/', { skipAuthRedirect: true })
    expect(loc.href).toBe(expectedTarget)
    expect(messageWarning).toHaveBeenCalledWith('请先登录')
    expect(err.__handled).toBe(true)
  })

  it.each([401, 403])('%s 且 /auth/me/ 探测成功 → 已登录无权限，不跳转不弹「请先登录」', async (status) => {
    const { default: request } = await loadRequest()
    const loc = stubLocation()
    vi.spyOn(request, 'get').mockResolvedValue({ data: { id: 1, username: 'tester' } })

    const err = authError(status)
    await expect(rejectHandlerOf(request)(err)).rejects.toBe(err)

    expect(loc.href).toBe('')
    expect(messageWarning).not.toHaveBeenCalled()
    expect(err.__handled).toBe(true)
  })

  it('skipAuthRedirect 请求既不探测也不跳转（防拦截器递归）', async () => {
    const { default: request } = await loadRequest()
    const loc = stubLocation()
    const probe = vi.spyOn(request, 'get')

    const err = authError(403, { skipAuthRedirect: true })
    await expect(rejectHandlerOf(request)(err)).rejects.toBe(err)

    expect(probe).not.toHaveBeenCalled()
    expect(loc.href).toBe('')
    expect(messageWarning).not.toHaveBeenCalled()
    expect(err.__handled).toBe(true)
  })

  it('silent 请求的认证双判与跳转不受 silent 影响', async () => {
    const { default: request } = await loadRequest()
    const loc = stubLocation()
    vi.spyOn(request, 'get').mockRejectedValue(authError(401, { skipAuthRedirect: true }))

    const err = authError(401, { silent: true })
    await expect(rejectHandlerOf(request)(err)).rejects.toBe(err)
    expect(loc.href).toBe(expectedTarget)
  })

  it('并发多个 401/403 只探测一次会话（单飞，防探测风暴）', async () => {
    const { default: request } = await loadRequest()
    stubLocation()
    let release
    const pending = new Promise((resolve, reject) => { release = () => reject(authError(403, { skipAuthRedirect: true })) })
    const probe = vi.spyOn(request, 'get').mockReturnValue(pending)

    const first = authError(403)
    const second = authError(403)
    const handler = rejectHandlerOf(request)
    const results = [handler(first), handler(second)]
    await Promise.resolve()
    release()
    await Promise.allSettled(results)

    expect(probe).toHaveBeenCalledTimes(1)
  })
})

// US-NAV-01 F3：三态（已登录 / 明确未登录 / 无法判定）+ 已登录 403 可见交付 + 单次跳转闩锁
describe('request 认证三态、403 可见交付与跳转闩锁', () => {
  const SELF = '/ui-auto/projects/1/cases'
  const QUERY = '?kw=x'
  const HASH = '#h'
  const FIRST_PATH = `${SELF}${QUERY}${HASH}`
  const LATER_PATH = '/ui-auto/projects/2/suites'

  // href 写入次数即「跳转发生次数」，setter 收口便于断言风暴雨只跳一次
  const stubLocation = () => {
    const writes = []
    const loc = { pathname: SELF, search: QUERY, hash: HASH }
    Object.defineProperty(loc, 'href', {
      get: () => writes[writes.length - 1] || '',
      set: (value) => { writes.push(value) },
    })
    vi.stubGlobal('location', loc)
    return { loc, writes }
  }

  const loginTargetOf = (path) => `/login?redirect=${encodeURIComponent(path)}`

  const apiError = (status, data, config = {}) => Object.assign(new Error(`http ${status}`), {
    config: { ...config },
    response: { status, data },
  })

  const authError = (status, config = {}) => apiError(status, { message: '无权限访问' }, config)

  const probeError = (status) => apiError(status, { detail: '未认证' }, { skipAuthRedirect: true })

  const networkError = () => Object.assign(new Error('Network Error'), { config: { skipAuthRedirect: true } })

  const rejectHandlerOf = (request) => request.interceptors.response.handlers[0].rejected

  beforeEach(() => {
    messageError.mockClear()
    messageWarning.mockClear()
    messageInfo.mockClear()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it.each([
    ['网络错误', networkError],
    ['5xx', () => probeError(503)],
    ['超时', () => Object.assign(new Error('timeout'), { code: 'ECONNABORTED', config: { skipAuthRedirect: true } })],
  ])('探测遇到%s → 无法判定：不跳转、不提示「请先登录」，给可重试提示', async (_label, makeProbeError) => {
    const mod = await loadRequest()
    const { writes } = stubLocation()
    vi.spyOn(mod.default, 'get').mockRejectedValue(makeProbeError())

    const err = authError(401)
    await expect(rejectHandlerOf(mod.default)(err)).rejects.toBe(err)

    expect(writes).toEqual([])
    expect(messageWarning).not.toHaveBeenCalled()
    expect(messageError).toHaveBeenCalledTimes(1)
    expect(messageError).toHaveBeenCalledWith('无法确认登录状态，请稍后重试')
    expect(err.__handled).toBe(true)
    expect(mod.isAuthUndetermined(err)).toBe(true)
  })

  it('探测无法判定 + silent 请求：不打 toast，但原始错误仍交给调用方', async () => {
    const mod = await loadRequest()
    const { writes } = stubLocation()
    vi.spyOn(mod.default, 'get').mockRejectedValue(networkError())

    const err = authError(403, { silent: true })
    await expect(rejectHandlerOf(mod.default)(err)).rejects.toBe(err)

    expect(writes).toEqual([])
    expect(messageError).not.toHaveBeenCalled()
    expect(messageWarning).not.toHaveBeenCalled()
    expect(err.__handled).toBe(true)
    expect(mod.authStateOf(err)).toBe(mod.AUTH_STATE.unknown)
  })

  it.each([401, 403])('探测 %s → 明确未登录：跳登录页并带原地址', async (status) => {
    const mod = await loadRequest()
    const { writes } = stubLocation()
    vi.spyOn(mod.default, 'get').mockRejectedValue(probeError(status))

    const err = authError(401)
    await expect(rejectHandlerOf(mod.default)(err)).rejects.toBe(err)

    expect(writes).toEqual([loginTargetOf(FIRST_PATH)])
    expect(messageWarning).toHaveBeenCalledWith('请先登录')
    expect(mod.authStateOf(err)).toBe(mod.AUTH_STATE.anonymous)
  })

  it('已登录 403 非 silent：拦截器弹出后端 message（页面不再重复提示）', async () => {
    const mod = await loadRequest()
    stubLocation()
    vi.spyOn(mod.default, 'get').mockResolvedValue({ data: { id: 1, username: 'tester' } })

    const err = authError(403)
    await expect(rejectHandlerOf(mod.default)(err)).rejects.toBe(err)

    expect(messageError).toHaveBeenCalledWith('无权限访问')
    expect(messageWarning).not.toHaveBeenCalled()
    expect(err.__handled).toBe(true)
    expect(mod.authStateOf(err)).toBe(mod.AUTH_STATE.loggedIn)
  })

  it('已登录 403 且后端无 message：兜底提示「无权访问」', async () => {
    const mod = await loadRequest()
    stubLocation()
    vi.spyOn(mod.default, 'get').mockResolvedValue({ data: { id: 1, username: 'tester' } })

    const err = apiError(403, {})
    await expect(rejectHandlerOf(mod.default)(err)).rejects.toBe(err)

    expect(messageError).toHaveBeenCalledWith('无权访问')
  })

  it('已登录 403 + silent：不打 toast，但错误仍交给调用方', async () => {
    const mod = await loadRequest()
    const { writes } = stubLocation()
    vi.spyOn(mod.default, 'get').mockResolvedValue({ data: { id: 1, username: 'tester' } })

    const err = authError(403, { silent: true })
    await expect(rejectHandlerOf(mod.default)(err)).rejects.toBe(err)

    expect(writes).toEqual([])
    expect(messageError).not.toHaveBeenCalled()
    expect(err.__handled).toBe(true)
  })

  it('10 个并发 403 未登录：只跳一次、只提示一次，redirect 固定用首个失败时的地址', async () => {
    const mod = await loadRequest()
    const { loc, writes } = stubLocation()
    vi.spyOn(mod.default, 'get').mockImplementation(() => {
      loc.pathname = LATER_PATH
      return Promise.reject(probeError(403))
    })

    const handler = rejectHandlerOf(mod.default)
    const errors = Array.from({ length: 10 }, () => authError(403))
    await Promise.allSettled(errors.map((e) => handler(e)))

    expect(writes).toEqual([loginTargetOf(FIRST_PATH)])
    expect(messageWarning).toHaveBeenCalledTimes(1)
    errors.forEach((e) => expect(e.__handled).toBe(true))
  })

  it('10 个并发 403 已登录：只提示一次可见错误', async () => {
    const mod = await loadRequest()
    stubLocation()
    vi.spyOn(mod.default, 'get').mockResolvedValue({ data: { id: 1, username: 'tester' } })

    const handler = rejectHandlerOf(mod.default)
    const errors = Array.from({ length: 10 }, () => authError(403))
    await Promise.allSettled(errors.map((e) => handler(e)))

    expect(messageError).toHaveBeenCalledTimes(1)
    expect(messageError).toHaveBeenCalledWith('无权限访问')
  })
})
