import { describe, expect, it } from 'vitest'
import { generateRows, validateDataset, encodeCsv, checkCases } from '../factory'

const fields = [
  { name: 'id', type: 'sequence', value: 'ORDER-', required: true, unique: true },
  { name: 'amount', type: 'integer', min: 1, max: 100, required: true },
  { name: 'status', type: 'enum', value: 'CREATED,PAID', required: true },
]
describe('data factory real deterministic generation', () => {
  it('reproduces all rows using the same seed and preserves numeric types', () => {
    const a = generateRows(fields, 20, 15)
    expect(a).toEqual(generateRows(fields, 20, 15))
    expect(a).not.toEqual(generateRows(fields, 20, 16))
    expect(a[0].id).toBe('ORDER-0001')
    expect(a.every(row => Number.isInteger(row.amount) && row.amount >= 1 && row.amount <= 100)).toBe(true)
  })
  it('rejects invalid counts, missing enums, duplicate columns and impossible uniqueness', () => {
    for (const count of [0, 1001, 1.2, NaN]) expect(() => generateRows(fields, count, 1)).toThrow()
    expect(() => generateRows([...fields, fields[0]], 1, 1)).toThrow(/字段/)
    expect(() => generateRows([{ name: 's', type: 'enum', value: '' }], 1, 1)).toThrow(/枚举/)
    expect(() => generateRows([{ name: 's', type: 'constant', value: 'a', unique: true }], 2, 1)).toThrow(/唯一/)
  })
  it('checks edited data and backend contract before save', () => {
    expect(validateDataset('batch', fields, generateRows(fields, 3, 2))).toEqual([])
    expect(validateDataset('', fields, [])).toContain('请填写数据集名称')
    const rows = generateRows(fields, 2, 2)
    rows[1].id = rows[0].id
    rows[0].amount = 'bad'
    expect(validateDataset('batch', fields, rows).join(' ')).toMatch(/唯一/)
    expect(validateDataset('batch', fields, rows).join(' ')).toMatch(/整数/)
    expect(validateDataset('batch', fields, [{ id: 'one' }]).join(' ')).toMatch(/字段/)
  })
  it('escapes CSV values and neutralizes spreadsheet formulas without losing JSON data', () => {
    const csv = encodeCsv(['name', 'note'], [{ name: 'a,"b', note: '=1+1' }, { name: 'line\nbreak', note: null }])
    expect(csv).toContain('"a,""b"')
    expect(csv).toContain("'=1+1")
    expect(csv).toContain('"line\nbreak"')
  })
})
describe('local case rule review', () => {
  it('checks actual content and yields no invented suggestions for complete cases', () => {
    expect(checkCases([{ name: 'A', steps: ['Click'], expected: 'Dialog shows success' }])).toEqual([])
    const issues = checkCases([{ name: '', steps: [], expected: '成功' }, { name: '重复', steps: ['操作'], expected: '' }, { name: '重复', steps: ['操作'], expected: '状态码 200' }])
    expect(issues.map(x => x.rule)).toEqual(expect.arrayContaining(['name', 'steps', 'expected', 'duplicate']))
    expect(issues.every(x => x.caseIndex >= 0 && x.message)).toBe(true)
  })
})
