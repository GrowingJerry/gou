import { describe, expect, it } from 'vitest'

import { diffLines, diffStats } from '@/utils/lineDiff'

const types = (rows) => rows.map((r) => r.type)

describe('diffLines（行级 LCS 对齐）', () => {
  it('完全一致 → 全 same', () => {
    const rows = diffLines('a\nb\nc', 'a\nb\nc')
    expect(types(rows)).toEqual(['same', 'same', 'same'])
    expect(rows[1]).toMatchObject({ left: 'b', right: 'b', leftNo: 2, rightNo: 2 })
  })

  it('纯新增 → add 行（左空右绿，行号正确）', () => {
    const rows = diffLines('a\nc', 'a\nb\nc')
    expect(types(rows)).toEqual(['same', 'add', 'same'])
    expect(rows[1]).toMatchObject({ left: '', right: 'b', leftNo: null, rightNo: 2 })
  })

  it('纯删除 → del 行（左红右空）', () => {
    const rows = diffLines('a\nb\nc', 'a\nc')
    expect(types(rows)).toEqual(['same', 'del', 'same'])
    expect(rows[1]).toMatchObject({ left: 'b', right: '', leftNo: 2, rightNo: null })
  })

  it('改一行 → del+add 相邻成对', () => {
    const rows = diffLines('x\ny\nz', 'x\nY\nz')
    expect(types(rows)).toEqual(['same', 'del', 'add', 'same'])
    expect(rows[1].left).toBe('y')
    expect(rows[2].right).toBe('Y')
  })

  it('空边界与空文本', () => {
    expect(diffLines('', '')).toEqual([{ type: 'same', left: '', right: '', leftNo: 1, rightNo: 1 }])
    const allAdd = diffLines('', 'a\nb')
    expect(types(allAdd)).toEqual(['del', 'add', 'add'])  // '' 拆出一行 del（split 行为）
    expect(diffStats(allAdd)).toEqual({ added: 2, deleted: 1 })
  })

  it('diffStats 统计', () => {
    const rows = diffLines('a\nb\nc\nd', 'a\nB\nc\ne\nf')
    expect(diffStats(rows)).toEqual({ added: 3, deleted: 2 })
  })
})
