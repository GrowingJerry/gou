import { describe, expect, it, vi } from 'vitest'

import * as auth from '../auth'
import request from '../request'

vi.mock('../request', () => ({ default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }))

describe('用户管理 API', () => {
  it('列表保留服务端的 data.results 信封', async () => {
    const envelope = { code: 0, data: { results: [] } }
    request.get.mockResolvedValue(envelope)
    expect(await auth.listUsers()).toBe(envelope)
    expect(request.get).toHaveBeenCalledWith('/auth/users/', { silent: true, params: {} })
    await auth.listUsers(true)
    expect(request.get).toHaveBeenLastCalledWith('/auth/users/', { silent: true, params: { include_inactive: '1' } })
  })

  it('创建只发送用户名、原样密码、业务角色和邮箱，不传权限字段', async () => {
    const fields = { username: 'new-user', password: ' fixture ', role: 'tester' }
    await auth.createUser({ ...fields, is_staff: true, can_manage_users: true, is_fixed_admin: true })
    expect(request.post).toHaveBeenCalledWith('/auth/users/', { ...fields, email: '' }, { silent: true })
  })

  it('按用户 id 删除，不携带 body', async () => {
    await auth.deleteUser(23)
    expect(request.delete).toHaveBeenCalledWith('/auth/users/23/', { silent: true })
  })
})
