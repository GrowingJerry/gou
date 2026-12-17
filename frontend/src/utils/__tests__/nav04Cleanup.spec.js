import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { cleanupLegacyProjectPrefs } from '../listPrefs'
import { concepts, faqs, guides } from '@/content/help_content'

const storageMock = () => {
  const store = {}
  return {
    getItem: vi.fn((key) => (key in store ? store[key] : null)),
    setItem: vi.fn((key, value) => { store[key] = String(value) }),
    removeItem: vi.fn((key) => { delete store[key] }),
  }
}

describe('US-NAV-04 退役偏好清理', () => {
  beforeEach(() => {
    vi.stubGlobal('localStorage', storageMock())
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('仅清 projects 子键与独立 view_mode，其他偏好原样保留', () => {
    localStorage.setItem('uitest_list_prefs', JSON.stringify({
      projects: { pageSize: 20, keyword: '旧项目' },
      cases: { pageSize: 50, keyword: '登录' },
    }))
    const preserved = {
      uitest_theme: 'dark',
      uitest_guide_dismissed: '1',
      uitest_session_panel_width: '460',
      'nav_recent:7': '[{"id":1}]',
      'nav_batchpick:7': '{"taskId":55}',
    }
    Object.entries(preserved).forEach(([key, value]) => localStorage.setItem(key, value))
    localStorage.setItem('uitest_project_view_mode', 'cards')

    cleanupLegacyProjectPrefs()

    expect(JSON.parse(localStorage.getItem('uitest_list_prefs'))).toEqual({
      cases: { pageSize: 50, keyword: '登录' },
    })
    expect(localStorage.getItem('uitest_project_view_mode')).toBeNull()
    Object.entries(preserved).forEach(([key, value]) => {
      expect(localStorage.getItem(key)).toBe(value)
    })
  })

  it('损坏的列表 JSON 不阻断启动，独立 view_mode 仍被清理', () => {
    localStorage.setItem('uitest_list_prefs', '{不是 JSON')
    localStorage.setItem('uitest_project_view_mode', 'cards')
    expect(() => cleanupLegacyProjectPrefs()).not.toThrow()
    expect(localStorage.getItem('uitest_project_view_mode')).toBeNull()
  })

  it('无 projects 子键时不改写其他列表偏好', () => {
    localStorage.setItem('uitest_list_prefs', JSON.stringify({ cases: { pageSize: 50 } }))
    cleanupLegacyProjectPrefs()
    expect(localStorage.setItem).toHaveBeenCalledTimes(1)
    expect(JSON.parse(localStorage.getItem('uitest_list_prefs'))).toEqual({ cases: { pageSize: 50 } })
  })
})

describe('US-NAV-04 帮助文案核对', () => {
  it('不包含旧左侧菜单或项目级工作台入口描述', () => {
    const text = JSON.stringify([concepts, guides, faqs])
    expect(text).not.toContain('左侧菜单')
    expect(text).not.toContain('项目级工作台')
    expect(text).not.toContain('工作台（项目级）')
  })
})
