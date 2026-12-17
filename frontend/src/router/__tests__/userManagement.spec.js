import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { enableAutoUnmount, mount } from '@vue/test-utils'
import ElementPlus from 'element-plus'

import { getCurrentUser } from '@/api/auth'
import { useUserStore } from '@/stores/user'
import router from '..'

vi.mock('@/api/auth', () => ({ getCurrentUser: vi.fn() }))
enableAutoUnmount(afterEach)

const path = '/settings/users'
const location = () => router.currentRoute.value
const mountRoute = () => mount({ template: '<router-view />' }, { global: { plugins: [router, ElementPlus] } })

beforeEach(async () => {
  setActivePinia(createPinia())
  getCurrentUser.mockReset()
  useUserStore().$patch({ isLoggedIn: true, user: { username: 'member' } })
  await router.push('/portal')
})

describe('用户管理路由守卫', () => {
  it.each([false, undefined, 'true', 1])('staff、用户名和业务角色均不能替代布尔授权（%s）', async (permission) => {
    useUserStore().user = { username: 'admin', is_staff: true, role: 'supervisor', can_manage_users: permission }
    await router.push(path)
    expect(location().path).toBe('/portal')
    expect(mountRoute().get('[role="alert"]').text()).toContain('无权管理用户')
  })

  it('刷新深链从 /me 恢复权限，非 staff 且非 supervisor 也只按授权字段放行', async () => {
    useUserStore().$reset()
    getCurrentUser.mockResolvedValue({ data: { username: 'member', is_staff: false, role: 'tester', can_manage_users: true } })
    await router.push(path)
    expect(location().path).toBe(path)
    expect(getCurrentUser).toHaveBeenCalledTimes(1)
  })

  it('未登录保留完整回跳地址', async () => {
    useUserStore().$reset()
    getCurrentUser.mockRejectedValue({ response: { status: 403 } })
    await router.push(`${path}?from=account#list`)
    expect(location().path).toBe('/login')
    expect(location().query.redirect).toBe(`${path}?from=account#list`)
  })

  it('不能用过期 store 中残留的授权覆盖失败的会话探测', async () => {
    useUserStore().$patch({ isLoggedIn: false, user: { can_manage_users: true } })
    getCurrentUser.mockRejectedValue(new Error('timeout'))
    await router.push(path)
    expect(location().path).toBe('/portal')
    const portal = mountRoute()
    expect(portal.get('[role="alert"]').text()).toContain('无法确认用户管理权限')
    expect(portal.find('button[aria-label^="账户菜单"]').exists()).toBe(false)
  })

  it('会话探测失败不按匿名或无权限处理，提供重新核验的入口', async () => {
    useUserStore().$reset()
    getCurrentUser.mockRejectedValue(new Error('network'))
    await router.push(path)
    expect(location().path).toBe('/portal')
    const alert = mountRoute().get('[role="alert"]')
    expect(alert.text()).toContain('无法确认用户管理权限')
    expect(alert.get('a').attributes('href')).toBe(path)
  })
})
