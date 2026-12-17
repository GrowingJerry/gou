import { describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'
import {
  CircleCheckFilled, CircleCloseFilled, Document, Pointer, Position, Timer,
} from '@element-plus/icons-vue'

import StepCardFlow from '@/components/ui-auto/StepCardFlow.vue'

const mountFlow = (props) =>
  mount(StepCardFlow, { props, global: { plugins: [ElementPlus] } })

const baseStep = (over) => ({
  id: 1, seq: 1, action: 'click', method: 'css selector', value: '#btn',
  input_value: '', element: null, element_name: '', elem_index: 0, extra: {}, ...over,
})

const findDetailOverlay = (wrapper) =>
  wrapper.findAll('.el-overlay-dialog').find((o) => o.attributes('aria-label') === '步骤详情')
// el-dialog 关闭时仍渲染隐藏壳——以可见性判定开/关
const detailOpen = (wrapper) => {
  const o = findDetailOverlay(wrapper)
  return !!o && o.isVisible()
}

describe('StepCardFlow 四要素（US-VIEW-01）', () => {
  it('卡片渲染序号/动作图标/动作名/参数摘要四要素', () => {
    const wrapper = mountFlow({ steps: [baseStep({ id: 2, seq: 2, value: '#submit' })] })
    const card = wrapper.find('.step-card')
    expect(card.exists()).toBe(true)
    expect(card.find('.step-seq').text()).toBe('#2')
    expect(card.findComponent(Pointer).exists()).toBe(true)   // click → Pointer
    expect(card.find('.step-action-name').text()).toBe('点击')
    expect(card.find('.step-summary').text()).toBe('#submit')
    // 卡片头有「去处理」入口
    expect(card.find('.goto-btn').text()).toBe('去处理')
  })

  it('图标映射抽查：open=Position / wait=Timer / 未知动作=Document 缺省', () => {
    const wrapper = mountFlow({
      steps: [
        baseStep({ id: 1, seq: 1, action: 'open', value: 'https://e.com' }),
        baseStep({ id: 2, seq: 2, action: 'wait', value: '2' }),
        baseStep({ id: 3, seq: 3, action: 'mystery', value: 'x' }),
      ],
    })
    const cards = wrapper.findAll('.step-card')
    expect(cards[0].findComponent(Position).exists()).toBe(true)
    expect(cards[1].findComponent(Timer).exists()).toBe(true)
    expect(cards[2].findComponent(Document).exists()).toBe(true)
  })

  it('摘要规则抽查（含密码遮挡、assert_count 数量、缺省兜底）', () => {
    const longUrl = `https://example.com/${'a'.repeat(80)}`
    const cases = [
      [baseStep({ action: 'open', value: longUrl }), `${longUrl.slice(0, 60)}…`],
      [baseStep({ action: 'input', value: '#p', input_value: '***' }), '#p ← ••••••••'],
      [baseStep({ action: 'input', value: 'input[type=password]', input_value: 'Secret@123' }),
        'input[type=password] ← ••••••••'],
      [baseStep({ action: 'assert_text', value: '#m', input_value: '欢迎' }), '期望包含「欢迎」'],
      [baseStep({ action: 'assert_count', value: '.item', input_value: '3' }), '期望命中 3 个'],
      [baseStep({ action: 'assert_visible', value: '#v' }), '可见：#v'],
      [baseStep({ action: 'scroll', value: '#b' }), '滚动 #b'],
      [baseStep({ action: 'drag', value: '#c' }), '拖拽：#c'],
      [baseStep({ action: 'dialog', value: '', extra: { type: 'confirm' } }), '对话框 confirm'],
      [baseStep({ action: 'key_press', value: 'Enter' }), '按键 Enter'],
      [baseStep({ action: 'switch_tab', value: '', extra: { tab_id: 'tab_2' } }), '切到 tab_2'],
      [baseStep({ action: 'wait', value: '2' }), '等待 2s'],
      [baseStep({ action: 'sleep', value: '1' }), '等待 1s'],
      [baseStep({ action: 'upload', value: '#f' }), '文件：#f'],
      [baseStep({ action: 'download', value: '#dl' }), '文件：#dl'],
      [baseStep({ action: 'mystery', value: 'raw-value' }), 'raw-value'],
    ]
    const wrapper = mountFlow({ steps: cases.map(([s], i) => ({ ...s, id: i + 1, seq: i + 1 })) })
    const summaries = wrapper.findAll('.step-summary').map((x) => x.text())
    expect(summaries).toEqual(cases.map(([, expected]) => expected))
  })
})

describe('StepCardFlow 角标区（渐进呈现）', () => {
  it('无任何数据时角标区不渲染标签（不占位）', () => {
    const wrapper = mountFlow({ steps: [baseStep({})] })
    expect(wrapper.find('.step-badges').findAll('.el-tag').length).toBe(0)
    expect(wrapper.find('.debug-cursor-dot').exists()).toBe(false)
  })

  it('元素匹配四态：linked 绿元素名 / pending 待定 / suggested N 个建议 / none 未匹配 / null 不挂', () => {
    const steps = [
      baseStep({ id: 1, seq: 1, element: 5, element_name: 'submit_btn' }),
      baseStep({ id: 2, seq: 2 }),
      baseStep({ id: 3, seq: 3 }),
      baseStep({ id: 4, seq: 4 }),
      baseStep({ id: 5, seq: 5, action: 'open', value: 'https://e.com' }),
    ]
    const badgeOf = (row) => ({ 1: 'linked', 2: 'pending', 3: 'suggested', 4: 'none', 5: null })[row.id]
    const suggestionCountOf = (row) => (row.id === 3 ? 2 : undefined)
    const wrapper = mountFlow({ steps, badgeOf, suggestionCountOf })
    const cards = wrapper.findAll('.step-card')
    const tagOf = (i) => cards[i].find('.step-badges').findAll('.el-tag')
    expect(tagOf(0)[0].text()).toBe('submit_btn')
    expect(tagOf(1)[0].text()).toBe('待定')
    expect(tagOf(2)[0].text()).toBe('有 2 个建议')
    expect(tagOf(3)[0].text()).toBe('未匹配')
    expect(tagOf(4).length).toBe(0)   // null 不挂角标
  })

  it('体检三态染色：唯一命中绿 / 定位失效红 / 多命中黄带序号', () => {
    const steps = [baseStep({ id: 1 }), baseStep({ id: 2, seq: 2 }), baseStep({ id: 3, seq: 3 })]
    const probeMap = {
      1: { hit_count: 1, elem_index: 0, page_url: 'https://e.com' },
      2: { hit_count: 0, elem_index: 0, page_url: 'https://e.com' },
      3: { hit_count: 3, elem_index: 1, page_url: 'https://e.com' },
    }
    const wrapper = mountFlow({ steps, probeMap })
    const text = wrapper.text()
    expect(text).toContain('唯一命中')
    expect(text).toContain('定位失效')
    expect(text).toContain('命中 3 个（取第 2 个）')
  })

  it('命中详情入口（US-VIEW-03）：绿/黄态显示「详情」，点击 emit show-detail；红态不显示', async () => {
    const steps = [baseStep({ id: 1 }), baseStep({ id: 2, seq: 2 }), baseStep({ id: 3, seq: 3 })]
    const probeMap = {
      1: { hit_count: 1, elem_index: 0, page_url: 'https://e.com', detail: null },
      2: { hit_count: 0, elem_index: 0, page_url: 'https://e.com', detail: null },
      3: { hit_count: 3, elem_index: 1, page_url: 'https://e.com', detail: { hits: [], total: 3, truncated: false } },
    }
    const wrapper = mountFlow({ steps, probeMap })
    const cards = wrapper.findAll('.step-card')
    const linkOf = (i) => cards[i].findAll('.hit-detail-link')
    expect(linkOf(0).length).toBe(1)   // 绿（detail=null 也可点）
    expect(linkOf(1).length).toBe(0)   // 红不显示
    expect(linkOf(2).length).toBe(1)   // 黄
    await linkOf(0)[0].trigger('click')
    await linkOf(2)[0].trigger('click')
    await flushPromises()
    expect(wrapper.emitted('show-detail')).toHaveLength(2)
    expect(wrapper.emitted('show-detail')[0][0]).toEqual(steps[0])
    expect(wrapper.emitted('show-detail')[1][0]).toEqual(steps[2])
    // click.stop：不弹卡片只读详情浮层
    expect(detailOpen(wrapper)).toBe(false)
  })

  it('debug 态：ok 绿勾 / fail 红叉 / stale 已修改未重跑；游标步橙点', () => {
    const steps = [baseStep({ id: 1 }), baseStep({ id: 2, seq: 2 }), baseStep({ id: 3, seq: 3 })]
    const debugRowState = (row) => ({
      1: { ok: true },
      2: { ok: false, error: '定位超时' },
      3: { ok: true, stale: true },
    })[row.id] || null
    const wrapper = mountFlow({ steps, debugRowState, debugCursorId: 2 })
    const cards = wrapper.findAll('.step-card')
    expect(cards[0].findComponent(CircleCheckFilled).exists()).toBe(true)
    expect(cards[1].findComponent(CircleCloseFilled).exists()).toBe(true)
    expect(cards[2].text()).toContain('已修改未重跑')
    expect(cards[1].find('.debug-cursor-dot').exists()).toBe(true)
    expect(cards[0].find('.debug-cursor-dot').exists()).toBe(false)
  })

  it('候选数：locators 非空显示「候选 N」，无 locators 不显示', () => {
    const steps = [
      baseStep({ id: 1, locators: [
        { method: 'css selector', value: '#a' },
        { method: 'xpath', value: '//b' },
      ] }),
      baseStep({ id: 2, seq: 2 }),
    ]
    const wrapper = mountFlow({ steps })
    const cards = wrapper.findAll('.step-card')
    expect(cards[0].text()).toContain('候选 2')
    expect(cards[1].text()).not.toContain('候选')
  })
})

describe('StepCardFlow 详情浮层与交互', () => {
  it('点击卡片打开只读详情浮层：全字段展示且无操作按钮', async () => {
    const step = baseStep({
      id: 1, seq: 1, action: 'input', value: '#u', input_value: 'admin',
      element: 5, element_name: 'user_input', elem_index: 1,
      extra: { tab_id: 'tab_2', frame_chain: ['iframe#main'], sensitive: false },
      locators: [
        { method: 'css selector', value: '#u' },
        { method: 'xpath', value: '//input[1]' },
      ],
    })
    const wrapper = mountFlow({ steps: [step] })
    expect(detailOpen(wrapper)).toBe(false)
    await wrapper.find('.step-card').trigger('click')
    await flushPromises()
    const overlay = findDetailOverlay(wrapper)
    expect(overlay).toBeTruthy()
    expect(overlay.isVisible()).toBe(true)
    const text = overlay.text()
    expect(text).toContain('输入（input）')          // 动作
    expect(text).toContain('css selector')           // 定位方式
    expect(text).toContain('#u')                     // 定位值
    expect(text).toContain('admin')                  // 输入值
    expect(text).toContain('容器内序号')
    expect(text).toContain('user_input')             // 元素名
    expect(text).toContain('tab_2')
    expect(text).toContain('iframe#main')            // frame 链
    expect(text).toContain('sensitive')              // extra 摘要
    // locators 候选逐条 method=value
    const locItems = overlay.findAll('.locator-item')
    expect(locItems.length).toBe(2)
    expect(locItems[0].text()).toBe('css selector=#u')
    expect(locItems[1].text()).toBe('xpath=//input[1]')
    // 纯只读：footer 无按钮，正文无编辑/删除入口
    expect(overlay.findAll('.el-dialog__footer button').length).toBe(0)
    expect(overlay.findAll('button').filter((b) => ['编辑', '删除', '去处理'].includes(b.text())).length).toBe(0)
  })

  it('#76：技术细节默认折叠收起，展开后可见', async () => {
    const step = baseStep({
      id: 1, seq: 1, action: 'input', value: '#u', input_value: 'admin',
      element_name: 'user_input',
      extra: { tab_id: 'tab_2', frame_chain: ['iframe#main'] },
      locators: [{ method: 'css selector', value: '#u' }],
    })
    const wrapper = mountFlow({ steps: [step] })
    await wrapper.find('.step-card').trigger('click')
    await flushPromises()
    const overlay = findDetailOverlay(wrapper)
    // 简洁区直出业务字段
    expect(overlay.text()).toContain('user_input')
    // 技术区默认收起（内容在 DOM 但不可见）
    const techWrap = overlay.find('.el-collapse-item__wrap')
    expect(techWrap.exists()).toBe(true)
    expect(techWrap.isVisible()).toBe(false)
    // 展开后技术字段可见
    await overlay.find('.el-collapse-item__header').trigger('click')
    await flushPromises()
    // jsdom 不跑 EP 高度过渡，以 is-active 类断言展开接线（visibility 由浏览器实测兜底）
    expect(overlay.find('.el-collapse-item').classes()).toContain('is-active')
    expect(overlay.text()).toContain('tab_2')
  })
  it('「去处理」emit goto-step（且 click.stop 不弹详情）', async () => {
    const step = baseStep({ id: 2, seq: 2, value: '#submit' })
    const wrapper = mountFlow({ steps: [step] })
    await wrapper.find('.goto-btn').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('goto-step')).toHaveLength(1)
    expect(wrapper.emitted('goto-step')[0][0]).toEqual(step)
    expect(detailOpen(wrapper)).toBe(false)
  })

  it('空 steps 渲染空态文案', () => {
    const wrapper = mountFlow({ steps: [] })
    expect(wrapper.text()).toContain('暂无步骤')
    expect(wrapper.find('.step-card').exists()).toBe(false)
  })
})
