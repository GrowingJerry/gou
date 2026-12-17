import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElMessage } from 'element-plus'

import ProjectFormDialog from '@/components/project/ProjectFormDialog.vue'
import EnvVarsEditor from '@/components/project/EnvVarsEditor.vue'
import { createProject, getProjectDetail, updateProject } from '@/api/project'

// US-NAV-02 B2：对话框接口整体替身，不触网
vi.mock('@/api/project', () => ({
  createProject: vi.fn(),
  updateProject: vi.fn(),
  getProjectDetail: vi.fn(),
}))

enableAutoUnmount(afterEach)

// 导航栈可访问列表行：不含 env_vars → 编辑时补拉详情
const ROW = { id: 9, name: '项目甲', environments: ['https://a.com'], ignore_https_errors: true }
const DETAIL = { data: { id: 9, env_vars: { 'https://a.com': { 主机: 'http://10.0.0.1' } } } }

const deferred = () => {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

const mountDialog = async (props = { canManageAccessConfig: true }) => {
  const wrapper = mount(ProjectFormDialog, { props, global: { plugins: [ElementPlus] } })
  await flushPromises()
  return wrapper
}

const findBtn = (wrapper, text) => wrapper.findAllComponents({ name: 'ElButton' })
  .find((b) => b.text() === text)
const confirmBtn = (wrapper) => findBtn(wrapper, '确定')
const confirmDisabled = (wrapper) => confirmBtn(wrapper).attributes('disabled') !== undefined
// v-loading 遮罩由 v-show 控制：隐藏时内联 display: none
const loadingMaskShown = (wrapper) => {
  const mask = wrapper.find('.el-loading-mask')
  return mask.exists() && mask.element.style.display !== 'none'
}
const envVarValues = (wrapper) => wrapper.findAll('.env-var-row')
  .map((row) => row.findAll('input').map((input) => input.element.value))

const openEdit = async (wrapper, row = ROW) => {
  wrapper.vm.openEdit(row)
  await flushPromises()
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('ProjectFormDialog 编辑态环境变量安全（US-NAV-02 B2）', () => {
  it('普通用户只提交项目名称，不读取或修改环境接入配置', async () => {
    const wrapper = await mountDialog({ canManageAccessConfig: false })
    await openEdit(wrapper)
    expect(getProjectDetail).not.toHaveBeenCalled()
    expect(wrapper.text()).not.toContain('环境变量')

    await wrapper.find('input[placeholder="请输入项目名称"]').setValue('项目甲改')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()
    expect(updateProject).toHaveBeenCalledWith(9, { name: '项目甲改' })
  })

  it('详情 pending：「确定」禁用，强制触发提交入口也不发请求', async () => {
    const pending = deferred()
    getProjectDetail.mockReturnValueOnce(pending.promise)
    const wrapper = await mountDialog()

    await openEdit(wrapper)
    expect(getProjectDetail).toHaveBeenCalledWith(9)
    expect(confirmDisabled(wrapper)).toBe(true)
    expect(wrapper.text()).toContain('正在读取环境变量…')

    // 绕过按钮禁用态直接触发绑定的提交入口，验证 handleSubmit 自身的二次守卫
    confirmBtn(wrapper).vm.$emit('click', new MouseEvent('click'))
    await flushPromises()
    expect(updateProject).not.toHaveBeenCalled()
    expect(ElMessage.success).not.toHaveBeenCalled()

    pending.resolve(DETAIL)
    await flushPromises()
    expect(confirmDisabled(wrapper)).toBe(false)
    expect(wrapper.text()).not.toContain('正在读取环境变量…')
  })

  it('详情失败：「确定」保持禁用，重试成功后恢复可用并回填原值', async () => {
    getProjectDetail.mockRejectedValueOnce(new Error('500 详情失败'))
    const wrapper = await mountDialog()

    await openEdit(wrapper)
    expect(confirmDisabled(wrapper)).toBe(true)
    expect(wrapper.text()).toContain('环境变量读取失败，可重试')
    expect(envVarValues(wrapper)).toEqual([])

    getProjectDetail.mockResolvedValueOnce(DETAIL)
    await findBtn(wrapper, '重试').trigger('click')
    await flushPromises()

    expect(getProjectDetail).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).not.toContain('环境变量读取失败，可重试')
    expect(confirmDisabled(wrapper)).toBe(false)
    expect(envVarValues(wrapper)).toEqual([['主机', 'http://10.0.0.1']])
  })

  it('详情 pending 时切到新建：清除 loading 与遮罩，可直接提交且不再补拉详情', async () => {
    const pending = deferred()
    getProjectDetail.mockReturnValueOnce(pending.promise)
    createProject.mockResolvedValueOnce({ data: { id: 12 } })
    const wrapper = await mountDialog()

    await openEdit(wrapper)
    expect(loadingMaskShown(wrapper)).toBe(true)

    wrapper.vm.openCreate()
    await flushPromises()
    expect(loadingMaskShown(wrapper)).toBe(false)
    expect(wrapper.find('.detail-hint').exists()).toBe(false)
    expect(confirmDisabled(wrapper)).toBe(false)

    await wrapper.find('input[placeholder="请输入项目名称"]').setValue('新项目')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()

    expect(getProjectDetail).toHaveBeenCalledTimes(1)
    expect(createProject).toHaveBeenCalledWith({
      name: '新项目',
      environments: [],
      env_vars: {},
      ignore_https_errors: false,
    })
  })

  it('旧详情在下一个对话框打开后返回：不回填、不恢复 loading', async () => {
    const first = deferred()
    getProjectDetail.mockReturnValueOnce(first.promise)
    const wrapper = await mountDialog()
    await openEdit(wrapper)

    // 切到行内自带 env_vars 的项目：不补拉详情
    await openEdit(wrapper, {
      id: 10,
      name: '项目乙',
      environments: ['https://b.com'],
      env_vars: { 'https://b.com': { 主机: 'b-host' } },
    })
    expect(loadingMaskShown(wrapper)).toBe(false)

    first.resolve({ data: { id: 9, env_vars: { 'https://a.com': { 主机: 'a-host' } } } })
    await flushPromises()

    expect(envVarValues(wrapper)).toEqual([['主机', 'b-host']])
    expect(wrapper.text()).not.toContain('a-host')
    expect(loadingMaskShown(wrapper)).toBe(false)
    expect(confirmDisabled(wrapper)).toBe(false)
  })

  it('详情返回后提交完整 payload（name/environments/env_vars/ignore_https_errors）', async () => {
    getProjectDetail.mockResolvedValueOnce(DETAIL)
    updateProject.mockResolvedValueOnce({ data: { id: 9 } })
    const wrapper = await mountDialog()

    await openEdit(wrapper)
    expect(confirmDisabled(wrapper)).toBe(false)

    await wrapper.find('input[placeholder="请输入项目名称"]').setValue('项目甲改')
    await wrapper.find('.el-dialog__footer .el-button--primary').trigger('click')
    await flushPromises()

    expect(updateProject).toHaveBeenCalledTimes(1)
    expect(updateProject).toHaveBeenCalledWith(9, {
      name: '项目甲改',
      environments: ['https://a.com'],
      env_vars: { 'https://a.com': { 主机: 'http://10.0.0.1' } },
      ignore_https_errors: true,
    })
    expect(ElMessage.success).toHaveBeenCalled()
  })

  it('环境变量复用 EnvVarsEditor，移除分组后环境地址与提交行为不变', async () => {
    getProjectDetail.mockResolvedValueOnce(DETAIL)
    updateProject.mockResolvedValueOnce({ data: { id: 9 } })
    const wrapper = await mountDialog()
    await openEdit(wrapper)
    expect(wrapper.findComponent(EnvVarsEditor).exists()).toBe(true)

    await findBtn(wrapper, '移除分组').trigger('click')
    expect(wrapper.find('.env-vars-title').text()).toBe('https://a.com')
    expect(envVarValues(wrapper)).toEqual([])
    await confirmBtn(wrapper).trigger('click')
    await flushPromises()

    expect(updateProject).toHaveBeenCalledWith(9, expect.objectContaining({
      environments: ['https://a.com'],
      env_vars: {},
    }))
  })

  it('A 更新在途时打开 B：旧提交不关闭新对话框、不 emit saved、submitting 已复位', async () => {
    const pending = deferred()
    getProjectDetail.mockResolvedValueOnce(DETAIL)
    updateProject.mockReturnValueOnce(pending.promise)
    const wrapper = await mountDialog()
    await openEdit(wrapper)
    await confirmBtn(wrapper).trigger('click')
    await flushPromises()
    expect(updateProject).toHaveBeenCalledWith(9, expect.anything())

    await openEdit(wrapper, { ...ROW, id: 10, name: '项目乙' })
    expect(confirmBtn(wrapper).attributes('loading')).toBeUndefined()

    pending.resolve({ message: '修改成功' })
    await flushPromises()

    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(wrapper.find('.el-dialog__footer').exists()).toBe(true)
    expect(updateProject).toHaveBeenCalledTimes(1)
  })

  it('新建在途时打开编辑：旧提交不 emit saved 直进、不关闭新对话框', async () => {
    const pending = deferred()
    createProject.mockReturnValueOnce(pending.promise)
    const wrapper = await mountDialog()
    wrapper.vm.openCreate()
    await flushPromises()
    await wrapper.find('input[placeholder="请输入项目名称"]').setValue('新项目')
    await confirmBtn(wrapper).trigger('click')
    await flushPromises()
    expect(createProject).toHaveBeenCalled()

    await openEdit(wrapper, { ...ROW, id: 11, name: '项目丙' })
    expect(confirmBtn(wrapper).attributes('loading')).toBeUndefined()

    pending.resolve({ data: { id: 12 } })
    await flushPromises()

    expect(wrapper.emitted('saved')).toBeUndefined()
    expect(wrapper.find('.el-dialog__footer').exists()).toBe(true)
  })
})
