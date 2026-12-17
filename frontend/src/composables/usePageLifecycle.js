import { onBeforeUnmount } from 'vue'

/**
 * 页面级生命周期守卫（US-NAV-01 E8）：路由离开后组件销毁不等于在途请求已清理。
 * 用法：`const life = usePageLifecycle()`；拉取前 `const gen = life.begin()`，
 * 响应回来先 `if (life.isStale(gen)) return` 再写状态；定时器/监听用 `life.onDispose(fn)` 登记。
 * 代次按通道隔离：同一页面内互不相关的请求（如主详情 / 时间线）各用一个通道，
 * 否则任一通道 begin() 都会把另一通道的在途请求判过期；默认通道 'main' 与旧行为一致。
 */
export function usePageLifecycle() {
  const generations = new Map()
  let disposed = false
  let controller = null
  const cleanups = []

  const currentOf = (channel) => generations.get(channel) ?? 0

  const begin = (channel = 'main') => {
    const next = currentOf(channel) + 1
    generations.set(channel, next)
    return next
  }

  const isStale = (gen, channel = 'main') => disposed || gen !== currentOf(channel)

  const isDisposed = () => disposed

  const newController = () => {
    if (controller) controller.abort()
    controller = new AbortController()
    return controller
  }

  const onDispose = (fn) => {
    if (typeof fn === 'function') cleanups.push(fn)
  }

  onBeforeUnmount(() => {
    disposed = true
    if (controller) controller.abort()
    controller = null
    while (cleanups.length) {
      try {
        cleanups.pop()()
      } catch {
        // 清理失败不阻断其余清理
      }
    }
  })

  return { begin, isStale, isDisposed, newController, onDispose }
}
