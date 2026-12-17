import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import ElementPlus, { ElPagination, ElSelect, ElOption } from 'element-plus'
import ProjectMembersView from '../settings/ProjectMembersView.vue'
import { addProjectMembers, getProjectMembers } from '@/api/project'

vi.mock('@/api/project', () => ({ getProjectMembers: vi.fn(), addProjectMembers: vi.fn(), removeProjectMember: vi.fn() }))
enableAutoUnmount(afterEach)
beforeEach(() => vi.resetAllMocks())
const results = [{ id: 501, username: 'existing-member', role: 'tester', removable: true }]
const users = Array.from({ length: 106 }, (_, i) => ({ id: i + 1, username: `tester-${i + 1}` }))
async function open() {
  const view = mount(ProjectMembersView, { props: { current: { id: 7, name: '项目' } }, global: { plugins: [ElementPlus] } })
  await flushPromises()
  return view
}

it('导航到第六页、搜索后仍显示成员并提交跨页选择', async () => {
  getProjectMembers.mockImplementation(async (_, { params: { q, page, page_size } }) => {
    const matches = users.filter(user => user.username.includes(q))
    return { data: { results, can_manage: true, candidate_total: matches.length,
      candidates: matches.slice((page - 1) * page_size, page * page_size) } }
  })
  const view = await open()
  const select = view.getComponent(ElSelect)
  const pager = view.getComponent(ElPagination)
  expect(pager.props('total')).toBe(106)
  select.vm.$emit('update:modelValue', [1])
  pager.vm.$emit('current-change', 6)
  await flushPromises()
  expect(getProjectMembers).toHaveBeenLastCalledWith(7, { params: { q: '', page: 6, page_size: 20 } })
  const labels = () => view.findAllComponents(ElOption).map(o => o.props('label'))
  expect(labels()).toEqual(expect.arrayContaining(['tester-1', 'tester-106']))
  select.vm.$emit('update:modelValue', [1, 106])
  await view.get('input[type=search]').setValue('tester-78')
  await flushPromises()
  expect(getProjectMembers).toHaveBeenLastCalledWith(7, { params: { q: 'tester-78', page: 1, page_size: 20 } })
  expect(labels().sort()).toEqual(['tester-1', 'tester-106', 'tester-78'])
  expect(view.get('tbody').text()).toContain('existing-member')
  await view.findAll('button').find(b => b.text() === '添加成员').trigger('click')
  await flushPromises()
  expect(addProjectMembers).toHaveBeenCalledWith(7, [1, 106])
})

it('切换到受控项目后不再展示已有成员及维护操作', async () => {
  getProjectMembers.mockResolvedValueOnce({ data: { results, can_manage: true } })
    .mockRejectedValueOnce({ response: { status: 403, data: { message: '受控项目仅展示目录' } } })
  const view = await open()
  expect(view.get('tbody').text()).toContain('existing-member')
  await view.setProps({ current: { id: 8, name: '受控项目' } })
  await flushPromises()
  expect(view.get('[role=alert]').text()).toContain('受控项目仅展示目录')
  expect(view.text()).not.toContain('existing-member')
  expect(view.findComponent(ElSelect).exists()).toBe(false)
})

it('归档成员列表只读，不提供候选、添加或移除', async () => {
  getProjectMembers.mockResolvedValue({ data: { results, can_manage: false } })
  const view = await open()
  expect(view.get('tbody').text()).toContain('existing-member')
  expect(view.find('input[type=search]').exists()).toBe(false)
  expect(view.findAll('button')).toHaveLength(0)
})
