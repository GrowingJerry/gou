/**
 * selector_chain.js 副本测试（#103/#104/#107）：与 recorder.js 同口径的定位生成。
 * 该文件随 zip 注入被测页（重拾取候选链），此前无独立用例。
 */
import { describe, it, expect, beforeAll } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'

const chainCode = fs.readFileSync(
  path.resolve(process.cwd(), '../backend/client_runtime/public/selector_chain.js'),
  'utf-8'
)

beforeAll(() => {
  window.eval(chainCode)
})

describe('selector_chain 定位生成（与 recorder 同口径）', () => {
  it('#104 行内按钮生成「行身份 × 行内元素」双锚', () => {
    document.body.innerHTML = `
      <table><tbody>
        <tr><td>用户A</td><td>10</td><td><button class="op">编辑</button></td></tr>
        <tr><td>用户B</td><td>20</td><td><button class="op">编辑</button></td></tr>
      </tbody></table>`
    const sel = window.__selectorChain.generateSelector(document.querySelector('tbody button'))
    expect(sel).toEqual({
      method: 'xpath',
      value: "//tr[contains(., '用户A')]//button[normalize-space(.)='编辑']",
      elemIndex: 0,
    })
  })

  it('#104 aria-label 行内控件用属性谓语（防死锚）', () => {
    document.body.innerHTML = `
      <table><tbody>
        <tr><td>订单A</td><td>10</td><td><button aria-label="删除"></button></td></tr>
        <tr><td>订单B</td><td>20</td><td><button aria-label="删除"></button></td></tr>
      </tbody></table>`
    const sel = window.__selectorChain.generateSelector(document.querySelector('tbody button'))
    expect(sel.value).toBe("//tr[contains(., '订单A')]//button[@aria-label='删除']")
  })

  it('#104 同名行退化并打 rowAmbiguous 标', () => {
    document.body.innerHTML = `
      <table><tbody>
        <tr><td>张三</td><td>10</td><td><button class="op">编辑</button></td></tr>
        <tr><td>张三</td><td>20</td><td><button class="op">编辑</button></td></tr>
      </tbody></table>`
    const sel = window.__selectorChain.generateSelector(document.querySelector('tbody button'))
    expect(sel.method).toBe('role')
    expect(sel.rowAmbiguous).toBe(true)
  })

  it('#107 动态计数文本不作 role/文本锚', () => {
    document.body.innerHTML = '<div><button>共 10 条</button></div>'
    const sel = window.__selectorChain.generateSelector(document.querySelector('button'))
    expect(sel.value).toBe('(//button)[1]')
    const cands = window.__selectorChain.generateCandidates(document.querySelector('button'), sel)
    expect(cands.some((c) => String(c.value).includes('共 10 条'))).toBe(false)
  })

  it('#103 SVG 锚点（分组文本 × 图形）', () => {
    document.body.innerHTML = `
      <svg>
        <g><text>节点A</text><circle cx="10" cy="10" r="4" fill="#f00"></circle></g>
        <g><text>节点B</text><circle cx="50" cy="10" r="4" fill="#0f0"></circle></g>
      </svg>`
    const sel = window.__selectorChain.generateSelector(document.querySelectorAll('circle')[1])
    expect(sel.value).toBe('//*[local-name()="g"][contains(., \'节点B\')]//*[local-name()="circle"]')
    expect(sel.geomAnchor).toBe(true)
  })
})
