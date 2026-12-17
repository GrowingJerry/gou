import { describe, expect, it } from 'vitest'

import { MATCHABLE_ACTIONS, resolveMatchBadge } from '../matchBadge'

describe('matchBadge 角标派生（US-RECORDUX-01 BR-4/BR-6/BR-9）', () => {
  const clickRow = { id: 1, action: 'click', element: null }

  it('绿：element FK 已关联优先一切状态（含录制中，BR-6 已确认不覆盖）', () => {
    const row = { ...clickRow, element: 5 }
    expect(resolveMatchBadge(row, 'stopped', {})).toBe('linked')
    expect(resolveMatchBadge(row, 'recording', { 1: [{ element_id: 9 }] })).toBe('linked')
  })

  it('待定：录制中未确认的可匹配步骤（匹配结果仅作参考）', () => {
    expect(resolveMatchBadge(clickRow, 'recording', {})).toBe('pending')
    // 录制中即便已有轮询建议也保持待定
    expect(resolveMatchBadge(clickRow, 'recording', { 1: [{ element_id: 9 }] })).toBe('pending')
  })

  it('黄：停录后有相似建议未确认', () => {
    expect(resolveMatchBadge(clickRow, 'stopped', { 1: [{ element_id: 9 }] })).toBe('suggested')
  })

  it('灰：停录后无命中无建议', () => {
    expect(resolveMatchBadge(clickRow, 'stopped', {})).toBe('none')
    expect(resolveMatchBadge(clickRow, 'stopped', { 1: [] })).toBe('none')
  })

  it('不挂角标：无元素定位语义的动作返回 null（BR-9）', () => {
    for (const action of ['open', 'wait', 'sleep', 'dialog', 'switch_tab', 'scroll']) {
      expect(resolveMatchBadge({ id: 2, action, element: null }, 'stopped', {})).toBeNull()
    }
  })

  it('BR-9 动作面：14 个带定位动作可挂角标（#112 纳入属性/不可见断言）', () => {
    expect(MATCHABLE_ACTIONS).toEqual([
      'click', 'input', 'select_option', 'assert_text', 'assert_visible', 'assert_count',
      'assert_attribute', 'assert_hidden', 'key_press', 'dblclick', 'contextmenu', 'drag',
      'upload', 'hover',
    ])
    for (const action of MATCHABLE_ACTIONS) {
      expect(resolveMatchBadge({ id: 3, action, element: null }, 'stopped', {})).toBe('none')
    }
  })
})
