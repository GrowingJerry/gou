<script setup>
import OrbitMark from '@/components/OrbitMark.vue'
import { mountField } from '@/components/particles/loginField'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Hide, View } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { useRoute, useRouter } from 'vue-router'
import WorkspaceIcon from '@/components/WorkspaceIcon.vue'
import { PORTAL_TARGET, normalizeRedirect } from '../router/nav'
import { useUserStore } from '../stores/user'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const username = ref('')
const password = ref('')
const usernameInput = ref(null)
const passwordInput = ref(null)
const usernameTouched = ref(false)
const passwordTouched = ref(false)
const showPassword = ref(false)
const rememberPassword = ref(false)
const supportsPasswordSave = Boolean(window.isSecureContext && window.PasswordCredential && navigator.credentials?.store)
const loading = ref(false)
const feedback = ref('')
const returnPath = computed(() => normalizeRedirect(route.query.redirect))
const usernameError = computed(() => usernameTouched.value && !username.value.trim())
const passwordError = computed(() => passwordTouched.value && !password.value)
const fields = [['converge', '聚合'], ['flow', '流场'], ['wave', '波阵']]
const variant = ref('converge')
const field = ref(null)
const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')
const playing = ref(!reduced?.matches)
const available = ref(true)
let renderer
function syncMotion() { playing.value = !reduced.matches }
onMounted(() => {
  document.title = '登录 · 测试管理平台'
  renderer = window.ResizeObserver && window.CanvasRenderingContext2D && mountField(field.value)
  available.value = !!renderer
  if (renderer) renderer.set(variant.value, playing.value)
  reduced?.addEventListener?.('change', syncMotion)
})
watch([variant, playing], ([scene, play]) => {
  if (renderer) renderer.set(scene, play)
})
onBeforeUnmount(() => {
  reduced?.removeEventListener?.('change', syncMotion)
  if (renderer) renderer.destroy()
})

async function offerPasswordSave() {
  if (!supportsPasswordSave) return
  try {
    const credential = new window.PasswordCredential({ id: username.value, password: password.value })
    await navigator.credentials.store(credential)
  } catch {
    ElMessage.info('浏览器未保存密码，可在密码管理器中手动保存。')
  }
}

async function handleLogin() {
  if (loading.value) return
  usernameTouched.value = passwordTouched.value = true
  feedback.value = ''
  if (usernameError.value || passwordError.value) {
    await nextTick()
    const field = usernameError.value ? usernameInput : passwordInput
    field.value?.focus()
    return
  }
  loading.value = true
  try {
    await userStore.login(username.value, password.value)
  } catch (error) {
    const status = error?.response?.status
    const reason = error?.response?.data?.message || error?.message
    if (status === 400 || ['账号不存在', '密码错误'].includes(reason)) {
      feedback.value = reason === '账号不存在' ? '账号不存在，请核对用户名。' : '密码错误，请重新输入。'
      password.value = ''
      showPassword.value = passwordTouched.value = false
      await nextTick()
      const field = reason === '账号不存在' ? usernameInput : passwordInput
      field.value?.focus()
    } else {
      feedback.value = status === 403 ? '登录会话校验未通过，请重新登录。' : '暂时无法确认登录。请检查连接后重试。'
    }
    return
  } finally {
    loading.value = false
  }
  if (rememberPassword.value) void offerPasswordSave()
  await router.push(returnPath.value || PORTAL_TARGET)
}
</script>

<template>
  <main class="login-page">
    <canvas ref="field" class="field" aria-hidden="true" :data-scene="variant" />
    <div class="login-brand"><OrbitMark /> TESTHUB</div>
    <div v-if="available" class="scene-picker" role="group" aria-label="粒子背景">
      <button v-for="[value, label] in fields" :key="value" type="button"
        :aria-pressed="variant === value" @click="variant = value">{{ label }}</button>
      <button type="button" class="toggle" :aria-label="playing ? '暂停动效' : '播放动效'"
        :title="playing ? '暂停动效' : '播放动效'" @click="playing = !playing">
        <svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <path :d="playing ? 'M3 2h3v12H3zm7 0h3v12h-3z' : 'M4 2l10 6L4 14Z'" />
        </svg>
      </button>
    </div>
    <div class="login-layout">
      <div class="login-identity">
        <p>让每一次发布，<br><span>都有据可依。</span></p>
        <div>用例、计划、缺陷与自动化报告，汇聚一处。</div>
      </div>
      <details class="identity-copy"><summary>了解测试管理平台</summary>
        <p class="introduction">测试管理平台将测试计划、用例、自动化执行和项目文档集中在同一工作空间。测试人员可以按项目安排任务，查看每次运行的结果，沿失败步骤找到原始报告。交付评审时，团队成员可以引用同一版文档，核对测试结论与待办事项，减少跨系统查找和反复确认的时间。</p>
      </details>
      <section class="login-card" aria-labelledby="login-heading">
        <header>
          <h1 id="login-heading">测试管理平台</h1>
          <p>{{ returnPath ? '验证身份后，将返回刚才访问的页面。' : '欢迎回来，请使用平台账号登录。' }}</p>
        </header>
        <form class="login-form" novalidate :autocomplete="rememberPassword ? 'on' : 'off'" :aria-busy="loading" @submit.prevent="handleLogin">
          <div class="login-field">
            <label for="login-username">用户名</label>
            <input id="login-username" ref="usernameInput" v-model="username" name="username" aria-label="用户名"
              placeholder="请输入用户名" autocomplete="username" :readonly="loading" autocapitalize="none" spellcheck="false" required
              :aria-invalid="!!usernameError" :aria-describedby="usernameError ? 'username-error' : undefined"
              @blur="usernameTouched = true" @input="feedback = ''" />
            <span v-if="usernameError" id="username-error" class="field-error" aria-live="polite">请填写用户名。</span>
          </div>
          <div class="login-field">
            <label for="login-password">密码</label>
            <div class="password-wrap">
              <input id="login-password" ref="passwordInput" v-model="password" name="password" aria-label="密码"
                :type="showPassword ? 'text' : 'password'" placeholder="请输入密码" autocomplete="current-password" :readonly="loading" required
                :aria-invalid="!!passwordError" :aria-describedby="passwordError ? 'password-error' : undefined"
                @blur="passwordTouched = true" @input="feedback = ''" />
              <button v-if="password" type="button" class="password-toggle" aria-controls="login-password"
                :aria-label="showPassword ? '隐藏密码' : '显示密码'" :title="showPassword ? '隐藏密码' : '显示密码'"
                @click="showPassword = !showPassword"><component :is="showPassword ? Hide : View" /></button>
            </div>
            <span v-if="passwordError" id="password-error" class="field-error" aria-live="polite">请填写密码。</span>
          </div>
          <div class="remember-row">
            <label><input v-model="rememberPassword" type="checkbox" :disabled="loading" aria-describedby="remember-help">记住密码</label>
            <small id="remember-help">{{ rememberPassword ? (supportsPasswordSave ? '由浏览器密码管理器保存' : '请在浏览器密码管理器中确认保存') : '仅在个人设备上勾选' }}</small>
          </div>
          <p v-if="feedback" class="login-feedback" role="alert"><WorkspaceIcon name="circle-alert" />{{ feedback }}</p>
          <button class="login-submit" type="submit" :disabled="loading">
            <span>{{ loading ? '正在登录…' : '登录' }}</span><WorkspaceIcon v-if="!loading" name="arrow-right" />
          </button>
        </form>
        <footer><WorkspaceIcon name="info" /><span>需要账号或忘记密码？请联系测试主管。</span></footer>
      </section>
    </div>
  </main>
</template>

<style scoped>
.login-page, .login-page * { box-sizing:border-box; }
.login-page {
  position:relative; isolation:isolate; min-height:100svh; color:#edf5ff;
  display:grid; grid-template-columns:1fr auto; grid-template-rows:auto 1fr; align-items:center;
  background:radial-gradient(ellipse at 32% 37%,#102e52,#09182c 43%,#040912 90%);
  padding:clamp(22px,5vh,60px) max(6vw,(100vw - 1480px)/2); font:var(--ui-body)/1.55 var(--ui-font);
}
.field, .login-page::before { position:absolute; inset:0; width:100%; height:100%; pointer-events:none; }
.field { z-index:-2; }
.field[data-scene=flow] { mask-image:linear-gradient(180deg,#0005,black 33%,#0008 78%); }
.login-page::before { content:''; z-index:-1; background:linear-gradient(0deg,#040c1bda,transparent 62%),
  repeating-linear-gradient(-15deg,transparent 0 20px,#addbff06 21px,transparent 22px); }
.login-brand,.scene-picker,button,.remember-row,.remember-row label,footer,.login-feedback { display:flex; align-items:center; }
.login-brand { gap:12px; font:720 21px/1.2 'Segoe UI',sans-serif; letter-spacing:.14em; }
.login-brand svg { width:36px; height:36px; color:#aedcff; }
button,input { font:inherit; color:inherit; }
button { border:0; background:none; cursor:pointer; justify-content:center; }
.scene-picker { gap:4px; color:#b6c9e2; }
.scene-picker button { min-width:45px; min-height:40px; padding:0 12px; border-radius:9px; }
.scene-picker button:hover,.scene-picker [aria-pressed=true] { color:white; background:#b1d4ff24; }
.toggle { margin-left:6px; }
.toggle svg,.password-toggle svg,footer svg,.login-feedback svg,.login-submit svg { width:17px; height:17px; flex:none; }
.login-layout { grid-column:1/-1; display:grid; align-items:end; grid-template-columns:minmax(0,1fr) clamp(395px,33vw,468px);
  grid-template-rows:1fr auto; gap:22px 4vw; padding:38px 0; width:100%; margin:auto; }
.login-identity { color:#c1d1e7; padding-top:22vh; line-height:1.85; font-size:16px; }
.login-identity p { margin:0 0 22px; color:#f5faff; font-size:clamp(42px,4.55vw,76px); letter-spacing:-.032em; line-height:1.26; font-weight:520; }
.login-identity p span { color:#a4d4ff; }
.identity-copy { grid-column:1; color:#b9d2f0; font-size:14px; max-width:32rem; }
.identity-copy summary { cursor:pointer; width:fit-content; }
.introduction { margin:10px 0 0; line-height:1.8; }
.login-card { grid-area:1/2/3/3; align-self:center; padding:clamp(32px,3.3vw,48px);
  background:linear-gradient(136deg,#132236f7,#091322fa); border:1px solid #cadfff35; border-radius:22px; }
.login-card h1 { margin:0; font-size:1.86rem; line-height:1.35; font-weight:630; }
.login-card header p { color:#b6c5d9; margin:9px 0 30px; }
.login-form { display:grid; gap:19px; }
.login-field { display:grid; gap:8px; }
.login-field label { font-weight:550; }
.login-field input { height:48px; width:100%; padding:0 14px; border-radius:10px; border:1px solid #657994;
  background:#07111f; caret-color:#a7d8ff; color:#eff8ff; color-scheme:dark; }
.login-field input::placeholder { color:#94a8c3; }
.login-field input[aria-invalid=true] { border-color:#ffadb0; }
.password-wrap { position:relative; }
.password-wrap input { padding-right:52px; }
.password-toggle { width:42px; position:absolute; right:4px; top:4px; bottom:4px; color:#becfe5; border-radius:6px; }
.password-toggle:hover { color:white; background:#183557; }
.remember-row { flex-wrap:wrap; gap:6px; justify-content:space-between; }
.remember-row label { cursor:pointer; min-height:32px; gap:8px; }
.remember-row input { margin:0; accent-color:#addbff; width:16px; height:16px; color-scheme:dark; }
.remember-row small,footer { font-size:13px; color:#abbfd9; }
.login-feedback,.field-error { color:#ffb0b6; margin:0; gap:8px; }
.login-submit { gap:12px; min-height:49px; border-radius:10px; background:linear-gradient(110deg,#c4e2ff,#92c3f8); color:#071830; font-size:16px; font-weight:650; }
.login-submit:enabled:hover { background:#d5eeff; }
.login-submit:disabled { cursor:progress; }
footer { margin-top:24px; gap:8px; }
.login-page :focus-visible { outline:2px solid #99d5ff; outline-offset:3px; }
@media(prefers-reduced-motion:no-preference) {
  .login-submit svg,button { transition:background-color .18s,transform .22s var(--ui-ease); }
  .login-submit:enabled:hover svg { transform:translateX(4px); }
  button:active { transform:scale(.98); }
}
@media(max-width:800px) {
  .login-page { padding:18px 5% 28px; gap:18px 0; align-content:start; grid-template-rows:auto auto; }
  .field[data-scene] { mask-image:linear-gradient(110deg,#0001 14%,black 36%); }
  .login-brand { font-size:15px; gap:6px; letter-spacing:.09em; }
  .login-brand svg { width:26px; height:26px; }
  .scene-picker { gap:0; }
  .scene-picker button { min-width:40px; min-height:44px; padding:0 6px; font-size:13px; }
  .scene-picker .toggle { margin:0; }
  .login-layout { max-width:430px; padding:0; display:flex; flex-direction:column; align-items:stretch; gap:20px; }
  .login-identity { padding:9vh 0 0; }
  .login-identity p { margin:0; font-size:31px; }
  .login-identity div { display:none; }
  .login-card { width:100%; padding:26px 24px; border-radius:18px; }
  .login-card h1 { font-size:24px; }
  .login-card header p { margin:7px 0 22px; }
  .login-field input { font-size:16px; }
  .identity-copy { order:3; }
  .remember-row label { min-height:40px; }
  .login-form { gap:14px; }
}
@media(max-width:365px) {
  .login-brand { font-size:13px; }
  .login-brand svg { width:21px; }
  .login-card { padding:22px 16px; }
  .login-identity { padding-top:23px; }
  .login-identity p { font-size:26px; }
}
</style>
