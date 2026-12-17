import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import ElementPlus from 'element-plus'

import { createUser, deleteUser, listUsers, resetUserPassword, toggleUserActive, updateUser } from '@/api/auth'
import router from '@/router'
import { useUserStore } from '@/stores/user'

vi.mock('@/api/auth', () => ({
  listUsers: vi.fn(),
  createUser: vi.fn(),
  deleteUser: vi.fn(),
  updateUser: vi.fn(),
  resetUserPassword: vi.fn(),
  toggleUserActive: vi.fn(),
}))
enableAutoUnmount(afterEach)

const fixed = { id: 7, username: 'fixed-user', role: 'supervisor', is_fixed_admin: true, email: '', is_active: true, last_login: null }
const member = { id: 23, username: 'member', role: 'tester', is_fixed_admin: false, email: '', is_active: true, last_login: null }
const envelope = (...results) => ({ code: 0, data: { results } })
const button = (wrapper, text) => {
  const match = wrapper.findAll('button').find((item) => item.text() === text)
  expect(match, `按钮「${text}」`).toBeDefined()
  return match
}
const dialog = (wrapper) => wrapper.get('[role="dialog"]')
const rows = (wrapper) => wrapper.findAll('tbody tr')
const deferred = () => {
  let resolve, reject
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail })
  return { promise, resolve, reject }
}

async function openPage() {
  await router.push('/settings/users')
  const wrapper = mount({ template: '<router-view />' }, {
    attachTo: document.body,
    global: { plugins: [router, ElementPlus], stubs: { GlobalShell: { template: '<router-view />' } } },
  })
  await flushPromises()
  return wrapper
}

async function openCreate(wrapper) {
  await button(wrapper, '创建用户').trigger('click')
  await flushPromises()
  return dialog(wrapper)
}

async function fillForm(panel) {
  await panel.get('input[name="username"]').setValue('  new-user  ')
  await panel.get('input[type="password"]').setValue(' fixture ')
}

beforeEach(async () => {
  vi.resetAllMocks()
  setActivePinia(createPinia())
  useUserStore().$patch({ isLoggedIn: true, user: { id: 7, username: 'operator', can_manage_users: true } })
  await router.push('/portal')
  listUsers.mockResolvedValue(envelope(fixed, member))
})

describe('用户管理页面', () => {
  it('只列出服务端用户，固定标志和业务角色并存且固定账户无操作', async () => {
    const wrapper = await openPage()
    expect(listUsers).toHaveBeenCalledTimes(1)
    expect(rows(wrapper)).toHaveLength(2)
    const [admin, ordinary] = rows(wrapper)
    expect(admin.text()).toContain('fixed-user')
    expect(admin.text()).toContain('固定管理员')
    expect(admin.text()).toContain('测试主管')
    expect(admin.find('button, a, input, select').exists()).toBe(false)
    expect(ordinary.text()).toContain('普通用户')
    expect(ordinary.findAll('button').map((b) => b.text())).toEqual(['编辑', '重置密码', '停用', '删除'])
  })

  it('加载失败在页内显示服务端错误，重试能区分空列表', async () => {
    listUsers.mockRejectedValueOnce({ response: { status: 403, data: { message: '无权查看用户列表' } } })
    listUsers.mockResolvedValueOnce(envelope())
    const wrapper = await openPage()
    expect(wrapper.get('[role="alert"]').text()).toContain('无权查看用户列表')
    expect(wrapper.text()).not.toContain('暂无用户')
    expect(button(wrapper, '创建用户').element.disabled).toBe(true)
    await button(wrapper, '重试').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('暂无用户')
    expect(wrapper.find('[role="alert"]').exists()).toBe(false)
  })

  it.each(['tester', 'supervisor'])('创建 %s：仅提交一次，成功后清除表单并读取真实列表', async (role) => {
    const request = deferred()
    createUser.mockReturnValueOnce(request.promise)
    const wrapper = await openPage()
    const panel = await openCreate(wrapper)
    expect(panel.findAll('input[type="radio"]').map((r) => r.element.value).sort()).toEqual(['supervisor', 'tester'])
    expect(panel.get('input:checked').element.value).toBe('tester')
    await fillForm(panel)
    await panel.get(`input[value="${role}"]`).setValue()
    const form = panel.get('form')
    await Promise.all([form.trigger('submit'), form.trigger('submit')])
    expect(createUser.mock.calls).toEqual([[{ username: 'new-user', password: ' fixture ', role, email: '' }]])
    expect(button(panel, '确认创建').element.disabled).toBe(true)
    listUsers.mockResolvedValue(envelope(fixed, member, { ...member, id: 24, username: 'new-user', role }))
    request.resolve({ code: 0 })
    await flushPromises()
    expect(listUsers).toHaveBeenCalledTimes(2)
    expect(rows(wrapper).at(-1).text()).toContain('new-user')
    const fresh = await openCreate(wrapper)
    expect(fresh.get('input[name="username"]').element.value).toBe('')
    expect(fresh.get('input[type="password"]').element.value).toBe('')
    expect(fresh.get('input:checked').element.value).toBe('tester')
  })

  it('空输入不提交；冲突消息留在对话框，保留用户名但清除密码，取消后不留草稿', async () => {
    const wrapper = await openPage()
    const panel = await openCreate(wrapper)
    await panel.get('form').trigger('submit')
    expect(createUser).not.toHaveBeenCalled()
    await fillForm(panel)
    createUser.mockRejectedValueOnce({ response: { status: 409, data: { message: '用户名已存在' } } })
    await panel.get('form').trigger('submit')
    await flushPromises()
    expect(panel.get('[role="alert"]').text()).toContain('用户名已存在')
    expect(panel.get('input[name="username"]').element.value.trim()).toBe('new-user')
    expect(panel.get('input[type="password"]').element.value).toBe('')
    await panel.get('input[type="password"]').setValue('unsent fixture')
    await button(panel, '取消').trigger('click')
    const fresh = await openCreate(wrapper)
    expect(fresh.get('input[type="password"]').element.value).toBe('')
    expect(fresh.find('[role="alert"]').exists()).toBe(false)
    expect(listUsers).toHaveBeenCalledTimes(1)
  })

  it('密码最长 128，其他 Django 校验失败显示原始消息且不保留密码', async () => {
    const wrapper = await openPage()
    const panel = await openCreate(wrapper)
    const password = panel.get('input[type="password"]')
    expect(panel.text()).toContain('最多 128 个字符')
    await panel.get('input[name="username"]').setValue('new-user')
    await password.setValue('a'.repeat(129))
    await panel.get('form').trigger('submit')
    expect(createUser).not.toHaveBeenCalled()
    expect(panel.get('[role="alert"]').text()).toContain('128')
    await password.setValue('a'.repeat(128))
    createUser.mockRejectedValueOnce({ response: { status: 400, data: { message: '密码过于常见' } } })
    await panel.get('form').trigger('submit')
    await flushPromises()
    expect(createUser).toHaveBeenCalledTimes(1)
    expect(panel.get('[role="alert"]').text()).toContain('密码过于常见')
    expect(password.element.value).toBe('')
  })

  it('与 Django 一致按 Unicode 字符计数，128 个字符的密码不会截断或改写', async () => {
    const wrapper = await openPage()
    const panel = await openCreate(wrapper)
    const password = 'aB!8'.repeat(24) + '🌱'.repeat(32)
    await panel.get('input[name="username"]').setValue('new-user')
    await panel.get('input[type="password"]').setValue(password)
    await panel.get('form').trigger('submit')
    expect(createUser).toHaveBeenCalledWith({ username: 'new-user', password, role: 'tester', email: '' })
  })

  it('删除必须点名确认；可取消，失败保留用户与错误，重试仍防重入', async () => {
    const wrapper = await openPage()
    await button(wrapper, '删除').trigger('click')
    await flushPromises()
    expect(dialog(wrapper).text()).toContain('member')
    expect(deleteUser).not.toHaveBeenCalled()
    await button(dialog(wrapper), '取消').trigger('click')
    expect(deleteUser).not.toHaveBeenCalled()
    await button(wrapper, '删除').trigger('click')
    await flushPromises()
    deleteUser.mockRejectedValueOnce(new Error('当前无法删除'))
    await button(dialog(wrapper), '确认删除').trigger('click')
    await flushPromises()
    expect(dialog(wrapper).get('[role="alert"]').text()).toContain('当前无法删除')
    expect(rows(wrapper)).toHaveLength(2)
    const request = deferred()
    deleteUser.mockReturnValueOnce(request.promise)
    const confirm = button(dialog(wrapper), '确认删除')
    await Promise.all([confirm.trigger('click'), confirm.trigger('click')])
    expect(confirm.element.disabled).toBe(true)
    expect(deleteUser.mock.calls).toEqual([[23], [23]])
    listUsers.mockResolvedValue(envelope(fixed))
    request.resolve({ code: 0, data: null })
    await flushPromises()
    expect(rows(wrapper)).toHaveLength(1)
    expect(wrapper.text()).not.toContain('member')
  })

  it('创建成功但回读失败时，只重试列表，不重放创建', async () => {
    const wrapper = await openPage()
    const panel = await openCreate(wrapper)
    await fillForm(panel)
    listUsers.mockRejectedValueOnce(new Error('列表暂不可用'))
    await button(panel, '确认创建').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('列表暂不可用')
    expect(wrapper.text()).toContain('已创建')
    await button(wrapper, '重试').trigger('click')
    await flushPromises()
    expect(createUser).toHaveBeenCalledTimes(1)
    expect(listUsers).toHaveBeenCalledTimes(3)
  })

  it('权限撤回时立即隐藏用户和表单，迟到的写响应不能再次读取或恢复数据', async () => {
    const wrapper = await openPage()
    const panel = await openCreate(wrapper)
    await fillForm(panel)
    const request = deferred()
    createUser.mockReturnValueOnce(request.promise)
    await panel.get('form').trigger('submit')
    useUserStore().user.can_manage_users = false
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('无权管理用户')
    expect(wrapper.find('input[type="password"], [role="dialog"], table').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('fixed-user')
    request.resolve({ code: 0 })
    await flushPromises()
    expect(listUsers).toHaveBeenCalledTimes(1)
  })
})
