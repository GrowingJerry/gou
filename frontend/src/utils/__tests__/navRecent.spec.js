import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { clearAllRecent, clearRecent, pushRecent, readRecent, removeRecent } from '../navRecent'

const memoryStorage = () => {
  let store = {}
  return {
    getItem: (key) => (key in store ? store[key] : null),
    setItem: (key, value) => { store[key] = String(value) },
    removeItem: (key) => { delete store[key] },
    key: (index) => Object.keys(store)[index] ?? null,
    get length() { return Object.keys(store).length },
    clear: () => { store = {} },
  }
}

describe('navRecent 最近访问（按用户隔离，最多 5 条）', () => {
  beforeEach(() => {
    vi.stubGlobal('localStorage', memoryStorage())
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('新写入置顶、同 id 去重、超过 5 条截断', () => {
    ;[1, 2, 3, 4, 5, 6].forEach((id) => pushRecent(7, { id, name: `项目${id}` }))
    expect(readRecent(7).map((item) => item.id)).toEqual([6, 5, 4, 3, 2])
    pushRecent(7, { id: 3, name: '项目3' })
    expect(readRecent(7).map((item) => item.id)).toEqual([3, 6, 5, 4, 2])
  })

  it('按用户隔离，读取不存在的用户返回空数组', () => {
    pushRecent(1, { id: 11, name: '甲' })
    pushRecent(2, { id: 22, name: '乙' })
    expect(readRecent(1).map((item) => item.id)).toEqual([11])
    expect(readRecent(2).map((item) => item.id)).toEqual([22])
    expect(readRecent(3)).toEqual([])
    expect(localStorage.getItem('nav_recent:1')).toContain('甲')
  })

  it('剔除失效条目：结构损坏、缺名称、重复 id、非法 id', () => {
    localStorage.setItem('nav_recent:1', JSON.stringify([
      { id: 1, name: '正常' },
      { id: 1, name: '重复' },
      { id: 2 },
      { id: 0, name: '零' },
      { id: 'x', name: '非法' },
      null,
      { id: 3, name: '  尾部空格保留 ' },
    ]))
    expect(readRecent(1)).toEqual([
      { id: 1, name: '正常', at: 0 },
      { id: 3, name: '尾部空格保留', at: 0 },
    ])
  })

  it('removeRecent 只删指定项目；clearRecent 只清当前用户', () => {
    ;[1, 2, 3].forEach((id) => pushRecent(5, { id, name: `项目${id}` }))
    pushRecent(6, { id: 9, name: '别人' })

    expect(removeRecent(5, 2).map((item) => item.id)).toEqual([3, 1])
    expect(readRecent(5).map((item) => item.id)).toEqual([3, 1])
    expect(readRecent(6).map((item) => item.id)).toEqual([9])

    clearRecent(5)
    expect(readRecent(5)).toEqual([])
    expect(readRecent(6).map((item) => item.id)).toEqual([9])
  })

  it('clearAllRecent 按前缀清台且不动其他键', () => {
    pushRecent(1, { id: 11, name: '甲' })
    pushRecent(2, { id: 22, name: '乙' })
    localStorage.setItem('uitest_theme', 'dark')

    clearAllRecent()
    expect(readRecent(1)).toEqual([])
    expect(readRecent(2)).toEqual([])
    expect(localStorage.getItem('nav_recent:1')).toBeNull()
    expect(localStorage.getItem('uitest_theme')).toBe('dark')
  })

  it('损坏 JSON 与非法 userId 静默降级为空', () => {
    localStorage.setItem('nav_recent:1', '{不是 JSON')
    expect(readRecent(1)).toEqual([])
    expect(readRecent(null)).toEqual([])
    expect(readRecent(0)).toEqual([])
    expect(pushRecent(null, { id: 1, name: '甲' })).toEqual([])
    expect(localStorage.getItem('nav_recent:null')).toBeNull()
  })

  it('storage 抛异常时不冒泡（隐私模式/配额满）', () => {
    vi.stubGlobal('localStorage', {
      getItem: () => { throw new Error('denied') },
      setItem: () => { throw new Error('quota') },
      removeItem: () => { throw new Error('denied') },
      key: () => { throw new Error('denied') },
      get length() { throw new Error('denied') },
    })
    expect(readRecent(1)).toEqual([])
    expect(() => pushRecent(1, { id: 2, name: '乙' })).not.toThrow()
    expect(readRecent(1)).toEqual([])
    expect(() => removeRecent(1, 2)).not.toThrow()
    expect(() => clearRecent(1)).not.toThrow()
    expect(() => clearAllRecent()).not.toThrow()
  })
})
