import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus from 'element-plus'

import LoginView from '../LoginView.vue'
import { useUserStore } from '../../stores/user'
import entryHtml from '../../../index.html?raw'

// 测试用 router（带占位路由，避免 push 到不存在路由的告警）
const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/login', component: { template: '<div>login</div>' } },
    { path: '/portal', component: { template: '<div>portal</div>' } },
  ],
})

const mountOptions = () => ({
  global: { plugins: [testRouter, ElementPlus] },
})

describe('LoginView', () => {
  afterEach(() => { vi.unstubAllGlobals() })
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('renders login form', () => {
    const wrapper = mount(LoginView, mountOptions())
    expect(wrapper.find('input[placeholder="请输入用户名"]').exists()).toBe(true)
    expect(wrapper.find('input[type="password"]').exists()).toBe(true)
    expect(wrapper.find('button').exists()).toBe(true)
  })

  it('leaves untouched fields quiet and clears field errors while correcting input', async () => {
    const wrapper = mount(LoginView, mountOptions())
    const name = wrapper.get('#login-username')
    const password = wrapper.get('#login-password')
    expect(wrapper.find('#username-error').exists()).toBe(false)
    await name.setValue('   ')
    await name.trigger('blur')
    expect(name.attributes('aria-describedby')).toBe('username-error')
    expect(password.attributes('aria-invalid')).toBe('false')
    await name.setValue('tester')
    expect(name.attributes('aria-invalid')).toBe('false')
    expect(wrapper.find('#username-error').exists()).toBe(false)
  })

  it('declares the Chinese page language and identifies the product before Vue starts', () => {
    const entry = new DOMParser().parseFromString(entryHtml, 'text/html')
    expect(entry.documentElement.lang).toBe('zh-CN')
    expect(entry.title).toBe('测试管理平台')
  })

  it('names both sign-in fields and identifies the login page', () => {
    const wrapper = mount(LoginView, mountOptions())
    expect(wrapper.get('input[autocomplete="username"]').attributes('aria-label')).toBe('用户名')
    expect(wrapper.get('input[autocomplete="current-password"]').attributes('aria-label')).toBe('密码')
    expect(document.title).toBe('登录 · 测试管理平台')
    expect(wrapper.get('h1').text()).toBe('测试管理平台')
    const introduction = wrapper.get('.identity-copy').text()
    expect(introduction.length).toBeGreaterThanOrEqual(100)
    expect(introduction.length).toBeLessThanOrEqual(150)
  })

  it('submits a pending sign-in only once when Enter is pressed again', async () => {
    const wrapper = mount(LoginView, mountOptions())
    let finish
    const login = vi.fn(() => new Promise(resolve => { finish = resolve }))
    useUserStore().login = login
    await wrapper.get('input[autocomplete="username"]').setValue('tester')
    await wrapper.get('input[type="password"]').setValue('test-only')
    await wrapper.get('form').trigger('submit')
    await wrapper.get('form').trigger('submit')
    expect(login).toHaveBeenCalledTimes(1)
    finish()
    await flushPromises()
  })

  it('login success calls store with credentials', async () => {
    const wrapper = mount(LoginView, mountOptions())
    const userStore = useUserStore()
    userStore.login = vi.fn().mockResolvedValue()

    await wrapper.find('input[placeholder="请输入用户名"]').setValue('testuser')
    await wrapper.find('input[type="password"]').setValue('password')
    await wrapper.find('form').trigger('submit.prevent')

    expect(userStore.login).toHaveBeenCalledWith('testuser', 'password')
  })

  it.each([
    [true, true, 1],
    [false, true, 0],
    [true, false, 0],
  ])('requests password storage only after opt-in and success (%s, %s)', async (optIn, accepted, expected) => {
    const store = vi.fn().mockResolvedValue(undefined)
    vi.stubGlobal('isSecureContext', true)
    vi.stubGlobal('PasswordCredential', class { constructor(data) { Object.assign(this, data) } })
    vi.stubGlobal('navigator', Object.create(navigator, { credentials: { value: { store } } }))
    const wrapper = mount(LoginView, mountOptions())
    useUserStore().login = accepted ? vi.fn().mockResolvedValue() : vi.fn().mockRejectedValue(new Error('密码错误'))
    const check = wrapper.get('input[type=checkbox]')
    expect(check.element.checked).toBe(false)
    await check.setValue(optIn)
    await wrapper.get('#login-username').setValue('qa-user')
    await wrapper.get('#login-password').setValue('fixture-password')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(store).toHaveBeenCalledTimes(expected)
    if (expected) expect(store).toHaveBeenCalledWith(expect.objectContaining({ id: 'qa-user', password: 'fixture-password' }))
    wrapper.unmount()
  })

  it('密码显隐切换：输入内容后眼睛按钮可切换 input type', async () => {
    const wrapper = mount(LoginView, mountOptions())
    const pwdInput = wrapper.find('input[placeholder="请输入密码"]')
    expect(pwdInput.attributes('type')).toBe('password')
    expect(wrapper.find('.password-toggle').exists()).toBe(false)
    await pwdInput.setValue('abc')
    await flushPromises()
    const toggle = wrapper.find('.password-toggle')
    expect(toggle.exists()).toBe(true)
    await toggle.trigger('click')
    expect(wrapper.find('input[placeholder="请输入密码"]').attributes('type')).toBe('text')
    await toggle.trigger('click')
    expect(wrapper.find('input[placeholder="请输入密码"]').attributes('type')).toBe('password')
  })

  it('登录失败保留用户名、清空密码（无需重输账号）', async () => {
    const wrapper = mount(LoginView, mountOptions())
    const userStore = useUserStore()
    userStore.login = vi.fn().mockRejectedValue(new Error('密码错误'))

    await wrapper.find('input[placeholder="请输入用户名"]').setValue('testuser')
    await wrapper.find('input[type="password"]').setValue('wrongpwd')
    await wrapper.find('form').trigger('submit.prevent')
    await flushPromises()

    expect(wrapper.find('input[placeholder="请输入用户名"]').element.value).toBe('testuser')
    expect(wrapper.find('input[placeholder="请输入密码"]').element.value).toBe('')
  })

  it('空表单提交：警告提示且不调用 store.login', async () => {
    const wrapper = mount(LoginView, mountOptions())
    const userStore = useUserStore()
    userStore.login = vi.fn()

    await wrapper.find('form').trigger('submit.prevent')
    await flushPromises()

    expect(wrapper.get('#username-error').text()).toBe('请填写用户名。')
    expect(wrapper.get('#password-error').text()).toBe('请填写密码。')
    expect(userStore.login).not.toHaveBeenCalled()
  })
})

// US-NAV-01 F3：登录成功后按 ?redirect= 回原（只认站内路径，其余回门户）
describe('LoginView 登录回原', () => {
  const makeRouter = () => createRouter({
    history: createWebHistory(),
    routes: [
      { path: '/login', component: { template: '<div>login</div>' } },
      { path: '/portal', component: { template: '<div>portal</div>' } },
      { path: '/:pathMatch(.*)*', component: { template: '<div>fallback</div>' } },
    ],
  })

  const submitLogin = async (query) => {
    const router = makeRouter()
    await router.push({ path: '/login', query })
    await router.isReady()
    const wrapper = mount(LoginView, { global: { plugins: [router, ElementPlus] } })
    const userStore = useUserStore()
    userStore.login = vi.fn().mockResolvedValue()

    await wrapper.find('input[placeholder="请输入用户名"]').setValue('testuser')
    await wrapper.find('input[type="password"]').setValue('password')
    await wrapper.find('form').trigger('submit.prevent')
    await flushPromises()
    return router
  }

  it('合法 redirect 登录后回原，query/hash 原样保留', async () => {
    const target = '/ui-auto/projects/7/plans/9/runs/44?tab=2#stage'
    const router = await submitLogin({ redirect: target })
    expect(router.currentRoute.value.fullPath).toBe(target)
  })

  it.each([
    ['协议相对地址', '//evil.com'],
    ['绝对跨站地址', 'https://evil.com'],
    ['伪协议', 'javascript:alert(1)'],
    ['登录页自身', '/login'],
    ['登录页尾斜杠变体', '/login/'],
  ])('%s 拒绝回原，落 /portal', async (_label, redirect) => {
    const router = await submitLogin({ redirect })
    expect(router.currentRoute.value.path).toBe('/portal')
  })

  it('无 redirect 参数时回 /portal', async () => {
    const router = await submitLogin({})
    expect(router.currentRoute.value.path).toBe('/portal')
  })

  it('中文与特殊字符往返不丢参', async () => {
    const keyword = '中文 & 特殊/字符#1'
    const target = `/ui-auto/projects/7/cases?kw=${encodeURIComponent(keyword)}`
    const router = await submitLogin({ redirect: target })
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/cases')
    expect(router.currentRoute.value.query.kw).toBe(keyword)
  })
})
