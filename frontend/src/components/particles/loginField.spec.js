import { afterEach, describe, expect, it, vi } from 'vitest'
import { mountField } from './loginField'

describe('登录页粒子背景', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('没有二维画布时不启用动效', () => {
    expect(mountField({ getContext: () => null })).toBeNull()
  })

  it('静态模式也绘制三种背景，暂停、隐藏、卸载时均停止请求下一帧', () => {
    const frames = new Set()
    const disconnect = vi.fn()
    vi.stubGlobal('ResizeObserver', class {
      observe() {}
      disconnect = disconnect
    })
    vi.stubGlobal('requestAnimationFrame', cb => { frames.add(cb); return cb })
    vi.stubGlobal('cancelAnimationFrame', cb => frames.delete(cb))
    const visibility = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const ctx = {
      setTransform() {}, clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, arc() {}, fill() {},
      createRadialGradient: () => ({ addColorStop() {} }), stroke: vi.fn(), fillRect() {},
    }
    const renderer = mountField({ getContext: () => ctx, clientWidth: 460, clientHeight: 720 })
    try {
      for (const scene of ['flow', 'converge', 'wave']) {
        ctx.stroke.mockClear()
        renderer.set(scene, false)
        expect(ctx.stroke).toHaveBeenCalled()
        expect(frames.size).toBe(0)
      }
      renderer.set('wave', true)
      expect(frames.size).toBe(1)
      renderer.set('wave', false)
      expect(frames.size).toBe(0)
      renderer.set('converge', true)
      visibility.mockReturnValue(true)
      document.dispatchEvent(new Event('visibilitychange'))
      expect(frames.size).toBe(0)
      visibility.mockReturnValue(false)
      document.dispatchEvent(new Event('visibilitychange'))
      expect(frames.size).toBe(1)
    } finally {
      renderer.destroy()
    }
    document.dispatchEvent(new Event('visibilitychange'))
    expect(frames.size).toBe(0)
    expect(disconnect).toHaveBeenCalledOnce()
  })
})
