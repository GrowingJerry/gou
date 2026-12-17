import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import ProjectFilesView from '../ProjectFilesView.vue'
import { deleteProjectFile, getProjectFiles, uploadProjectFile } from '@/api/uiAuto'

// Mock API 层（不触网）
vi.mock('@/api/uiAuto', () => ({
  getProjectFiles: vi.fn(),
  uploadProjectFile: vi.fn(),
  deleteProjectFile: vi.fn(),
}))

const mockFiles = () => ({
  data: {
    files: [
      { name: 'login_data.csv', size: 2048, mtime: '2026-10-01T10:00:00Z' },
      { name: 'seed.xlsx', size: 5242880, mtime: '2026-10-02T09:30:00Z' },
    ],
    usage: 5244928,
    quota: 104857600,
  },
})

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/files', component: ProjectFilesView },
    { path: '/portal', component: { template: '<div>portal</div>' } },
  ],
})

const mountView = async () => {
  testRouter.push('/ui-auto/projects/7/files')
  await testRouter.isReady()
  const wrapper = mount(ProjectFilesView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

// 文件输入框：直接注入 files 后触发 change（等价用户选择文件）
const pickFile = async (wrapper, file) => {
  const input = wrapper.find('input[type="file"]')
  Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
  await input.trigger('change')
  await flushPromises()
}

describe('ProjectFilesView（项目文件）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    getProjectFiles.mockResolvedValue(mockFiles())
    uploadProjectFile.mockResolvedValue({ data: {} })
    deleteProjectFile.mockResolvedValue({ data: {} })
  })

  it('渲染文件列表：文件名/大小/修改时间与配额摘要', async () => {
    const wrapper = await mountView()
    expect(getProjectFiles).toHaveBeenCalledWith(7)
    const text = wrapper.text()
    expect(text).toContain('login_data.csv')
    expect(text).toContain('seed.xlsx')
    expect(text).toContain('2.0 KB')
    expect(text).toContain('5.0 MB')
    expect(text).toContain('配额：已用 5.0 MB / 100 MB')
  })

  it('空态：无文件时给上传引导', async () => {
    getProjectFiles.mockResolvedValue({ data: { files: [], usage: 0, quota: 104857600 } })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('项目还没有文件')
    expect(wrapper.findAll('button').some((b) => b.text().includes('上传文件'))).toBe(true)
  })

  it('上传：选择文件后调用 uploadProjectFile(projectId, file) 并刷新列表', async () => {
    const wrapper = await mountView()
    const callsBefore = getProjectFiles.mock.calls.length
    const file = new File(['a,b'], 'new_data.csv', { type: 'text/csv' })
    await pickFile(wrapper, file)
    expect(uploadProjectFile).toHaveBeenCalledWith(7, file)
    expect(getProjectFiles.mock.calls.length).toBeGreaterThan(callsBefore)
  })

  it('413：显示配额与超限文案（含已用/配额）且不刷新列表', async () => {
    const wrapper = await mountView()
    uploadProjectFile.mockRejectedValue(Object.assign(new Error('413'), {
      response: { status: 413, data: { message: '文件超出项目配额' } },
    }))
    const callsBefore = getProjectFiles.mock.calls.length
    await pickFile(wrapper, new File(['x'], 'huge.zip'))
    const text = wrapper.text()
    expect(text).toContain('文件超出项目配额')
    expect(text).toContain('huge.zip')
    expect(text).toContain('已用 5.0 MB / 配额 100 MB')
    expect(getProjectFiles.mock.calls.length).toBe(callsBefore)
  })

  it('删除：确认后调用 deleteProjectFile 并刷新列表', async () => {
    vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountView()
    const callsBefore = getProjectFiles.mock.calls.length
    const delBtn = wrapper.findAll('button').find((b) => b.text() === '删除')
    await delBtn.trigger('click')
    await flushPromises()
    expect(deleteProjectFile).toHaveBeenCalledWith(7, 'login_data.csv')
    expect(getProjectFiles.mock.calls.length).toBeGreaterThan(callsBefore)
  })

  // US-NAV-01 E8：离开页面后在途响应不得回写（代次守卫）
  it('卸载后迟到的文件列表响应不写状态（代次）', async () => {
    let resolveReq
    getProjectFiles.mockImplementation(() => new Promise((r) => { resolveReq = r }))
    const wrapper = await mountView()
    const setupState = wrapper.vm.$.setupState

    wrapper.unmount()
    resolveReq({ data: { files: [{ name: 'stale.csv', size: 1024 }], usage: 1024, quota: 2048 } })
    await flushPromises()
    expect(setupState.fileList).toEqual([])
  })
})
