import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import RecordRhythm from '../RecordRhythm.vue'

it('工作节奏仅在选择日期后进入日历，保留零记录日', async () => {
  const days = [{date:'2026-10-03', count:0}, {date:'2026-10-04', count:3}]
  const view = mount(RecordRhythm, { props:{days} })
  expect(view.get('.reading b').text()).toBe('3')
  const button = view.get('button')
  await button.trigger('focus')
  expect(view.get('.reading b').text()).toBe('0')
  expect(view.emitted('select')).toBeUndefined()
  await button.trigger('click')
  expect(view.emitted('select')[0]).toEqual(['2026-10-03'])
})

it('工时折线不跨过未填写的日期', async () => {
  const days = [2, 0, null, 4, 1].map((hours, i) => ({ date:'2026-12-1' + i, hours, count:1 }))
  const view = mount(RecordRhythm, { props:{ days, withHours:true } })
  expect(view.findAll('.trace g')).toHaveLength(1)
  await view.get('.metric').trigger('click')
  expect(view.findAll('.trace g')).toHaveLength(2)
  const buttons = view.findAll('.columns button')
  expect(buttons[1].attributes('aria-label')).toContain('0 小时')
  expect(buttons[2].attributes('aria-label')).toContain('未填工时')
  expect(buttons[2].find('i').exists()).toBe(false)
})

it('工时视图区分零工时与未填，按原日期进入日历', async () => {
  const days = [{date:'2026-10-03',count:1,hours:null}, {date:'2026-10-04',count:2,hours:'0.00'}]
  const view = mount(RecordRhythm, { props:{days,withHours:true} })
  await view.get('.metric').trigger('click')
  expect(view.get('.reading b').text()).toBe('0')
  const bar = view.get('.columns button')
  await bar.trigger('focus')
  expect(view.get('.reading b').text()).toBe('未填')
  await bar.trigger('click')
  expect(view.emitted('select')).toEqual([['2026-10-03']])
  await view.get('.metric').trigger('click')
  expect(view.get('.reading b').text()).toBe('1')
})
