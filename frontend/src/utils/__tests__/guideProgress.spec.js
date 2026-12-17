import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import { ref } from 'vue'

import { listAgents } from '@/api/agent'
import { getCases, getSuiteRuns, getSuites } from '@/api/uiAuto'
import { useGuideProgress } from '../guideProgress'

vi.mock('@/api/agent', () => ({ listAgents: vi.fn() }))
vi.mock('@/api/uiAuto', () => ({
  getCases: vi.fn(),
  getSuites: vi.fn(),
  getSuiteRuns: vi.fn(),
}))

const AGENT_CONNECTED = {
  data: {
    results: [{
      id: 1,
      name: '本机 Agent',
      status: 'offline',
      last_heartbeat_at: '2026-10-20T08:00:00Z',
      host_info: { device_name: 'DESKTOP-A' },
    }],
    count: 1,
  },
}

const CASES_FOUND = { data: { results: [{ id: 1 }], total: 1 } }
const SUITES_ONE = { data: { results: [{ id: 10 }], total: 1 } }
const RUN_QUEUED = { data: { results: [{ id: 98, status: 'queued' }], total: 1 } }
const RUN_TERMINAL = {
  data: {
    results: [{ id: 99, status: 'success', pass_count: 2, fail_count: 0, blocked_count: 0 }],
    total: 1,
  },
}

const setupProject = async (projectId = 1) => {
  const idRef = ref(projectId)
  const progress = useGuideProgress(idRef)
  await flushPromises()
  return { idRef, progress }
}

describe('useGuideProgress（US-GUIDE-01 BR-3）', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    listAgents.mockResolvedValue(AGENT_CONNECTED)
    getCases.mockResolvedValue(CASES_FOUND)
    getSuites.mockResolvedValue(SUITES_ONE)
    getSuiteRuns.mockResolvedValue(RUN_TERMINAL)
  })

  it('四步按用户维度探测并打勾，③④共用一次探测', async () => {
    const { progress } = await setupProject()

    expect(progress.allDone.value).toBe(true)
    expect(progress.steps.agent).toEqual({ state: 'done', deviceName: 'DESKTOP-A' })
    expect(progress.steps.case.state).toBe('done')
    expect(progress.steps.suite.state).toBe('done')
    expect(progress.steps.report.state).toBe('done')

    expect(listAgents).toHaveBeenCalledWith(
      1, { user_id: 'me', page_size: 1 }, { silent: true })
    expect(getCases).toHaveBeenCalledWith(
      1, { created_by: 'me', page_size: 1 }, { silent: true })
    // 测试集列表只取一次，③④共享
    expect(getSuites).toHaveBeenCalledTimes(1)
    expect(getSuites).toHaveBeenCalledWith(
      1, { page: 1, page_size: 100 }, { silent: true })
    expect(getSuiteRuns).toHaveBeenCalledTimes(1)
    expect(getSuiteRuns).toHaveBeenCalledWith(
      10, { created_by: 'me', page_size: 100 }, { silent: true })
  })

  it('Agent 从未连接不打勾（打勾依据 last_heartbeat_at 非空）', async () => {
    listAgents.mockResolvedValue({
      data: { results: [{ id: 1, name: '新 Agent', last_heartbeat_at: null, host_info: {} }] },
    })

    const { progress } = await setupProject()

    expect(progress.steps.agent).toEqual({ state: 'todo', deviceName: '' })
    expect(progress.allDone.value).toBe(false)
  })

  it('无用例/无测试集时不打勾且不探测运行', async () => {
    getCases.mockResolvedValue({ data: { results: [], total: 0 } })
    getSuites.mockResolvedValue({ data: { results: [], total: 0 } })

    const { progress } = await setupProject()

    expect(progress.steps.case.state).toBe('todo')
    expect(progress.steps.suite.state).toBe('todo')
    expect(progress.steps.report.state).toBe('todo')
    expect(getSuiteRuns).not.toHaveBeenCalled()
  })

  it('③只看运行存在性（queued 也算），④不认非终态', async () => {
    getSuiteRuns.mockResolvedValue(RUN_QUEUED)

    const { progress } = await setupProject()

    expect(progress.steps.suite.state).toBe('done')
    expect(progress.steps.report.state).toBe('todo')
  })

  it('④只认终态且计数>0的运行', async () => {
    getSuiteRuns.mockResolvedValue({
      data: {
        results: [{ id: 99, status: 'success', pass_count: 0, fail_count: 0, blocked_count: 0 }],
        total: 1,
      },
    })

    const { progress } = await setupProject()

    expect(progress.steps.suite.state).toBe('done')
    expect(progress.steps.report.state).toBe('todo')
  })

  it('单步失败只影响该步，可单独重试', async () => {
    getCases.mockRejectedValue(new Error('network'))

    const { progress } = await setupProject()

    expect(progress.steps.case.state).toBe('error')
    expect(progress.steps.agent.state).toBe('done')
    expect(progress.steps.suite.state).toBe('done')

    getCases.mockResolvedValue(CASES_FOUND)
    await progress.retry('case')
    await flushPromises()

    expect(progress.steps.case.state).toBe('done')
  })

  it('打勾即锁：后续探测失败不回退已完成步', async () => {
    const { progress } = await setupProject()
    expect(progress.steps.case.state).toBe('done')

    getCases.mockRejectedValue(new Error('network'))
    await progress.reload()
    await flushPromises()

    expect(progress.steps.case.state).toBe('done')
  })

  it('无项目上下文时不发请求，四步保持未完成', async () => {
    const { progress } = await setupProject(null)

    expect(progress.steps.agent.state).toBe('todo')
    expect(progress.steps.case.state).toBe('todo')
    expect(progress.allDone.value).toBe(false)
    expect(listAgents).not.toHaveBeenCalled()
    expect(getCases).not.toHaveBeenCalled()
    expect(getSuites).not.toHaveBeenCalled()
  })

  it('测试集超过 100 个时按页取全，不丢第 101 个集的运行', async () => {
    getSuites.mockImplementation((projectId, params) => {
      if (params.page === 1) {
        return Promise.resolve({
          data: { results: Array.from({ length: 100 }, (_, i) => ({ id: i + 1 })), total: 101 },
        })
      }
      return Promise.resolve({ data: { results: [{ id: 101 }], total: 101 } })
    })

    const { progress } = await setupProject()

    expect(getSuites).toHaveBeenCalledTimes(2)
    expect(getSuites).toHaveBeenLastCalledWith(
      1, { page: 2, page_size: 100 }, { silent: true })
    expect(getSuiteRuns).toHaveBeenCalledTimes(101)
    expect(progress.steps.suite.state).toBe('done')
    expect(progress.steps.report.state).toBe('done')
  })

  it('单集请求失败按子请求隔离：已命中即判定完成', async () => {
    getSuites.mockResolvedValue({ data: { results: [{ id: 10 }, { id: 11 }], total: 2 } })
    getSuiteRuns.mockImplementation((suiteId) => {
      if (suiteId === 10) return Promise.reject(new Error('network'))
      return Promise.resolve(RUN_TERMINAL)
    })

    const { progress } = await setupProject()

    expect(progress.steps.suite.state).toBe('done')
    expect(progress.steps.report.state).toBe('done')
  })

  it('单集失败且从未命中时置 error，不误判为未完成', async () => {
    getSuites.mockResolvedValue({ data: { results: [{ id: 10 }, { id: 11 }], total: 2 } })
    getSuiteRuns.mockImplementation((suiteId) => {
      if (suiteId === 10) return Promise.reject(new Error('network'))
      return Promise.resolve(RUN_QUEUED)
    })

    const { progress } = await setupProject()

    expect(progress.steps.suite.state).toBe('done')
    expect(progress.steps.report.state).toBe('error')
  })

  it('首屏 100 轮无终态命中时做一次状态过滤兜底', async () => {
    getSuiteRuns.mockImplementation((suiteId, params) => {
      if (params.status) {
        return Promise.resolve({ data: { results: [RUN_TERMINAL.data.results[0]], total: 1 } })
      }
      return Promise.resolve({
        data: {
          results: Array.from({ length: 100 }, (_, i) => ({
            id: i + 1, status: 'queued', pass_count: 0, fail_count: 0, blocked_count: 0,
          })),
          total: 150,
        },
      })
    })

    const { progress } = await setupProject()

    expect(progress.steps.suite.state).toBe('done')
    expect(progress.steps.report.state).toBe('done')
    expect(getSuiteRuns).toHaveBeenCalledWith(
      10, { created_by: 'me', status: 'success,failed,partial', page_size: 1 },
      { silent: true })
  })
})
