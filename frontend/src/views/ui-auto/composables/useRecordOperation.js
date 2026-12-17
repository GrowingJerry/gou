// 录制创建编排 operation（#128 D1 批二，设计 record-create-operation-2026-10-28 §五/§六）
// 语义：operation_id 每次提交生成、重试复用同值；用户任何编辑后视为新 operation（换新 id）；
// 指纹 409 = 服务端拒绝（同 id 异参数），前端自动换新 id 重交（用户无感）；
// 离页补偿（D-2 混合）：executor=local 已回包 → 补偿停止（404/409=已收口；5xx/网络
// 重试 3 次退避后交服务端截止扫描，不无限重试）；未回包不盲发（无 id 可发，交扫描）；
// executor=agent 不发停止（可恢复，重进可见）。in-flight 创建请求 keep-alive 不 abort；
// 迟到 201 只更新内存，禁路由跳转（由 pageLeft 驱动，调用方跳转前必须检查）。
import { ref } from 'vue'
import { stopRecordSession } from '@/api/uiAuto'

export const genOperationId = () => {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID()
  // 退化实现（uuid v4 形状；仅极端老浏览器）
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0
    return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16)
  })
}

export const COMPENSATE_MAX_ATTEMPTS = 3

export function useRecordOperation() {
  const operationId = ref(genOperationId())
  const pageLeft = ref(false)       // 离页已发生：迟到响应禁导航
  const settled = ref(false)        // 创建请求已回包（成功或终败）
  const createdSession = ref(null)  // { id, executor }；executor 决定补偿分支
  const compensated = ref(false)    // 补偿已触发（重复卸载单次补偿）
  const handedOff = ref(false)      // 已正常进入新会话页，离页不再按放弃补偿

  const resetOperation = () => {
    operationId.value = genOperationId()
  }

  const markLeft = () => {
    pageLeft.value = true
  }

  const markCreated = (sessionId, executor) => {
    createdSession.value = { id: sessionId, executor }
    settled.value = true
  }

  const markHandedOff = () => {
    handedOff.value = true
  }

  // 提交包装：携带当前 operation_id；仅「指纹冲突」409（reason='fingerprint'）
  // 换新 id 重交一次（用户无感）——Agent 忙/离线等其他 409 语义不同，原样抛出
  const submitWithOperation = async (submitFn) => {
    settled.value = false
    try {
      return await submitFn(operationId.value)
    } catch (error) {
      const isFingerprintConflict = error?.response?.status === 409
        && error?.response?.data?.data?.reason === 'fingerprint'
      if (isFingerprintConflict && !pageLeft.value) {
        resetOperation()
        return await submitFn(operationId.value)
      }
      throw error
    } finally {
      settled.value = true
    }
  }

  // 补偿停止：幂等防抖；404/409 视为已收口；其余重试 3 次退避后交截止扫描
  const maybeCompensate = async () => {
    if (handedOff.value || compensated.value || !settled.value) return
    const target = createdSession.value
    if (!target || target.executor === 'agent') return  // agent 路径不补偿（D-2）
    compensated.value = true
    for (let attempt = 0; attempt < COMPENSATE_MAX_ATTEMPTS; attempt++) {
      try {
        await stopRecordSession(target.id)
        return
      } catch (error) {
        const status = error?.response?.status
        if (status === 404 || status === 409) return  // 会话已删/非进行中=已收口
        await new Promise((resolve) => setTimeout(resolve, 300 * 2 ** attempt))
      }
    }
    // 3 次未成功：交服务端截止扫描（RECORD_OPERATION_TIMEOUT 内收口），不无限重试
  }

  // 路由离开/页面卸载钩：置离页标记 + 触发补偿（fire-and-forget，不阻塞导航）
  const handleLeave = () => {
    markLeft()
    maybeCompensate()
  }

  return {
    operationId, pageLeft, settled, createdSession, compensated, handedOff,
    resetOperation, markLeft, markCreated, markHandedOff, submitWithOperation, maybeCompensate,
    handleLeave,
  }
}
