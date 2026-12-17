import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import { ElButton, ElDialog, ElEmpty, ElSkeleton, ElTabPane, ElTabs } from 'element-plus'
import request from '@/api/request'
import { confirmImpact } from '@/utils/confirmImpact'

vi.mock('@/utils/confirmImpact', () => ({ confirmImpact: vi.fn() }))
import * as legacy from '@/api/platform'
import Workspace from '../Workspace.vue'

vi.mock('@/api/request', () => ({ default: { get: vi.fn(), post: vi.fn() } }))
vi.mock('@/api/platform', () => ({ list: vi.fn(), getRecord: vi.fn() }))

const root = '/mgmt/7/delivery/'
const sha = 'a'.repeat(40)
const repository = {
  id: 19, key: 'orders', gitlab_project_id: 42, branch_rules: ['release/*'], tag_rules: ['v*'],
  pipeline_ref: 'qa-ci', contract_path: 'spec/openapi.json', artifact_job: 'contract', artifact_path: 'out/openapi.json',
}
const environment = {
  id: 12, name: '订单测试环境', mode: 'ci', target: 'orders-qa', repository_id: 19,
  access_url: 'https://orders.qa.example.test', gitlab_environment: 'qa', auto_submit: true,
  responsible_id: 18, responsible_name: '宋同学', current_submission_id: 31, current_version: sha, active_uses: [],
}
const ready = {
  id: 31, title: '取消订单回归', environment_id: 12, status: 'ready', ref_type: 'tag', ref: 'v1.2.3',
  requested_sha: sha, actual_sha: sha, access_url: environment.access_url, pipeline_id: 59,
  pipeline_url: 'https://gitlab.example.test/orders/-/pipelines/59', deploy_job_url: 'https://gitlab.example.test/orders/-/jobs/84',
  changes: [{ sha, title: '修复取消订单规则' }],
}
const pending = { id: 32, environment_id: 12, title: '下一次送测', status: 'requested', ref_type: 'branch', ref: 'release/spring' }
const legacyRecord = { id: 90, name: '原有前端预发布', status: 'idle', target: 'staging', pending_change: {} }
const occupied = { id: 5, user: '林同学', task: '订单验收', manual: true, can_release: false }
let board, records, mounted

async function render(query = 'delivery=app', manage = true) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }] })
  await router.push(`/deployments?project=7${query ? `&${query}` : ''}`)
  const wrapper = mount(Workspace, { props: { current: { id: 7, can_manage: manage } }, global: { plugins: [router], components: { ElButton, ElDialog, ElEmpty, ElSkeleton, ElTabPane, ElTabs }, stubs: {
    ElDialog: { props: ['title'], template: '<section role="dialog" :aria-label="title"><slot /><slot name="footer" /></section>' },
    ElEmpty: true,
  } } })
  mounted.push(wrapper)
  await vi.dynamicImportSettled()
  await flushPromises()
  return { wrapper, router }
}
const button = (wrapper, text) => wrapper.findAll('button').find(node => node.text() === text)
async function click(wrapper, text) {
  await button(wrapper, text).trigger('click')
  await flushPromises()
}
async function submit(wrapper, selector) {
  await wrapper.get(selector).trigger('submit')
  await flushPromises()
}
const post = (path, data) => expect(request.post).toHaveBeenCalledWith(root + path, data, expect.objectContaining({ silent: true }))

beforeEach(() => {
  vi.resetAllMocks()
  confirmImpact.mockResolvedValue(true)
  mounted = []
  board = {
    manage: true, can_operate: true, repositories: [repository], approved_repositories: [{ key: 'orders', gitlab_project_id: 42, base_url: 'https://gitlab.example.test' }],
    approved_targets: [{ key: 'orders-qa', access_url: environment.access_url }], maintainers: [{ id: 18, name: '宋同学' }],
    environments: [{ ...environment }], submissions: [pending, ready], page: 1, total: 2, page_size: 25,
  }
  records = { 31: ready, 32: pending }
  request.get.mockImplementation(async (path) => ({ data: structuredClone(path === root ? board :
    path.includes('/expert/') ? { results: [] } : records[path.split('/').at(-2)]) }))
  request.post.mockResolvedValue({ data: {} })
  legacy.list.mockImplementation(async (_, kind) => ({ results: kind === 'deployments' ? [legacyRecord] : [], total: 1, editable: true }))
  legacy.getRecord.mockResolvedValue(legacyRecord)
})
afterEach(() => mounted.forEach(wrapper => wrapper.unmount()))

describe('应用测试环境', () => {
  it('defaults to the original workspace with its record deep link and switches via a project-scoped query', async () => {
    const { wrapper, router } = await render('record=90')
    expect(wrapper.get('h1').text()).toBe('自动部署')
    expect(wrapper.text()).toContain('原有前端预发布')
    expect(legacy.getRecord).toHaveBeenCalledWith(7, 'deployments', '90')
    expect(request.get).not.toHaveBeenCalled()
    const nav = wrapper.get('nav[aria-label="部署类型"]')
    expect(nav.get('a[aria-current="page"]').text()).toBe('前端预发布')
    await nav.findAll('a')[1].trigger('click')
    await flushPromises()
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(router.currentRoute.value.query).toMatchObject({ project: '7', delivery: 'app' })
    expect(wrapper.text()).not.toContain('原有前端预发布')
    expect(request.get).toHaveBeenCalledWith(root, expect.objectContaining({ params: { page: 1 } }))
    await nav.findAll('a')[0].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({ project: '7', record: '90' })
    expect(wrapper.text()).toContain('原有前端预发布')
  })

  it('reads an off-page submission and offers current ready versions to the contract workflow', async () => {
    board.submissions = [pending]
    const { wrapper } = await render('delivery=app&submission=31')
    expect(legacy.list).not.toHaveBeenCalled()
    expect(request.get).toHaveBeenCalledWith(`${root}submissions/31/`, expect.objectContaining({ silent: true }))
    expect(wrapper.text()).toContain('取消订单回归')
    expect(wrapper.text()).toContain('修复取消订单规则')
    expect(wrapper.text()).toContain(sha)
    expect(wrapper.get(`a[href="${new URL(ready.access_url).href}"]`).text()).toBe(ready.access_url)
    expect(wrapper.get(`a[href="${ready.deploy_job_url}"]`).text()).toContain('部署日志')
    expect(wrapper.get('a[href="/api-test?project=7&submission=31"]').text()).toBe('前往接口测试')
  })

  it('allows a project member to submit a ref and keeps deployment blocked while the environment is occupied', async () => {
    board.manage = false
    board.environments[0].active_uses = [occupied]
    request.post.mockResolvedValue({ data: pending })
    const { wrapper, router } = await render('delivery=app&submission=32')
    expect(button(wrapper, '触发部署').element.disabled).toBe(true)
    expect(button(wrapper, '添加环境')).toBeUndefined()
    expect(button(wrapper, '添加仓库')).toBeUndefined()
    expect(wrapper.text()).not.toContain('/webhook/')
    await click(wrapper, '创建送测单')
    const dialog = wrapper.get('[role="dialog"]')
    await dialog.get('select[name="ref_type"]').setValue('merge_request')
    expect(dialog.text()).toContain('合并请求编号')
    await dialog.get('input[name="ref"]').setValue(' 7 ')
    await dialog.get('input[name="title"]').setValue(' 权限回归 ')
    await dialog.get('input[name="module"]').setValue(' 订单 ')
    await submit(dialog, 'form')
    post('submissions/', { environment_id: 12, ref_type: 'merge_request', ref: '7', title: '权限回归', module: '订单' })
    expect(router.currentRoute.value.query.submission).toBe('32')
  })

  it('marks and releases a manual use on the current submission and respects can_release', async () => {
    board.manage = false
    board.environments[0].active_uses = [occupied, { id: 6, user: '接口运行人', task: '自动回归', manual: false, can_release: false }]
    request.post.mockImplementation(async (path) => {
      if (path.endsWith('/start-use/')) board.environments[0].active_uses.push({ id: 8, user: '当前成员', task: '补充回归', manual: true, can_release: true })
      if (path.endsWith('/end-use/')) board.environments[0].active_uses = board.environments[0].active_uses.filter(use => use.id !== 8)
      return { data: {} }
    })
    const { wrapper } = await render('delivery=app&submission=32')
    expect(wrapper.text()).toContain('林同学')
    expect(wrapper.text()).toContain('订单验收')
    expect(wrapper.text()).toContain('自动回归')
    expect(wrapper.text()).toContain('测试运行结束后自动释放')
    expect(button(wrapper, '释放占用')).toBeUndefined()
    await wrapper.get('input[name="task"]').setValue('补充回归')
    await submit(wrapper, 'form[aria-label="标记测试占用"]')
    post('submissions/31/start-use/', { task: '补充回归' })
    await click(wrapper, '释放占用')
    post('submissions/31/end-use/', { use_id: 8 })
    expect(wrapper.text()).not.toContain('补充回归')
  })

  it('blocks privileged deployment during an environment use and rechecks the server before making actions available', async () => {
    board.environments[0].active_uses = [{ ...occupied, can_release: true }]
    request.post.mockImplementation(async (path) => {
      if (path.endsWith('/end-use/')) board.environments[0].active_uses = []
      return { data: {} }
    })
    const { wrapper } = await render('delivery=app&submission=32')
    expect(button(wrapper, '触发部署').element.disabled).toBe(true)
    expect(wrapper.text()).toContain('占用期间暂停部署、版本登记和回滚')
    confirmImpact.mockResolvedValueOnce(false)
    await click(wrapper, '释放占用')
    expect(request.post).not.toHaveBeenCalled()
    await click(wrapper, '释放占用')
    expect(button(wrapper, '触发部署').element.disabled).toBe(false)
    confirmImpact.mockResolvedValueOnce(false)
    await click(wrapper, '触发部署')
    expect(request.post).toHaveBeenCalledTimes(1)
    await click(wrapper, '触发部署')
    post('submissions/32/trigger/', {})
  })

  it.each([
    ['build_failed', 'build', '构建失败'],
    ['migration_failed', 'migration', '数据库迁移失败'],
    ['not_ready', 'readiness', '就绪检查失败'],
    ['version_mismatch', 'version', '版本不匹配'],
  ])('shows %s on the relevant stage and keeps the ready link unavailable', async (status, stage, label) => {
    records[31] = { ...ready, status, message: '服务返回的诊断信息' }
    const { wrapper } = await render('delivery=app&submission=31')
    expect(wrapper.get(`[data-stage="${stage}"]`).text()).toContain(label)
    expect(wrapper.text()).toContain('服务返回的诊断信息')
    expect(wrapper.find('a[href^="/api-test"]').exists()).toBe(false)
  })

  it('recovers an ambiguous trigger with a pipeline ID and does not offer a duplicate trigger', async () => {
    records[32] = { ...pending, status: 'pipeline_unconfirmed' }
    const { wrapper } = await render('delivery=app&submission=32')
    expect(button(wrapper, '触发部署')).toBeUndefined()
    expect(wrapper.text()).toContain('在 GitLab 核对流水线')
    await wrapper.get('input[name="pipeline_id"]').setValue('67')
    await submit(wrapper, 'form[aria-label="恢复流水线状态"]')
    post('submissions/32/refresh/', { pipeline_id: 67 })
  })

  it('registers an observed package version and rolls back from the current submission after consent', async () => {
    board.environments[0] = { ...environment, mode: 'package', repository_id: null, current_submission_id: 31, current_version: 'orders-1.2.3' }
    records[31] = { ...ready, actual_sha: 'orders-1.2.3', requested_sha: 'orders-1.2.3', ref_type: 'delivery', ref: 'orders-1.2.3' }
    records[32] = { ...pending, ref_type: 'delivery', ref: 'orders-1.2.4' }
    request.post.mockImplementation(async (path) => {
      if (path.endsWith('/register/')) {
        records[32] = { ...records[32], actual_sha: 'orders-1.2.4', requested_sha: 'orders-1.2.4', status: 'ready', rollback_targets: [records[31]] }
        Object.assign(board.environments[0], { current_submission_id: 32, current_version: 'orders-1.2.4' })
      }
      if (path.endsWith('/rollback/')) return { data: (records[33] = { ...records[31], id: 33 }) }
      return { data: records[32] }
    })
    const { wrapper, router } = await render('delivery=app&submission=32')
    expect(button(wrapper, '触发部署')).toBeUndefined()
    await click(wrapper, '登记版本')
    await wrapper.get('input[name="actual_version"]').setValue('orders-1.2.4')
    await submit(wrapper, 'form[aria-label="登记实际版本"]')
    post('submissions/32/register/', { actual_version: 'orders-1.2.4' })
    await router.push(`/deployments?project=7&delivery=app&submission=31`)
    await flushPromises()
    expect(wrapper.find('a[href^="/api-test"]').exists()).toBe(false)
    await router.push(`/deployments?project=7&delivery=app&submission=32`)
    await flushPromises()
    await click(wrapper, '回滚应用版本')
    expect(wrapper.text()).toContain('应用版本')
    expect(wrapper.text()).toContain('数据库结构和数据不会随应用版本回滚')
    expect(button(wrapper, '确认回滚').element.disabled).toBe(true)
    await wrapper.get('select[name="target_submission_id"]').setValue('31')
    await wrapper.get('input[name="confirm_data_limit"]').setValue(true)
    await submit(wrapper, 'form[aria-label="回滚确认"]')
    post('submissions/32/rollback/', { target_submission_id: 31, confirm_data_limit: true })
    expect(router.currentRoute.value.query.submission).toBe('33')
  })

  it('edits allowlisted repository and environment data without exposing secret fields', async () => {
    const { wrapper } = await render()
    expect(wrapper.text()).toContain(`${window.location.origin}/api/v1${root}repositories/19/webhook/`)
    expect(wrapper.text()).toContain(`${window.location.origin}/api/v1${root}repositories/19/callback/`)
    await click(wrapper, '编辑仓库')
    let dialog = wrapper.get('[role="dialog"]')
    expect(dialog.get('select[name="key"]').element.value).toBe('orders')
    expect(dialog.find('input[type="password"]').exists()).toBe(false)
    await dialog.get('textarea[name="branch_rules"]').setValue('release/*\n support/* \n')
    await submit(dialog, 'form')
    const { gitlab_project_id, ...payload } = repository
    post('repositories/', { ...payload, branch_rules: ['release/*', 'support/*'] })
    await click(wrapper, '编辑环境')
    dialog = wrapper.get('[role="dialog"]')
    expect(dialog.get('select[name="target"]').element.value).toBe('orders-qa')
    expect(dialog.get('select[name="responsible_id"]').element.value).toBe('18')
    await submit(dialog, 'form')
    post('environments/', { id: 12, name: '订单测试环境', target: 'orders-qa', mode: 'ci', repository_id: 19, gitlab_environment: 'qa', auto_submit: true, responsible_id: 18 })
  })

  it('lets a project member refresh a submission without access to connection settings', async () => {
    board.manage = false
    const { wrapper } = await render('delivery=app&submission=31')
    expect(button(wrapper, '刷新送测状态')).toBeDefined()
    await click(wrapper, '刷新环境')
    expect(request.get.mock.calls.filter(([path]) => path.startsWith(root))).toHaveLength(4)
    expect(request.post).not.toHaveBeenCalled()
  })

  it('releases a manual use against its recorded submission even after the current version is cleared', async () => {
    board.environments[0] = { ...environment, current_submission_id: null, current_version: '', active_uses: [
      { ...occupied, can_release: true, submission_id: 29 },
    ] }
    const { wrapper } = await render()
    await click(wrapper, '释放占用')
    post('submissions/29/end-use/', { use_id: 5 })
  })

  it('offers recovery only for the latest confirmed failure, not a historical failure', async () => {
    records[31] = { ...ready, status: 'version_mismatch', actual_sha: 'unexpected', rollback_targets: [{ id: 26, requested_sha: 'b'.repeat(40) }] }
    Object.assign(board.environments[0], { current_submission_id: null, current_version: '', changing_submission_id: 31 })
    const { wrapper } = await render('delivery=app&submission=31')
    await click(wrapper, '回滚应用版本')
    expect(wrapper.get('form[aria-label="回滚确认"]').text()).toContain('unexpected')
    expect(wrapper.find('a[href*="/api-test"]').exists()).toBe(false)
    await wrapper.get('select[name="target_submission_id"]').setValue('26')
    await wrapper.get('input[name="confirm_data_limit"]').setValue(true)
    await submit(wrapper, 'form[aria-label="回滚确认"]')
    post('submissions/31/rollback/', { target_submission_id: 26, confirm_data_limit: true })
    board.environments[0].changing_submission_id = 32
    await click(wrapper, '刷新环境')
    expect(button(wrapper, '回滚应用版本')).toBeUndefined()
    expect(wrapper.find('form[aria-label="回滚确认"]').exists()).toBe(false)
  })

  it('lets a maintainer select a verified rollback target without finding the record on the current page', async () => {
    records[31] = { ...ready, rollback_targets: [{ id: 26, title: '上一版', requested_sha: 'b'.repeat(40) }] }
    const { wrapper } = await render('delivery=app&submission=31')
    await click(wrapper, '回滚应用版本')
    expect(wrapper.get('select[name="target_submission_id"]').text()).toContain('上一版')
    await wrapper.get('select[name="target_submission_id"]').setValue('26')
    await wrapper.get('input[name="confirm_data_limit"]').setValue(true)
    await submit(wrapper, 'form[aria-label="回滚确认"]')
    post('submissions/31/rollback/', { target_submission_id: 26, confirm_data_limit: true })
  })

  it('allows a member to trigger an available test environment', async () => {
    board.manage = false
    const { wrapper } = await render('delivery=app&submission=32')
    expect(button(wrapper, '添加环境')).toBeUndefined()
    await click(wrapper, '触发部署')
    post('submissions/32/trigger/', {})
  })

  it('renders archived projects for browsing and blocks member writes', async () => {
    board.manage = false
    board.archived = true
    board.environments[0].active_uses = [{ ...occupied, can_release: true }]
    const { wrapper } = await render('delivery=app&submission=31')
    expect(wrapper.text()).toContain('项目已归档')
    expect(button(wrapper, '创建送测单').element.disabled).toBe(true)
    expect(button(wrapper, '释放占用').element.disabled).toBe(true)
    expect(button(wrapper, '标记测试占用').element.disabled).toBe(true)
    expect(wrapper.find('a[href^="/api-test"]').exists()).toBe(false)
  })

  it('blocks actions on an unapproved environment but still allows configuration and viewing its history', async () => {
    board.environments[0].approved = false
    const { wrapper } = await render('delivery=app&submission=32')
    expect(wrapper.text()).toContain('接入目标待核对')
    expect(wrapper.find('[aria-label="送测详情"]').text()).toContain('下一次送测')
    expect(button(wrapper, '创建送测单').element.disabled).toBe(true)
    expect(button(wrapper, '触发部署').element.disabled).toBe(true)
    expect(button(wrapper, '编辑环境').element.disabled).toBe(false)
  })

  it('does not offer the contract workflow when a ready record lacks a verified version', async () => {
    records[31] = { ...ready, requested_sha: '', actual_sha: '' }
    const { wrapper } = await render('delivery=app&submission=31')
    expect(wrapper.find('a[href^="/api-test"]').exists()).toBe(false)
  })

  it('ignores an in-flight detail response after the user opens another record', async () => {
    let resolveEarlier
    request.get.mockImplementation(async (path) => {
      if (path.endsWith('/submissions/31/')) return new Promise(resolve => { resolveEarlier = resolve })
      return { data: structuredClone(path === root ? board : records[32]) }
    })
    const { wrapper } = await render('delivery=app&submission=31')
    await click(wrapper, '下一次送测')
    resolveEarlier({ data: ready })
    await flushPromises()
    expect(wrapper.get('[aria-label="送测详情"] h2').text()).toBe('下一次送测')
  })

  it('pages submission history without losing an existing deep link', async () => {
    board.total = 26
    const { wrapper, router } = await render('delivery=app&submission=31')
    board = { ...board, page: 2, submissions: [{ ...pending, id: 29, title: '上一批次' }] }
    await click(wrapper, '下一页')
    expect(request.get).toHaveBeenCalledWith(root, expect.objectContaining({ params: { page: 2 } }))
    expect(wrapper.text()).toContain('上一批次')
    expect(router.currentRoute.value.query.submission).toBe('31')
  })
})
