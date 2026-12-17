import { beforeEach, describe, expect, it, vi } from 'vitest'

import { dismissGuide, isGuideDismissed } from '../guidePrefs'

// 本环境 jsdom 的 localStorage 被 Node 内建不可用实现遮蔽（沿用旧壳测试先例）
const makeStorage = () => {
  let store = {}
  return {
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v) },
    removeItem: (k) => { delete store[k] },
    clear: () => { store = {} },
  }
}

describe('guidePrefs（US-GUIDE-01 BR-8）', () => {
  beforeEach(() => {
    vi.unstubAllGlobals()
    vi.stubGlobal('localStorage', makeStorage())
  })

  it('未收起时返回 false', () => {
    expect(isGuideDismissed()).toBe(false)
  })

  it('收起写 uitest_guide_dismissed 且幂等', () => {
    expect(dismissGuide()).toBe(true)
    expect(localStorage.getItem('uitest_guide_dismissed')).toBe('1')
    expect(isGuideDismissed()).toBe(true)
    expect(dismissGuide()).toBe(true)
  })

  it('写入失败（隐私模式）时静默降级，不阻塞收起', () => {
    const broken = makeStorage()
    broken.setItem = () => { throw new Error('denied') }
    vi.stubGlobal('localStorage', broken)

    expect(dismissGuide()).toBe(false)
    expect(isGuideDismissed()).toBe(false)
  })

  it('读取失败时按未收起处理（每次会话重现可接受）', () => {
    const broken = makeStorage()
    broken.getItem = () => { throw new Error('denied') }
    vi.stubGlobal('localStorage', broken)

    expect(isGuideDismissed()).toBe(false)
  })
})
