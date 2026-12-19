import { expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import DeliveryPulse from '../DeliveryPulse.vue'
import AssignedTasks from '../pm/AssignedTasks.vue'

it('按任务总数计算进度，焦点查看项目，点击才切换范围', async () => {
  const projects = [
    { id:1, name:'甲', delivery:{done:1,total:2,percent:50} },
    { id:2, name:'乙', delivery:{done:0,total:8,percent:0} },
  ]
  const view = mount(DeliveryPulse, { props:{ projects } })
  expect(view.get('.dial strong').text()).toBe('10%')
  expect(view.findAll('.tiles i')).toHaveLength(10)
  expect(view.findAll('.tiles .done')).toHaveLength(1)
  const item = view.get('.project-lines button')
  await item.trigger('focus')
  expect(view.get('.dial strong').text()).toBe('50%')
  expect(view.findAll('.tiles .muted')).toHaveLength(8)
  expect(view.emitted('select')).toBeUndefined()
  await item.trigger('click')
  expect(view.emitted('select')[0]).toEqual(['1'])
  await view.setProps({ projects:[{ ...projects[0], delivery:{done:52,total:209,percent:25} }] })
  expect(view.findAll('.tiles i')).toHaveLength(100)
  expect(view.findAll('.tiles .done')).toHaveLength(25)
  expect(view.get('.waffle').text()).toContain('1%')
  expect(view.get('.dial').text()).toContain('52 / 209')
  await view.setProps({ projects:[] })
  expect(view.find('.dial').exists()).toBe(false)
})

it('同名项目按 ID 独立筛选，叠加搜索后清除条件，保留本人任务总数', async () => {
  const rows = ['甲', '乙', '丙'].map((title, i) => ({
    key: String(i), title, project_id: i === 0 ? '1' : '2', project_name: '同名项目', status: 'pending',
  }))
  const view = mount(AssignedTasks, { props:{ rows, inbox:true } })
  const buttons = view.findAll('.delivery-projects button')
  expect(buttons).toHaveLength(2)
  await buttons[1].trigger('click')
  expect(view.findAll('.delivery-title strong').map(node => node.text())).toEqual(['乙', '丙'])
  expect(view.get('.delivery-head span').text()).toBe('3')
  await view.get('.delivery-search').setValue('丙')
  expect(view.findAll('.delivery-title')).toHaveLength(1)
  await view.get('.reset-tasks').trigger('click')
  expect(view.get('.delivery-search').element.value).toBe('')
  expect(view.get('.delivery-title strong').text()).toBe('甲')
  await buttons[1].trigger('click')
  await view.setProps({ rows: rows.slice(0,1) })
  expect(view.find('.delivery-projects').exists()).toBe(false)
  expect(view.get('.delivery-title strong').text()).toBe('甲')
  expect(view.emitted('handle')).toBeUndefined()
})

it('从工作台展开任务时只显示一个搜索框，Esc 清除检索', async () => {
  const rows = Array.from({ length: 4 }, (_,i) => ({ key:String(i), title:'任务'+i, status:'pending' }))
  const view = mount(AssignedTasks, { props:{ rows } })
  await view.get('.delivery-link').trigger('click')
  expect(view.findAll('input[type=search]')).toHaveLength(1)
  const search = view.get('.delivery-search')
  await search.setValue('3')
  expect(view.findAll('li')).toHaveLength(1)
  await search.trigger('keydown.esc')
  expect(view.findAll('li')).toHaveLength(4)
})

it('进行中筛选不影响任务总数，任务结束后恢复列表', async () => {
  const rows = [{ key:'1', title:'任务一', status:'pending' }, { key:'2', title:'任务二', status:'in_progress' }]
  const view = mount(AssignedTasks, { props:{ rows } })
  await view.get('.delivery-switch button:last-child').trigger('click')
  expect(view.get('.delivery-head span').text()).toBe('2')
  expect(view.findAll('li')).toHaveLength(1)
  expect(view.get('li').text()).toContain('任务二')
  await view.setProps({ rows:rows.slice(0,1) })
  expect(view.get('li').text()).toContain('任务一')
})

it('待办按接收状态叠加项目和搜索，接收后回到当前项目，保留真实任务来源', async () => {
  const rows = [
    { key:'a', project_id:1, project_name:'甲', title:'核对报告', status:'in_progress' },
    { key:'b', project_id:1, project_name:'甲', title:'提交报告', status:'pending' },
    { key:'c', project_id:2, project_name:'乙', title:'提交报告', status:'in_progress' },
  ]
  const view = mount(AssignedTasks, { props:{ rows, inbox:true } })
  await view.get('.delivery-projects button').trigger('click')
  await view.get('.delivery-switch button:nth-child(2)').trigger('click')
  await view.get('.delivery-search').setValue('核对')
  expect(view.find('.delivery-title').exists()).toBe(false)
  await view.get('.delivery-search').trigger('keydown.esc')
  expect(view.findAll('.delivery-title')).toHaveLength(1)
  await view.get('.delivery-handle').trigger('click')
  expect(view.emitted('handle')).toEqual([[rows[1]]])
  await view.setProps({ rows:[rows[0], {...rows[1], status:'in_progress'}, rows[2]] })
  expect(view.get('.delivery-switch button').attributes('aria-pressed')).toBe('true')
  expect(view.get('.delivery-projects button').attributes('aria-pressed')).toBe('true')
  expect(view.findAll('.delivery-title')).toHaveLength(2)
  expect(view.get('.delivery-head span').text()).toBe('3')
})
