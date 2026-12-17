import { describe, expect, it } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import HitDetailDrawer from '@/components/ui-auto/HitDetailDrawer.vue'

// US-VIEW-03：probe-locator detail 契约（逐步 data.detail / 批量 results[i].detail）
const baseStep = {
  id: 2, seq: 2, action: 'click', method: 'css selector', value: '#del-btn', elem_index: 1,
}

const hitA = {
  tag: 'button', id: 'del-btn', classes: ['danger'], role: '',
  text: '删除记录',
  attrs: { name: 'del', type: 'button', 'data-testid': 'del-btn' },
  ancestors: [
    { tag: 'div', id: 'app', classes: ['page'], role: '', stable_kind: 'id' },
    { tag: 'section', id: '', classes: ['panel', 'list'], role: '', stable_kind: 'container_class' },
    { tag: 'main', id: '', classes: [], role: 'main', stable_kind: 'role' },
    { tag: 'body', id: '', classes: [], role: '', stable_kind: null },
  ],
}
const hitB = {
  tag: 'a', id: '', classes: ['link'], role: '',
  text: '删除', attrs: { href: '/del/2', title: '删除该条' }, ancestors: [],
}
const hitC = {
  tag: 'span', id: 'x', classes: [], role: 'button',
  text: '移除', attrs: {}, ancestors: [{ tag: 'div', id: '', classes: [], role: '', stable_kind: null }],
}

// el-drawer 内容在 rendered 标记后异步挂载——统一 flush 后再断言
const mountDrawer = async (props) => {
  const wrapper = mount(HitDetailDrawer, {
    props: { visible: true, ...props },
    global: { plugins: [ElementPlus] },
  })
  await flushPromises()
  return wrapper
}

const probeOf = (over) => ({
  hit_count: 1, elem_index: 0, page_url: 'https://example.com/list', ...over,
})

describe('HitDetailDrawer 头部摘要（US-VIEW-03）', () => {
  it('步骤动作+定位、命中数、体检页 URL、瞬态说明小字', async () => {
    const wrapper = await mountDrawer({
      step: baseStep,
      probe: probeOf({ detail: { hits: [hitA], total: 1, truncated: false } }),
    })
    const summary = wrapper.find('.hit-summary')
    expect(summary.text()).toContain('点击')
    expect(summary.text()).toContain('css selector=#del-btn')
    expect(summary.text()).toContain('唯一命中')
    expect(summary.text()).toContain('https://example.com/list')
    expect(wrapper.find('.hit-snapshot-tip').text()).toBe('详情为体检时刻快照，页面刷新后需重新体检')
    // 多命中时命中数文案
    const wrapper2 = await mountDrawer({
      step: baseStep,
      probe: probeOf({ hit_count: 3, elem_index: 1, detail: { hits: [hitA, hitB, hitC], total: 3, truncated: false } }),
    })
    expect(wrapper2.find('.hit-summary').text()).toContain('命中 3 个')
  })
})

describe('HitDetailDrawer 属性树与祖先链', () => {
  it('属性树键值呈现：基础键 + attrs 逐键', async () => {
    const wrapper = await mountDrawer({
      step: baseStep,
      probe: probeOf({ detail: { hits: [hitA], total: 1, truncated: false } }),
    })
    const rows = wrapper.findAll('.attr-row')
    const kv = Object.fromEntries(rows.map((r) => [r.find('label').text(), r.find('.attr-value').text()]))
    expect(kv.tag).toBe('button')
    expect(kv.id).toBe('del-btn')
    expect(kv.classes).toBe('danger')
    expect(kv.role).toBe('-')
    expect(kv.text).toBe('删除记录')
    // attrs 白名单逐键
    expect(kv.name).toBe('del')
    expect(kv.type).toBe('button')
    expect(kv['data-testid']).toBe('del-btn')
    expect(rows.length).toBe(8)   // 5 基础键 + 3 attrs
  })

  it('祖先链逐级呈现（最近在上），stable_kind 三种标注 + null 不标', async () => {
    const wrapper = await mountDrawer({
      step: baseStep,
      probe: probeOf({ detail: { hits: [hitA], total: 1, truncated: false } }),
    })
    const nodes = wrapper.findAll('.ancestor-node')
    expect(nodes.length).toBe(4)
    expect(nodes[0].find('.ancestor-summary').text()).toBe('div#app.page')
    expect(nodes[1].find('.ancestor-summary').text()).toBe('section.panel.list')
    expect(nodes[2].find('.ancestor-summary').text()).toBe('main')
    expect(nodes[3].find('.ancestor-summary').text()).toBe('body')
    // stable 标注：id→稳定 id / container_class→容器 / role→语义 role / null 不标
    expect(nodes[0].find('.ancestor-stable-tag').text()).toBe('稳定 id')
    expect(nodes[1].find('.ancestor-stable-tag').text()).toBe('容器')
    expect(nodes[2].find('.ancestor-stable-tag').text()).toBe('语义 role')
    expect(nodes[3].find('.ancestor-stable-tag').exists()).toBe(false)
    expect(wrapper.findAll('.ancestor-stable-tag').length).toBe(3)
  })

  it('attrs 空对象、无祖先：仅基础键 + 祖先链空态', async () => {
    const wrapper = await mountDrawer({
      step: baseStep,
      probe: probeOf({ detail: { hits: [{ ...hitC, attrs: {} }], total: 1, truncated: false } }),
    })
    expect(wrapper.findAll('.attr-row').length).toBe(5)
    expect(wrapper.find('.ancestor-empty').exists()).toBe(false)   // hitC 有 1 层祖先
    const wrapper2 = await mountDrawer({
      step: baseStep,
      probe: probeOf({ detail: { hits: [hitB], total: 1, truncated: false } }),
    })
    expect(wrapper2.find('.ancestor-empty').text()).toBe('无（已接近页面根节点）')
  })
})

describe('HitDetailDrawer 多命中列表', () => {
  const multiProbe = probeOf({
    hit_count: 3, elem_index: 1,
    detail: { hits: [hitA, hitB, hitC], total: 3, truncated: false },
  })

  it('逐个命中一行摘要，第 elem_index 项标注「回放取这个」', async () => {
    const wrapper = await mountDrawer({ step: baseStep, probe: multiProbe })
    const items = wrapper.findAll('.hit-list-item')
    expect(items.length).toBe(3)
    expect(items[0].find('.hit-list-summary').text()).toBe('<button#del-btn.danger> 删除记录')
    expect(items[1].find('.hit-list-summary').text()).toBe('<a.link> 删除')
    // elem_index=1 → 仅第二项挂标注
    expect(items[1].find('.hit-replay-tag').text()).toBe('回放取这个')
    expect(items[0].find('.hit-replay-tag').exists()).toBe(false)
    expect(items[2].find('.hit-replay-tag').exists()).toBe(false)
  })

  it('默认选中回放取用项；点击列表项切换下方详情', async () => {
    const wrapper = await mountDrawer({ step: baseStep, probe: multiProbe })
    // 默认选中 elem_index=1（hitB：tag=a）
    const kv = () => Object.fromEntries(
      wrapper.findAll('.attr-row').map((r) => [r.find('label').text(), r.find('.attr-value').text()]))
    expect(kv().tag).toBe('a')
    expect(kv().href).toBe('/del/2')
    expect(wrapper.findAll('.hit-list-item')[1].classes()).toContain('is-active')
    // 点击第一项切换到 hitA
    await wrapper.findAll('.hit-list-item')[0].trigger('click')
    await flushPromises()
    expect(kv().tag).toBe('button')
    expect(kv().id).toBe('del-btn')
    expect(wrapper.findAll('.hit-list-item')[0].classes()).toContain('is-active')
  })

  it('truncated 时底部小字「共 N 个，仅列前 10 个」', async () => {
    const hits = Array.from({ length: 10 }, (_, i) => ({ ...hitA, id: `b${i}` }))
    const wrapper = await mountDrawer({
      step: baseStep,
      probe: probeOf({
        hit_count: 12, elem_index: 0,
        detail: { hits, total: 12, truncated: true },
      }),
    })
    expect(wrapper.findAll('.hit-list-item').length).toBe(10)
    expect(wrapper.find('.hit-truncated-tip').text()).toBe('共 12 个，仅列前 10 个')
  })

  it('非截断多命中不显示截断小字', async () => {
    const wrapper = await mountDrawer({ step: baseStep, probe: multiProbe })
    expect(wrapper.find('.hit-truncated-tip').exists()).toBe(false)
  })
})

describe('HitDetailDrawer detail=null 失效态', () => {
  it('显示失效提示，不渲染属性树/祖先链/列表', async () => {
    const wrapper = await mountDrawer({
      step: baseStep,
      probe: probeOf({ hit_count: 1, detail: null }),
    })
    expect(wrapper.find('.hit-detail-empty').text()).toContain('命中已失效或详情获取失败，请重新体检')
    expect(wrapper.find('.attr-tree').exists()).toBe(false)
    expect(wrapper.find('.ancestor-chain').exists()).toBe(false)
    expect(wrapper.find('.hit-list').exists()).toBe(false)
    // 头部摘要仍在（含瞬态说明）
    expect(wrapper.find('.hit-snapshot-tip').exists()).toBe(true)
  })
})
