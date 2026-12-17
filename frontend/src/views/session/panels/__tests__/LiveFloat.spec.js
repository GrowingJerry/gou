// #125：debug 实时画面悬浮浮窗（拖拽/缩放大窗 + 拾取态窗内点选）。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import LiveFloat from '../LiveFloat.vue'

// jsdom 的 localStorage 被 Node 内建不可用实现遮蔽，按浏览器语义补内存版 stub
vi.stubGlobal('localStorage', (() => {
  let s = {}
  return {
    getItem: (k) => (k in s ? s[k] : null),
    setItem: (k, v) => { s[k] = String(v) },
    removeItem: (k) => { delete s[k] },
    clear: () => { s = {} },
  }
})())

const SHOT = 'data:image/png;base64,AAAA'
const KEY = 'ui-auto.liveFloat'

const mountFloat = (props = {}) => mount(LiveFloat, {
  props: { active: true, shot: SHOT, ...props },
  global: { plugins: [ElementPlus] },
  attachTo: document.body,
})

describe('LiveFloat 悬浮实时画面（#125）', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('active=false 不渲染；active 渲染浮窗与画面', async () => {
    const off = mountFloat({ active: false })
    expect(document.querySelector('.live-float')).toBeNull()
    off.unmount()
    const wrapper = mountFloat()
    await flushPromises()
    expect(document.querySelector('.live-float')).toBeTruthy()
    expect(document.querySelector('.lf-img').getAttribute('src')).toBe(SHOT)
    wrapper.unmount()
  })

  it('最小化缩为小条并持久化，点击小条展开', async () => {
    const wrapper = mountFloat()
    await flushPromises()
    document.querySelector('.lf-min').click()
    await flushPromises()
    expect(document.querySelector('.live-float').classList.contains('is-minimized')).toBe(true)
    expect(JSON.parse(localStorage.getItem(KEY)).minimized).toBe(true)
    document.querySelector('.lf-bar').click()
    await flushPromises()
    expect(document.querySelector('.live-float').classList.contains('is-minimized')).toBe(false)
    expect(document.querySelector('.lf-head')).toBeTruthy()
    wrapper.unmount()
  })

  it('刷新后按 localStorage 恢复位置与大小', async () => {
    localStorage.setItem(KEY, JSON.stringify({ x: 120, y: 80, w: 500, h: 300, minimized: false }))
    const wrapper = mountFloat()
    await flushPromises()
    const style = document.querySelector('.live-float').style
    expect(style.left).toBe('120px')
    expect(style.top).toBe('80px')
    expect(style.width).toBe('500px')
    expect(style.height).toBe('300px')
    wrapper.unmount()
  })

  it('普通态点击画面不触发点选；拾取态按原始像素比例 emit pick-at', async () => {
    const wrapper = mountFloat()
    await flushPromises()
    const img = document.querySelector('.lf-img')
    img.getBoundingClientRect = () => ({ left: 10, top: 20, width: 200, height: 100 })
    Object.defineProperty(img, 'naturalWidth', { value: 1000 })
    Object.defineProperty(img, 'naturalHeight', { value: 500 })
    img.click()
    expect(wrapper.emitted('pick-at')).toBeFalsy()

    await wrapper.setProps({ picking: true })
    img.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 110, clientY: 70 }))
    const events = wrapper.emitted('pick-at')
    expect(events).toBeTruthy()
    // (110-10)*1000/200 = 500；(70-20)*500/100 = 250
    expect(events[0][0]).toEqual({ x: 500, y: 250 })
    wrapper.unmount()
  })

  it('拖拽标题栏移动并持久化位置', async () => {
    localStorage.setItem(KEY, JSON.stringify({ x: 100, y: 100, w: 400, h: 300, minimized: false }))
    const wrapper = mountFloat()
    await flushPromises()
    const head = document.querySelector('.lf-head')
    head.dispatchEvent(new MouseEvent('pointerdown', {
      bubbles: true, button: 0, clientX: 150, clientY: 120,
    }))
    window.dispatchEvent(new MouseEvent('pointermove', { clientX: 200, clientY: 170 }))
    window.dispatchEvent(new MouseEvent('pointerup'))
    await flushPromises()
    const style = document.querySelector('.live-float').style
    expect(style.left).toBe('150px')
    expect(style.top).toBe('150px')
    expect(JSON.parse(localStorage.getItem(KEY))).toMatchObject({ x: 150, y: 150 })
    wrapper.unmount()
  })

  it('右下角拖拽缩放并持久化尺寸（不小于最小尺寸）', async () => {
    localStorage.setItem(KEY, JSON.stringify({ x: 40, y: 40, w: 400, h: 300, minimized: false }))
    const wrapper = mountFloat()
    await flushPromises()
    const handle = document.querySelector('.lf-resize')
    handle.dispatchEvent(new MouseEvent('pointerdown', {
      bubbles: true, button: 0, clientX: 400, clientY: 300,
    }))
    window.dispatchEvent(new MouseEvent('pointermove', { clientX: 460, clientY: 350 }))
    window.dispatchEvent(new MouseEvent('pointerup'))
    await flushPromises()
    const style = document.querySelector('.live-float').style
    expect(style.width).toBe('460px')
    expect(style.height).toBe('350px')
    expect(JSON.parse(localStorage.getItem(KEY))).toMatchObject({ w: 460, h: 350 })
    wrapper.unmount()
  })

  it('拾取中关闭与最小化禁用；普通态关闭 emit close', async () => {
    const wrapper = mountFloat()
    await flushPromises()
    document.querySelector('.lf-close').click()
    expect(wrapper.emitted('close')).toBeTruthy()

    await wrapper.setProps({ picking: true })
    await flushPromises()
    expect(document.querySelector('.lf-close').disabled).toBe(true)
    expect(document.querySelector('.lf-min').disabled).toBe(true)
    wrapper.unmount()
  })

  it('拾取态自动从最小化展开', async () => {
    const wrapper = mountFloat()
    await flushPromises()
    document.querySelector('.lf-min').click()
    await flushPromises()
    expect(document.querySelector('.live-float').classList.contains('is-minimized')).toBe(true)
    await wrapper.setProps({ picking: true })
    await flushPromises()
    expect(document.querySelector('.live-float').classList.contains('is-minimized')).toBe(false)
    wrapper.unmount()
  })

  it('竖长窗口（contain 留白）：按画面内容区换算，黑边点击不产生坐标', async () => {
    const wrapper = mountFloat({ picking: true })
    await flushPromises()
    const img = document.querySelector('.lf-img')
    // 元素框 400x600，截图 1920x1080 按 contain 缩放后 400x225，上下各留 187.5px 黑边
    img.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 600 })
    Object.defineProperty(img, 'naturalWidth', { value: 1920 })
    Object.defineProperty(img, 'naturalHeight', { value: 1080 })
    // 上方黑边落点：不是画面内容，不回传越界坐标
    img.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 200, clientY: 50 }))
    expect(wrapper.emitted('pick-at')).toBeFalsy()
    // 画面内容中心 → 截图中心（200/0.2083≈960；(300-187.5)/0.2083≈540）
    img.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 200, clientY: 300 }))
    const events = wrapper.emitted('pick-at')
    expect(events).toHaveLength(1)
    expect(events[0][0]).toEqual({ x: 960, y: 540 })
    wrapper.unmount()
  })
})
