import { expect, it, vi } from 'vitest'
import request from '../request'
import { restoreWorkflow, sendWorkflow } from '../projectWorkflow'

it('preserves original prototype references in commands and restored workflow data', async () => {
  const adapter = vi.fn(async config => ({ data: { data: {} }, status: 200, headers: {}, config }))
  const original = request.defaults.adapter
  request.defaults.adapter = adapter
  try {
    const check = { requirement: '10', prototype: '1.0版本', status: 'MATCH' }
    await sendWorkflow({ type: 'CHECK_SAVE', data: check })
    expect(JSON.parse(adapter.mock.lastCall[0].data).data).toEqual(check)
    await sendWorkflow({ type: 'ISSUE_CREATE', data: check }, [new File(['proof'], 'proof.txt')])
    expect(JSON.parse(adapter.mock.lastCall[0].data.get('command')).data).toEqual(check)
    expect(adapter.mock.lastCall[0].data.get('attachment').name).toBe('proof.txt')
    const backup = { projects: [{ stages: [{ checks: [check] }] }] }
    await restoreWorkflow(backup, { projects: [{ id: 1, revision: 4 }] })
    expect(JSON.parse(adapter.mock.lastCall[0].data)).toEqual({ backup, expectedRevisions: { 1: 4 } })
  } finally {
    request.defaults.adapter = original
  }
})
