import { effectScope, nextTick, ref, shallowRef } from 'vue'
import { afterEach, expect, it, vi } from 'vitest'
import { enterProjectPage, useNavigationTrail } from '../navigationMotion'

afterEach(() => vi.unstubAllGlobals())

it('does not animate project content with reduced motion', () => {
  vi.stubGlobal('matchMedia', () => ({ matches: false }))
  const header = { animate: vi.fn() }
  enterProjectPage({ animate: vi.fn(), querySelectorAll: () => [header] }, true)
  expect(header.animate).not.toHaveBeenCalled()
})

it('interrupts the previous trail and panel when navigating quickly', async () => {
  vi.stubGlobal('matchMedia', () => ({ matches: true }))
  const scope = effectScope()
  const tab = ref('workspace')
  const cancel = vi.fn()
  const animate = vi.fn(() => ({ cancel }))
  let x = 20
  const active = { getBoundingClientRect: () => ({ x: x += 80, width: 72, bottom: 190 }) }
  const main = { parentElement: { querySelector: () => active }, querySelector: () => ({ animate }) }
  scope.run(() => useNavigationTrail(shallowRef(main), shallowRef({ animate }), () => '/workspace', () => tab.value))
  tab.value = 'calendar'
  await nextTick()
  await nextTick()
  expect(animate).toHaveBeenCalledTimes(2)
  tab.value = 'records'
  await nextTick()
  await nextTick()
  expect(cancel).toHaveBeenCalledTimes(2)
  scope.stop()
  expect(cancel).toHaveBeenCalledTimes(4)
})

it('uses the clicked card geometry for the project header, leaving page controls in place', () => {
  vi.stubGlobal('matchMedia', () => ({ matches:true }))
  const title = document.createElement('header')
  title.className = 'project-title'
  title.getBoundingClientRect = () => ({ left:50, top:100, width:800, height:160 })
  title.animate = vi.fn()
  enterProjectPage({ animate: vi.fn(), querySelectorAll: () => [title] }, true,
    { left:100, top:300, width:400, height:80 })
  const [frames] = title.animate.mock.calls[0]
  expect(frames[0].transform).toBe('translate(-150px,160px) scale(0.5)')
  expect(frames[1].transform).toBe('translate(0,0) scale(1)')
})
