import { beforeAll, describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

// 加载被测页录制器（IIFE 依赖 jsdom 全局 window/document；副作用挂 window.__recorder）
// 路径相对 spec 文件解析（与 cwd 无关）：src/__tests__ → 仓库根
const recorderPath = resolve(__dirname, '../../../backend/client_runtime/public/recorder.js')
const src = readFileSync(recorderPath, 'utf-8')
// eslint-disable-next-line no-new-func
new Function(src)()

const R = () => window.__recorder

describe('recorder.js 容器判定层（US-SELECTOR-01）', () => {
  beforeAll(() => {
    expect(R()).toBeTruthy()
    expect(typeof R().resolveContainerClick).toBe('function')
  })

  it('① el-select 触发器 → 容器级 css（就近 label 关联）', () => {
    document.body.innerHTML = `
      <div class="el-form-item"><label>环境</label>
        <div class="el-select"><div class="el-select__wrapper"><input readonly /></div></div>
      </div>`
    const hit = R().resolveContainerClick(document.querySelector('.el-select__wrapper'))
    expect(hit).toBeTruthy()
    expect(hit.selector).toEqual({
      method: 'css selector',
      value: '.el-form-item:has-text("环境") .el-select',
    })
    expect(hit.elemIndex).toBe(0)
    expect(hit.extra.container_name).toBe('el-select')
  })

  it('① 同名 label 重复时触发器回退容器类+页内序号', () => {
    document.body.innerHTML = `
      <div class="el-form-item"><label>环境</label><div class="el-select"><div class="el-select__wrapper"></div></div></div>
      <div class="el-form-item"><label>环境</label><div class="el-select"><div class="el-select__wrapper"></div></div></div>`
    const wrappers = document.querySelectorAll('.el-select__wrapper')
    const hit = R().resolveContainerClick(wrappers[1])
    expect(hit.selector).toEqual({ method: 'css selector', value: '.el-select' })
    expect(hit.elemIndex).toBe(1)
  })

  it('② 选项（唯一文本）→ text + 容器范围 + 序号 0', () => {
    document.body.innerHTML = `
      <div class="el-select-dropdown"><ul>
        <li class="el-select-dropdown__item"><span>开发</span></li>
        <li class="el-select-dropdown__item"><span>测试</span></li>
      </ul></div>`
    const items = document.querySelectorAll('.el-select-dropdown__item')
    const hit = R().resolveContainerClick(items[1])
    expect(hit.selector).toEqual({ method: 'text', value: '测试' })
    expect(hit.extra.container).toBe('.el-select-dropdown')
    expect(hit.extra.container_name).toBe('el-select')
    expect(hit.elemIndex).toBe(0)
    expect(hit.hint).toContain('已按文本定位')
  })

  it('② 重名选项 → 容器内序号消解（第 2 个命中）', () => {
    document.body.innerHTML = `
      <div class="el-select-dropdown"><ul>
        <li class="el-select-dropdown__item"><span>全部</span></li>
        <li class="el-select-dropdown__item"><span>全部</span></li>
      </ul></div>`
    const items = document.querySelectorAll('.el-select-dropdown__item')
    // 与 Playwright 最内层命中对齐：span1(0) span2(1) —— 点第二个 li（映射到其 span）应为 1
    const hit = R().resolveContainerClick(items[1])
    expect(hit.selector).toEqual({ method: 'text', value: '全部' })
    expect(hit.elemIndex).toBe(1)
  })

  it('③ 纯图标选项（无可见文本）→ xpath 兜底 + fallback 打标', () => {
    document.body.innerHTML = `
      <div class="el-select-dropdown"><ul>
        <li class="el-select-dropdown__item"><i class="el-icon-star"></i></li>
      </ul></div>`
    const hit = R().resolveContainerClick(document.querySelector('.el-select-dropdown__item'))
    expect(hit.selector.method).toBe('xpath')
    expect(hit.selector.value).toContain('/')
    expect(hit.extra.fallback).toBe('xpath')
  })

  it('③ 找不到稳定容器的选项 → 全页面 text + page-text 打标', () => {
    document.body.innerHTML = `
      <div class="plain-wrap"><ul>
        <li class="el-select__item"><span>孤立项</span></li>
      </ul></div>`
    const hit = R().resolveContainerClick(document.querySelector('.el-select__item'))
    expect(hit.selector).toEqual({ method: 'text', value: '孤立项' })
    expect(hit.extra.fallback).toBe('page-text')
    expect(hit.elemIndex).toBe(0)
  })

  it('④ 弹窗内文本按钮 → text 定位 + 弹窗容器范围（BR-7 按钮容器化）', () => {
    document.body.innerHTML = `
      <div class="el-dialog"><div class="el-dialog__footer">
        <button class="el-button el-button--primary"><span>确 定</span></button>
      </div></div>`
    const hit = R().resolveContainerClick(document.querySelector('.el-button'))
    expect(hit.selector).toEqual({ method: 'text', value: '确 定' })
    expect(hit.extra.container).toBe('.el-dialog')
    expect(hit.extra.container_name).toBe('el-dialog')
    expect(hit.elemIndex).toBe(0)
  })

  it('⑤ 普通按钮（不在任何容器内）→ 返回 null 走旧链（id 优先）', () => {
    document.body.innerHTML = '<button id="save-btn">保存</button>'
    const btn = document.querySelector('#save-btn')
    expect(R().resolveContainerClick(btn)).toBeNull()
    expect(R().generateSelector(btn)).toEqual({ method: 'css selector', value: '#save-btn', elemIndex: 0 })
  })

  it('⑤ AntD 选项 → 同样走 text 定位（ant-select）', () => {
    document.body.innerHTML = `
      <div class="ant-select-dropdown"><ul>
        <li class="ant-select-item"><span>选项A</span></li>
      </ul></div>`
    const hit = R().resolveContainerClick(document.querySelector('.ant-select-item'))
    expect(hit.selector).toEqual({ method: 'text', value: '选项A' })
    expect(hit.extra.container_name).toBe('ant-select')
    expect(hit.extra.container).toBe('.ant-select-dropdown')
  })
})

describe('recorder.js 定位链路 2.0（US-SELECTOR-02）', () => {
  it('① testid 提权至链首：id+testid 同存选 testid', () => {
    document.body.innerHTML = '<button id="save" data-testid="save-btn">保存</button>'
    expect(R().generateSelector(document.querySelector('button'))).toEqual({
      method: 'css selector', value: '[data-testid="save-btn"]', elemIndex: 0,
    })
  })

  it('① testid 提权：动态 id + testid 跳过动态 id 选 testid', () => {
    document.body.innerHTML = '<button id="el-id-7507-3" data-testid="save-btn">保存</button>'
    expect(R().generateSelector(document.querySelector('button')).value).toBe('[data-testid="save-btn"]')
  })

  it('② label 关联：显式 for/id（动态 id 输入框的典型场景）', () => {
    document.body.innerHTML = '<label for="el-id-7507-3">项目名称</label><input id="el-id-7507-3" type="text" />'
    const sel = R().generateSelector(document.querySelector('input'))
    expect(sel.method).toBe('xpath')
    expect(sel.value).toBe("//label[normalize-space(text())='项目名称']/..//input")
    expect(sel.elemIndex).toBe(0)
  })

  it('② label 关联：包裹式 label', () => {
    document.body.innerHTML = '<label>环境名称<input type="text" /></label>'
    expect(R().generateSelector(document.querySelector('input')).value)
      .toBe("//label[normalize-space(text())='环境名称']/..//input")
  })

  it('② label 关联：aria-labelledby 引用（锚点 tag 取引用元素）', () => {
    document.body.innerHTML = '<span id="lab-t">负责人</span><input type="text" aria-labelledby="lab-t" />'
    expect(R().generateSelector(document.querySelector('input')).value)
      .toBe("//span[normalize-space(text())='负责人']/..//input")
  })

  it('② label 重名 → elem_index 消歧', () => {
    document.body.innerHTML = `
      <label for="el-id-7507-1">名称</label><input id="el-id-7507-1" type="text" />
      <label for="el-id-7507-2">名称</label><input id="el-id-7507-2" type="text" />`
    const sel = R().generateSelector(document.querySelectorAll('input')[1])
    expect(sel.value).toBe("//label[normalize-space(text())='名称']/..//input")
    expect(sel.elemIndex).toBe(1)
  })

  it('② placeholder 优先于 label 关联（链序不动）', () => {
    document.body.innerHTML = '<label>邮箱<input type="text" placeholder="请输入邮箱" /></label>'
    expect(R().generateSelector(document.querySelector('input')).value).toBe('input[placeholder="请输入邮箱"]')
  })

  it('③ role：button 带文本 → button:文本', () => {
    document.body.innerHTML = '<div><button>登 录</button></div>'
    expect(R().generateSelector(document.querySelector('button'))).toEqual({
      method: 'role', value: 'button:登 录', elemIndex: 0,
    })
  })

  it('③ role：同名按钮 → 序号消歧', () => {
    document.body.innerHTML = '<button>保存</button><button>保存</button>'
    expect(R().generateSelector(document.querySelectorAll('button')[1])).toEqual({
      method: 'role', value: 'button:保存', elemIndex: 1,
    })
  })

  it('③ role：h2 → heading:文本', () => {
    document.body.innerHTML = '<h2>用例管理</h2>'
    expect(R().generateSelector(document.querySelector('h2')).value).toBe('heading:用例管理')
  })

  it('③ 非 role 元素（普通 div）→ 不落 role 走 class', () => {
    document.body.innerHTML = '<div class="x-panel">纯容器</div>'
    const sel = R().generateSelector(document.querySelector('.x-panel'))
    expect(sel.method).not.toBe('role')
    expect(sel.value).toBe('.x-panel')
  })

  it('④ xpath 锚定：清单外 role 属性 → role 属性锚（非 Full Path）', () => {
    document.body.innerHTML = `
      <span role="menuitem" class="dyn-a dyn-b">详情</span>
      <span class="dyn-a dyn-b">占位</span>`
    const sel = R().generateSelector(document.querySelector('[role="menuitem"]'))
    expect(sel.method).toBe('xpath')
    expect(sel.value).toBe("//*[@role='menuitem']")  // issue #17：xpathLiteral 单引号字面量（不走 CSS.escape）
    expect(sel.value).not.toContain('/html/body')
  })

  it('④ xpath 锚定：同 tag 文本锚 + elem_index', () => {
    document.body.innerHTML = `
      <span class="dyn-a dyn-b">唯一说明文字</span>
      <span class="dyn-a dyn-b">唯一说明文字</span>`
    const sel = R().generateSelector(document.querySelectorAll('span')[1])
    expect(sel.method).toBe('xpath')
    expect(sel.value).toBe("//span[normalize-space(.)='唯一说明文字']")
    expect(sel.elemIndex).toBe(1)
  })

  it('④ xpath 锚定：无文本元素走稳定祖先两级（非动态 id 祖先；序号由 xpath 自带）', () => {
    document.body.innerHTML = '<form id="main"><div><i class="dyn-a dyn-b"></i><i class="dyn-a dyn-b"></i></div></form>'
    const sel = R().generateSelector(document.querySelectorAll('i')[1])
    expect(sel.method).toBe('xpath')
    // issue #21：祖先内序号整路括号化——(anc//tag)[N] 才是"祖先内第 N 个后代"，anc//tag[N] 是"父内第 N 个"（语义错误）
    expect(sel.value).toBe("(//form[@id='main']//i)[2]")
    expect(sel.elemIndex).toBe(0)  // 定位序号语义：xpath 结果集内的位置（位置型 xpath 结果集唯一 → 0）
  })

  it('④ xpath 锚定：无稳定祖先退化纯 tag 页内序号', () => {
    document.body.innerHTML = '<div><i class="dyn-a dyn-b"></i><i class="dyn-a dyn-b"></i></div>'
    const sel = R().generateSelector(document.querySelectorAll('i')[1])
    expect(sel.value).toBe('(//i)[2]')  // issue #21：文档级序号括号化（//i[2] 是"父内第 2 个"语义错误）
    expect(sel.elemIndex).toBe(0)
  })
})
