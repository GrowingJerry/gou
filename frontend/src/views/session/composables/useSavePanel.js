// US-SESSION-01 PBI-05-FE：保存编排——三模式（绑定会话=覆盖保存 / 新建 / 回填已有用例）
// + F16 软提醒（非阻断：绿直存，非绿/未验证确认后仍可存）+ 敏感值暂存（sessionStorage 仅存本机，
// 成功即弃）+ 400 校验族行内透出（E3 语法错 / E4 前置校验族，文案原样取 response.data.message）。
// 脚本与生成兜底经 SESSION_CTX（scriptContent 唯一载体，ensureScript 收起态先生成）。
import { computed, inject, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { applyScript, saveAsCase } from '@/api/uiAuto'
import { countLoginPasswordLines } from '@/utils/stepSensitive'
import { SESSION_CTX } from './sessionContext'

export function useSavePanel({ props, emit }) {
  const ctx = inject(SESSION_CTX)

  const saveMode = ref('new')          // 'new' 新建 | 'apply' 回填到已有用例（绑定会话不渲染此选择）
  const saveCaseName = ref('')
  const nameTouched = ref(false)       // 未手改时跟随会话名
  const targetCaseId = ref(null)       // 回填目标（saveMode==='apply' 时必填）
  const preCases = ref([])             // 前置用例 id 有序列表（payload 恒携带，空数组=清空现值）
  // WP5 5.10：新建/绑定/回填三模式默认都取会话 pre_cases（面板侧初始化）；用户显式改动后
  // 不再被会话刷新、切换模式或目标用例覆盖，保存按当前选择提交
  const preCasesTouched = ref(false)
  const onPreCasesChange = () => { preCasesTouched.value = true }
  const submitting = ref(false)
  const saveError = ref('')            // 400 行内透出（持久呈现，改完再交）

  // ---- 敏感值（US-SECRET-01 语义平移自旧脚本弹窗）----
  const secretPassword = ref('')
  const secretKey = computed(() => `case_secret_${ctx.sessionId.value}`)
  // 输入时暂存在当前标签页，保存成功后清除
  secretPassword.value = sessionStorage.getItem(secretKey.value) || ''
  watch(secretPassword, (v) => {
    if (v) sessionStorage.setItem(secretKey.value, v)
    else sessionStorage.removeItem(secretKey.value)
  })
  // 脚本中待填密码行计数（检测到才渲染填写区）
  const sensitiveLineCount = computed(() => countLoginPasswordLines(ctx.scriptContent.value))

  const boundCase = computed(() => ctx.session.value?.bound_case || null)
  const boundCaseName = computed(() =>
    ctx.session.value?.bound_case_name || String(boundCase.value || ''))

  // 会话名晚到时回填默认用例名（用户已手改则不覆盖）
  watch(() => ctx.session.value?.name, (n) => {
    if (!nameTouched.value) saveCaseName.value = n || ''
  }, { immediate: true })
  const onNameInput = () => { nameTouched.value = true }

  const buildSecrets = () =>
    sensitiveLineCount.value && secretPassword.value ? { 登录密码: secretPassword.value } : {}

  const doSave = async () => {
    submitting.value = true
    saveError.value = ''
    try {
      const script = ctx.scriptContent.value
      if (boundCase.value) {
        await applyScript(ctx.sessionId.value, {
          case_id: boundCase.value,
          script,
          pre_cases: preCases.value,
          secrets: buildSecrets(),
        })
        ElMessage.success(`已覆盖保存用例「${boundCaseName.value}」脚本`)
      } else if (saveMode.value === 'apply') {
        await applyScript(ctx.sessionId.value, {
          case_id: targetCaseId.value,
          script,
          pre_cases: preCases.value,
          secrets: buildSecrets(),
        })
        ElMessage.success('已回填到目标用例')
      } else {
        await saveAsCase(ctx.sessionId.value, {
          name: saveCaseName.value.trim(),
          script,
          pre_cases: preCases.value,
          secrets: buildSecrets(),
        })
        ElMessage.success('已保存为用例')
      }
      // 成功即弃：真实密码不留本机
      sessionStorage.removeItem(secretKey.value)
      secretPassword.value = ''
      emit('saved')
    } catch (e) {
      // E3/E4：400 校验族（语法错/撞名/前置校验族）行内透出；其余拦截器已统一提示
      const msg = e?.response?.data?.message
      if (e?.response?.status === 400 && msg) saveError.value = msg
    } finally {
      submitting.value = false
    }
  }

  // 保存入口：先兜底生成（收起态未生成过也能存），再按模式确认（F16 软提醒非阻断）
  const submit = async () => {
    if (submitting.value) return
    saveError.value = ''
    await ctx.ensureScript()
    if (!ctx.scriptContent.value.trim()) {
      saveError.value = ctx.scriptError.value || '脚本为空，无法保存'
      return
    }
    try {
      if (boundCase.value) {
        // 覆盖模式：仅既有覆盖确认（US-ENTRY-02 BR-3），不叠软提醒
        await ElMessageBox.confirm(
          `保存将覆盖用例「${boundCaseName.value}」脚本（旧脚本文件将被删除，不可恢复）`,
          '覆盖确认',
          { type: 'warning', confirmButtonText: '覆盖保存', cancelButtonText: '取消' },
        )
      } else if (props.verifyStatus !== 'success') {
        // F16 软提醒：未验证 / 进行中 / 非绿（含失败数）先确认，确认即存
        const failedCount = (props.failedSteps || []).length
        const msg = !props.verifyStarted
          ? '本会话尚未试跑验证，仍要保存吗？'
          : ['queued', 'running'].includes(props.verifyStatus)
            ? '试跑仍在进行中，尚未出结论，现在保存将以当前脚本为准，仍要保存吗？'
            : failedCount > 0
              ? `上次试跑有 ${failedCount} 步失败，仍要保存吗？`
              : '上次试跑未通过，仍要保存吗？'
        await ElMessageBox.confirm(msg, '保存确认',
          { type: 'warning', confirmButtonText: '仍要保存', cancelButtonText: '取消' })
      }
    } catch {
      return  // 取消：不发请求
    }
    await doSave()
  }

  const canSubmit = computed(() => {
    if (submitting.value) return false
    if (ctx.session.value?.status === 'recording') return false
    if (!ctx.stepList.value.length) return false
    if (boundCase.value) return true
    if (saveMode.value === 'apply') return !!targetCaseId.value
    return !!saveCaseName.value.trim()
  })

  return {
    saveMode, saveCaseName, onNameInput, targetCaseId, preCases,
    preCasesTouched, onPreCasesChange,
    submitting, saveError, secretPassword, sensitiveLineCount,
    boundCase, boundCaseName, canSubmit, submit,
  }
}
