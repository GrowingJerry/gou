<template>
  <section class="users-page" aria-labelledby="users-title">
    <header class="users-header">
      <h1 id="users-title">用户管理</h1>
      <el-button v-if="user.canManageUsers" type="primary" :disabled="loading || !!listError || saving" @click="openDialog()">创建用户</el-button>
    </header>

    <p v-if="!user.canManageUsers" role="alert">当前账号无权管理用户。</p>
    <template v-else>
      <p v-if="notice" role="status" class="notice">{{ notice }}</p>
      <div class="users-panel" :aria-busy="loading">
        <p v-if="loading" class="list-state" role="status">正在加载用户…</p>
        <div v-else-if="listError" class="list-state" role="alert">
          {{ listError }} <el-button plain @click="loadUsers">重试</el-button>
        </div>
        <p v-else-if="!rows.length" class="list-state" role="status">暂无用户</p>
        <table v-else aria-label="用户列表">
          <thead><tr><th scope="col">用户名</th><th scope="col">业务角色</th><th scope="col">邮箱</th><th scope="col">最后登录</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>
          <tbody>
            <tr v-for="row in rows" :key="row.id">
              <td>{{ row.username }} <el-tag v-if="row.is_fixed_admin === true" size="small" type="info">固定管理员</el-tag></td>
              <td data-label="业务角色">{{ roles[row.role] || '—' }}</td>
              <td data-label="邮箱">{{ row.email || '—' }}</td>
              <td data-label="最后登录">{{ row.last_login ? row.last_login.slice(0, 16).replace('T', ' ') : '—' }}</td>
              <td><el-tag :type="row.is_active ? 'success' : 'info'" size="small">{{ row.is_active ? '启用' : '已停用' }}</el-tag></td>
              <td class="actions">
                <template v-if="row.is_fixed_admin === false">
                  <el-button link type="primary" :disabled="saving" @click="openDialog(row)">编辑</el-button>
                  <el-button link :disabled="saving" @click="resetPassword(row)">重置密码</el-button>
                  <el-button link :type="row.is_active ? 'warning' : 'success'" :disabled="saving" @click="toggleActive(row)">{{ row.is_active ? '停用' : '启用' }}</el-button>
                  <el-button link type="danger" :disabled="saving" @click="openDialog(row, 'delete')">删除</el-button>
                </template>
                <span v-else aria-label="无可用操作">—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <el-dialog :model-value="!!mode" :title="dialogTitle" width="min(460px, 92vw)"
        :close-on-click-modal="false" :close-on-press-escape="!saving" :show-close="!saving" :before-close="cancelDialog" destroy-on-close>
        <el-form v-if="mode === 'create' || mode === 'edit'" id="account-form" label-position="top" :disabled="saving" @submit.prevent="submit">
          <el-form-item v-if="mode === 'create'" label="用户名"><el-input v-model="form.username" name="username" autocomplete="off" /></el-form-item>
          <el-form-item v-if="mode === 'create'" :label="`密码（最多 ${passwordLimit} 个字符）`">
            <el-input v-model="form.password" name="password" type="password" autocomplete="new-password" />
          </el-form-item>
          <el-form-item label="邮箱"><el-input v-model="form.email" name="email" type="email" autocomplete="off" placeholder="用于通知与联系，可留空" /></el-form-item>
          <el-form-item label="业务角色">
            <el-radio-group v-model="form.role">
              <el-radio v-for="(label, role) in roles" :key="role" :value="role">{{ label }}</el-radio>
            </el-radio-group>
          </el-form-item>
        </el-form>
        <p v-else-if="mode === 'delete'" class="delete-copy">删除用户「{{ target.username }}」后，该账号将无法登录。确认删除吗？</p>
        <p v-if="actionError" class="action-error" role="alert">{{ actionError }}</p>
        <template #footer>
          <el-button :disabled="saving" @click="cancelDialog()">取消</el-button>
          <el-button v-if="mode === 'create' || mode === 'edit'" native-type="submit" form="account-form" type="primary" :loading="saving" :disabled="saving">
            {{ mode === 'create' ? '确认创建' : '保存修改' }}
          </el-button>
          <el-button v-else-if="mode === 'delete'" type="danger" :loading="saving" :disabled="saving" @click="submit">确认删除</el-button>
        </template>
      </el-dialog>
    </template>
  </section>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  createUser, deleteUser, listUsers, resetUserPassword, toggleUserActive, updateUser,
} from '@/api/auth'
import { useUserStore } from '@/stores/user'

const user = useUserStore()
const roles = { tester: '普通用户', supervisor: '测试主管' }
const passwordLimit = 128
const rows = ref([])
const loading = ref(false)
const listError = ref('')
const notice = ref('')
const mode = ref('')
const target = ref(null)
const blankForm = () => ({ username: '', password: '', role: 'tester', email: '' })
const form = reactive(blankForm())
const saving = ref(false)
const actionError = ref('')
let generation = 0

const dialogTitle = computed(() => (mode.value === 'delete' ? '删除用户' : mode.value === 'edit' ? '编辑用户' : '创建用户'))
const messageOf = (error, fallback) => error?.response?.data?.message || error?.message || fallback

async function loadUsers() {
  if (!user.canManageUsers || loading.value) return
  const current = generation
  loading.value = true
  listError.value = ''
  try {
    const { data } = await listUsers(true)
    if (current !== generation) return
    if (!Array.isArray(data?.results)) throw new Error('未能读取用户列表，请重试')
    rows.value = data.results
  } catch (error) {
    if (current !== generation) return
    rows.value = []
    listError.value = messageOf(error, '用户列表加载失败')
  } finally {
    if (current === generation) loading.value = false
  }
}

function resetDialog() {
  mode.value = ''
  target.value = null
  Object.assign(form, blankForm())
  actionError.value = ''
}

function cancelDialog(done) {
  if (saving.value) return
  resetDialog()
  done?.()
}

function openDialog(row = null, nextMode = '') {
  if (!user.canManageUsers || loading.value || listError.value || saving.value) return
  if (row && row.is_fixed_admin !== false) return
  resetDialog()
  notice.value = ''
  target.value = row
  mode.value = nextMode || (row ? 'edit' : 'create')
  if (row) Object.assign(form, { username: row.username, password: '', role: row.role, email: row.email || '' })
}

function validateForm() {
  if (mode.value === 'create' && !form.username.trim()) return '请输入用户名'
  if (mode.value === 'create' && !form.password) return '请输入密码'
  if (mode.value === 'create' && Array.from(form.password).length > passwordLimit) return `密码最多 ${passwordLimit} 个字符`
  if (!Object.hasOwn(roles, form.role)) return '请选择业务角色'
  return ''
}

async function submit() {
  if (!user.canManageUsers || !mode.value || saving.value) return
  const current = generation
  actionError.value = mode.value === 'delete' ? '' : validateForm()
  if (actionError.value) {
    form.password = ''
    return
  }
  const action = mode.value
  saving.value = true
  try {
    if (action === 'create') {
      await createUser({ username: form.username.trim(), password: form.password, role: form.role, email: form.email.trim() })
    } else if (action === 'edit') {
      await updateUser(target.value.id, { role: form.role, email: form.email.trim() })
    } else {
      await deleteUser(target.value.id)
    }
    form.password = ''
    if (current !== generation) return
    resetDialog()
    notice.value = action === 'delete' ? '已删除用户' : action === 'edit' ? '已保存修改' : '已创建用户'
    await loadUsers()
  } catch (error) {
    if (current !== generation) return
    form.password = ''
    actionError.value = messageOf(error, '操作失败')
  } finally {
    if (current === generation) saving.value = false
  }
}

async function resetPassword(row) {
  if (saving.value) return
  try {
    await ElMessageBox.confirm(`重置「${row.username}」的密码后，原密码立即失效。`, '重置密码', {
      type: 'warning', confirmButtonText: '重置', cancelButtonText: '取消',
    })
  } catch { return }
  saving.value = true
  try {
    const { data } = await resetUserPassword(row.id)
    await ElMessageBox.alert(`临时密码：${data.temporary_password}`, '密码已重置', {
      confirmButtonText: '我已记录',
    })
  } catch (error) {
    ElMessage.error(messageOf(error, '重置密码失败'))
  } finally {
    saving.value = false
  }
}

async function toggleActive(row) {
  if (saving.value) return
  const next = !row.is_active
  try {
    await ElMessageBox.confirm(
      next ? `启用「${row.username}」后可重新登录。` : `停用「${row.username}」后，其现有会话将失效。`,
      next ? '启用账号' : '停用账号',
      { type: 'warning', confirmButtonText: next ? '启用' : '停用', cancelButtonText: '取消' },
    )
  } catch { return }
  saving.value = true
  try {
    await toggleUserActive(row.id, next)
    ElMessage.success(next ? '账号已启用' : '账号已停用')
    await loadUsers()
  } catch (error) {
    ElMessage.error(messageOf(error, '操作失败'))
  } finally {
    saving.value = false
  }
}

watch(() => user.canManageUsers, (allowed, _, onCleanup) => {
  if (!allowed) return
  onCleanup(() => {
    generation++
    resetDialog()
    rows.value = []
    listError.value = notice.value = ''
    loading.value = saving.value = false
  })
  loadUsers()
}, { immediate: true, flush: 'sync' })
</script>

<style scoped>
.users-page { max-width: 1100px; margin: 0 auto; color: var(--ink-navy); }
.users-header { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); margin-bottom: var(--space-4); }
h1 { margin: 0; font-size: var(--text-xl); }
.users-panel { border: 1px solid var(--glass-border); border-radius: var(--radius-lg); background: linear-gradient(152deg, var(--glass-bg), var(--glass-bg-2)); overflow: hidden; }
table { width: 100%; border-collapse: collapse; font-size: var(--text-sm); }
th, td { padding: var(--space-3) var(--space-4); text-align: left; overflow-wrap: anywhere; }
th { font-weight: 600; color: var(--ink-navy-2); }
td { border-top: 1px solid var(--border-soft); }
th:last-child, td:last-child { text-align: right; white-space: nowrap; }
.actions { display: flex; justify-content: flex-end; flex-wrap: wrap; gap: 2px; }
.list-state { padding: var(--space-5); margin: 0; }
.notice { color: var(--ink-navy-2); }
.action-error { color: var(--el-color-danger); }
.action-error, .delete-copy { overflow-wrap: anywhere; }
th { background: var(--panel-cap); }
tbody tr:is(:hover, :focus-within) { background: var(--ui-tint); }
@media (max-width: 900px) {
  h1 { font-size: var(--text-lg); }
  thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  table, tbody { display: block; }
  tbody tr { display: grid; grid-template-columns: minmax(0, 1fr) auto; padding: 16px; gap: 10px; }
  tbody tr + tr { border-top: 1px solid var(--ui-line); }
  td { grid-column: 1 / -1; padding: 0; border: none; line-height: 1.5; }
  td:first-child { grid-column: 1; font-weight: 650; }
  td:nth-child(5) { grid-area: 1 / 2; }
  td[data-label] { display: grid; grid-template-columns: 72px minmax(0, 1fr); }
  td[data-label]::before { content: attr(data-label); color: var(--ui-muted); }
  .actions { justify-content: flex-start; gap: 8px; }
  .actions .el-button { margin: 0; min-height: 32px; }
}
</style>
