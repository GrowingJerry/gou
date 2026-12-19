import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import WorkLogTable from '../WorkLogTable.vue'

it('只搜索已加载的记录，空结果保留加载入口和服务端总数，清空恢复原行', async () => {
  const rows = ['登录', '支付'].map((content, id) => ({ id, content, work_date:'2026-12-01', hours:null }))
  const w = mount(WorkLogTable, {props:{ full:true, loadMore:true, rows, total:7 }})
  const field = w.get('input[type=search]')
  await field.setValue(' 支付 ')
  expect(w.findAll('tbody tr')).toHaveLength(1)
  await w.get('tbody button').trigger('click')
  expect(w.emitted('detail')[0][0]).toEqual(rows[1])
  await field.setValue('未知')
  expect(w.find('table').exists()).toBe(false)
  expect(w.text()).toContain('加载更多')
  expect(w.text()).toContain('7 条记录')
  await field.trigger('keydown.esc')
  expect(w.findAll('tbody tr')).toHaveLength(2)
  w.unmount()
})

it('记录速筛遵循逐行可更正权限，作废和零工时不计入未填，末条更新后恢复', async () => {
  const rows = [
    { id:1, content:'只读记录', work_date:'2026-12-01', hours:null, can_edit:false },
    { id:2, content:'已更正', work_date:'2026-12-02', hours:'0.00', can_edit:true },
    { id:3, content:'已作废', work_date:'2026-12-03', voided_at:'2026-12-04', hours:null, can_edit:false },
  ]
  const w = mount(WorkLogTable, { props:{ full:true, showVoided:true, rows, total:8, loadMore:true } })
  const [, editable, missing] = w.findAll('.log-shortcuts [role=group] button')
  await editable.trigger('click')
  expect(w.findAll('tbody tr')).toHaveLength(1)
  expect(w.get('.log-hours').text()).toBe('0 小时')
  await w.get('.log-action').trigger('click')
  expect(w.emitted('detail')).toEqual([[rows[1]]])
  await missing.trigger('click')
  expect(w.findAll('tbody tr')).toHaveLength(1)
  expect(w.get('.log-action').text()).toBe('查看')
  await w.get('input[type=search]').setValue('已更正')
  expect(w.find('table').exists()).toBe(false)
  await w.get('.wb-panel-foot button').trigger('click')
  expect(w.emitted('more')).toHaveLength(1)
  await w.get('input[type=search]').trigger('keydown.esc')
  await w.setProps({ rows:[{...rows[0], hours:1}, ...rows.slice(1)] })
  expect(missing.attributes('disabled')).toBeDefined()
  expect(w.findAll('tbody tr')).toHaveLength(3)
  expect(w.text()).toContain('8 条记录')
})
