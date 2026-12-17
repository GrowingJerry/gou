import { beforeEach, describe, it, expect, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import domain from '../../../../../backend/apps/test_mgmt/pm_engine/domain.cjs'
import ProjectWorkspace from '../ProjectWorkspace.vue'
import { linkedTaskLocation, platformLocation, sourceKind, workflowRoute } from '../pmRoutes'
import { workspace, workLog } from '@/api/platform'
import { loadWorkflow, sendWorkflow } from '@/api/projectWorkflow'

vi.mock('@/api/platform', () => ({workspace:vi.fn(), workLog:vi.fn()}))
vi.mock('@/api/projectWorkflow', () => ({loadWorkflow:vi.fn(), backupWorkflow:vi.fn(), sendWorkflow:vi.fn(), restoreWorkflow:vi.fn(), workflowFile:vi.fn()}))
const response = {model:{projects:[], personalTodos:[], worklogs:[], audit:[]},actor:{id:'u1',name:'测试',projectRoles:{}}}
async function start(path) {
  const router = createRouter({history:createMemoryHistory(),routes:[{path:'/:pathMatch(.*)*',component:ProjectWorkspace}]})
  await router.push(path)
  const wrapper = mount({template:'<main><router-view /></main>'}, {global:{plugins:[router]}})
  await flushPromises(); return {wrapper,router}
}
beforeEach(() => {
  vi.resetAllMocks()
})
describe('站内待办', () => {
  it.each(['/my-todos','/workspace?tab=todos'])('在 %s 显示收件箱，无邮件通知偏好', async path => {
    loadWorkflow.mockResolvedValue(response)
    const {wrapper} = await start(path)
    expect(wrapper.text()).toContain('暂无待处理事项')
    expect(wrapper.text()).not.toContain('邮件通知')
    expect(wrapper.find('.notification-preferences').exists()).toBe(false)
  })
})

describe('真实项目和待办入口', () => {
  it('读取失败时可重试，空收件箱无需选择项目且可返回项目列表', async () => {
    loadWorkflow.mockRejectedValueOnce(new Error('服务暂不可用')).mockResolvedValue(response)
    const {wrapper,router} = await start('/my-todos')
    expect(wrapper.get('[role=alert]').text()).toContain('服务暂不可用')
    await wrapper.get('button').trigger('click'); await flushPromises()
    expect(wrapper.find('#todo-project').exists()).toBe(true)
    expect(wrapper.text()).toContain('暂无待处理事项')
    await router.push('/project-management'); await flushPromises()
    expect(wrapper.findAll('.stat-card')).toHaveLength(4)
    expect(loadWorkflow).toHaveBeenCalledTimes(2); wrapper.unmount()
  })
  it('区分旧计划/本人待办详情和新阶段交付标签；保留原型返回路径', () => {
    expect(sourceKind({path:'/project-management',query:{project:'7',tab:'plans',record:'3'}})).toBe('plans')
    expect(sourceKind({path:'/my-todos',query:{project:'7',record:'3'}})).toBe('todos')
    const route = platformLocation('#/project/7?stage=config&tab=tasks')
    expect(sourceKind(route)).toBeNull();expect(workflowRoute(route)).toMatchObject({page:'project',projectId:'7',stageKey:'config',tab:'tasks'})
    expect(workflowRoute({path:'/my-todos',query:{project:'7'}})).toMatchObject({page:'tasks',projectId:'7'})
    expect(sourceKind({path:'/workspace',query:{project:'7',tab:'todos'}})).toBeNull()
    expect(workflowRoute({path:'/workspace',query:{tab:'todos'}})).toMatchObject({page:'tasks',projectId:null,tab:'todos'})
    expect(platformLocation('#/workspace?project=7&tab=calendar&stage=third')).toEqual({path:'/workspace',query:{project:'7',tab:'calendar',stage:'third_party'}})
  })
  it('工作记录回到真实关联任务；项目收尾不伪造所属阶段', async () => {
    expect(linkedTaskLocation({project_id:7,task_id:3})).toEqual({path:'/my-todos',query:{project:'7',record:'3'}})
    const dest = linkedTaskLocation({project_id:7,stage:'project',pm_task_id:'T007'})
    expect(dest.query.stage).toBeUndefined()
    loadWorkflow.mockResolvedValue({...response, model:{...response.model, projects:[{id:'7', name:'示例项目', stages:[], tasks:[{id:'T007',title:'归档复查',stageId:null,status:'TODO'}]}]}})
    const {wrapper} = await start(dest)
    expect(wrapper.get('[role=dialog]').text()).toContain('归档复查');expect(wrapper.get('[role=dialog]').text()).toContain('项目收尾')
    wrapper.unmount()
  })
  it('保留阶段选择器的阅读位置，并在其他来源和跨项目导航时回到页首', async () => {
    const projects = ['7','8'].map(id => domain.createProject({name:'项目' + id},id,'2026-01-01T00:00:00Z'))
    const actor = {...response.actor, role:'SUPERVISOR', projectRoles:{7:'SUPERVISOR',8:'SUPERVISOR'}}
    loadWorkflow.mockResolvedValue({model:{...response.model,projects}, actor})
    const {wrapper,router} = await start('/project-management?project=7&stage=config&tab=overview')
    const main = wrapper.element
    main.scrollTop = 620
    main.scrollTo = vi.fn(({top}) => { main.scrollTop = top })
    try {
      await wrapper.get('#stage-nav-system').trigger('click')
      await flushPromises()
      expect(router.currentRoute.value.query.stage).toBe('system')
      expect(main.scrollTop).toBe(620)
      await wrapper.get('#test-stage-select').setValue('third')
      await flushPromises()
      expect(router.currentRoute.value.query.stage).toBe('third')
      expect(main.scrollTop).toBe(620)
      await router.push('/project-management?stage=system&tab=overview&project=7')
      await flushPromises()
      expect(main.scrollTop).toBe(0)
      main.scrollTop = 430
      await router.push('/project-management?stage=system&tab=overview&project=8')
      await flushPromises()
      expect(main.scrollTop).toBe(0)
    } finally { wrapper.unmount() }
  })
  it('无权访问或不存在的项目不能默认为其他项目', async () => {
    loadWorkflow.mockResolvedValue(response)
    const {wrapper} = await start('/test-mgmt?project=9')
    expect(wrapper.text()).toContain('未找到项目');expect(wrapper.text()).not.toContain('新建项目');wrapper.unmount()
  })
})


it('只读项目即使另有可写项目，也不打开业务来源或记录工作', async () => {
  const projects = ['7','8'].map(id => ({id,name:`项目${id}`,stages:[],tasks:[]}))
  loadWorkflow.mockResolvedValue({model:{...response.model,projects},actor:{id:'user-1',name:'主管',role:'SUPERVISOR',projectRoles:{7:'VIEWER',8:'TESTER'}}})
  const {wrapper} = await start('/project-management?project=7&tab=cases')
  expect(wrapper.text()).toContain('进度只读')
  const pm = wrapper.getComponent(ProjectWorkspace)
  expect(pm.emitted('pm-shell').at(-1)[0]).toMatchObject({supervisor:true,recordDisabled:true})
  await pm.vm.pmAction('record'); expect(workspace).not.toHaveBeenCalled(); wrapper.unmount()
})

it('记录工作使用工作台当前可关联的交付任务，保留每项唯一来源', async () => {
  const projects = [{id:'7',name:'共同项目',stages:[],tasks:[{id:'gone',title:'已被裁剪',ownerId:'user-1'},
    {id:'live',title:'旧标题',ownerId:'user-1'}]}]
  loadWorkflow.mockResolvedValue({model:{...response.model,projects},actor:{id:'user-1',role:'TESTER',projectRoles:{7:'TESTER'}}})
  workspace.mockResolvedValue({tasks:[{id:2,project_id:7,person_id:1,can_record:true}],pm_tasks:[
    {id:'live',pm:true,title:'关联交付',project_id:7,person_id:1,stage:'system',can_record:true},
    {id:'peer',pm:true,title:'他人交付',project_id:7,person_id:2,can_record:false}]})
  const {wrapper} = await start('/project-management')
  await wrapper.getComponent(ProjectWorkspace).vm.pmAction('record'); await flushPromises()
  const rows = wrapper.getComponent({name:'WorkLogDialog'}).props('tasks')
  expect(rows.map(t => [t.id,t.title])).toEqual([[2,undefined],['live','关联交付']])
  wrapper.unmount()
})

it('负责人从交付任务打开他人的记录，可以更正且只能换到记录人的任务', async () => {
  const projects = [{id:'7',name:'受管项目',stages:[],tasks:[{id:'peer-1',title:'已关联的交付',ownerId:'user-2'}]}]
  const log = {id:'9',projectId:'7',taskId:'peer-1',date:'2026-01-03',content:'记录原文',result:'依据',status:'ACTIVE'}
  loadWorkflow.mockResolvedValue({model:{...response.model,projects,worklogs:[log]},actor:{id:'user-1',role:'SUPERVISOR',projectRoles:{7:'SUPERVISOR'}}})
  workLog.mockResolvedValue({id:9,project_id:7,person_id:2,pm_task_id:'peer-1',stage:'project',task:'已关联的交付',can_edit:true})
  workspace.mockResolvedValue({tasks:[],pm_tasks:[
    {id:'peer-2',title:'记录人另一项交付',pm:true,project_id:7,person_id:2,can_record:false},
    {id:'lead',title:'负责人的任务',pm:true,project_id:7,person_id:1,can_record:true}]})
  const {wrapper} = await start('/project-management?project=7&tab=tasks&item=peer-1')
  await wrapper.get('[data-action=wl-detail]').trigger('click'); await flushPromises()
  const dialog = wrapper.getComponent({name:'WorkLogDialog'})
  expect(dialog.props('entry').can_edit).toBe(true)
  dialog.vm.$emit('change-mode','correct'); await flushPromises()
  expect(wrapper.getComponent({name:'WorkLogDialog'}).props('tasks').map(t=>t.id)).toEqual(['peer-2'])
  wrapper.unmount()
})

it('从数字编号的交付详情登记进展，向表单传递交付来源', async () => {
  const task = {id:'7', title:'历史交付', ownerId:'user-1', canRecord:true}
  const actor = {id:'user-1', role:'TESTER', projectRoles:{7:'TESTER'}}
  loadWorkflow.mockResolvedValue({model:{...response.model, projects:[{id:'7', name:'示例', stages:[], tasks:[task]}]}, actor})
  const todo = {id:7, title:'普通任务', project_id:7, person_id:1, stage:'project', can_record:true}
  workspace.mockResolvedValue({tasks:[todo], pm_tasks:[{...todo, id:'7', title:task.title, pm:true}]})
  const {wrapper} = await start('/project-management?project=7&tab=tasks&item=7')
  await wrapper.get('[data-action=wl-new]').trigger('click'); await flushPromises()
  const form = wrapper.getComponent({name:'WorkLogDialog'})
  expect(form.props('prefill')).toMatchObject({taskId:'7', pmTask:true})
  wrapper.unmount()
})

it('主管作为成员填报时，只可选择当前账号的项目任务和 PM 任务', async () => {
  const projects = [{id:'7',name:'已加入',stages:[],tasks:[{id:'t1',title:'自己的 PM 任务',ownerId:'user-1'},{id:'t2',title:'同事 PM 任务',ownerId:'user-2'}]},
    {id:'8',name:'只读',stages:[],tasks:[{id:'old',ownerId:'user-1'}]}]
  loadWorkflow.mockResolvedValue({model:{...response.model,projects},actor:{id:'user-1',name:'同名',role:'SUPERVISOR',projectRoles:{7:'TESTER',8:'VIEWER'}}})
  workspace.mockResolvedValue({tasks:[{id:1,project_id:7,title:'自己的待办',person_id:1},{id:2,project_id:7,title:'同事待办',person_id:2},{id:3,project_id:8,title:'原来参与的待办',person_id:1}]})
  const {wrapper} = await start('/project-management'); const pm = wrapper.getComponent(ProjectWorkspace)
  await pm.vm.pmAction('record'); await flushPromises()
  const dialog = wrapper.getComponent({name:'WorkLogDialog'}); expect(dialog.props('projects').map(p => p.id)).toEqual(['7'])
  expect(dialog.props('tasks').map(t => t.id)).toEqual([1,'t1']); wrapper.unmount()
})

it.each(['/my-todos?project=7', '/workspace?tab=todos&project=7'])('在 %s 恢复项目、可复核与期限筛选，并从来源详情返回', async path => {
  const projects = ['7','8'].map(id => ({id, name:'项目' + id, stages:[], tasks:[]}))
  const row = {id:41, project_id:7, title:'来自甲的复核', status:'review', task_id:4, worklog_id:41, can_review:true, source_type:'worklog'}
  const other = { ...row, id:42, task_id:5, worklog_id:42, title:'等待他人复核', can_review:false }
  loadWorkflow.mockResolvedValue({model:{...response.model, projects, personalTodos:[row, other, {...row, project_id:8, title:'乙项目待办'}]}, actor:{id:'user-1', projectRoles:{7:'TESTER',8:'TESTER'}}})
  workLog.mockResolvedValue({id:41,project_id:7,task_id:4,content:'实际工作依据'})
  const {wrapper,router} = await start(path + '&status=review&due=unset')
  expect(wrapper.text()).toContain('来自甲的复核')
  expect(wrapper.text()).not.toContain('乙项目待办')
  expect(wrapper.text()).not.toContain('等待他人复核')
  expect(wrapper.getComponent(ProjectWorkspace).emitted('pm-shell').at(-1)[0].reviewCount).toBe(3)
  await wrapper.get('[data-action="inbox-source"]').trigger('click'); await flushPromises()
  expect(router.currentRoute.value.query).toMatchObject({project:'7',status:'review',due:'unset',detail:'source',worklog:'41',task:'4',taskType:'todo'})
  expect(workLog).toHaveBeenCalledWith('7','41')
  wrapper.getComponent({name:'WorkLogDialog'}).vm.$emit('close'); await flushPromises()
  expect(router.currentRoute.value.query).toMatchObject({project:'7',status:'review',due:'unset'})
  expect(router.currentRoute.value.query.detail).toBeUndefined()
  await wrapper.get('#todo-project').setValue('8'); await flushPromises()
  expect(router.currentRoute.value.query.project).toBe('8')
  router.back(); await flushPromises()
  expect(wrapper.get('#todo-project').element.value).toBe('7')
  wrapper.unmount()
})

it('无权或已失效的收件箱项目需要明确清除后才展示全局', async () => {
  loadWorkflow.mockResolvedValue(response)
  const {wrapper,router} = await start('/my-todos?project=999')
  expect(wrapper.text()).toContain('所选项目不可用')
  await wrapper.get('[data-action="clear-inbox-project"]').trigger('click'); await flushPromises()
  expect(router.currentRoute.value.query.project).toBeUndefined()
  expect(wrapper.text()).toContain('暂无待处理事项')
  wrapper.unmount()
})

it('交付详情关闭后保留筛选，接收动作提交对应交付 ID 并刷新快照', async () => {
  const task = {id:'7',title:'待接收交付',status:'TODO',ownerId:'user-1',canRecord:true}
  const project = {id:'7',name:'交付项目',stages:[],tasks:[task]}
  const row = {id:31,project_id:7,pm_task_id:'7',worklog_id:31,title:task.title,status:'pending',can_handle:true,source_type:'worklog'}
  const initial = {model:{...response.model,projects:[project],personalTodos:[row]},actor:{id:'user-1',projectRoles:{7:'TESTER'}}}
  loadWorkflow.mockResolvedValue(initial)
  sendWorkflow.mockResolvedValue({...initial,model:{...initial.model,projects:[{...project,tasks:[{...task,status:'IN_PROGRESS'}]}],personalTodos:[{...row,status:'in_progress'}]}})
  const {wrapper,router} = await start('/my-todos?project=7&status=pending')
  const open = async () => { await wrapper.get('[data-action=inbox-task]').trigger('click'); await flushPromises() }
  await open()
  expect(router.currentRoute.value.query).toMatchObject({task:'7',worklog:'31',taskType:'pm',itemProject:'7'})
  expect(wrapper.get('[role=dialog]').text()).toContain(task.title)
  await wrapper.get('[role=dialog]').trigger('keydown',{key:'Escape'}); await flushPromises()
  expect(router.currentRoute.value.query).toEqual({project:'7',status:'pending'})
  await open()
  await wrapper.get('[data-actionkind=start]').trigger('click')
  await wrapper.get('#pm-form').trigger('submit'); await flushPromises()
  expect(sendWorkflow).toHaveBeenCalledWith(expect.objectContaining({projectId:'7',type:'TASK_ACTION',data:{id:'7',action:'start'}}),[])
  expect(router.currentRoute.value.query).toEqual({project:'7',status:'pending'})
  expect(wrapper.find('[role=dialog]').exists()).toBe(false)
  expect(wrapper.text()).toContain('没有符合筛选的待办')
  wrapper.unmount()
})
