import { mount } from '@vue/test-utils'
import { afterEach, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'
import PortfolioOverview from './PortfolioOverview.vue'
import NodeSchedule from './NodeSchedule.vue'

let view
afterEach(() => {
  view?.unmount()
  vi.useRealTimers()
})

it('按全部未归档项目绘制风险分布，快捷项目用方向键联动预览，不改变分类跳转', async () => {
  const a = { id:1, name:'甲', risk:{ kind:'phase', label:'超期', title:'计划', scope:'测试' } }
  const b = { id:2, name:'乙' }
  const c = { id:3, name:'丙', risk:{ kind:'defect' } }
  view = mount(PortfolioOverview, {
    attachTo:document.body,
    props:{ coverage:9, active:8, delay:2, quality:1, top:a, highest:a.risk,
      leads:{ delay:a, clear:b, quality:c }, points:[a,b] },
  })
  const pins = view.findAll('.prism-pin')
  expect(pins).toHaveLength(2)
  expect(view.findAll('.portfolio-bar b').map(el => el.text())).toEqual(['2','1','5'])
  expect(view.findAll('.streams rect[x="3"]').map(el => Number(el.attributes('height')))).toEqual([30,15,75])
  pins[0].element.focus()
  await pins[0].trigger('keydown', { key:'ArrowRight' })
  expect(document.activeElement).toBe(pins[1].element)
  expect(view.get('.portfolio-lead:not(.concealed)').text()).toContain('乙')
  expect(view.get('.portfolio-bar.highlighted').attributes('data-project')).toBe('2')
  expect(view.findAll('.streams .faded')).toHaveLength(2)
  await pins[1].trigger('keydown', { key:'Home' })
  expect(view.get('.portfolio-bar.highlighted').attributes('data-project')).toBe('1')
  await view.setProps({ points:[b], active:1, delay:0, quality:0, highest:null, leads:{clear:b} })
  expect(view.find('.highlighted').exists()).toBe(false)
  expect(view.findAll('.portfolio-bar:enabled')).toHaveLength(1)
  expect(view.findAll('.streams rect[x="3"]')).toHaveLength(1)
})

it('按北京时间聚焦同日节点，保留所有项目，翻页和筛选时清除失效日期', async () => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-12-19T00:00:00Z'))
  const rows = [
    { id:1, name:'甲', deadline:Date.parse('2026-12-18T16:00:00Z'), late:true },
    { id:2, name:'乙', deadline:Date.parse('2026-12-19T15:59:00Z') },
    { id:3, name:'丙', deadline:Date.parse('2026-12-19T16:00:00Z') },
    { id:4, name:'丁', deadline:Infinity },
  ]
  view = mount(NodeSchedule, { props:{ rows } })
  const today = view.get('.ruler [aria-current=date]')
  expect(today.attributes('aria-label')).toBe('2026-12-19，2 个节点，1 个延期')
  await today.trigger('click')
  expect(view.findAll('.matched .pin').map(el => el.attributes('data-project'))).toEqual(['1','2'])
  expect(view.findAll('.line')).toHaveLength(4)
  await today.trigger('keydown', { key:'Escape' })
  expect(view.find('.matched').exists()).toBe(false)
  await today.trigger('click')
  await view.get('[aria-label="后九天"]').trigger('click')
  expect(view.find('.matched').exists()).toBe(false)
  await view.get('.ruler button').trigger('click')
  expect(view.findAll('.matched')).toHaveLength(3)
  await view.setProps({ rows:[rows[3]] })
  await nextTick()
  expect(view.find('[aria-pressed=true]').exists()).toBe(false)
  expect(view.find('.pin').exists()).toBe(false)
})
