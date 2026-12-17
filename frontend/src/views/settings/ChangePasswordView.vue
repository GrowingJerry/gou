<template>
  <section class="password-page" aria-labelledby="password-title">
    <header>
      <h1 id="password-title">修改密码</h1>
      <p>修改后当前会话保持登录，其他设备需要重新登录。</p>
    </header>
    <form class="password-card" @submit.prevent="submit">
      <label>原密码
        <input v-model="oldPassword" type="password" autocomplete="current-password" required />
      </label>
      <label>新密码
        <input v-model="newPassword" type="password" autocomplete="new-password" required />
      </label>
      <label>确认新密码
        <input v-model="confirmPassword" type="password" autocomplete="new-password" required />
      </label>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <p v-if="notice" class="notice" role="status">{{ notice }}</p>
      <button type="submit" :disabled="saving">{{ saving ? '正在保存…' : '保存新密码' }}</button>
    </form>
  </section>
</template>

<script setup>
import { ref } from 'vue'
import { changePassword } from '@/api/auth'
import { useUserStore } from '@/stores/user'

const userStore = useUserStore()

const oldPassword = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const saving = ref(false)
const error = ref('')
const notice = ref('')

async function submit() {
  if (saving.value) return
  error.value = ''
  notice.value = ''
  if (!oldPassword.value || !newPassword.value) {
    error.value = '请填写原密码和新密码'
    return
  }
  if (newPassword.value !== confirmPassword.value) {
    error.value = '两次输入的新密码不一致'
    return
  }
  saving.value = true
  try {
    await changePassword(oldPassword.value, newPassword.value)
    if (userStore.user) userStore.user.must_change_password = false
    oldPassword.value = newPassword.value = confirmPassword.value = ''
    notice.value = '密码已修改'
  } catch (e) {
    error.value = e?.response?.data?.message || e?.message || '修改密码失败'
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.password-page { max-width: 560px; margin: 0 auto; color: var(--ui-text); }
.password-page header { margin-bottom: var(--space-5); }
.password-page h1 { margin: 0; font-size: var(--ui-title); }
.password-page header p { margin: var(--space-2) 0 0; color: var(--ui-muted); }
.password-card { display: grid; gap: var(--space-4); padding: var(--space-6); border: 1px solid var(--ui-hairline); border-radius: var(--ui-radius); background: var(--ui-surface); }
.password-card label { display: grid; gap: var(--space-2); font-weight: 600; }
.password-card input { height: 44px; padding: 0 var(--space-3); border: 1px solid var(--ui-control-line); border-radius: var(--ui-radius); background: var(--ui-surface); color: var(--ui-text); font: inherit; }
.password-card input:focus { outline: 2px solid var(--ui-focus); outline-offset: 1px; }
.password-card button { min-height: 44px; border: 0; border-radius: var(--ui-radius); background: var(--ui-primary); color: var(--ui-on-primary); font: inherit; font-weight: 650; cursor: pointer; }
.password-card button:disabled { cursor: progress; opacity: .7; }
.error { margin: 0; color: var(--ui-danger); }
.notice { margin: 0; color: var(--ui-success); }
</style>
