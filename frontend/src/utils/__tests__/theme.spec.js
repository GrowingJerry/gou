import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { applyTheme, getThemeMode, initTheme, resolveMode, setThemeMode } from '@/utils/theme'

// 本环境 jsdom 的 localStorage 被 Node 内建不可用实现遮蔽（同 ElementListView.spec 先例），
// 按浏览器语义补内存版 stub 供断言
vi.stubGlobal('localStorage', (() => {
  let s = {}
  return {
    getItem: (k) => (k in s ? s[k] : null),
    setItem: (k, v) => { s[k] = String(v) },
    removeItem: (k) => { delete s[k] },
    clear: () => { s = {} },
  }
})())

// jsdom 无 matchMedia：注入可控 mock，dispatch 可派发 change 事件
const mockMatchMedia = (matches) => {
  const listeners = new Set()
  const media = {
    matches,
    addEventListener: vi.fn((_, fn) => listeners.add(fn)),
    removeEventListener: vi.fn((_, fn) => listeners.delete(fn)),
    dispatch: (m) => {
      media.matches = m
      listeners.forEach((fn) => fn({ matches: m }))
    },
  }
  window.matchMedia = vi.fn(() => media)
  return media
}

const htmlDark = () => document.documentElement.classList.contains('dark')

beforeEach(() => {
  localStorage.clear()
  document.documentElement.classList.remove('dark')
})

afterEach(() => {
  delete window.matchMedia
  vi.restoreAllMocks()
})

describe('resolveMode 三分支', () => {
  it('light/dark 原样返回', () => {
    mockMatchMedia(true)
    expect(resolveMode('light')).toBe('light')
    expect(resolveMode('dark')).toBe('dark')
  })

  it('system：系统深色 → dark，系统浅色 → light', () => {
    mockMatchMedia(true)
    expect(resolveMode('system')).toBe('dark')
    mockMatchMedia(false)
    expect(resolveMode('system')).toBe('light')
  })
})

describe('getThemeMode', () => {
  it('首次访问即使系统暗色也以浅色开始', () => {
    mockMatchMedia(true)
    expect(getThemeMode()).toBe('light')
    const cleanup = initTheme()
    expect(htmlDark()).toBe(false)
    cleanup()
  })

  it('合法值原样返回', () => {
    localStorage.setItem('uitest_theme', 'dark')
    expect(getThemeMode()).toBe('dark')
  })

  it('非法值回退 system', () => {
    localStorage.setItem('uitest_theme', 'bogus')
    expect(getThemeMode()).toBe('system')
  })

  it('localStorage 读抛异常 → 静默降级 system 不炸', () => {
    vi.spyOn(localStorage, 'getItem').mockImplementation(() => {
      throw new Error('denied')
    })
    expect(getThemeMode()).toBe('system')
  })
})

describe('setThemeMode', () => {
  it('写键 + html.dark class 翻转', () => {
    mockMatchMedia(false)
    setThemeMode('dark')
    expect(localStorage.getItem('uitest_theme')).toBe('dark')
    expect(htmlDark()).toBe(true)

    setThemeMode('light')
    expect(localStorage.getItem('uitest_theme')).toBe('light')
    expect(htmlDark()).toBe(false)
  })

  it('非法值回退写 system', () => {
    setThemeMode('bogus')
    expect(localStorage.getItem('uitest_theme')).toBe('system')
  })

  it('localStorage 写抛异常 → 不炸，仅会话内生效（class 仍翻转）', () => {
    vi.spyOn(localStorage, 'setItem').mockImplementation(() => {
      throw new Error('denied')
    })
    expect(() => setThemeMode('dark')).not.toThrow()
    expect(htmlDark()).toBe(true)
  })
})

describe('applyTheme', () => {
  it('system + 系统深色 → html.dark', () => {
    mockMatchMedia(true)
    applyTheme('system')
    expect(htmlDark()).toBe(true)
  })
})

describe('initTheme', () => {
  it('apply 当前持久化偏好', () => {
    localStorage.setItem('uitest_theme', 'dark')
    mockMatchMedia(false)
    initTheme()
    expect(htmlDark()).toBe(true)
  })

  it('system 模式：matchMedia change 实时跟随重 apply；清理函数卸载监听', () => {
    localStorage.setItem('uitest_theme', 'system')
    const media = mockMatchMedia(false)
    const cleanup = initTheme()
    expect(htmlDark()).toBe(false)

    media.dispatch(true)
    expect(htmlDark()).toBe(true)

    cleanup()
    media.dispatch(false)
    expect(htmlDark()).toBe(true) // 监听已卸，不再跟随
  })

  it('非 system 模式：系统外观变化不影响', () => {
    localStorage.setItem('uitest_theme', 'dark')
    const media = mockMatchMedia(false)
    initTheme()
    media.dispatch(true)
    expect(htmlDark()).toBe(true)
    media.dispatch(false)
    expect(htmlDark()).toBe(true)
  })
})
