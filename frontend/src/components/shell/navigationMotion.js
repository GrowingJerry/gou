import { nextTick, watch } from 'vue'

const ease = 'cubic-bezier(.2,.78,.18,1)'
const enabled = () => window.matchMedia?.('(prefers-reduced-motion: no-preference)')?.matches

// 只跟随已经确认的导航，避免取消离开表单时误报切换。
export function useNavigationTrail(main, trail, path, tab) {
  watch([path, tab], async ([to, view], [from, previous], invalidate) => {
    if (!main.value || !trail.value?.animate || !enabled()) return
    const vertical = to !== from
    const selector = vertical
      ? '.platform-nav-item.router-link-exact-active, .pm-chrome .nav-item.active'
      : '.wb-tab-strip [aria-selected=true]'
    const shell = main.value.parentElement
    const measure = () => shell.querySelector(selector)?.getBoundingClientRect()
    const start = measure()
    if (!start?.width) return
    let cancelled = false
    const animations = []
    invalidate(() => {
      cancelled = true
      animations.forEach(a => a.cancel())
    })
    await nextTick()
    if (cancelled) return
    const end = measure()
    if (!end?.width) return
    const distance = vertical ? end.y - start.y : end.x - start.x
    if (!distance) return
    // 页签上下布局变化时，只在新页签栏内横向移动。
    const x = vertical ? end.x - 20 : end.x + end.width / 2 - 14
    const y = vertical ? end.y + end.height / 2 - 2 : end.bottom + 1
    const delta = vertical ? -distance : start.x + start.width / 2 - end.x - end.width / 2
    const frame = (offset, scale, opacity) => ({
      transform: `translate3d(${x}px,${y}px,0) rotate(${vertical ? 90 : 0}deg) translateX(${offset}px) scaleX(${scale})`,
      opacity,
    })
    animations.push(trail.value.animate([
      frame(delta, .45, 0), { ...frame(delta * .53, 1.7, 1), offset:.23 },
      { ...frame(0, 1, 1), offset:.64 }, frame(0, .32, 0),
    ], { duration:480, easing:'ease-out' }))
    if (!vertical && view !== previous) {
      const panel = main.value.querySelector('.wb-content')
      if (panel) animations.push(panel.animate([
        { translate:`${Math.sign(distance) * 14}px 0`, opacity:.68 },
        { translate:'0 0', opacity:1 },
      ], { duration:260, easing:ease }))
    }
  })
}

export function projectOrigin(element) {
  if (!enabled() || !element.getBoundingClientRect) return
  const rect = (element.closest('.project-card, tr') || element).getBoundingClientRect()
  if (rect.width && rect.height) return rect
}

export function enterProjectPage(page, detail, origin) {
  if (!page.animate || !enabled()) return
  const sections = page.querySelectorAll(':scope > .page-head, .portfolio-summary, .project-results, .project-title, .task-focus, .stage-tabs')
  Array.from(sections).slice(0, 3).forEach((section, i) => {
    if (origin && section.matches('.project-title')) {
      // Measure after navigation resets the scroll position. Content remains live.
      const target = section.getBoundingClientRect()
      if (!target.width || !target.height) return
      const x = origin.left + origin.width / 2 - target.left - target.width / 2
      const y = origin.top + origin.height / 2 - target.top - target.height / 2
      const scale = Math.max(.46, Math.min(.92, origin.width / target.width))
      section.animate([
        { transform:`translate(${x}px,${y}px) scale(${scale})`, opacity:.45 },
        { transform:'translate(0,0) scale(1)', opacity:1 },
      ], { duration:465, easing:ease })
      return
    }
    section.animate([
      { translate:detail ? '18px 0' : '0 12px', opacity:.5 },
      { translate:'0 0', opacity:1 },
    ], { duration:320, delay:i * 45, easing:ease, fill:'backwards' })
  })
}
