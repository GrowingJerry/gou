import axios from 'axios'
import { ElMessage } from 'element-plus'

// 注意：Django 6.1 的 csrftoken cookie 只存 32 位 secret，请求头必须带 64 位 masked token
//（从 /auth/csrf/ 响应体获取）。缓存放 sessionStorage：Vite 首次发现新依赖会触发整页
// reload，模块级变量会被重置，sessionStorage 不会。
const CSRF_KEY = 'csrf_masked_token'

// 隐私模式/禁用存储时 sessionStorage 读写会抛 SecurityError：启动期 hasCsrfToken() 一旦抛出
// 整站白屏（US-NAV-01 用例 41），故存储访问一律降级为内存缓存。
let csrfMemory = ''

export function setCsrfToken(token) {
  csrfMemory = token || ''
  try {
    sessionStorage.setItem(CSRF_KEY, csrfMemory)
  } catch {
    // 存储不可用：本次会话内仅内存生效
  }
}

function getCsrfTokenCache() {
  try {
    return sessionStorage.getItem(CSRF_KEY) || csrfMemory
  } catch {
    return csrfMemory
  }
}

export function hasCsrfToken() {
  return Boolean(getCsrfTokenCache())
}

const request = axios.create({
  baseURL: '/api/v1',  // 注意：后端路由统一带 /v1/ 段
  withCredentials: true,  // 携带 cookie
})

// 请求拦截器：自动添加 CSRF Token（缓存值）
request.interceptors.request.use((config) => {
  const token = getCsrfTokenCache()
  if (token) {
    config.headers['X-CSRFToken'] = token
  }
  return config
})

// US-NAV-01 F3：401/403 三态——先探测会话，区分
//   已登录（探测成功，403 即无权限）/ 明确未登录（探测 401/403）/ 无法判定（网络错误、5xx、超时）。
// 只有「明确未登录」才回登录页；「无法判定」保留现场、给可重试提示，绝不把可能已登录的用户踢走。
export const AUTH_STATE = {
  anonymous: 'anonymous',
  loggedIn: 'logged-in',
  unknown: 'unknown',
}

export function authStateOf(error) {
  return error?.__authState || null
}

export function isAuthUndetermined(error) {
  return authStateOf(error) === AUTH_STATE.unknown
}

// 探测必须带 skipAuthRedirect，否则探测自身的 401/403 会递归进本分支；
// 并发多个失败只探测一次（单飞），避免 401/403 风暴放大成 N 次 /auth/me/。
// notice 随探测批次共享：同一批失败只提示一次，风暴不会刷屏。
let authProbe = null

function probeSession() {
  if (!authProbe) {
    const notice = { notified: false }
    const promise = request.get('/auth/me/', { skipAuthRedirect: true })
    authProbe = { notice, promise: promise.finally(() => { authProbe = null }) }
  }
  return authProbe
}

function currentPath() {
  const { pathname, search, hash } = window.location
  return `${pathname}${search}${hash}`
}

// 跳转闩锁：一次 401/403 风暴只提示一次、只写一次 window.location.href
let loginBounced = false

function bounceToLogin(redirect) {
  if (loginBounced) return
  loginBounced = true
  ElMessage.warning('请先登录')
  window.location.href = `/login?redirect=${encodeURIComponent(redirect)}`
}

function resolveAuthError(error) {
  // 回跳地址取「失败发生时」的地址：探测期间页面若已变化，仍按首次失败的原地址回跳
  const redirect = currentPath()
  const silent = !!error.config?.silent
  const { notice, promise } = probeSession()
  return promise.then(
    () => {
      // 已登录但无权限：不跳转；非 silent 由拦截器给出可见提示，silent 只把错误交给调用方
      error.__authState = AUTH_STATE.loggedIn
      error.__handled = true
      if (!silent && !notice.notified) {
        notice.notified = true
        ElMessage.error(error.response?.data?.message || '无权访问')
      }
      return Promise.reject(error)
    },
    (probeError) => {
      const status = probeError?.response?.status
      error.__handled = true
      if (status === 401 || status === 403) {
        // 明确未登录：会话已失效，回登录页（latch 保证风暴只跳一次）
        error.__authState = AUTH_STATE.anonymous
        bounceToLogin(redirect)
        return Promise.reject(error)
      }
      // 无法判定：不跳转、不清用户态（store 由调用方按错误态决定），提示可重试并透传原始错误
      error.__authState = AUTH_STATE.unknown
      if (!silent && !notice.notified) {
        notice.notified = true
        ElMessage.error('无法确认登录状态，请稍后重试')
      }
      return Promise.reject(error)
    }
  )
}

// 响应拦截器：处理 401/403 回登录（DRF SessionAuth 未认证返回 403，两者同义处理）
// 错误提示统一由此出口弹出并打 __handled 标记；组件 catch 里须判 `!err?.__handled` 再弹，避免双重 toast
request.interceptors.response.use(
  (response) => {
    // 统一处理业务错误码
    if (response.data.code !== undefined && response.data.code !== 0) {
      const message = response.data.message || '请求失败'
      // config.silent=true 的请求（如轮询）不弹全局 toast，错误仍 reject 交由调用方处理
      if (!response.config?.silent) ElMessage.error(message)
      // reject 统一为 Error 形态（.message 即后端中文提示），勿再 reject response.data
      return Promise.reject(Object.assign(new Error(message), { __handled: true, code: response.data.code }))
    }
    return response.data
  },
  (error) => {
    // US-NAV-01：路由离开主动取消（AbortController）不当作网络异常，也不打 __handled
    if (error.code === 'ERR_CANCELED' || error.name === 'CanceledError' || error.name === 'AbortError') {
      return Promise.reject(error)
    }
    if (error.response) {
      const { status, data } = error.response
      // silent=true 静默全局 toast（含已登录 403）；「明确未登录」的回跳属认证语义，不受 silent 影响
      const silent = !!error.config?.silent
      if ([401, 403].includes(status)) {
        // 探测型请求（如路由守卫里的 /auth/me/）用 skipAuthRedirect 跳过全局跳转，避免死循环
        if (!error.config?.skipAuthRedirect) return resolveAuthError(error)
      } else if (status === 501) {
        if (!silent) ElMessage.info(data.message || '功能规划中')
      } else {
        if (!silent) ElMessage.error(data.message || '请求异常')
      }
    } else {
      if (!error.config?.silent) ElMessage.error('网络异常，请检查连接')
    }
    error.__handled = true
    return Promise.reject(error)
  }
)

export default request
