import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { useUserStore } from '@/stores/user'
import { workspace, workLog, taskWorkLogs } from '@/api/platform'
import ProjectWorkbench from '../ProjectWorkbench.vue'
import { dayKey } from '../workbench'

vi.mock('@/api/platform', () => ({ workspace: vi.fn(), workLog: vi.fn(), taskWorkLogs: vi.fn(),
  createWorkLog: vi.fn(), updateWorkLog: vi.fn(), newRequestKey: vi.fn() }))

const today = dayKey(new Date())
const ownProject = { id: 1, name: '成员项目' }, external = { id: 2, name: '跨项目进度' }
const me = { id: 7, username: '主管', role: 'supervisor' }, peer = { id: 8, name: '同事' }
const tasks = [
  { id: 11, title: '本人可办任务', project_id: 1, person_id: 7, can_record: true },
  { id: 12, title: '成员项目只读任务', project_id: 1, person_id: 8, can_record: false },
  { id: 21, title: '跨项目历史任务', project_id: 2, person_id: 7, can_record: false },
].map(t => ({ ...t, stage: 'system', status: 'pending', owner: t.person_id === 7 ? '主管' : '同事' }))
const rows = tasks.map(t => ({ id: t.id + 100, project_id: t.project_id, project_name: t.project_id === 1 ? ownProject.name : external.name,
  task_id: t.id, task: t.title, stage: t.stage, work_date: today, person_id: t.person_id, person: t.owner,
  hours: '1.00', content: `记录 ${t.id}`, outcome: '完成检查', can_edit: t.can_record, version: 1 }))
const result = { people: [{ id: 7, name: '主管' }, peer], team: true, project_options: [ownProject, external],
  writable_project_ids: [1], rows, tasks, total: rows.length, projects: [], blockers: [], events: [], metrics: {},
  daily: [], trend: {}, task_states: {}, people_counts: [], calendar_rows: [], calendar_total: 0 }
const dialog = { props: ['title'], template: '<section role="dialog" :aria-label="title"><slot /></section>' }
let wrapper
async function start(query = { tab: 'records' }, props = {}) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:pathMatch(.*)*', component: ProjectWorkbench }] })
  await router.push({ path: '/workspace', query })
  const pinia = createPinia(), store = useUserStore(pinia)
  store.user = me
  wrapper = mount(ProjectWorkbench, { props: { projects: [ownProject, { id: 3, name: '受控目录' }], ...props },
    global: { plugins: [pinia, router], stubs: { ElDialog: dialog } } })
  await flushPromises()
  return { router, store }
}
function button(label, root = wrapper) {
  const found = root.findAll('button').find(b => b.text() === label)
  expect(found, `按钮 ${label}`).toBeDefined()
  return found
}
function field(label) {
  return wrapper.get('[role="dialog"]').findAll('label').find(el => el.text().startsWith(label)).get('select')
}
beforeEach(() => {
  vi.resetAllMocks()
  workspace.mockResolvedValue(result)
  workLog.mockImplementation(async (project, id) => rows.find(r => r.project_id === project && r.id === id))
  taskWorkLogs.mockImplementation(async (project, id) => ({ task: tasks.find(t => t.project_id === project && t.id === id), rows: [], total: 0 }))
})
afterEach(() => wrapper?.unmount())

describe('工作台读取范围与办理入口', () => {
  it('工作记录深链打开具体来源，关闭后保留记录页的项目范围', async () => {
    const {router} = await start({tab:'records',project:'1',record:String(rows[0].id)})
    expect(workLog).toHaveBeenCalledWith(1, rows[0].id)
    expect(wrapper.get('[role="dialog"]').text()).toContain(rows[0].content)
    await button('关闭',wrapper.get('[role="dialog"]')).trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query).toEqual({tab:'records',project:'1'})
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  })

  it('离开来源深链时忽略尚未返回的旧记录', async () => {
    let finish
    workLog.mockImplementationOnce(() => new Promise(resolve => {finish = resolve}))
    const {router} = await start({tab:'records',project:'1',record:String(rows[0].id)})
    await router.replace({query:{tab:'records',project:'1'}})
    finish(rows[0]); await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  })

  it('defaults to visible team progress and keeps a personal filter available', async () => {
    await start({ tab: 'workspace' })
    const person = wrapper.get('select[aria-label="人员"]')
    expect(person.element.value).toBe('all')
    await person.setValue(String(me.id))
    await flushPromises()
    expect(workspace.mock.calls.at(-1)[0].person).toBe(String(me.id))
  })

  it('保留主管可见的历史任务名，在来源已移除时只显示文本', async () => {
    workspace.mockResolvedValue({...result, rows:[{...rows[0],task:'历史交付',task_id:null,pm_task_id:''}]})
    await start()
    const cell = wrapper.get('tbody tr').findAll('td')[3]
    expect(cell.text()).toContain('历史交付')
    expect(cell.find('button').exists()).toBe(false)
  })

  it('更正他人记录时保留原待办，仅列同一项目中属于记录人的其他待办及交付', async () => {
    const entry = {...rows[1], task_id:13, task:'原先关联的待办', can_edit:true}
    const pm = {id:'peer-delivery', title:'该记录人的交付', pm:true, project_id:1, person_id:8, stage:'system', can_record:false}
    workspace.mockResolvedValue({...result, rows:[entry], pm_tasks:[pm, {...pm, id:'elsewhere', project_id:2, title:'别的项目交付'}]})
    workLog.mockResolvedValue(entry)
    await start()
    await button(entry.content).trigger('click'); await flushPromises()
    await button('更正记录').trigger('click'); await flushPromises()
    expect(field('关联任务').element.value).toBe('13')
    expect(field('关联任务').findAll('option').map(o => o.text())).toEqual([
      '请选择任务或明确不关联','不关联任务','原先关联的待办','成员项目只读任务','该记录人的交付',
    ])
  })

  it('从工作台查看交付进度，回到对应阶段与交付任务并可登记过程', async () => {
    const delivery = { id: 'delivery-7', pm_task_id: 'delivery-7', pm: true, project_id: 1, project_name: ownProject.name,
      title: '复核配置交付', stage: 'configuration', person_id: 7, status: 'review', can_record: true, can_review: false }
    const stage = {key:'configuration', done:0, total:1, percent:0, applicable:true, status:'PLANNED'}
    const peerDelivery = {...delivery, id:'delivery-8', title:'同事的阶段任务', person_id:peer.id}
    workspace.mockResolvedValue({...result, pm_tasks:[delivery, peerDelivery], pm_reviews:[delivery], pm_review_count:1,
      projects:[{...ownProject, percent:100, stages:[], delivery:{total:1,done:0,percent:0}, delivery_stages:[stage]}]})
    const {router} = await start({project:'1'})
    expect(wrapper.get('.wb-progress').text()).toContain('交付任务完成率')
    await wrapper.get('.wb-stages button').trigger('click')
    expect(wrapper.get('[role="dialog"]').text()).toContain(peerDelivery.title)
    const openStage = wrapper.get('[role="dialog"] a')
    expect(openStage.attributes('href')).toContain('stage=config')
    expect(openStage.attributes('href')).toContain('tab=overview')
    await button(delivery.title).trigger('click'); await flushPromises()
    expect(router.currentRoute.value).toMatchObject({path:'/project-management',query:{project:'1',stage:'config',tab:'tasks',item:'delivery-7'}})
    await router.push('/workspace?project=1'); await flushPromises()
    await button('新增工作记录').trigger('click'); await flushPromises()
    await field('所属阶段').setValue('configuration')
    expect(field('关联任务').text()).toContain(delivery.title)
    expect(taskWorkLogs).not.toHaveBeenCalled()
  })

  it('waits for write access before consuming a record shortcut', async () => {
    let finish
    workspace.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const { router } = await start({ project: '1', intent: 'record' })
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    finish(result)
    await flushPromises()
    expect(wrapper.get('[role="dialog"]').attributes('aria-label')).toBe('自然语言记录工作')
    expect(router.currentRoute.value.query.intent).toBeUndefined()
  })

  it('explains an unavailable record shortcut in a read-only project', async () => {
    await start({ project: '2', intent: 'record' })
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.get('.wb-callout[role="status"]').text()).toContain('只读')
  })

  it('does not show zero metrics when the overview could not be loaded', async () => {
    workspace.mockRejectedValueOnce(new Error('network unavailable'))
    await start({ project: '1' })
    expect(wrapper.get('[role="alert"]').text()).toContain('工作台加载失败')
    expect(wrapper.get('[role="tabpanel"]').text()).not.toContain('有效工作记录')
    await button('重试').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="tabpanel"]').text()).toContain('有效工作记录')
  })

  it('stores stage changes in the URL and clears them on reset', async () => {
    const { router } = await start({ project: '1', stage: 'system' })
    await wrapper.get('select[aria-label="测试阶段"]').setValue('acceptance')
    await flushPromises()
    expect(router.currentRoute.value.query.stage).toBe('acceptance')
    await button('重置').trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.stage).toBeUndefined()
  })

  it.each([false, true])('exports the selected voided-record filter (%s) in one request', async (includeVoided) => {
    const { router } = await start({ project: '1', tab: 'records' })
    if (includeVoided) {
      await wrapper.get('input[type="checkbox"]').setValue(true)
      await flushPromises()
    }
    const selected = includeVoided ? [rows[0], rows[1], { ...rows[0], id: 909, voided_at: today }] : [rows[0], rows[1]]
    workspace.mockResolvedValueOnce({ rows: selected, total: selected.length })
    const files = []
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const url = vi.spyOn(URL, 'createObjectURL').mockImplementation(blob => { files.push(blob); return 'blob:fixture' })
    try {
      workspace.mockClear()
      await router.replace({ query: { ...router.currentRoute.value.query, intent: 'export' } })
      await flushPromises()
      expect(workspace.mock.calls.map(([q]) => [q.export, q.voided])).toEqual([['1', includeVoided ? '1' : '']])
      expect(click).toHaveBeenCalledOnce()
      const dump = JSON.parse(await files[0].text())
      expect(dump.work_logs.map(row => row.id)).toEqual(selected.map(row => row.id))
    } finally { url.mockRestore(); click.mockRestore() }
  })

  it('导出进行中切换阶段时丢弃旧范围的文件', async () => {
    const { router } = await start({ project: '1', tab: 'records' })
    let finish
    workspace.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    const url = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:fixture')
    try {
      await router.replace({ query: { ...router.currentRoute.value.query, intent: 'export' } })
      await flushPromises()
      await wrapper.get('select[aria-label="测试阶段"]').setValue('system')
      await flushPromises()
      finish({ rows, total: rows.length })
      await flushPromises()
      expect(click).not.toHaveBeenCalled()
    } finally { url.mockRestore(); click.mockRestore() }
  })

  it.each([
    [rows.slice(1), rows.length], [[rows[0], rows[0]], 2], [[{ ...rows[0], id: undefined }], 1],
    [[rows[1]], 1], [[rows[2]], 1], [[{ ...rows[0], voided_at: today }], 1],
  ])('导出响应的数量、标识或数据范围不符时不生成文件 %#', async (exported, total) => {
    const { router } = await start({ project: '1', tab: 'records' })
    await wrapper.get('select[aria-label="人员"]').setValue(String(me.id))
    await flushPromises()
    workspace.mockResolvedValueOnce({ rows: exported, total })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    try {
      await router.replace({ query: { ...router.currentRoute.value.query, intent: 'export' } })
      await flushPromises()
      expect(wrapper.get('[role="status"]').text()).toContain('导出数据不完整')
      expect(click).not.toHaveBeenCalled()
    } finally { click.mockRestore() }
  })

  it('翻页失败保留已读记录并重试原页', async () => {
    workspace.mockResolvedValueOnce({ ...result, rows: [rows[0]] })
    await start()
    workspace.mockRejectedValueOnce(new Error('断线'))
    await button('加载更多').trigger('click')
    await flushPromises()
    expect(wrapper.get('tbody').text()).toContain(rows[0].content)
    expect(wrapper.get('[role="alert"]').text()).toContain('重试')
    workspace.mockResolvedValueOnce({ ...result, rows: rows.slice(1) })
    await button('重试').trigger('click')
    await flushPromises()
    expect(workspace.mock.calls.map(([query]) => query.page)).toEqual([1, 2, 2])
    expect(wrapper.findAll('tbody tr')).toHaveLength(rows.length)
  })

  it('工作草稿限于当前项目，切回时可继续填写', async () => {
    await start({ project: '1' })
    await button('快速记录').trigger('click')
    await wrapper.get('textarea[aria-label="工作记录原文"]').setValue('成员项目的未提交记录')
    await wrapper.get('select[aria-label="项目"]').setValue('2')
    await flushPromises()
    expect(wrapper.get('textarea[aria-label="工作记录原文"]').element.value).toBe('')
    await wrapper.get('select[aria-label="项目"]').setValue('1')
    await flushPromises()
    expect(wrapper.get('textarea[aria-label="工作记录原文"]').element.value).toBe('成员项目的未提交记录')
  })

  it('从进度接口而非项目成员目录列出可筛选项目，直接进入跨项目只读页面', async () => {
    workspace.mockResolvedValue({ ...result, rows: [rows[2]], tasks: [tasks[2]], total: 1 })
    await start({ tab: 'records', project: '2' }, { invalidProject: true })
    expect(workspace).toHaveBeenCalledWith(expect.objectContaining({ project: '2' }))
    const project = wrapper.get('select[aria-label="项目"]')
    expect(project.findAll('option').map(o => o.text())).toEqual(['全部可查看项目', '成员项目', '跨项目进度'])
    expect(project.element.value).toBe('2')
    expect(button('新增工作记录').element.disabled).toBe(true)
    expect(wrapper.get('tbody').text()).toContain('记录 21')
    await wrapper.get('select[aria-label="人员"]').setValue('all')
    await flushPromises()
    expect(workspace).toHaveBeenLastCalledWith(expect.objectContaining({ person: 'all', project: '2' }))
  })

  it('即使有其他可写项目，只读任务也不能预填记录或进入本人办理', async () => {
    await start()
    expect(button('新增工作记录').element.disabled).toBe(false)
    for (const task of tasks.slice(1)) {
      await button(task.title).trigger('click'); await flushPromises()
      const detail = wrapper.get('[role="dialog"]')
      expect(button('记录进展', detail).element.disabled).toBe(true)
      expect(detail.text()).not.toContain('打开关联待办')
      await button('关闭', detail).trigger('click')
    }
    await button(tasks[0].title).trigger('click'); await flushPromises()
    await button('记录进展').trigger('click')
    expect(field('所属项目').element.value).toBe('1')
    expect(field('关联任务').element.value).toBe('11')
    expect(field('所属项目').text()).not.toContain('跨项目进度')
    expect(field('关联任务').text()).not.toContain('成员项目只读任务')
  })

  it('表格和详情逐行使用 can_edit，主管不能更正其他人的只读记录', async () => {
    await start()
    const actions = wrapper.findAll('tbody tr').map(r => r.findAll('td').at(-1).text())
    expect(actions).toEqual(['查看 / 更正', '查看', '查看'])
    for (const [index, row] of rows.entries()) {
      await button(row.content).trigger('click'); await flushPromises()
      const detail = wrapper.get('[role="dialog"]')
      const labels = detail.findAll('button').map(b => b.text())
      expect(labels.includes('更正记录')).toBe(index === 0)
      expect(labels.includes('作废')).toBe(index === 0)
      await button('关闭', detail).trigger('click')
    }
  })

  it('切换成测试人员立即清除主管筛选、多余人员、已打开详情和上个账号的记录', async () => {
    const { store } = await start()
    await wrapper.get('select[aria-label="人员"]').setValue('all'); await flushPromises()
    await button(rows[2].content).trigger('click'); await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(true)
    const mine = { ...result, team: false, people: [peer], project_options: [ownProject], rows: [rows[1]], tasks: [tasks[1]], total: 1 }
    let finish
    workspace.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    store.user = { id: peer.id, username: peer.name, role: 'tester' }; await flushPromises()
    expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
    expect(wrapper.text()).not.toContain(rows[2].content)
    expect(wrapper.get('select[aria-label="人员"]').text()).not.toContain('全部可查看人员')
    expect(workspace).toHaveBeenLastCalledWith(expect.objectContaining({ person: '' }))
    finish(mine); await flushPromises()
    expect(wrapper.get('select[aria-label="人员"]').findAll('option')).toHaveLength(1)
    expect(wrapper.get('tbody').text()).toContain(rows[1].content)
  })
})

it('仅本人可写的开放阶段交付进入工作台，记录进展时自动关联并可直接打开对应项目任务', async () => {
  const pm = { ...tasks[0], id:'pm-1', pm_task_id:'pm-1', pm:true, project_name:ownProject.name }
  workspace.mockResolvedValue({ ...result, projects:[{...ownProject,
    delivery_stages:[{key:'system',applicable:true,status:'PLANNED'}, {key:'delivery',applicable:true,status:'COMPLETED'}]}],
    pm_tasks:[pm, pm, {...pm,id:'locked',stage:'delivery'}, {...pm,id:'read',can_record:false},
      {...pm,id:'peer',person_id:8}, {...pm,id:'other',project_id:2}] })
  const {router} = await start({})
  expect(wrapper.get('.delivery-head span').text()).toBe('1')
  await wrapper.get('.delivery-record').trigger('click')
  expect(wrapper.get('.wb-linked').text()).toContain(pm.title)
  expect(field('所属项目').element.value).toBe('1')
  expect(field('所属阶段').element.value).toBe('system')
  expect(field('关联任务').element.value).toBe('pm-1')
  await wrapper.get('.delivery-title').trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.query).toMatchObject({project:'1',tab:'tasks',stage:'system',item:'pm-1'})
})

it('工作记录、日历和分析使用紧凑页头，工作节奏仍可展开', async () => {
  const { router } = await start()
  expect(wrapper.get('.wb-heading h1').text()).toBe('工作记录')
  const charts = wrapper.get('.wb-rhythm-details')
  expect(charts.element.open).toBe(false)
  await charts.get('summary').trigger('click')
  expect(charts.element.open).toBe(true)
  for (const [tab, title] of [['calendar','工作日历'], ['analytics','数据分析']]) {
    await router.push({path:'/workspace', query:{tab}})
    await flushPromises()
    expect(wrapper.get('.wb-heading h1').text()).toBe(title)
    expect(wrapper.find('.wb-prism').exists()).toBe(false)
  }
})

it('项目总览直接打开今日日历，切换后保留项目范围并收起场景', async () => {
  const { router } = await start({ project:'1' })
  expect(wrapper.find('.wb-heading .workspace-wave').exists()).toBe(true)
  await wrapper.get('.resize-hero').trigger('click')
  expect(wrapper.get('.resize-hero').attributes('aria-expanded')).toBe('false')
  expect(wrapper.get('.wb-heading').classes()).toContain('compact-hero')
  await button('今日日历').trigger('click')
  await flushPromises()
  expect(router.currentRoute.value.query).toMatchObject({ project:'1', tab:'calendar' })
  expect(wrapper.find('.wb-heading .workspace-wave').exists()).toBe(false)
  expect(wrapper.get('.date-rail [aria-pressed=true]').classes()).toContain('current')
})

it('首屏沿用列表风险顺序，归档不占入口，无异常时不显示链接', async () => {
  const normal = { id:1, name:'无异常' }
  const risk = { id:2, name:'在测平台', current_phase_info:{ name:'系统测试', node_name:'签署', risk_level:'critical' } }
  workspace.mockResolvedValueOnce({ ...result, projects:[normal, { ...risk, id:3, name:'归档项目', archived:true }, risk] })
  await start({})
  const link = wrapper.get('.priority-link')
  expect(link.text()).toContain('在测平台')
  expect(link.text()).toContain('签署')
  expect(link.attributes('href')).toBe(wrapper.get('.wb-summary-risk a').attributes('href'))
  await button('快速记录').trigger('click')
  expect(wrapper.find('.priority-link').exists()).toBe(false)
  wrapper.unmount()
  await start({})
  expect(wrapper.find('.priority-link').exists()).toBe(false)
})
