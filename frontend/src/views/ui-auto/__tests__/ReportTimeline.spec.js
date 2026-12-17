import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import ReportTimeline from '@/components/ui-auto/ReportTimeline.vue'

// US-REPORT-01 契约样例：jsonl 原样行 {seq, action, target, result, ok, screenshot, time}
// screenshot 为服务端落盘路径（Windows 反斜杠形态），前端只取 basename 拼只读端点
const steps = [
  { seq: 1, action: 'open', target: 'https://example.com/login', result: '已打开登录页', ok: true, screenshot: 'D:\\runtime\\reports\\run_9\\screenshots\\step_001.png', time: '10:00:00' },
  { seq: 2, action: 'input', target: '#login-username', result: '输入 demo 成功', ok: true, screenshot: 'D:\\runtime\\reports\\run_9\\screenshots\\step_002.png', time: '10:00:03' },
  { seq: 3, action: 'click', target: '#submit', result: '点击失败：元素不可见', ok: false, screenshot: '', time: '10:00:33' },
]

const mountTimeline = (override = {}) =>
  mount(ReportTimeline, {
    props: { steps: structuredClone(steps), reportId: 9, ...override },
    global: { plugins: [ElementPlus] },
  })

describe('ReportTimeline 节点渲染（US-REPORT-01）', () => {
  it('渲染全部步骤行：seq + 动作原文 tag + target/result 摘要 + time', () => {
    const wrapper = mountTimeline()
    const rows = wrapper.findAll('.timeline-row')
    expect(rows).toHaveLength(3)
    expect(wrapper.text()).toContain('#1')
    expect(wrapper.text()).toContain('#3')
    // 动作原文小 tag（无映射）
    const tags = wrapper.findAll('.action-tag')
    expect(tags.map((t) => t.text())).toEqual(['open', 'input', 'click'])
    expect(wrapper.text()).toContain('https://example.com/login')
    expect(wrapper.text()).toContain('输入 demo 成功')
    expect(wrapper.text()).toContain('10:00:00')
    expect(wrapper.text()).toContain('10:00:33')
    wrapper.unmount()
  })

  it('US-METRICS-03：动作 tag 优先显示 action_label，缺省回退原文', () => {
    const labeled = structuredClone(steps)
    labeled[0].action_label = '打开页面 https://example.com/login'
    const wrapper = mountTimeline({ steps: labeled })
    const tags = wrapper.findAll('.action-tag')
    expect(tags[0].text()).toBe('打开页面 https://example.com/login')
    expect(tags[1].text()).toBe('input')  // 无 action_label → 原文
    wrapper.unmount()
  })

  it('ok=false 步骤节点红标，ok=true 绿标', () => {
    const wrapper = mountTimeline()
    const dots = wrapper.findAll('.node-dot')
    expect(dots).toHaveLength(3)
    expect(dots[0].classes()).toContain('dot-ok')
    expect(dots[1].classes()).toContain('dot-ok')
    expect(dots[2].classes()).toContain('dot-fail')
    wrapper.unmount()
  })

  it('耗时差：首步不显示，后续步显示与上一步 HH:MM:SS 差值秒数', () => {
    const wrapper = mountTimeline()
    const rows = wrapper.findAll('.timeline-row')
    expect(rows[0].find('.step-delta').exists()).toBe(false)
    expect(rows[1].find('.step-delta').text()).toBe('+3s')
    expect(rows[2].find('.step-delta').text()).toBe('+30s')
    wrapper.unmount()
  })

  it('time 无法解析的步骤不显示耗时差（不报错）', () => {
    const wrapper = mountTimeline({
      steps: [
        { seq: 1, action: 'open', target: '', result: '', ok: true, screenshot: '', time: '' },
        { seq: 2, action: 'click', target: '', result: '', ok: true, screenshot: '', time: '10:00:05' },
      ],
    })
    expect(wrapper.findAll('.step-delta')).toHaveLength(0)
    wrapper.unmount()
  })
})

describe('ReportTimeline hover 快速预览', () => {
  it('hover 节点弹出预览：result 全文 + 截图缩略图（basename 拼接 URL，lazy 加载）', async () => {
    const wrapper = mountTimeline()
    const nodeCells = wrapper.findAll('.node-cell')
    expect(wrapper.find('.node-popover').exists()).toBe(false)
    await nodeCells[0].trigger('mouseenter')
    const pop = wrapper.find('.node-popover')
    expect(pop.exists()).toBe(true)
    expect(pop.text()).toContain('已打开登录页')
    const img = pop.find('img')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toBe('/api/v1/ui/reports/9/screenshots/step_001.png')
    expect(img.attributes('loading')).toBe('lazy')
    await nodeCells[0].trigger('mouseleave')
    expect(wrapper.find('.node-popover').exists()).toBe(false)
    wrapper.unmount()
  })

  it('无截图步骤 hover 预览不显示图片', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[2].trigger('mouseenter')
    const pop = wrapper.find('.node-popover')
    expect(pop.exists()).toBe(true)
    expect(pop.text()).toContain('点击失败：元素不可见')
    expect(pop.find('img').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('ReportTimeline 点选详情', () => {
  it('点选节点展示详情：前后截图对照（上一步=执行前 / 本步=执行后，basename URL）+ 全字段', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[1].trigger('click')
    const detail = wrapper.find('.step-detail')
    expect(detail.exists()).toBe(true)
    expect(detail.text()).toContain('执行前')
    expect(detail.text()).toContain('执行后')
    const imgs = detail.findAll('.detail-shots img')
    expect(imgs).toHaveLength(2)
    expect(imgs[0].attributes('src')).toBe('/api/v1/ui/reports/9/screenshots/step_001.png')  // 执行前=上一步截图
    expect(imgs[1].attributes('src')).toBe('/api/v1/ui/reports/9/screenshots/step_002.png')  // 执行后=本步截图
    expect(detail.text()).toContain('input')
    expect(detail.text()).toContain('#login-username')
    expect(detail.text()).toContain('输入 demo 成功')
    expect(detail.text()).toContain('10:00:03')
    wrapper.unmount()
  })

  it('首步点选：执行前无图显示占位「无截图」', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[0].trigger('click')
    const detail = wrapper.find('.step-detail')
    expect(detail.findAll('.shot-placeholder')).toHaveLength(1)
    expect(detail.find('.shot-placeholder').text()).toBe('无截图')
    // 执行后仍为本步截图
    expect(detail.find('.detail-shots img').attributes('src'))
      .toBe('/api/v1/ui/reports/9/screenshots/step_001.png')
    wrapper.unmount()
  })

  it('本步无截图：执行后显示占位「无截图」，执行前仍为上一步截图', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[2].trigger('click')
    const detail = wrapper.find('.step-detail')
    expect(detail.findAll('.shot-placeholder')).toHaveLength(1)
    expect(detail.find('.detail-shots img').attributes('src'))
      .toBe('/api/v1/ui/reports/9/screenshots/step_002.png')
    wrapper.unmount()
  })
})

describe('ReportTimeline 失败-已继续（US-FAULT-01）', () => {
  it('result 以「失败-已继续」开头的行：结果文本带 result-continued（橙）不带 result-fail；普通失败行维持 result-fail', () => {
    const wrapper = mountTimeline({
      steps: [
        { seq: 1, action: 'click', target: '#a', result: '失败-已继续：元素不可见', ok: false, screenshot: '', time: '10:00:00' },
        { seq: 2, action: 'click', target: '#b', result: '失败：等待超时', ok: false, screenshot: '', time: '10:00:01' },
        { seq: 3, action: 'open', target: 'https://example.com', result: '成功', ok: true, screenshot: '', time: '10:00:02' },
      ],
    })
    const results = wrapper.findAll('.step-result')
    expect(results).toHaveLength(3)
    expect(results[0].classes()).toContain('result-continued')
    expect(results[0].classes()).not.toContain('result-fail')
    expect(results[1].classes()).toContain('result-fail')
    expect(results[1].classes()).not.toContain('result-continued')
    expect(results[2].classes()).not.toContain('result-fail')
    expect(results[2].classes()).not.toContain('result-continued')
    wrapper.unmount()
  })
})

describe('ReportTimeline 关键词过滤', () => {
  beforeEach(() => {
    // jsdom 未实现 scrollIntoView，打桩以便断言跳转定位
    window.HTMLElement.prototype.scrollIntoView = vi.fn()
  })

  it('大小写不敏感包含匹配（action+target+result）：命中行高亮 + 计数（当前/总数）', async () => {
    const wrapper = mountTimeline()
    await wrapper.find('.filter-input input').setValue('LOGIN')
    const hitRows = wrapper.findAll('.timeline-row.is-hit')
    expect(hitRows).toHaveLength(2)  // step1 target + step2 target（大小写不敏感）
    expect(wrapper.find('.hit-counter').text()).toBe('1/2')
    wrapper.unmount()
  })

  it('result 字段同样参与匹配（失败步骤可检）', async () => {
    const wrapper = mountTimeline()
    await wrapper.find('.filter-input input').setValue('元素不可见')
    expect(wrapper.findAll('.timeline-row.is-hit')).toHaveLength(1)
    expect(wrapper.find('.timeline-row.is-hit .action-tag').text()).toBe('click')
    expect(wrapper.find('.hit-counter').text()).toBe('1/1')
    wrapper.unmount()
  })

  it('上/下一个命中跳转：计数随动并 scrollIntoView 定位，到边界循环', async () => {
    const wrapper = mountTimeline()
    await wrapper.find('.filter-input input').setValue('login')
    const btns = wrapper.findAll('button')
    const prevBtn = btns.find((b) => b.text() === '上一个')
    const nextBtn = btns.find((b) => b.text() === '下一个')
    await nextBtn.trigger('click')
    expect(wrapper.find('.hit-counter').text()).toBe('2/2')
    expect(window.HTMLElement.prototype.scrollIntoView).toHaveBeenCalled()
    // 当前命中行带 is-active-hit
    expect(wrapper.find('.timeline-row.is-active-hit .action-tag').text()).toBe('input')
    await nextBtn.trigger('click')  // 越过末位循环回首位
    expect(wrapper.find('.hit-counter').text()).toBe('1/2')
    await prevBtn.trigger('click')  // 越过首位循环回末位
    expect(wrapper.find('.hit-counter').text()).toBe('2/2')
    wrapper.unmount()
  })

  it('未命中显示「无命中」提示且全貌保留；清空恢复', async () => {
    const wrapper = mountTimeline()
    const input = wrapper.find('.filter-input input')
    await input.setValue('不存在的关键词')
    expect(wrapper.text()).toContain('无命中')
    expect(wrapper.findAll('.timeline-row.is-hit')).toHaveLength(0)
    expect(wrapper.findAll('.timeline-row')).toHaveLength(3)  // 不删数据
    await input.setValue('')
    expect(wrapper.text()).not.toContain('无命中')
    expect(wrapper.find('.hit-counter').exists()).toBe(false)
    expect(wrapper.findAll('.timeline-row')).toHaveLength(3)
    wrapper.unmount()
  })
})

describe('ReportTimeline 截图悬停放大（#78 BR-10）', () => {
  it('行内缩略图包在 .zoom-wrap 内，内含同图 .zoom-clone 放大副本（aria 隐藏、bg 同源 URL）', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[0].trigger('mouseenter')
    const wrap = wrapper.find('.node-popover .zoom-wrap')
    expect(wrap.exists()).toBe(true)
    // 原图保持 .popover-shot 不变；副本为 div（不重复 img，不干扰既有 img 计数断言）
    expect(wrap.find('.popover-shot').exists()).toBe(true)
    const clone = wrap.find('.zoom-clone')
    expect(clone.exists()).toBe(true)
    expect(clone.attributes('aria-hidden')).toBe('true')
    expect(clone.attributes('style')).toContain('/api/v1/ui/reports/9/screenshots/step_001.png')
    wrapper.unmount()
  })

  it('hover 行内缩略图容器加 is-zoomed 可见类，移出移除', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[0].trigger('mouseenter')
    const wrap = wrapper.find('.node-popover .zoom-wrap')
    expect(wrap.classes()).not.toContain('is-zoomed')
    await wrap.trigger('mouseenter')
    expect(wrap.classes()).toContain('is-zoomed')
    await wrap.trigger('mouseleave')
    expect(wrap.classes()).not.toContain('is-zoomed')
    wrapper.unmount()
  })

  it('点选详情前后对照图均为 .zoom-wrap + .zoom-clone 结构，hover 各自独立加 is-zoomed', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[1].trigger('click')
    const wraps = wrapper.findAll('.step-detail .zoom-wrap')
    expect(wraps).toHaveLength(2)
    expect(wraps[0].find('.zoom-clone').attributes('style'))
      .toContain('/api/v1/ui/reports/9/screenshots/step_001.png')  // 执行前=上一步
    expect(wraps[1].find('.zoom-clone').attributes('style'))
      .toContain('/api/v1/ui/reports/9/screenshots/step_002.png')  // 执行后=本步
    await wraps[0].trigger('mouseenter')
    expect(wraps[0].classes()).toContain('is-zoomed')
    expect(wraps[1].classes()).not.toContain('is-zoomed')  // 互不影响
    await wraps[0].trigger('mouseleave')
    expect(wraps[0].classes()).not.toContain('is-zoomed')
    wrapper.unmount()
  })

  it('点击步骤截图打开全屏查看器，支持 Esc 关闭', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[1].trigger('click')
    const img = wrapper.findAll('.detail-shots img')[1]
    await img.trigger('click')
    await flushPromises()
    const viewer = document.querySelector('.el-image-viewer__wrapper')
    expect(viewer).toBeTruthy()
    expect(viewer.querySelector('.el-image-viewer__img').getAttribute('src'))
      .toBe('/api/v1/ui/reports/9/screenshots/step_002.png')
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    await flushPromises()
    expect(document.querySelector('.el-image-viewer__wrapper')).toBeNull()
    wrapper.unmount()
  })
  it('无截图占位行不渲染 .zoom-wrap（执行前/后占位逻辑不变）', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[0].trigger('click')  // 首步：执行前无图
    const detail = wrapper.find('.step-detail')
    expect(detail.findAll('.shot-placeholder')).toHaveLength(1)
    expect(detail.findAll('.zoom-wrap')).toHaveLength(1)  // 仅执行后有图一处
    wrapper.unmount()
  })

  it('P2-2：放大副本 fixed 视口定位——hover 时内联注入 wrap 矩形中心+尺寸（脱 overflow 容器不裁剪）', async () => {
    const wrapper = mountTimeline()
    await wrapper.findAll('.node-cell')[1].trigger('click')
    const wrap = wrapper.find('.step-detail .zoom-wrap')
    // jsdom getBoundingClientRect 返回全零，打桩为确定矩形以验证中心换算
    wrap.element.getBoundingClientRect = () => ({ left: 100, top: 200, width: 300, height: 160 })
    await wrap.trigger('mouseenter')
    expect(wrap.classes()).toContain('is-zoomed')
    const style = wrap.find('.zoom-clone').attributes('style')
    expect(style).toContain('left: 250px')   // 100 + 300/2（视口中心 X）
    expect(style).toContain('top: 280px')    // 200 + 160/2（视口中心 Y）
    expect(style).toContain('width: 300px')
    expect(style).toContain('height: 160px')
    await wrap.trigger('mouseleave')
    expect(wrap.classes()).not.toContain('is-zoomed')
    // 移出后内联定位保留：副本原地淡出，不跳变
    expect(wrap.find('.zoom-clone').attributes('style')).toContain('left: 250px')
    wrapper.unmount()
  })
})

describe('ReportTimeline #91-C 同画面折叠', () => {
  const grouped = [
    { seq: 1, action: 'click', target: '#a', result: '成功', ok: true, screenshot: 'a.png', time: '10:00:00', group: { head: true, size: 3, start: 1, end: 3 } },
    { seq: 2, action: 'click', target: '#b', result: '成功', ok: true, screenshot: 'b.png', time: '10:00:01', group: { head: false, size: 3, start: 1, end: 3 } },
    { seq: 3, action: 'click', target: '#c', result: '成功', ok: true, screenshot: 'c.png', time: '10:00:02', group: { head: false, size: 3, start: 1, end: 3 } },
    { seq: 4, action: 'click', target: '#d', result: '失败：元素不可见', ok: false, screenshot: 'd.png', time: '10:00:03' },
  ]

  it('组头角标文案 + 组内非首行「同上 ⤴」', () => {
    const wrapper = mount(ReportTimeline, {
      props: { steps: structuredClone(grouped), reportId: 9 },
      global: { plugins: [ElementPlus] },
    })
    const tags = wrapper.findAll('.group-tag')
    expect(tags).toHaveLength(3)
    expect(tags[0].text()).toContain('同画面 ×3')
    expect(tags[0].attributes('title')).toContain('步骤 1-3 同画面（3 步）')
    expect(tags[1].text()).toBe('同上 ⤴')
    expect(tags[2].text()).toBe('同上 ⤴')
    // 失败行永不带组标记
    const failRow = wrapper.findAll('.timeline-row')[3]
    expect(failRow.find('.group-tag').exists()).toBe(false)
    wrapper.unmount()
  })

  it('非首行默认不加载截图，点击「同上」展开后可预览', async () => {
    const wrapper = mount(ReportTimeline, {
      props: { steps: structuredClone(grouped), reportId: 9 },
      global: { plugins: [ElementPlus] },
    })
    const secondRow = wrapper.findAll('.timeline-row')[1]
    await secondRow.find('.node-cell').trigger('mouseenter')
    expect(secondRow.find('.popover-same').exists()).toBe(true)
    expect(secondRow.find('.popover-shot').exists()).toBe(false)

    await secondRow.find('.same-tag').trigger('click')
    await secondRow.find('.node-cell').trigger('mouseenter')
    expect(secondRow.find('.popover-shot').exists()).toBe(true)
    wrapper.unmount()
  })

  it('无 group 字段时保持旧渲染（不出现折叠标记）', () => {
    const wrapper = mountTimeline()
    expect(wrapper.find('.group-tag').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('ReportTimeline 失败行人话描述（US-ELEM-04 V2/F5）', () => {
  it('带 locator_desc 的失败行：目标位显示人话描述 + 中文原因，title 保留原始 target', () => {
    const withDesc = structuredClone(steps)
    withDesc[2].action_label = '点击'
    withDesc[2].locator_desc = 'ID「submit」'
    const wrapper = mountTimeline({ steps: withDesc })
    const failRow = wrapper.findAll('.timeline-row')[2]
    expect(failRow.find('.action-tag').text()).toBe('点击')
    expect(failRow.find('.step-target').text()).toBe('ID「submit」')
    expect(failRow.find('.step-target').attributes('title')).toBe('#submit')
    expect(failRow.find('.step-result').text()).toContain('点击失败：元素不可见')
    wrapper.unmount()
  })

  it('locator_desc 为「自定义定位」或缺省时回退原始 target（open 步 URL 直读不回退成人话）', () => {
    const fb = structuredClone(steps)
    fb[2].locator_desc = '自定义定位'
    const wrapper = mountTimeline({ steps: fb })
    expect(wrapper.findAll('.timeline-row')[2].find('.step-target').text()).toBe('#submit')
    // 无 locator_desc 字段（历史报告）：维持原文渲染
    const legacy = mountTimeline()
    expect(legacy.findAll('.timeline-row')[0].find('.step-target').text())
      .toBe('https://example.com/login')
    wrapper.unmount()
    legacy.unmount()
  })

  it('点选详情面板透出「元素」行（locator_desc），无该字段显示 -', async () => {
    const withDesc = structuredClone(steps)
    withDesc[2].locator_desc = 'ID「submit」'
    const wrapper = mountTimeline({ steps: withDesc })
    await wrapper.findAll('.node-cell')[2].trigger('click')
    const detail = wrapper.find('.step-detail')
    expect(detail.text()).toContain('元素')
    expect(detail.text()).toContain('ID「submit」')
    wrapper.unmount()

    const legacy = mountTimeline()
    await legacy.findAll('.node-cell')[0].trigger('click')
    const legacyDetail = legacy.find('.step-detail')
    expect(legacyDetail.text()).toContain('元素')
    wrapper.unmount()
  })
})
