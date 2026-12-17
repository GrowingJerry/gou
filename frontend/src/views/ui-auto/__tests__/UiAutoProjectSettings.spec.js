import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'
import request from '@/api/request'

const apiMock = vi.hoisted(() => ({
  getProjectMeta: vi.fn(),
  getProjectDetail: vi.fn(),
  updateProject: vi.fn(),
  transferProjectOwner: vi.fn(),
  deleteProject: vi.fn(),
}))
const downloadMock = vi.hoisted(() => ({ downloadClient: vi.fn() }))

vi.mock('@/api/project', () => apiMock)
vi.mock('@/api/uiAuto', () => downloadMock)

import UiAutoProjectSettings from '../UiAutoProjectSettings.vue'

const META = {
  id: 7,
  name: '项目甲',
  environments: ['https://a.com'],
  created_at: '2026-01-02T03:04:05Z',
  owner_username: 'owner-a',
  can_manage: true,
  can_download: true,
  role: 'owner',
  env_vars: { hidden: 'META_ENV_VARS_MUST_NOT_RENDER' },
  engine: 'META_ENGINE_MUST_NOT_RENDER',
}
const DETAIL = {
  data: {
    id: 7,
    name: '项目甲',
    environments: ['https://a.com'],
    env_vars: { 'https://a.com': { HOST: '10.0.0.1' } },
    ignore_https_errors: true,
  },
}

const makeRouter = () => createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/overview', name: 'UiAutoOverview', component: { template: '<div />' } },
    { path: '/ui-auto/projects/:projectId/settings', name: 'UiAutoProjectSettings', component: UiAutoProjectSettings },
    { path: '/ui-auto/projects/:projectId/auth-profiles', name: 'UiAutoAuthProfiles', component: { template: '<div />' } },
  ],
})

const mountView = async () => {
  const router = makeRouter()
  await router.push('/ui-auto/projects/7/settings')
  await router.isReady()
  const wrapper = mount({ template: '<router-view />' }, { global: { plugins: [router, ElementPlus] } })
  await flushPromises()
  return { router, wrapper }
}

const findBtn = (wrapper, text) => wrapper.findAllComponents({ name: 'ElButton' })
  .find((button) => button.text() === text)
const envRows = (wrapper) => wrapper.findAll('.env-var-row')
const changeName = async (wrapper, name) => {
  await wrapper.find('input[placeholder="请输入项目名称"]').setValue(name)
}

enableAutoUnmount(afterEach)

beforeEach(() => {
  vi.clearAllMocks()
  Object.values(apiMock).forEach((fn) => fn.mockReset())
  downloadMock.downloadClient.mockReset()
  apiMock.getProjectMeta.mockResolvedValue({ data: { ...META } })
  apiMock.getProjectDetail.mockResolvedValue({ data: { ...DETAIL.data, env_vars: { 'https://a.com': { HOST: '10.0.0.1' } } } })
  apiMock.updateProject.mockResolvedValue({ data: {} })
  apiMock.deleteProject.mockResolvedValue({ data: {} })
  downloadMock.downloadClient.mockResolvedValue(new Blob(['zip']))
  URL.createObjectURL = vi.fn(() => 'blob:client')
  URL.revokeObjectURL = vi.fn()
  vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
  vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
})

afterEach(() => {
  vi.restoreAllMocks()
  delete URL.createObjectURL
  delete URL.revokeObjectURL
})

describe('getProjectDetail 请求配置', () => {
  it('透传调用方 config', async () => {
    const requestGet = vi.spyOn(request, 'get').mockResolvedValue({ data: {} })
    const { getProjectDetail } = await vi.importActual('@/api/project')
    const controller = new AbortController()
    const config = { signal: controller.signal, silent: true }

    await getProjectDetail(7, config)

    expect(requestGet).toHaveBeenCalledWith('/ui/projects/7/', config)
  })
})

describe('UiAutoProjectSettings 权限与信息白名单', () => {
  it('member 可编辑项目业务但不能管理接入配置、成员或令牌', async () => {
    apiMock.getProjectMeta.mockResolvedValue({
      data: { ...META, can_manage: true, can_download: false, role: 'member' },
    })
    const { wrapper } = await mountView()

    expect(wrapper.find('.project-info').text()).toContain('项目甲')
    expect(wrapper.find('.project-info').text()).toContain('owner-a')
    expect(findBtn(wrapper, '改派负责人')).toBeUndefined()
    expect(wrapper.find('.project-info').text()).not.toContain('META_ENV_VARS_MUST_NOT_RENDER')
    expect(wrapper.find('.project-info').text()).not.toContain('META_ENGINE_MUST_NOT_RENDER')
    expect(wrapper.find('.settings-form').exists()).toBe(true)
    expect(wrapper.find('.settings-form').text()).toContain('项目名称')
    expect(wrapper.find('.settings-form').text()).not.toContain('环境地址')
    expect(wrapper.find('.settings-form').text()).not.toContain('环境变量')
    expect(wrapper.find('.download-section').exists()).toBe(false)
    expect(wrapper.find('.danger-section').exists()).toBe(true)
    expect(apiMock.getProjectDetail).not.toHaveBeenCalled()
  })

  it('主管确认后改派并显示新负责人', async () => {
    vi.spyOn(ElMessageBox, 'prompt').mockResolvedValue({ value: ' new-owner ' })
    apiMock.transferProjectOwner.mockResolvedValue({ data: { owner_username: 'new-owner' } })
    const { wrapper } = await mountView()
    await findBtn(wrapper, '改派负责人').trigger('click')
    await flushPromises()
    expect(apiMock.transferProjectOwner).toHaveBeenCalledWith(7, 'new-owner')
    expect(wrapper.find('.project-info').text()).toContain('new-owner')
  })

  it('主管可下载客户端令牌', async () => {
    apiMock.getProjectMeta.mockResolvedValue({ data: { ...META, role: 'supervisor' } })
    const { wrapper } = await mountView()

    expect(wrapper.find('.settings-form').exists()).toBe(true)
    expect(wrapper.find('.danger-section').exists()).toBe(true)
    expect(apiMock.getProjectDetail).toHaveBeenCalled()
    await findBtn(wrapper, '下载客户端').trigger('click')
    await flushPromises()

    expect(downloadMock.downloadClient).toHaveBeenCalledWith(7)
    expect(URL.createObjectURL).toHaveBeenCalled()
    expect(ElMessage.success).toHaveBeenCalledWith('客户端下载成功')
  })

  it('主管由 can_manage 显示业务和接入配置表单并加载完整详情', async () => {
    apiMock.getProjectMeta.mockResolvedValue({ data: { ...META, role: 'supervisor' } })
    const { wrapper } = await mountView()

    expect(wrapper.find('.settings-form').exists()).toBe(true)
    expect(apiMock.getProjectDetail).toHaveBeenCalledWith(7, { signal: expect.any(AbortSignal) })
    expect(apiMock.getProjectDetail.mock.calls[0][1].signal)
      .toBe(apiMock.getProjectMeta.mock.calls[0][1].signal)
    expect(wrapper.find('input[placeholder="请输入项目名称"]').element.value).toBe('项目甲')
    expect(envRows(wrapper)).toHaveLength(1)
  })
})

describe('UiAutoProjectSettings 详情失败恢复', () => {
  it('详情失败保留项目信息和禁用提交，重试成功后回填并恢复提交', async () => {
    apiMock.getProjectDetail.mockRejectedValueOnce(new Error('network down'))
    const { wrapper } = await mountView()

    expect(wrapper.find('.project-info').text()).toContain('项目甲')
    expect(wrapper.find('.el-alert').text()).toContain('项目信息加载失败')
    expect(findBtn(wrapper, '保存修改').attributes('disabled')).toBeDefined()

    apiMock.getProjectDetail.mockResolvedValueOnce({ data: { ...DETAIL.data } })
    await findBtn(wrapper, '重试').trigger('click')
    await flushPromises()

    expect(wrapper.find('input[placeholder="请输入项目名称"]').element.value).toBe('项目甲')
    expect(findBtn(wrapper, '保存修改').attributes('disabled')).toBeUndefined()
  })

  it('详情 pending 时路由离开会中止共享 signal，迟到响应不回填也不提示错误', async () => {
    let resolveDetail
    let detailSignal
    apiMock.getProjectDetail.mockImplementationOnce((id, config = {}) => {
      detailSignal = config.signal
      return new Promise((resolve) => {
        resolveDetail = resolve
      })
    })
    const { router, wrapper } = await mountView()
    const settings = wrapper.findComponent(UiAutoProjectSettings)

    await router.push('/ui-auto/projects/7/auth-profiles')
    await flushPromises()

    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/auth-profiles')
    expect(detailSignal).toBeDefined()
    expect(detailSignal.aborted).toBe(true)

    resolveDetail({ data: { ...DETAIL.data, name: '迟到项目名称' } })
    await flushPromises()

    expect(settings.find('input[placeholder="请输入项目名称"]').exists()).toBe(false)
    expect(settings.find('.form-error').exists()).toBe(false)
    expect(ElMessage.error).not.toHaveBeenCalled()
  })
})

describe('UiAutoProjectSettings 保存与 G4', () => {
  it('保存 400 在表单内提示且不跳转', async () => {
    apiMock.updateProject.mockRejectedValue({ response: { status: 400, data: { message: '同名项目已存在' } } })
    const { router, wrapper } = await mountView()
    await changeName(wrapper, '项目乙')
    await findBtn(wrapper, '保存修改').trigger('click')
    await flushPromises()

    expect(wrapper.find('.form-error').text()).toBe('同名项目已存在')
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/settings')
  })

  it('移除分组后取消不写库并恢复初始键值', async () => {
    const { wrapper } = await mountView()
    await findBtn(wrapper, '移除分组').trigger('click')
    expect(envRows(wrapper)).toHaveLength(0)

    await findBtn(wrapper, '取消').trigger('click')
    await flushPromises()

    expect(apiMock.updateProject).not.toHaveBeenCalled()
    expect(envRows(wrapper)).toHaveLength(1)
    expect(envRows(wrapper)[0].findAll('input')[0].element.value).toBe('HOST')
  })

  it('移除分组只在保存时持久化且环境地址仍保留', async () => {
    const { wrapper } = await mountView()
    await findBtn(wrapper, '移除分组').trigger('click')
    expect(apiMock.updateProject).not.toHaveBeenCalled()

    await findBtn(wrapper, '保存修改').trigger('click')
    await flushPromises()

    expect(apiMock.updateProject).toHaveBeenCalledWith(7, expect.objectContaining({
      environments: ['https://a.com'],
      env_vars: {},
    }))
  })

  it('半完成新键不提前裁剪，保存按当前键值提交', async () => {
    const { wrapper } = await mountView()
    await findBtn(wrapper, '添加变量').trigger('click')
    const inputs = envRows(wrapper)[1].findAll('input')
    await inputs[0].setValue('NEW_KEY')
    await flushPromises()

    expect(envRows(wrapper)).toHaveLength(2)
    expect(inputs[0].element.value).toBe('NEW_KEY')
    expect(inputs[1].element.value).toBe('')
    await findBtn(wrapper, '保存修改').trigger('click')
    await flushPromises()

    expect(apiMock.updateProject).toHaveBeenCalledWith(7, expect.objectContaining({
      env_vars: { 'https://a.com': { HOST: '10.0.0.1', NEW_KEY: '' } },
    }))
  })
})

describe('UiAutoProjectSettings 离开、删除与下载', () => {
  it('脏数据离开先确认，继续编辑不跳转不写库，确认离开才导航', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockRejectedValueOnce('cancel')
    const { router, wrapper } = await mountView()
    await changeName(wrapper, '未保存名称')

    await router.push('/ui-auto/projects/7/auth-profiles')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledWith(expect.any(String), expect.any(String), expect.objectContaining({
      confirmButtonText: '离开', cancelButtonText: '继续编辑',
    }))
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/settings')
    expect(apiMock.updateProject).not.toHaveBeenCalled()

    confirmSpy.mockResolvedValueOnce('confirm')
    await router.push('/ui-auto/projects/7/auth-profiles')
    await flushPromises()
    expect(router.currentRoute.value.path).toBe('/ui-auto/projects/7/auth-profiles')
    expect(apiMock.updateProject).not.toHaveBeenCalled()
  })

  it('删除经级联警示确认，成功后 replace 到汇总大屏', async () => {
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const { router, wrapper } = await mountView()
    const replaceSpy = vi.spyOn(router, 'replace')

    await findBtn(wrapper, '删除项目').trigger('click')
    await flushPromises()

    expect(confirmSpy.mock.calls[0][0]).toContain('同时删除该项目下的所有用例、元素和报告，且不可恢复')
    expect(apiMock.deleteProject).toHaveBeenCalledWith(7)
    expect(replaceSpy).toHaveBeenCalledWith('/ui-auto/overview')
  })

  it('下载只由点击触发，失败后恢复并允许再次点击', async () => {
    let rejectDownload
    downloadMock.downloadClient.mockImplementationOnce(() => new Promise((resolve, reject) => {
      rejectDownload = reject
    }))
    const { wrapper } = await mountView()
    expect(downloadMock.downloadClient).not.toHaveBeenCalled()

    const button = findBtn(wrapper, '下载客户端')
    await button.trigger('click')
    expect(downloadMock.downloadClient).toHaveBeenCalledWith(7)
    expect(button.classes()).toContain('is-loading')

    rejectDownload(new Error('下载失败'))
    await flushPromises()
    expect(button.classes()).not.toContain('is-loading')
    expect(downloadMock.downloadClient).toHaveBeenCalledTimes(1)

    await button.trigger('click')
    await flushPromises()
    expect(downloadMock.downloadClient).toHaveBeenCalledTimes(2)
    expect(URL.createObjectURL).toHaveBeenCalled()
  })
})
