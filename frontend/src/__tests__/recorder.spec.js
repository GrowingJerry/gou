/**
 * recorder.js 核心逻辑测试（vitest + jsdom，真实执行脚本文件）
 */
import { describe, it, expect, vi, beforeAll, beforeEach, afterEach } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'

const recorderCode = fs.readFileSync(
  path.resolve(process.cwd(), '../backend/client_runtime/public/recorder.js'),
  'utf-8'
)

let initialSteps = []

function loadRecorder() {
  window.saveStep = vi.fn()
  window.logInfo = vi.fn()
  window.eval(recorderCode)  // IIFE 注入（含防重复注入守卫，仅首次生效）
}

function steps() {
  return window.saveStep.mock.calls.map((c) => JSON.parse(c[0]))
}

beforeAll(() => {
  loadRecorder()
  initialSteps = steps()
})

beforeEach(() => {
  window.__resetRecorder()
  window.saveStep.mockClear()
  window.logInfo.mockClear()
  document.body.innerHTML = ''
})

afterEach(() => {
  vi.useRealTimers()
})

describe('generateSelector 优先级（定位链路 2.0，US-SELECTOR-02）', () => {
  it('id 优先 → #id', () => {
    document.body.innerHTML = '<button id="login-btn">OK</button>'
    const el = document.querySelector('button')
    expect(window.__recorder.generateSelector(el)).toEqual({ method: 'css selector', value: '#login-btn', elemIndex: 0 })
  })

  it('BUG-026：EP 动态 id 不采，降级 placeholder', () => {
    document.body.innerHTML = '<input id="el-id-7507-3" placeholder="请输入用户名">'
    const el = document.querySelector('input')
    expect(window.__recorder.generateSelector(el)).toEqual({
      method: 'css selector', value: 'input[placeholder="请输入用户名"]', elemIndex: 0,
    })
  })

  it('BUG-026：动态 id + 无 placeholder 的密码框 → type=password', () => {
    document.body.innerHTML = '<input id="el-id-7507-4" type="password" class="el-input__inner">'
    const el = document.querySelector('input')
    expect(window.__recorder.generateSelector(el)).toEqual({
      method: 'css selector', value: 'input[type="password"]', elemIndex: 0,
    })
  })

  it('BUG-026：class 多命中时不采，落 xpath', () => {
    document.body.innerHTML = '<input class="el-input__inner"><input class="el-input__inner">'
    const el = document.querySelector('input')
    const sel = window.__recorder.generateSelector(el)
    expect(sel.method).toBe('xpath')
    expect(sel.value).not.toContain('el-input__inner')
  })

  it('name 唯一 → [name=...]', () => {
    document.body.innerHTML = '<input name="username">'
    const el = document.querySelector('input')
    expect(window.__recorder.generateSelector(el)).toEqual({ method: 'css selector', value: '[name="username"]', elemIndex: 0 })
  })

  it('data-testid → [data-testid=...]', () => {
    document.body.innerHTML = '<span data-testid="submit">x</span>'
    const el = document.querySelector('span')
    expect(window.__recorder.generateSelector(el)).toEqual({ method: 'css selector', value: '[data-testid="submit"]', elemIndex: 0 })
  })

  it('class 组合过滤动态类（active/hover 等剔除）', () => {
    document.body.innerHTML = '<div class="btn primary active"></div>'
    const el = document.querySelector('div')
    expect(window.__recorder.generateSelector(el)).toEqual({ method: 'css selector', value: '.btn.primary', elemIndex: 0 })
  })

  it('无可用属性 → xpath 锚定（同 tag 文本锚，非 Full Path，US-SELECTOR-02）', () => {
    document.body.innerHTML = '<div><span>a</span><span>b</span></div>'
    const el = document.querySelectorAll('span')[1]
    const result = window.__recorder.generateSelector(el)
    expect(result.method).toBe('xpath')
    expect(result.value).toBe("//span[normalize-space(.)='b']")
    expect(result.value).not.toContain('/html/body')
    expect(result.elemIndex).toBe(0)
  })

  it('issue #30：SVG 图形聚合文本不出全文谓语，落文档级序号（画布文本漂移必失效）', () => {
    document.body.innerHTML = '<svg><text>数据库输出数据库输入</text></svg><svg><text>x</text></svg>'
    const el = document.querySelectorAll('svg')[0]
    const result = window.__recorder.generateSelector(el)
    expect(result.method).toBe('xpath')
    expect(result.value).not.toContain('normalize-space')  // 全文精确相等谓语不再产出
    expect(result.value).toBe('(//svg)[1]')  // 文档级序号兜底
  })

  it('issue #30：canvas 同样跳过全文谓语（回退文本也视为不稳定内容）', () => {
    document.body.innerHTML = '<canvas>浏览器不支持</canvas>'
    const el = document.querySelector('canvas')
    const result = window.__recorder.generateSelector(el)
    expect(result.method).toBe('xpath')
    expect(result.value).not.toContain('normalize-space')
    expect(result.value).toBe('(//canvas)[1]')
  })

  it('#104 行内按钮：取「唯一行身份 × 行内元素」双锚 xpath', () => {
    document.body.innerHTML = `
      <table><tbody>
        <tr><td>用户A</td><td>10</td><td><button class="op">编辑</button></td></tr>
        <tr><td>用户B</td><td>20</td><td><button class="op">编辑</button></td></tr>
      </tbody></table>`
    const el = document.querySelector('tr button')
    const sel = window.__recorder.generateSelector(el)
    expect(sel.method).toBe('xpath')
    expect(sel.value).toBe("//tr[contains(., '用户A')]//button[normalize-space(.)='编辑']")
    expect(sel.rowAmbiguous).toBeUndefined()
  })

  it('#104 行身份不唯一：回退原链并打 rowAmbiguous 标', () => {
    document.body.innerHTML = `
      <table><tbody>
        <tr><td>张三</td><td>10</td><td><button class="op">编辑</button></td></tr>
        <tr><td>张三</td><td>20</td><td><button class="op">编辑</button></td></tr>
      </tbody></table>`
    const el = document.querySelector('tr button')
    const sel = window.__recorder.generateSelector(el)
    expect(sel.method).toBe('role')
    expect(sel.rowAmbiguous).toBe(true)
  })

  it('#104 非行内独立按钮不误判行作用域', () => {
    document.body.innerHTML = '<div id="wrap"><button>提交</button></div>'
    const sel = window.__recorder.generateSelector(document.querySelector('button'))
    expect(sel).toEqual({ method: 'role', value: 'button:提交', elemIndex: 0 })
  })

  it('#104 aria-label 行内控件：用属性谓语而非 normalize-space（防死锚）', () => {
    document.body.innerHTML = `
      <table><tbody>
        <tr><td>订单A</td><td>10</td><td><button class="op" aria-label="删除"></button></td></tr>
        <tr><td>订单B</td><td>20</td><td><button class="op" aria-label="删除"></button></td></tr>
      </tbody></table>`
    const el = document.querySelector('tbody button')
    const sel = window.__recorder.generateSelector(el)
    expect(sel.method).toBe('xpath')
    expect(sel.value).toBe("//tr[contains(., '订单A')]//button[@aria-label='删除']")
    expect(sel.value).not.toContain("normalize-space(.)='删除'")
  })

  it('#104 非组合行 li（导航 <li><a>）不再视作行容器', () => {
    document.body.innerHTML = '<ul><li><a href="/home">首页</a></li></ul>'
    const sel = window.__recorder.generateSelector(document.querySelector('a'))
    expect(sel.rowAmbiguous).toBeUndefined()
    expect(sel.value).not.toContain('//li')
  })

  it('#107 动态文本（计数）不作 role/文本锚', () => {
    document.body.innerHTML = '<div><button>共 10 条</button></div>'
    const el = document.querySelector('button')
    const sel = window.__recorder.generateSelector(el)
    expect(sel.value).toBe('(//button)[1]')
    const cands = window.__recorder.generateCandidates(el, sel)
    expect(cands.some((c) => String(c.value).includes('共 10 条'))).toBe(false)
  })

  it('#103 SVG 锚点：分组文本 × 图形产出命名空间安全双锚', () => {
    document.body.innerHTML = `
      <svg>
        <g><text>节点A</text><circle cx="10" cy="10" r="4"></circle><circle cx="20" cy="10" r="4" fill="#f00"></circle></g>
        <g><text>节点B</text><circle cx="50" cy="10" r="4" fill="#0f0"></circle></g>
      </svg>`
    const el = document.querySelectorAll('circle')[2]  // 节点B 的锚点
    const sel = window.__recorder.generateSelector(el)
    expect(sel.method).toBe('xpath')
    expect(sel.value).toBe('//*[local-name()="g"][contains(., \'节点B\')]//*[local-name()="circle"]')
    expect(sel.geomAnchor).toBe(true)
    expect(sel.elemIndex).toBe(0)

    const secondInA = document.querySelectorAll('circle')[1]
    const selA = window.__recorder.generateSelector(secondInA)
    expect(selA.value).toContain('节点A')
    expect(selA.elemIndex).toBe(1)  // 同分组第二个图形 → 序号 1

    const cands = window.__recorder.generateCandidates(el, sel)
    expect(cands.some((c) => String(c.value).includes('local-name()="circle"'))).toBe(false)  // 与 primary 同形态去重
  })
})

describe('#108 键盘捕获面（控制键 / 组合键 / 连按计数）', () => {
  it('Esc 关弹窗 → key_press[Escape]', () => {
    vi.useFakeTimers()
    document.body.innerHTML = '<div id="dlg">弹窗</div>'
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    vi.advanceTimersByTime(1100)  // 连按合并窗口落盘
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('key_press')
    expect(s[0].extra.key).toBe('Escape')
  })

  it('方向键连按 3 次 → 1 条 press_count=3（焦点元素随步骤携带）', () => {
    vi.useFakeTimers()
    document.body.innerHTML = '<div id="grid" tabindex="0">grid</div>'
    const grid = document.querySelector('#grid')
    grid.focus()
    for (let i = 0; i < 3; i++) {
      grid.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))
      vi.advanceTimersByTime(200)
    }
    vi.advanceTimersByTime(1100)
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].extra).toMatchObject({ key: 'ArrowDown', press_count: 3 })
    expect(s[0].value).toBe('#grid')
  })

  it('组合键 Ctrl+A → Playwright 形态 Control+a', () => {
    document.body.innerHTML = '<input id="kw">'
    const el = document.querySelector('#kw')
    el.focus()
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', ctrlKey: true, bubbles: true }))
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('key_press')
    expect(s[0].extra.key).toBe('Control+a')
  })

  it('相邻不同键不被 2 秒去重吞掉（去重键含键名）', () => {
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
    const keys = steps().map((x) => x.extra.key)
    expect(keys).toEqual(['Escape', 'Enter'])
  })

  it('纯字符键不产生 key_press 噪音（输入步已承载值）', () => {
    vi.useFakeTimers()
    document.body.innerHTML = '<input id="kw2">'
    const el = document.querySelector('#kw2')
    el.focus()
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', bubbles: true }))
    el.value = 'a'
    el.dispatchEvent(new Event('input', { bubbles: true }))
    vi.advanceTimersByTime(600)
    const s = steps()
    expect(s.filter((x) => x.action === 'key_press').length).toBe(0)
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('input')
  })

  it('编辑控件内 Backspace 不重复录（值变化已由 input 步骤承载）', () => {
    vi.useFakeTimers()
    document.body.innerHTML = '<input id="kw3">'
    const el = document.querySelector('#kw3')
    el.focus()
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Backspace', bubbles: true }))
    vi.advanceTimersByTime(1100)
    expect(steps().length).toBe(0)
  })

  it('Shift+Tab / Ctrl+Enter 保留修饰键组合形态', () => {
    document.body.innerHTML = '<input id="kw4">'
    const el = document.querySelector('#kw4')
    el.focus()
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', shiftKey: true, bubbles: true }))
    el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true }))
    const keys = steps().map((s) => s.extra.key)
    expect(keys).toEqual(['Shift+Tab', 'Control+Enter'])
  })
})

describe('getTagHtml', () => {
  it('HTML 快照限制 500 长度并追加省略号', () => {
    document.body.innerHTML = '<div id="x">' + 'y'.repeat(600) + '</div>'
    const html = window.__recorder.getTagHtml(document.querySelector('#x'))
    expect(html.length).toBe(503)
    expect(html.endsWith('...')).toBe(true)
  })
})

describe('事件捕获与回传', () => {
  it('初始 open 步骤（注入即记录当前 URL）', () => {
    expect(initialSteps.length).toBeGreaterThan(0)
    expect(initialSteps[0].action).toBe('open')
    expect(initialSteps[0].value).toContain('http://localhost')  // vitest jsdom 默认带 :3000 端口
  })

  it('click 捕获：action/method/value/tag_html 字段正确', () => {
    document.body.innerHTML = '<button id="login-btn">Login</button>'
    document.querySelector('#login-btn').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('click')
    expect(s[0].method).toBe('css selector')
    expect(s[0].value).toBe('#login-btn')
    expect(s[0].tag_html).toContain('login-btn')
  })

  it('data-testid 元素无交互特征也可捕获点击', () => {
    document.body.innerHTML = '<span data-testid="submit">提交</span>'
    document.querySelector('span').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('click')
    expect(s[0].value).toBe('[data-testid="submit"]')
  })

  it('input 500ms 防抖合并：连续输入 hello 只产生 1 条步骤', () => {
    vi.useFakeTimers()
    document.body.innerHTML = '<input name="username">'
    const el = document.querySelector('input')
    let text = ''
    for (const ch of 'hello') {
      text += ch
      el.value = text
      el.dispatchEvent(new Event('input', { bubbles: true }))
      vi.advanceTimersByTime(100)
    }
    vi.advanceTimersByTime(600)
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('input')
    expect(s[0].input_value).toBe('hello')
    expect(s[0].value).toBe('[name="username"]')
  })

  it('#109 原生 select 变更 → select_option（label 入值、value 入 extra，input 事件不重复录）', () => {
    vi.useFakeTimers()
    document.body.innerHTML = `
      <select id="priority">
        <option value="1">高</option>
        <option value="2">中</option>
      </select>`
    const el = document.querySelector('#priority')
    el.value = '2'
    el.dispatchEvent(new Event('input', { bubbles: true }))
    el.selectedIndex = 1
    el.dispatchEvent(new Event('change', { bubbles: true }))
    vi.advanceTimersByTime(600)
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('select_option')
    expect(s[0].input_value).toBe('中')
    expect(s[0].extra.option_value).toBe('2')
    expect(s[0].value).toBe('#priority')
  })

  it('#109 label 相同 value 不同：去重键含 value，不吞第二步', () => {
    document.body.innerHTML = `
      <select id="dup">
        <option value="a">同名</option>
        <option value="b">同名</option>
      </select>`
    const el = document.querySelector('#dup')
    el.selectedIndex = 0
    el.dispatchEvent(new Event('change', { bubbles: true }))
    el.selectedIndex = 1
    el.dispatchEvent(new Event('change', { bubbles: true }))
    const s = steps()
    expect(s.length).toBe(2)
    expect(s.map((item) => item.extra.option_value)).toEqual(['a', 'b'])
  })

  it('2 秒去重：相同操作窗口内丢弃，窗口外放行', () => {
    vi.useFakeTimers()
    document.body.innerHTML = '<button id="b">x</button>'
    const btn = document.querySelector('#b')
    btn.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    btn.dispatchEvent(new MouseEvent('click', { bubbles: true }))  // 同一时刻 → 去重
    expect(steps().length).toBe(1)
    expect(window.logInfo.mock.calls.some((c) => String(c[0]).includes('[去重]'))).toBe(true)
    vi.advanceTimersByTime(2500)  // 超出 2s 窗口
    btn.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(steps().length).toBe(2)
  })

  it('password 输入打标并掩码（input_value=***，extra.sensitive=true）', () => {
    vi.useFakeTimers()
    document.body.innerHTML = '<input type="password" id="pwd">'
    const el = document.querySelector('#pwd')
    el.value = 'secret123'
    el.dispatchEvent(new Event('input', { bubbles: true }))
    vi.advanceTimersByTime(600)
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].input_value).toBe('***')
    expect(s[0].extra.sensitive).toBe(true)
  })

  it('BUG-031：眼睛图标切成 text 的密码框（autocomplete=current-password）同样掩码', () => {
    vi.useFakeTimers()
    document.body.innerHTML = '<input type="text" autocomplete="current-password" id="pwd2">'
    const el = document.querySelector('#pwd2')
    el.value = 'Test@123456'
    el.dispatchEvent(new Event('input', { bubbles: true }))
    vi.advanceTimersByTime(600)
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].input_value).toBe('***')
    expect(s[0].extra.sensitive).toBe(true)
  })

  it('SPA 导航（pushState）→ open 步骤', async () => {
    // 导航轮询的 setInterval 在脚本注入时（真实定时器环境）注册，
    // fake timers 管不到已注册的 interval，此处用真实等待
    window.history.pushState({}, '', '/spa-page')
    await new Promise((r) => setTimeout(r, 1200))
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('open')
    expect(s[0].value).toContain('/spa-page')
    window.history.pushState({}, '', '/')
  })

  it('stopRecording 后不再记录新步骤', () => {
    document.body.innerHTML = '<button id="b">x</button>'
    window.stopRecording()
    expect(window.__isRecording()).toBe(false)
    document.querySelector('#b').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(steps().length).toBe(0)
  })

  it('纯文本/静态元素点击不记录（无交互特征回退过滤）', () => {
    document.body.innerHTML = '<div class="plain">text</div>'
    document.querySelector('.plain').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(steps().length).toBe(0)
  })
})

describe('悬浮工具条与断言模式（1.3.2）', () => {
  beforeEach(() => {
    window.__recorder.createToolbar()  // 外层 beforeEach 清空了 body，重挂工具条
  })

  it('工具条渲染：状态灯/文字/计数/断言/等待/停止齐全', () => {
    const bar = document.querySelector('.recorder-toolbar')
    expect(bar).toBeTruthy()
    expect(bar.querySelector('.recorder-status')).toBeTruthy()
    expect(bar.querySelector('.recorder-status-text').textContent).toBe('录制中')
    expect(document.getElementById('recorder-step-counter').textContent).toBe('0 步')
    expect(bar.querySelector('.assert-btn')).toBeTruthy()
    expect(bar.querySelector('.stop-btn')).toBeTruthy()
  })

  it('步骤计数随操作实时更新', () => {
    document.body.insertAdjacentHTML('beforeend', '<button id="c1">x</button>')
    document.querySelector('#c1').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(document.getElementById('recorder-step-counter').textContent).toBe('1 步')
  })

  it('断言模式切换：按钮文字变化 + 状态翻转', () => {
    const btn = document.querySelector('.recorder-toolbar .assert-btn')
    btn.click()
    expect(window.__assertModeActive).toBe(true)
    expect(btn.textContent).toContain('开启')
    btn.click()
    expect(window.__assertModeActive).toBe(false)
  })

  it('#110 工具条悬停按钮：点选目标记 hover 步（selector/locators/tag_html 三件套）', () => {
    document.body.insertAdjacentHTML('beforeend', '<button id="avatar">头像</button>')
    document.querySelector('.recorder-toolbar .hover-btn').click()
    expect(window.__hoverModeActive).toBe(true)

    document.querySelector('#avatar').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('hover')
    expect(s[0].value).toBe('#avatar')
    expect(s[0].tag_html).toContain('avatar')
    expect(Array.isArray(s[0].locators)).toBe(true)
    expect(window.__hoverModeActive).toBe(false)  // 记录后自动退出
  })

  it('#110 悬停与断言模式互斥（同一点选交互不叠加）', () => {
    document.querySelector('.recorder-toolbar .hover-btn').click()
    window.__setAssertMode(true)
    expect(window.__hoverModeActive).toBe(false)
    expect(window.__assertModeActive).toBe(true)
    window.__setHoverMode(true)
    expect(window.__assertModeActive).toBe(false)
    expect(window.__hoverModeActive).toBe(true)
  })

  it('#103 几何锚点步骤携带 geom_anchor 标', () => {
    document.body.insertAdjacentHTML(
      'beforeend', '<svg><g><text>节点A</text><circle cx="10" cy="10" r="4" fill="#f00"></circle></g></svg>')
    window.__setHoverMode(true)
    document.querySelector('circle').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('hover')
    expect(s[0].extra.geom_anchor).toBe(true)
  })

  it('#104 同名行：步骤 extra 携带 row_ambiguous 标', () => {
    document.body.insertAdjacentHTML('beforeend', `
      <table><tbody>
        <tr><td>张三</td><td>10</td><td><button class="op">编辑</button></td></tr>
        <tr><td>张三</td><td>20</td><td><button class="op">编辑</button></td></tr>
      </tbody></table>`)
    document.querySelector('tbody button').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].extra.row_ambiguous).toBe(true)
  })

  it('#112 属性断言：录入属性名与当前布尔值（extra.attribute/operator）', () => {
    document.body.insertAdjacentHTML('beforeend', '<button id="save" disabled>保存</button>')
    window.__setAssertMode(true)
    document.querySelector('#save').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    const dialog = document.querySelector('.recorder-assert-dialog')
    dialog.querySelector('.assert-attr-input').value = 'disabled'
    dialog.querySelector('.assert-attribute-btn').click()
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('assert_attribute')
    expect(s[0].input_value).toBe('true')
    expect(s[0].extra.attribute).toBe('disabled')
    expect(s[0].extra.operator).toBe('contains')  // 对话框操作符默认「包含」原样落库
  })

  it('#112 不可见断言：仅定位不取值', () => {
    document.body.insertAdjacentHTML('beforeend', '<div id="row">行</div>')
    window.__setAssertMode(true)
    document.querySelector('#row').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    document.querySelector('.recorder-assert-dialog .assert-hidden-btn').click()
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('assert_hidden')
    expect(s[0].input_value).toBe('')
  })

  it('#112 文本断言操作符：选择正则后随 extra 落库', () => {
    document.body.insertAdjacentHTML('beforeend', '<div id="msg">order-2026</div>')
    window.__setAssertMode(true)
    document.querySelector('#msg').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    const dialog = document.querySelector('.recorder-assert-dialog')
    dialog.querySelector('.assert-operator-select').value = 'regex'
    dialog.querySelector('.assert-text-btn').click()
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('assert_text')
    expect(s[0].extra.operator).toBe('regex')
  })

  it('#112 页面断言：URL 免点选直填', () => {
    document.querySelector('.recorder-toolbar .page-assert-btn').click()
    const dialog = document.querySelector('.recorder-mini-dialog')
    expect(dialog).toBeTruthy()
    dialog.querySelector('.page-assert-type').value = 'url'
    dialog.querySelector('.page-assert-operator').value = 'contains'
    dialog.querySelector('.page-assert-value').value = '/admin'
    dialog.querySelector('.page-assert-confirm').click()
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('assert_url')
    expect(s[0].input_value).toBe('/admin')
    expect(s[0].method).toBe('')
  })

  it('#112 断言对话框内输入/下拉不录成业务步骤（验收发现）', () => {
    document.body.insertAdjacentHTML('beforeend', '<div id="target2">x</div>')
    window.__setAssertMode(true)
    document.querySelector('#target2').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    const dialog = document.querySelector('.recorder-assert-dialog')
    const attr = dialog.querySelector('.assert-attr-input')
    attr.value = 'disabled'
    attr.dispatchEvent(new Event('input', { bubbles: true }))
    const op = dialog.querySelector('.assert-operator-select')
    op.value = 'eq'
    op.dispatchEvent(new Event('change', { bubbles: true }))
    expect(steps().length).toBe(0)
    dialog.querySelector('.assert-cancel-btn').click()
  })

  it('断言流程：开启→点元素→对话框出现→文本断言落库', () => {
    document.body.insertAdjacentHTML('beforeend', '<div id="target">预期文本ABC</div>')
    window.__setAssertMode(true)
    document.querySelector('#target').dispatchEvent(new MouseEvent('click', { bubbles: true }))

    const dialog = document.querySelector('.recorder-assert-dialog')
    expect(dialog).toBeTruthy()
    dialog.querySelector('.assert-text-btn').click()

    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('assert_text')
    expect(s[0].value).toBe('#target')
    expect(s[0].input_value).toBe('预期文本ABC')
    expect(window.__assertModeActive).toBe(false)  // 完成后自动退出断言模式
    expect(document.querySelector('.recorder-assert-dialog')).toBeNull()
  })

  it('#113 断言输入框：预填控件当前值（inner_text 恒空）', () => {
    document.body.insertAdjacentHTML('beforeend', '<input id="kw" value="张三">')
    window.__setAssertMode(true)
    document.querySelector('#kw').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    document.querySelector('.recorder-assert-dialog .assert-text-btn').click()
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('assert_text')
    expect(s[0].input_value).toBe('张三')
  })

  it('#113 断言原生 select：预填选中 option 的 label', () => {
    document.body.insertAdjacentHTML(
      'beforeend',
      '<select id="city"><option value="bj">北京</option><option value="sh">上海</option></select>')
    const el = document.querySelector('#city')
    el.selectedIndex = 1
    window.__setAssertMode(true)
    el.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    document.querySelector('.recorder-assert-dialog .assert-text-btn').click()
    expect(steps()[0].input_value).toBe('上海')
  })

  it('#113 安全：密码框不做文本断言，且预填不持有明文', () => {
    document.body.insertAdjacentHTML('beforeend', '<input type="password" id="pwd" value="secret123">')
    window.__setAssertMode(true)
    document.querySelector('#pwd').dispatchEvent(new MouseEvent('click', { bubbles: true }))

    const dialog = document.querySelector('.recorder-assert-dialog')
    const textBtn = dialog.querySelector('.assert-text-btn')
    expect(textBtn.disabled).toBe(true)
    expect(window.__assertTarget.assertText).toBe('')
    expect(window.__assertTarget.sensitive).toBe(true)

    window.__confirmAssert('text')  // 即使程序触发也被拦
    expect(steps().length).toBe(0)
    expect(window.logInfo.mock.calls.some(
      (c) => String(c[0]).includes('密码框不做文本断言'))).toBe(true)

    // 可见断言仍可用（仅定位，不含值）
    window.__setAssertMode(true)
    document.querySelector('#pwd').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    window.__confirmAssert('visible')
    expect(steps().length).toBe(1)
    expect(steps()[0].action).toBe('assert_visible')
  })

  it('断言流程：可见断言分支（无 input_value）', () => {
    document.body.insertAdjacentHTML('beforeend', '<span id="v">shown</span>')
    window.__setAssertMode(true)
    document.querySelector('#v').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    document.querySelector('.recorder-assert-dialog .assert-visible-btn').click()
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('assert_visible')
    expect(s[0].input_value).toBe('')
  })

  it('断言流程：取消不记步骤', () => {
    document.body.insertAdjacentHTML('beforeend', '<div id="cancel-target">x</div>')
    window.__setAssertMode(true)
    document.querySelector('#cancel-target').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    document.querySelector('.recorder-assert-dialog .assert-cancel-btn').click()
    expect(steps().length).toBe(0)
    expect(window.__assertModeActive).toBe(false)
  })

  it('等待按钮：对话框输入秒数 → sleep 步骤', () => {
    // ec30a01 起为自定义 DOM 对话框（Playwright 会自动 dismiss 原生 prompt，禁用原生）
    const bar = document.querySelector('.recorder-toolbar')
    const waitBtn = Array.from(bar.querySelectorAll('button')).find((b) => b.textContent.includes('等待'))
    waitBtn.click()
    const dialog = document.querySelector('.recorder-mini-dialog')
    expect(dialog).toBeTruthy()
    dialog.querySelector('.wait-seconds-input').value = '2'
    dialog.querySelector('.wait-confirm-btn').click()
    const s = steps()
    expect(s.length).toBe(1)
    expect(s[0].action).toBe('sleep')
    expect(s[0].value).toBe('2')
    // 对话框确认后即移除
    expect(document.querySelector('.recorder-mini-dialog')).toBeNull()
  })

  it('停止按钮：确认后停止录制 + 灰化 + 通知 Python 端', () => {
    window.__notifyStop = vi.fn()
    document.querySelector('.recorder-toolbar .stop-btn').click()
    // 原生 confirm 已弃用：先弹自定义确认框
    const dialog = document.querySelector('.recorder-mini-dialog')
    expect(dialog).toBeTruthy()
    dialog.querySelector('.stop-confirm-btn').click()

    expect(window.__isRecording()).toBe(false)
    expect(window.__notifyStop).toHaveBeenCalled()
    const bar = document.querySelector('.recorder-toolbar')
    expect(bar.style.opacity).toBe('0.5')
    expect(bar.querySelector('.recorder-status-text').textContent).toBe('已停止')

    // 停止后点击不再记录
    document.body.insertAdjacentHTML('beforeend', '<button id="after-stop">x</button>')
    document.querySelector('#after-stop').dispatchEvent(new MouseEvent('click', { bubbles: true }))
    expect(steps().length).toBe(0)
  })

  it('停止降级：Python 端未注册 __notifyStop 时不报错且留痕', () => {
    delete window.__notifyStop  // 模拟 Python 端未注册
    document.querySelector('.recorder-toolbar .stop-btn').click()
    document.querySelector('.recorder-mini-dialog .stop-confirm-btn').click()

    expect(window.__isRecording()).toBe(false)
    expect(window.logInfo.mock.calls.some((c) => String(c[0]).includes('未注册 __notifyStop'))).toBe(true)
  })
})
