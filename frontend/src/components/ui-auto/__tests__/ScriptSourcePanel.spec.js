import { afterEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessage } from 'element-plus'

import ScriptSourcePanel from '@/components/ui-auto/ScriptSourcePanel.vue'

enableAutoUnmount(afterEach)

// 行号约定（1-based）：1-2 头注释/函数声明（非步骤行）；3→step 11；4→step 12（含未匹配 TODO）；
// 5 区间内脱敏 TODO（P4 回归：口径收窄后不挂 ⚠）；6→step 13
const scriptText = [
  '# 录制生成脚本',
  'def run(page):',
  '    page.goto("https://example.com")',
  '    # TODO 未匹配元素库，使用内联定位符',
  "    page.fill('#pwd', '***')  # TODO: 录制时已脱敏（掩码为 ***），请手工填入真实密码",
  '    return True',
].join('\n')

const stepMap = [
  { step_id: 11, seq: 1, start_line: 3, end_line: 3 },
  { step_id: 12, seq: 2, start_line: 4, end_line: 4 },
  { step_id: 13, seq: 3, start_line: 5, end_line: 6 },
]
const stats = { step_count: 3, element_linked: 2 }
const warnings = ['步骤 2（click）未匹配元素库，使用内联定位符']

const mountPanel = (props) =>
  mount(ScriptSourcePanel, {
    props: { script: scriptText, stepMap, stats, warnings, ...props },
    global: { plugins: [ElementPlus] },
  })

const lineEl = (wrapper, n) => wrapper.find(`.code-line[data-line="${n}"]`)

describe('ScriptSourcePanel 渲染（US-VIEW-02）', () => {
  it('逐行渲染行号槽+代码内容（含缩进保留）', () => {
    const wrapper = mountPanel()
    const lines = wrapper.findAll('.code-line')
    expect(lines.length).toBe(6)
    expect(lines.map((l) => l.find('.line-no').text())).toEqual(['1', '2', '3', '4', '5', '6'])
    // VTU text() 会 trim——缩进保留断言走原生 textContent（CSS white-space: pre 保证渲染保留）
    expect(lineEl(wrapper, 3).find('.line-text').element.textContent).toBe('    page.goto("https://example.com")')
    expect(lineEl(wrapper, 1).find('.line-text').text()).toBe('# 录制生成脚本')
  })

  it('头部统计 chips：总步骤/已关联元素/警告数（>0 时黄色）', () => {
    const wrapper = mountPanel()
    expect(wrapper.find('.panel-title').text()).toBe('源码对照')
    const tags = wrapper.findAll('.panel-stats .el-tag')
    expect(tags[0].text()).toBe('总步骤 3')
    expect(tags[1].text()).toBe('已关联元素 2')
    expect(tags[2].text()).toBe('警告 1')
    expect(tags[2].classes()).toContain('el-tag--warning')
    // 无警告时灰色 info
    const wrapper2 = mountPanel({ warnings: [] })
    const tags2 = wrapper2.findAll('.panel-stats .el-tag')
    expect(tags2[2].text()).toBe('警告 0')
    expect(tags2[2].classes()).toContain('el-tag--info')
  })

  it('stats 缺省显示 —', () => {
    const wrapper = mountPanel({ stats: null })
    expect(wrapper.find('.panel-stats').text()).toContain('总步骤 —')
    expect(wrapper.find('.panel-stats').text()).toContain('已关联元素 —')
  })
})

describe('ScriptSourcePanel 点击联动（容器事件委托）', () => {
  it('点击步骤代码行 emit select-step 对应 step_id', async () => {
    const wrapper = mountPanel()
    await lineEl(wrapper, 3).trigger('click')
    await lineEl(wrapper, 4).find('.line-text').trigger('click')  // 点行内文本同样冒泡命中
    expect(wrapper.emitted('select-step')).toHaveLength(2)
    expect(wrapper.emitted('select-step')[0][0]).toBe(11)
    expect(wrapper.emitted('select-step')[1][0]).toBe(12)
  })

  it('点击行号槽按行号反查 emit', async () => {
    const wrapper = mountPanel()
    await lineEl(wrapper, 6).find('.line-gutter').trigger('click')
    expect(wrapper.emitted('select-step')).toHaveLength(1)
    expect(wrapper.emitted('select-step')[0][0]).toBe(13)
  })

  it('点击头注释等非步骤行：轻提示「非步骤代码行」且不 emit', async () => {
    const infoSpy = vi.spyOn(ElMessage, 'info').mockImplementation(() => {})
    const wrapper = mountPanel()
    await lineEl(wrapper, 1).trigger('click')
    await lineEl(wrapper, 2).trigger('click')
    expect(infoSpy).toHaveBeenCalledTimes(2)
    expect(infoSpy).toHaveBeenCalledWith('非步骤代码行，无对应步骤')
    expect(wrapper.emitted('select-step')).toBeUndefined()
    infoSpy.mockRestore()
  })

  it('⚠ 图标：区间内未匹配 TODO 行显示且点击 emit 该区间 step_id；区间内脱敏 TODO 行不显示（P4 口径收窄）', async () => {
    const wrapper = mountPanel()
    const icons = wrapper.findAll('.line-warn-icon')
    expect(icons.length).toBe(1)  // 仅第 4 行（第 5 行脱敏 TODO 在区间内但与 warnings 计数不同口径，不挂图标）
    expect(lineEl(wrapper, 4).find('.line-warn-icon').exists()).toBe(true)
    expect(lineEl(wrapper, 5).find('.line-warn-icon').exists()).toBe(false)
    await icons[0].trigger('click')
    expect(wrapper.emitted('select-step')).toHaveLength(1)
    expect(wrapper.emitted('select-step')[0][0]).toBe(12)
  })
})

describe('ScriptSourcePanel 选中高亮与滚动', () => {
  it('selectedStepId 命中区间整体浅蓝高亮，区间外不高亮', async () => {
    const wrapper = mountPanel({ selectedStepId: 12 })
    await flushPromises()
    expect(lineEl(wrapper, 4).classes()).toContain('is-selected')
    expect(lineEl(wrapper, 3).classes()).not.toContain('is-selected')
    expect(lineEl(wrapper, 6).classes()).not.toContain('is-selected')
    // 切换选中步骤 13 → 高亮跟随到第 6 行
    await wrapper.setProps({ selectedStepId: 13 })
    await flushPromises()
    expect(lineEl(wrapper, 6).classes()).toContain('is-selected')
    expect(lineEl(wrapper, 4).classes()).not.toContain('is-selected')
  })

  it('selectedStepId 变化滚动到区间首行（同值不重复滚）', async () => {
    const scrollSpy = vi.fn()
    Element.prototype.scrollIntoView = scrollSpy  // jsdom 无此方法，测试注入
    try {
      const wrapper = mountPanel({ selectedStepId: null })
      await wrapper.setProps({ selectedStepId: 11 })
      await flushPromises()
      expect(scrollSpy).toHaveBeenCalledTimes(1)
      expect(scrollSpy).toHaveBeenCalledWith({ block: 'center', behavior: 'smooth' })
      await wrapper.setProps({ selectedStepId: 11 })  // 同值不重复滚
      await flushPromises()
      expect(scrollSpy).toHaveBeenCalledTimes(1)
    } finally {
      delete Element.prototype.scrollIntoView
    }
  })

  it('选中步骤无 map 条目（生成时已合并/丢弃）：轻提示且不高亮；同步骤不重复弹', async () => {
    const infoSpy = vi.spyOn(ElMessage, 'info').mockImplementation(() => {})
    const wrapper = mountPanel({ selectedStepId: null })
    await wrapper.setProps({ selectedStepId: 99 })
    await flushPromises()
    expect(infoSpy).toHaveBeenCalledTimes(1)
    expect(infoSpy).toHaveBeenCalledWith('该步骤在生成时已合并/丢弃，无对应代码行')
    expect(wrapper.findAll('.code-line.is-selected').length).toBe(0)
    // stepMap 引用变化（重生成）触发的补同步不重复弹同步骤
    await wrapper.setProps({ stepMap: [...stepMap] })
    await flushPromises()
    expect(infoSpy).toHaveBeenCalledTimes(1)
    infoSpy.mockRestore()
  })
})

describe('ScriptSourcePanel 头部操作与状态', () => {
  it('「刷新」「关闭」按钮分别 emit refresh/close', async () => {
    const wrapper = mountPanel()
    await wrapper.find('button[title="重新生成"]').trigger('click')
    await wrapper.find('button[title="关闭"]').trigger('click')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    expect(wrapper.emitted('close')).toHaveLength(1)
  })

  it('loading 态：刷新按钮 loading + 代码区罩层', () => {
    const wrapper = mountPanel({ loading: true })
    expect(wrapper.find('button[title="重新生成"]').classes()).toContain('is-loading')
  })

  it('空态：无 script 显示「暂无生成脚本」', () => {
    const wrapper = mountPanel({ script: '', stepMap: [] })
    expect(wrapper.text()).toContain('暂无生成脚本')
    expect(wrapper.find('.code-scroll').exists()).toBe(false)
  })

  it('loading 且无 script：显示加载区而非空态', () => {
    const wrapper = mountPanel({ script: '', stepMap: [], loading: true })
    expect(wrapper.find('.panel-loading').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('暂无生成脚本')
  })

  it('error 文案 el-alert 展示（不显示空态）', () => {
    const wrapper = mountPanel({ script: '', stepMap: [], error: '脚本生成失败，请查看服务端日志' })
    const alert = wrapper.find('.el-alert--error')
    expect(alert.exists()).toBe(true)
    expect(alert.text()).toContain('脚本生成失败，请查看服务端日志')
    expect(wrapper.text()).not.toContain('暂无生成脚本')
  })
})
