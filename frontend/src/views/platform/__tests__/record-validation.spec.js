import { describe, it, expect } from 'vitest'
import { validateRecord } from '../record-validation'

describe('模块表单业务校验', () => {
  it('用例步骤必须同时有动作与可观察预期', () => {
    expect(validateRecord('cases', { name: '登录', steps: [{ action: '登录' }], expected: '' }).steps).toBeTruthy()
    expect(validateRecord('cases', { name: '登录', steps: [{ action: '登录', expected: '进入工作台' }], expected: '进入工作台' })).toEqual({})
  })
  it('计划结束不能早于开始且关联项不可重复', () => {
    const result = validateRecord('plans', { name: '回归', case_ids: [1, 1], start_at: '2026-11-25T09:00:00Z', due_at: '2026-11-24T09:00:00Z' })
    expect(result.due_at).toBeTruthy()
    expect(result.case_ids).toBeTruthy()
  })
  it('数据集拒绝重复列、异构行及超过存储限制的行', () => {
    expect(validateRecord('datasets', { name: '数据', schema: ['id', 'id'], rows: [] }).schema).toBeTruthy()
    expect(validateRecord('datasets', { name: '数据', schema: ['id'], rows: [{ other: 1 }] }).rows).toBeTruthy()
    expect(validateRecord('datasets', { name: '数据', schema: ['id'], rows: Array.from({ length: 1001 }, () => ({ id: 1 })) }).rows).toBeTruthy()
  })
  it('性能配置遵守服务端限制和升压时长', () => {
    const result = validateRecord('scenarios', { name: '压测', endpoint: 'not-url', users: 5, duration_seconds: 2, ramp_up_seconds: 3 })
    expect(result.endpoint).toBeTruthy()
    expect(result.users).toBeTruthy()
    expect(result.ramp_up_seconds).toBeTruthy()
  })
  it('请求要求本项目集合、合法状态码和对象字段', () => {
    const result = validateRecord('requests', { name: '查询', collection_id: null, path: '/', expected_status: 700, headers: [] })
    expect(result.collection_id).toBeTruthy()
    expect(result.expected_status).toBeTruthy()
    expect(result.headers).toBeTruthy()
  })
  it('空白名称和发布正文不允许绕过校验', () => {
    expect(validateRecord('knowledge', { title: ' ', tags: [], content: '', status: 'published' }).title).toBeTruthy()
    expect(validateRecord('knowledge', { title: '规范', tags: [], content: '', status: 'published' }).content).toBeTruthy()
  })
})
