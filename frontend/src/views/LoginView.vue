<script setup>
import { computed, nextTick, onMounted, ref } from 'vue'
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
onMounted(() => { document.title = '登录 · 测试管理平台' })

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
    <video class="login-bg-video" autoplay muted loop playsinline preload="auto" aria-hidden="true" :src="'/assets/orbit-login-bg.mp4'"></video>
    <div class="login-layout">
      <div class="login-identity">
        <div class="login-brand">
          <span class="login-mark"><WorkspaceIcon name="layers-2" /></span>
          <span lang="en">Test Management Platform</span>
        </div>
        <h1 class="identity-title">测试管理平台</h1>
      </div>
      <div class="identity-art" aria-hidden="true">
        <img class="identity-photo" src="@/assets/field-verification.webp" alt="" fetchpriority="high">
      </div>
      <p class="identity-copy">测试管理平台将测试计划、用例、自动化执行和项目文档集中在同一工作空间。测试人员可以按项目安排任务，查看每次运行的结果，沿失败步骤找到原始报告。交付评审时，团队成员可以引用同一版文档，核对测试结论与待办事项，减少跨系统查找和反复确认的时间。</p>
      <section class="login-card" aria-labelledby="login-heading">
        <header>
          <h2 id="login-heading">登录工作台</h2>
          <p>{{ returnPath ? '验证身份后，将返回刚才访问的页面。' : '使用平台账号进入你的项目工作空间。' }}</p>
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
.login-page {
  min-height: 100vh;
  min-height: 100svh;
  display: grid;
  align-content: center;
  background: var(--ui-canvas);
  color: var(--ui-text);
  font: var(--ui-body)/var(--ui-leading) var(--ui-font);
  padding: var(--space-8);
}
.login-page, .login-page * { box-sizing: border-box; }
.login-layout {
  width: min(100%, 76rem);
  margin: auto;
  display: grid;
  grid-template-columns: minmax(0, 1.05fr) minmax(0, 1fr);
  grid-template-rows: auto minmax(160px, 1fr) auto;
  grid-template-areas: "identity form" "art form" "intro form";
  border: 1px solid var(--ui-hairline);
  border-radius: var(--ui-raised-radius);
  overflow: clip;
  background: var(--ui-surface);
}
.login-identity, .identity-copy { background: var(--ui-identity-bg); color: var(--ui-identity-ink); padding-inline: var(--space-12); }
.login-identity { grid-area: identity; padding-block: var(--space-8) var(--space-6); }
.login-brand { display: flex; align-items: center; gap: var(--space-3); font-size: var(--ui-caption); }
.login-mark { display: grid; place-items: center; height: 32px; width: 32px; border: 1px solid currentColor; border-radius: var(--ui-radius); }
.login-mark svg { width: 20px; height: 20px; }
.identity-title { margin: var(--space-6) 0 0; color: var(--ui-identity-title); font-size: 2.75rem; line-height: 1.2; font-weight: 650; letter-spacing: 0; }
.identity-art { grid-area: art; min-width: 0; position: relative; background: var(--ui-identity-bg); overflow: hidden; }
.identity-photo { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; object-position: center; filter: brightness(var(--ui-identity-exposure)); }
.identity-copy { grid-area: intro; margin: 0; padding-block: var(--space-6) var(--space-8); line-height: 1.9; text-wrap: pretty; }
.login-card { grid-area: form; align-self: center; width: min(calc(100% - 2 * var(--space-8)), 24rem); margin: auto; padding-block: var(--space-12); }
.login-card h2 { margin: 0; font-size: 2rem; line-height: 1.25; font-weight: 650; }
.login-card header p { margin: var(--space-2) 0 var(--space-8); color: var(--ui-muted); }
.login-form { display: grid; gap: var(--space-4); }
.login-field { display: grid; gap: var(--space-2); }
.login-field label { font-weight: 600; }
input, button { color: inherit; font: inherit; }
.login-field input {
  width: 100%; height: 48px; padding: 0 var(--space-3);
  border: 1px solid var(--ui-control-line); border-radius: var(--ui-input-radius);
  background: var(--ui-surface);
  transition: border-color var(--motion-fast), box-shadow var(--motion-fast);
}
.login-field input::placeholder { color: var(--ui-muted); opacity: 1; }
.login-field input:focus { border-color: var(--ui-focus); box-shadow: 0 0 0 3px var(--ui-tint); }
.login-field input[aria-invalid=true] { border-color: var(--ui-danger); }
.password-wrap { position: relative; }
.password-wrap input { padding-inline-end: 48px; }
.password-toggle { display: grid; place-items: center; position: absolute; inset: 2px 2px 2px auto; width: 44px; border: 0; border-radius: var(--ui-input-radius); color: var(--ui-primary); background: var(--ui-surface); cursor: pointer; }
.password-toggle svg { width: 19px; height: 19px; }
.password-toggle:hover { background: var(--ui-tint); }
.remember-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-1) var(--space-2); }
.remember-row label { display: inline-flex; min-height: 36px; align-items: center; gap: var(--space-2); cursor: pointer; }
.remember-row input { margin: 0; width: 17px; height: 17px; accent-color: var(--ui-primary); }
.remember-row small, footer { color: var(--ui-muted); font-size: var(--ui-caption); }
.field-error, .login-feedback { color: var(--ui-danger); }
.login-feedback { display: flex; align-items: center; gap: var(--space-2); background: var(--ui-danger-bg); margin: 0; padding: var(--space-3); border-radius: var(--ui-radius); }
.login-submit { display: flex; align-items: center; justify-content: center; gap: var(--space-2); min-height: 48px; padding-inline: var(--space-4); border: 0; border-radius: var(--ui-radius); background: var(--ui-primary); color: var(--ui-on-primary); font-weight: 650; cursor: pointer; transition: background-color var(--motion-fast), transform var(--motion-fast); }
.login-submit:disabled { cursor: progress; }
.login-submit svg { transition: transform var(--motion-fast) var(--ease-standard); }
@media (hover: hover) {
  .login-submit:enabled:hover { background: var(--ui-primary-hover); }
  .login-submit:enabled:hover svg { transform: translateX(3px); }
}
.login-submit:enabled:active { transform: translateY(1px); }
:where(input, button):focus-visible { outline: 2px solid var(--ui-focus); outline-offset: 2px; }
footer { display: flex; align-items: center; gap: var(--space-2); margin-top: var(--space-6); padding-top: var(--space-4); border-top: 1px solid var(--ui-hairline); }
@keyframes login-enter { from { opacity: .2; transform: translateY(6px); } to { opacity: 1; transform: translateY(0); } }
@keyframes mark-nod { 35% { transform: rotate(-8deg) translateY(-2px); } 70% { transform: rotate(3deg); } }
@media (prefers-reduced-motion: no-preference) {
  .login-card header, .login-form { animation: login-enter var(--motion-base) var(--ease-standard) both; }
  .login-form { animation-delay: 45ms; }
  .login-mark svg { animation: mark-nod 440ms var(--ease-standard) 1; }
}
@media (max-width: 850px) {
  .login-page { padding: var(--space-4); }
  .login-identity, .identity-copy { padding-inline: var(--space-6); }
  .identity-title { font-size: 2.1rem; }
  .login-card { width: min(calc(100% - 2 * var(--space-5)), 24rem); }
}
@media (max-width: 700px) {
  .login-page { padding: 0; align-content: start; background: var(--ui-surface); }
  .login-layout { border: 0; border-radius: 0; grid-template: "identity" auto "form" auto "intro" auto / minmax(0, 1fr); }
  .identity-art { display: none; }
  .login-identity { padding: var(--space-4) max(var(--space-5), calc((100% - 25rem) / 2)); }
  .identity-title { font-size: 1.75rem; margin-top: var(--space-3); }
  .login-card, .identity-copy { width: min(calc(100% - 2 * var(--space-5)), 25rem); }
  .login-card { padding-block: var(--space-6); }
  .login-card h2 { font-size: 1.5rem; }
  .login-card header p { margin-bottom: var(--space-5); }
  .login-field input { font-size: 16px; }
  .remember-row label { min-height: 44px; }
  .identity-copy { padding: var(--space-4) 0 var(--space-6); margin: 0 auto; border-top: 1px solid var(--ui-hairline); background: var(--ui-surface); color: var(--ui-muted); }
}
@media (prefers-reduced-motion: reduce) {
  .login-page *, .login-page *::before, .login-page *::after { transition: none; animation: none; }
  .login-submit:enabled:hover svg, .login-submit:enabled:active { transform: none; }
}
/* ── 深蓝粒子光环风格层：对齐 test-platform-login.html 原型（仅样式与装饰视频） ── */
.login-page {
  position: relative; isolation: isolate; overflow: hidden;
  color: var(--orbit-text);
  background: radial-gradient(ellipse at 35% 55%, rgba(10, 23, 43, .4), transparent 56%), var(--orbit-void);
}
/* 静音循环视频底：与原型同源，遮罩压住产品界面文字与水印 */
.login-bg-video {
  position: absolute; inset: 0; width: 100%; height: 100%; z-index: -3;
  object-fit: cover; object-position: center; pointer-events: none; opacity: .42;
}
.login-page::before, .login-page::after { content: ''; position: absolute; pointer-events: none; }
.login-page::before {
  width: min(72vw, 820px); height: min(72vw, 820px); left: min(4vw, 70px); top: 0; bottom: 0; margin: auto;
  z-index: -1; border-radius: 50%;
  background:
    radial-gradient(circle, rgba(200, 230, 255, .9) 0 1px, transparent 1.6px) 0 0 / 19px 19px,
    radial-gradient(circle, rgba(130, 195, 255, .55) 0 .8px, transparent 1.3px) 7px 9px / 27px 27px,
    conic-gradient(from 0deg, transparent 0deg, rgba(120, 190, 255, .28) 40deg, rgba(180, 225, 255, .62) 68deg,
      transparent 98deg, transparent 178deg, rgba(90, 160, 235, .3) 222deg, transparent 266deg, transparent 360deg);
  -webkit-mask: radial-gradient(circle, transparent 36%, #000 46%, #000 64%, transparent 74%);
  mask: radial-gradient(circle, transparent 36%, #000 46%, #000 64%, transparent 74%);
  opacity: .78; animation: orbit-spin 48s linear infinite;
}
.login-page::after {
  inset: 0; z-index: -2;
  background:
    linear-gradient(90deg, rgba(4, 8, 16, .76) 0%, rgba(4, 8, 16, .5) 45%, rgba(4, 8, 16, .92) 100%),
    linear-gradient(180deg, rgba(4, 8, 16, .35) 0%, transparent 35%, rgba(4, 8, 16, .72) 100%),
    var(--orbit-halo),
    radial-gradient(circle at 76% 20%, rgba(106, 181, 238, .1), transparent 44%),
    repeating-linear-gradient(-14deg, transparent 0 22px, rgba(138, 182, 224, .06) 22px 23px);
  animation: orbit-breathe 9s ease-in-out infinite;
}
.login-layout {
  background: transparent; border: 0; border-radius: 0; box-shadow: none; overflow: visible;
  backdrop-filter: none; -webkit-backdrop-filter: none;
  column-gap: clamp(24px, 4vw, 60px);
}
.login-layout > * { position: relative; z-index: 1; }
.login-layout::before {
  content: ''; position: absolute; inset: 0; z-index: 0; pointer-events: none;
  background: repeating-linear-gradient(-14deg, transparent 0 92px, rgba(138, 182, 224, .03) 92px 93px);
  -webkit-mask-image: linear-gradient(90deg, transparent, #000 18%, #000 82%, transparent);
  mask-image: linear-gradient(90deg, transparent, #000 18%, #000 82%, transparent);
}
.login-layout::after {
  content: 'T E S T H U B  ·  S H I P  W I T H  C O N F I D E N C E';
  position: absolute; left: 0; right: 0; bottom: -34px; text-align: center;
  font-size: 9px; letter-spacing: .5em; color: rgba(168, 195, 222, .24); pointer-events: none;
}
.login-identity, .identity-copy { background: transparent; color: var(--orbit-muted); }
.login-identity::before {
  content: 'QUALITY ASSURANCE PLATFORM'; display: block; margin-bottom: 30px;
  font-size: 10px; letter-spacing: .32em; color: #a7bdd4;
}
.login-identity::after {
  content: 'Q U A L I T Y   E N G I N E E R I N G'; position: absolute; right: 0; top: 0;
  font-size: 9px; letter-spacing: .22em; color: rgba(168, 205, 250, .3); pointer-events: none;
}
.login-brand { color: var(--orbit-muted); }
.login-mark { border-color: var(--orbit-line-strong); color: var(--orbit-ice); box-shadow: 0 0 18px rgba(106, 181, 238, .16); }
.identity-title {
  background: linear-gradient(100deg, #eaf6ff, #8fc8ff 72%, #b6dcff);
  -webkit-background-clip: text; background-clip: text; color: transparent;
  font-weight: 500; letter-spacing: .04em;
}
.identity-art { background: transparent; }
.identity-photo { display: none; }
.identity-art::before {
  content: '用例、计划、缺陷与自动化报告，汇聚一处。\A 登录 TESTHUB，掌控完整的质量链路。';
  white-space: pre-line; position: absolute; left: var(--space-12); top: 42%;
  font-size: 13px; line-height: 1.9; letter-spacing: .06em; color: #9fb0c6;
  text-shadow: 0 2px 16px #040810, 0 0 32px #040810;
}
.identity-copy { display: none; }
.login-card {
  position: relative; width: min(100%, 26rem); padding: 38px 34px 30px;
  background: linear-gradient(135deg, rgba(20, 32, 51, .72), rgba(9, 17, 29, .86));
  border: 1px solid var(--orbit-line); border-radius: 24px;
  box-shadow: 0 25px 100px rgba(0, 0, 0, .5), inset 0 1px 0 rgba(183, 216, 255, .06);
  backdrop-filter: blur(22px) saturate(140%); -webkit-backdrop-filter: blur(22px) saturate(140%);
}
.login-card::before {
  content: ''; position: absolute; left: 25%; right: 25%; top: -1px; height: 1px;
  background: linear-gradient(90deg, transparent, rgba(185, 217, 251, .5), transparent);
}
.login-card::after {
  content: 'TESTHUB'; position: absolute; right: 30px; top: 22px;
  font-size: 9px; letter-spacing: .6em; color: rgba(178, 205, 234, .16); pointer-events: none;
}
.login-card h2 { color: var(--orbit-text); font-size: 27px; font-weight: 550; letter-spacing: .04em; }
.login-card header p { color: var(--orbit-muted); font-size: 12px; margin-bottom: 30px; }
.login-field label { font-size: 11px; font-weight: 500; color: #b4bfd0; }
.login-field input {
  background: rgba(4, 10, 20, .3); border-color: rgba(138, 168, 204, .15); color: var(--orbit-text);
}
.login-field input::placeholder { color: #53647b; }
.login-field input:focus {
  border-color: rgba(143, 198, 255, .5);
  box-shadow: 0 0 0 3px rgba(133, 183, 255, .035), 0 0 18px rgba(106, 181, 238, .16);
}
.login-field input[aria-invalid=true] { border-color: var(--orbit-risk); }
.password-toggle { background: rgba(6, 18, 36, .72); color: var(--orbit-ice); }
.password-toggle:hover { background: rgba(143, 200, 255, .14); }
.remember-row small, footer { color: var(--orbit-faint); }
.remember-row label { color: #8d9caf; font-size: 11px; }
.field-error { color: var(--orbit-risk); }
.login-feedback { color: var(--orbit-risk); background: var(--orbit-risk-bg); }
.login-submit {
  background: linear-gradient(105deg, #c2def9, #8fbbeb); color: #10233a;
  box-shadow: 0 5px 30px rgba(118, 181, 255, .12), inset 0 1px 0 rgba(255, 255, 255, .4);
}
.login-submit:enabled:hover { background: linear-gradient(105deg, #d3eaff, #9cc6f0); }
:where(input, button):focus-visible { outline-color: var(--orbit-ice); }
footer { border-top-color: var(--orbit-line); }
/* 对齐原型「只有账号密码」：辅助项仅视觉隐藏，DOM、控件 ID 与既有逻辑不动 */
.remember-row, footer { display: none; }
@keyframes orbit-spin { to { transform: rotate(360deg); } }
@keyframes orbit-breathe { 0%, 100% { opacity: .72; } 50% { opacity: 1; } }
@media (max-width: 850px) {
  .login-card { padding: 30px 26px 26px; }
  .identity-art::before { left: var(--space-6); }
}
@media (max-width: 700px) {
  .login-page { align-content: start; }
  .login-bg-video { opacity: .3; }
  .login-page::before { width: 92vw; height: 92vw; left: 4vw; top: 40px; bottom: auto; margin: 0; }
  .login-identity::after, .login-layout::after, .identity-art, .identity-copy { display: none; }
  .login-identity::before { margin-bottom: 18px; }
  .login-card { width: min(calc(100% - 2 * var(--space-5)), 25rem); padding: 28px 26px 25px; border-radius: 20px; }
  .login-card::after { display: none; }
  .login-card h2 { font-size: 24px; }
  .login-card header p { margin-bottom: 22px; }
}
@media (prefers-reduced-motion: reduce) {
  .login-page::before, .login-page::after { animation: none; }
  .login-bg-video { display: none; }
}
</style>
