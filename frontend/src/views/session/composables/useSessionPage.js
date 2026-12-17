// US-SESSION-01 PBI-03-FE：会话页数据流 composable——自 RecordSessionView 原 <script setup> 零语义平移。
// SessionWorkbench（壳）在 setup 调用一次并 provide 给 StepFlow 与后续 panels/ 面板；
// 本文件不含模板，也不硬编码路由路径（#119 衔接缝：跳转目标经 options.nav 注入，默认值与现行菜单壳一致）。
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import Sortable from 'sortablejs'
import dayjs from 'dayjs'

import { actionText, STEP_ACTION_OPTIONS } from '@/components/ui-auto/actionText'
import { createWsClient, WS_CLOSE_FORBIDDEN, WS_FAIL_THRESHOLD } from '@/utils/wsClient'
import { MATCHABLE_ACTIONS, EXTRACTABLE_ACTIONS, resolveMatchBadge } from '@/views/ui-auto/matchBadge'
import { isSensitiveInputStep } from '@/utils/stepSensitive'
import {
  abandonRerecord, cancelRepick, confirmRepick, createDebugSession, createRecordStep, debugCancelPick,
  debugEnterPick, debugPause, debugPickAt, debugPickShot, debugRestart, debugResumeFrom, debugRerunStep,
  debugRun, debugStep, debugStop, deleteRecordStep, downloadArtifact, extractAuth, generateScript,
  getAITask, getAITaskBySession, getActiveDebug, getArtifactUrl, getAuthExtractionStatus, getCase,
  getCases, getDebugStatus, getElements, getRecordSession,
  getRecordSteps, getRepickStatus, getSessionFileArtifacts, matchRecordElements, prepRetryRecordSession, probeLocator, reorderRecordSteps, repickStep, rerecordRecordSession, refreshAuthProfile, saveStepAsElement, stopRecordSession,
  submitAITask, updateRecordStep,
} from '@/api/uiAuto'
import { listAgents } from '@/api/agent'
import { genOperationId } from '@/views/ui-auto/composables/useRecordOperation'

export function useSessionPage(options = {}) {
  // #119 衔接缝：路由跳转目标经注入（默认值与现行菜单壳路径一致），工作台组件不硬编码路由
  const nav = {
    toCases: (pid) => `/ui-auto/projects/${pid}/cases`,
    toAuthProfiles: (pid) => `/ui-auto/projects/${pid}/auth-profiles`,
    ...(options.nav || {}),
  }
  const route = useRoute()
  const router = useRouter()
  const projectId = computed(() => parseInt(route.params.projectId))

  const sessionId = computed(() => parseInt(route.params.sessionId))

  // 录制模式（2.5.1）：manual=人工录制（默认），ai=AI 录制（停止后自动提交 AI 生成任务）
  const mode = computed(() => route.query.mode || 'manual')
  const isAIMode = computed(() => mode.value === 'ai')

  const session = ref(null)
  const stepList = ref([])
  const loadingSession = ref(false)
  const loadingSteps = ref(false)
  const stopping = ref(false)

  // WP5：会话详情请求序号 + 动作代际。轮询与操作并发时只应用最新一次响应；
  // 重试/取消/停止会推进代际，使动作前发出的详情响应整体失效，旧 attempt 不回填。
  let sessionReqSeq = 0
  let sessionEpoch = 0
  const sessionSyncFailed = ref(false)
  const invalidateSessionResponses = () => { sessionEpoch += 1 }

  // #65：步骤表懒渲染兜底（>120 步启用）——初始只渲染前 80 行，表尾「加载更多」每次 +40；
  // 渲染前缀切片故已渲染行序号与 stepList 下标一致，SortableJS 拖拽在已渲染行上工作不变。
  // 定位类操作（handleGotoStep，含 #77/VIEW-01 去处理与源码对照联动）先把「渲染全部」置 true
  // 再定位——目标行可能未渲染。renderAll 一旦置 true 本会话页保持全渲染（定位后不再回切）。
  const LAZY_THRESHOLD = 120
  const LAZY_INITIAL = 80
  const LAZY_PAGE = 40
  const renderAll = ref(false)
  const lazyShown = ref(LAZY_INITIAL)
  // 录制中不启用（#65 P2）：监控姿态看尾部，翻转裁剪会让最新步骤「消失」；
  // 全渲染成本由 #72 签名跳过兜底（200 步上限+增量追加，安全）
  const lazyEnabled = computed(() =>
    stepList.value.length > LAZY_THRESHOLD && !renderAll.value && session.value?.status !== 'recording')
  const displayedSteps = computed(() =>
    lazyEnabled.value ? stepList.value.slice(0, lazyShown.value) : stepList.value)
  const lazyHasMore = computed(() =>
    viewMode.value === 'table' && lazyEnabled.value && displayedSteps.value.length < stepList.value.length)
  const loadMoreSteps = () => { lazyShown.value += LAZY_PAGE }
  const forceRenderAll = () => { renderAll.value = true }

  // 轮询定时器（录制中每 2 秒刷新）
  let pollTimer = null
  const POLL_INTERVAL = 2000

  // ============ 显示映射 ============
  const PREP_STATUSES = ['preparing', 'prep_failed']
  const statusType = (s) => ({
    recording: 'danger', stopped: 'info', generated: 'success',
    preparing: 'warning', prep_failed: 'danger',
  })[s] || 'info'
  const statusText = (s) => ({
    recording: '录制中', stopped: '已停止', generated: '已生成脚本',
    preparing: '前置预备中', prep_failed: '前置预备失败',
  })[s] || s || '-'

  // ============ 前置预备（US-RECORD-05：录制前先跑前置用例） ============
  const formatPrepDuration = (ms) => {
    const value = Number(ms)
    if (!Number.isFinite(value) || value <= 0) return ''
    if (value < 60000) return `约 ${Math.max(1, Math.round(value / 1000))}s`
    return `约 ${Math.round(value / 6000) / 10} 分`
  }
  // WP5 5.9：attempt 阶段/清理/错误分类只做展示映射；未知值不原样回显内部字段
  const PREP_PHASE_LABELS = {
    dispatched: '已下发前置计划，等待 Agent 接收',
    running: '正在执行前置',
    succeeded_pending_arm: '前置完成，等待衔接录制',
    arming: '正在衔接录制器',
    cleanup_pending: '正在清理前置现场',
    finished: '前置现场已收尾',
  }
  const PREP_CLEANUP_LABELS = {
    cleanup_pending: '前置现场清理中，完成前不可重试',
    cleaned: '前置现场已清理',
    lost: '前置现场已丢失（不保证浏览器已关闭）',
  }
  const PREP_EXECUTION_LABELS = { agent: '本机 Agent', local: '服务器本地' }
  const PREP_ERROR_CATEGORY_LABELS = {
    navigation: '导航失败',
    locator: '定位失败',
    assertion: '断言失败',
    timeout: '执行超时',
    browser_lost: '浏览器现场丢失',
    protocol: '协议错误',
    permission: '权限拒绝',
    sensitive_data: '敏感数据拦截',
    cancelled: '已取消',
  }
  const prepText = (value) => (typeof value === 'string' ? value.trim() : '')
  // 5.6 白名单派生字段：prep_attempt 为规范名；其余别名只做兼容读取，缺省一律按旧口径降级
  const prepAttemptRaw = computed(() => {
    const candidate = session.value?.prep_attempt || session.value?.prep_attempt_info
      || session.value?.attempt
    return candidate && typeof candidate === 'object' && !Array.isArray(candidate) ? candidate : {}
  })
  const prepAttemptId = computed(() => prepText(prepAttemptRaw.value.attempt_id)
    || prepText(session.value?.prep_attempt_id))
  const prepAttemptShortId = computed(() => {
    const id = prepAttemptId.value
    return id.length > 12 ? `${id.slice(0, 8)}…` : id
  })
  const prepExecution = computed(() => {
    const execution = prepText(prepAttemptRaw.value.execution)
      || prepText(prepAttemptRaw.value.execution_location)
    if (execution === 'agent' || execution === 'local') return execution
    return session.value?.agent ? 'agent' : 'local'
  })
  const prepExecutionLabel = computed(() => {
    const base = PREP_EXECUTION_LABELS[prepExecution.value]
    const agentName = prepText(prepAttemptRaw.value.agent_name) || prepText(session.value?.agent_name)
    return prepExecution.value === 'agent' && agentName ? `${base}：${agentName}` : base
  })
  const prepPhase = computed(() =>
    prepText(prepAttemptRaw.value.internal_phase) || prepText(prepAttemptRaw.value.phase))
  const prepPhaseLabel = computed(() => PREP_PHASE_LABELS[prepPhase.value] || '')
  const prepCleanupState = computed(() => {
    const state = prepText(prepAttemptRaw.value.cleanup_state)
      || prepText(prepAttemptRaw.value.cleanup)
    return ['cleaned', 'lost'].includes(state) ? state : ''
  })
  // 与后端 attempt_released 同口径：finished + cleaned/lost 才算释放（可建新 attempt）
  const prepReleased = computed(() => prepPhase.value === 'finished' && !!prepCleanupState.value)
  // 清理中：预备失败但 attempt 尚未释放（或显式 cleanup 阶段）；清理/丢失完成后才允许重试，
  // 避免前端放开按钮却必然收到 409。preparing 态不据此展示清理文案。
  const prepCleanupPending = computed(() => {
    const raw = prepAttemptRaw.value
    if (!prepAttemptId.value) {
      return raw.cleanup_pending === true || prepPhase.value === 'cleanup_pending'
    }
    if (prepReleased.value) return false
    return prepPhase.value === 'cleanup_pending'
      || raw.cleanup_pending === true
      || session.value?.status === 'prep_failed'
  })
  const prepReconnectable = computed(() => prepAttemptRaw.value.reconnectable === true
    || prepAttemptRaw.value.recoverable === true
    || prepAttemptRaw.value.can_recover === true)
  const prepDeadlineText = computed(() => {
    const deadline = prepText(prepAttemptRaw.value.deadline_at)
    if (!deadline) return ''
    const parsed = dayjs(deadline)
    return parsed.isValid() ? parsed.format('HH:mm:ss') : ''
  })
  const prepRecoveryText = computed(() => {
    if (prepCleanupPending.value) return PREP_CLEANUP_LABELS.cleanup_pending
    if (prepReconnectable.value) {
      return `截止前可恢复：断线重连不会重跑已完成前置${prepDeadlineText.value ? `（截止 ${prepDeadlineText.value}）` : ''}`
    }
    const state = prepCleanupState.value
    return state ? PREP_CLEANUP_LABELS[state] : ''
  })
  const prepRecoveryType = computed(() => {
    if (prepCleanupPending.value || prepReconnectable.value) return 'warning'
    if (prepCleanupState.value === 'cleaned') return 'success'
    if (prepCleanupState.value === 'lost') return 'danger'
    return 'info'
  })
  const prepLocked = computed(() => PREP_STATUSES.includes(session.value?.status))
  // 旧 attempt 的进度不得回填到当前尝试（仅当后端同时给出两个 attempt_id 时才判定）
  const prepProgress = computed(() => {
    const progress = session.value?.prep_progress || null
    if (!progress) return null
    const current = prepAttemptId.value
    const progressAttempt = prepText(progress.attempt_id)
    return current && progressAttempt && progressAttempt !== current ? null : progress
  })
  const prepCaseItems = computed(() => session.value?.pre_case_items || [])
  const prepCompletedIds = computed(() => prepProgress.value?.completed || [])
  const prepTotal = computed(() => prepProgress.value?.total ?? prepCaseItems.value.length)
  // 序号按已完成数推进（后端 current_index 即已完成数语义，起始 0）：completed 为空即第 1 个
  const prepCurrentSeq = computed(() => {
    const total = Number(prepTotal.value) || 0
    const done = prepCompletedIds.value.length
    if (!total) return done
    return Math.min(done + 1, total)
  })
  const prepPercent = computed(() => {
    const total = Number(prepTotal.value) || 0
    if (!total) return 0
    return Math.min(100, Math.round((prepCompletedIds.value.length / total) * 100))
  })
  const prepEstimatedText = computed(() => formatPrepDuration(prepProgress.value?.estimated_ms))
  // 页面 URL：优先前置进度回传，其次会话级 page_url（后端未提供时留空不占位）
  const prepPageUrl = computed(() => prepProgress.value?.page_url || session.value?.page_url || '')
  const prepError = computed(() => prepProgress.value?.error || null)
  // 错误文案/分类/代码均为后端脱敏后的白名单字段；前端只回显已知分类与合法短码
  const prepErrorMessage = computed(() => prepText(prepError.value?.message)
    || prepText(prepError.value?.error) || '')
  const prepErrorCategory = computed(() => {
    const category = prepText(prepError.value?.category)
    return Object.prototype.hasOwnProperty.call(PREP_ERROR_CATEGORY_LABELS, category) ? category : ''
  })
  const prepErrorCategoryLabel = computed(() =>
    (prepErrorCategory.value ? PREP_ERROR_CATEGORY_LABELS[prepErrorCategory.value] : ''))
  const prepErrorCode = computed(() => {
    const code = prepText(prepError.value?.code)
    return /^[A-Za-z0-9_.-]{1,64}$/.test(code) ? code : ''
  })
  const prepRetrying = ref(false)
  const handlePrepRetry = async () => {
    if (prepRetrying.value) return
    if (prepCleanupPending.value) {
      ElMessage.warning(PREP_CLEANUP_LABELS.cleanup_pending)
      return
    }
    prepRetrying.value = true
    stopPolling()
    invalidateSessionResponses()
    try {
      await prepRetryRecordSession(sessionId.value)
      ElMessage.success('已重新发起前置预备')
      await fetchSession()
    } catch (e) {
      // 409 漂移：后端已落 prep_state.drift，刷新会话让卡片展示差异与「使用最新」出口
      await fetchSession().catch(() => {})
    } finally {
      prepRetrying.value = false
      resumePrepPolling()
    }
  }

  // H5 漂移确认：展示来源/步骤差异，用户显式「使用最新」后按当前来源重建快照重发
  const prepDrift = computed(() => prepProgress.value?.drift || null)
  const handlePrepAcceptDrift = async () => {
    if (prepRetrying.value) return
    if (prepCleanupPending.value) {
      ElMessage.warning(PREP_CLEANUP_LABELS.cleanup_pending)
      return
    }
    prepRetrying.value = true
    stopPolling()
    invalidateSessionResponses()
    try {
      await prepRetryRecordSession(sessionId.value, { accept_drift: true })
      ElMessage.success('已按最新前置步骤重新发起预备')
      await fetchSession()
    } catch (e) {
      // 来源已删除等拒绝：刷新会话以展示最新漂移信息
      await fetchSession().catch(() => {})
    } finally {
      prepRetrying.value = false
      resumePrepPolling()
    }
  }

  // H6 修改前置后重发：候选与保存面板同口径（后端 is_pre_recordable 过滤）
  const prepChainDialogVisible = ref(false)
  const prepChainOptions = ref([])
  const prepChainLoading = ref(false)
  const prepChainSubmitting = ref(false)
  const prepChainSelected = ref([])
  // 非录制形态的已选项：仅在仍被选中时展示（可移除）；移除后从候选消失，防重新加入
  const prepChainInvalidIds = ref([])
  const prepChainVisibleOptions = computed(() => prepChainOptions.value.filter(
    (c) => !prepChainInvalidIds.value.includes(c.id) || prepChainSelected.value.includes(c.id)))
  const prepChainPlanText = computed(() => prepChainOptions.value
    .filter((c) => prepChainSelected.value.includes(c.id))
    .map((c) => c.name)
    .join(' → '))
  const searchPrepCases = async (keyword) => {
    if (!projectId.value) return []
    prepChainLoading.value = true
    try {
      const res = await getCases(projectId.value, {
        keyword: keyword || undefined, page: 1, page_size: 500,
      })
      const rows = (res.data?.results || []).filter((c) => c.is_pre_recordable)
      const merged = new Map(prepChainOptions.value.map((c) => [c.id, c]))
      rows.forEach((c) => merged.set(c.id, c))
      prepChainOptions.value = [...merged.values()]
      return rows
    } catch (e) {
      // 静默：搜索失败保留旧候选，不阻塞对话框
      return []
    } finally {
      prepChainLoading.value = false
    }
  }
  const openPrepChainDialog = async () => {
    prepChainSelected.value = [...(session.value?.pre_cases || [])]
    prepChainInvalidIds.value = []
    prepChainOptions.value = prepCaseItems.value.map((item) => ({ id: item.id, name: item.name }))
    prepChainDialogVisible.value = true
    const rows = await searchPrepCases('')
    const rowIds = new Set((rows || []).map((c) => c.id))
    // 已选但不在搜索结果里的项（如来源已失效）回查详情：仍选中时保留可移除，
    // 移除后由可见列表过滤掉，避免把非录制形态用例重新加入链
    for (const id of prepChainSelected.value.filter((cid) => !rowIds.has(cid))) {
      try {
        const detail = (await getCase(id)).data || {}
        const idx = prepChainOptions.value.findIndex((o) => o.id === id)
        if (idx >= 0) {
          prepChainOptions.value[idx] = {
            ...prepChainOptions.value[idx],
            name: detail.name || prepChainOptions.value[idx].name,
          }
        }
        if (!detail.is_pre_recordable) {
          prepChainInvalidIds.value = [...prepChainInvalidIds.value, id]
        }
      } catch (e) {
        // 详情失败保持原样，提交时后端仍会拦截
      }
    }
  }
  const submitPrepChain = async () => {
    if (prepChainSubmitting.value) return
    if (prepCleanupPending.value) {
      ElMessage.warning(PREP_CLEANUP_LABELS.cleanup_pending)
      return
    }
    if (!prepChainSelected.value.length) {
      ElMessage.warning('请至少选择一个前置用例')
      return
    }
    prepChainSubmitting.value = true
    stopPolling()
    invalidateSessionResponses()
    try {
      await prepRetryRecordSession(sessionId.value, { pre_cases: prepChainSelected.value })
      ElMessage.success('已按新前置重新发起预备')
      prepChainDialogVisible.value = false
      await fetchSession()
    } catch (e) {
      // 拦截器统一提示（校验族 400 / 并发 409）
    } finally {
      prepChainSubmitting.value = false
      resumePrepPolling()
    }
  }

  // US-RECORD-05：前置链路变量一键转占位符——仅同值匹配，敏感输入步不参与
  const isSensitiveStep = isSensitiveInputStep
  const applyChainPlaceholder = async (stepIds, key) => {
    const ids = Array.isArray(stepIds) ? stepIds : [stepIds]
    for (const id of ids) {
      const row = stepList.value.find((s) => s.id === id)
      if (!row || isSensitiveStep(row)) continue
      await updateRecordStep(id, { input_value: `{{chain.${key}}}` })
    }
    await fetchSteps()
    scheduleScriptRegen()
  }

  // US-ENV-02：会话分辨率透出（后端序列化 viewport 为 {'width','height'} 或 null；null=录制端默认 1280×720）
  const viewportText = computed(() => {
    const vp = session.value?.viewport
    return vp?.width && vp?.height ? `${vp.width}×${vp.height}` : '1280×720'
  })

  // #63：工具栏提示条默认收起为一行摘要，点「展开」看完整 alert
  const tipExpanded = ref(false)
  const tipSummary = computed(() => {
    const status = session.value?.status
    if (status === 'recording') return '录制中：请在服务端浏览器窗口中操作，步骤实时回传（每 2 秒自动刷新）'
    if (status === 'preparing') return '前置预备中：正在按序执行前置用例，完成后自动进入录制（每 2 秒刷新进度）'
    if (status === 'prep_failed') return '前置预备失败：修复后重新发起预备；失败的前置不会自动跳过'
    return '录制已停止：可编辑步骤、匹配元素、生成脚本并回填到用例'
  })

  // PR-3：文件产物抽屉（upload=上传记录；download=下载产物，点击走 410 过期提示）
  const artifactDrawerVisible = ref(false)
  const loadingArtifacts = ref(false)
  const sessionArtifacts = ref([])

  const formatArtifactSize = (bytes) => {
    if (bytes === null || bytes === undefined || bytes === '') return '-'
    const size = Number(bytes)
    if (!Number.isFinite(size) || size < 0) return '-'
    if (size < 1024) return `${size} B`
    const units = ['KB', 'MB', 'GB', 'TB']
    let value = size / 1024
    let index = 0
    while (value >= 1024 && index < units.length - 1) {
      value /= 1024
      index += 1
    }
    return `${value >= 10 ? Math.round(value) : value.toFixed(1)} ${units[index]}`
  }
  const formatArtifactTime = (time) => (time ? dayjs(time).format('YYYY-MM-DD HH:mm:ss') : '-')

  const fetchArtifacts = async () => {
    loadingArtifacts.value = true
    try {
      const res = await getSessionFileArtifacts(sessionId.value)
      sessionArtifacts.value = res.data?.results || []
    } catch (error) {
      if (!error?.__handled) ElMessage.error('获取文件产物失败')
    } finally {
      loadingArtifacts.value = false
    }
  }

  const openArtifactDrawer = () => {
    artifactDrawerVisible.value = true
    fetchArtifacts()
  }

  const saveArtifactBlob = (blob, filename) => {
    if (typeof URL.createObjectURL !== 'function') return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename || 'artifact'
    link.click()
    URL.revokeObjectURL(url)
  }

  const handleArtifactDownload = async (row) => {
    try {
      const blob = await downloadArtifact(projectId.value, row.ref)
      saveArtifactBlob(blob, row.name)
    } catch (error) {
      if (error?.response?.status === 410) {
        ElMessage.error('产物已过期清理')
      } else if (!error?.__handled) {
        ElMessage.error(error?.message || '产物下载失败')
      }
    }
  }

  // US-ENTRY-01 AC-4：会话 → 用例管理页溯源（查看刚保存的用例）
  const goBoundCase = () => {
    router.push(nav.toCases(projectId.value))
  }
  const actionType = (a) => ({
    open: 'primary', click: 'success', input: 'warning',
    assert_text: 'info', assert_visible: 'info', assert_count: 'info', wait: 'info', sleep: 'info',
    switch_tab: 'warning',  // US-RECORD-01：tab 切换醒目标识
    contextmenu: 'warning', scroll: 'info', drag: 'warning',  // US-RECORD-02：富交互动作
    upload: 'warning', download: 'primary',  // US-RECORD-03：文件上传/下载
    dialog: 'danger', key_press: 'info', dblclick: 'warning',  // US-RECORD-04：事件面补全
  })[a] || 'info'
  // actionText 已由上方从 @/components/ui-auto/actionText 导入（US-VIEW-01：与 StepCardFlow 同源，文案行为不变）

  // ============ 表格/卡片双视图（US-VIEW-01：卡片=只读理解视图，本浏览器记忆不落库） ============
  const VIEW_MODE_KEY = 'ui-auto.stepViewMode'
  // localStorage 不可用时（如部分测试环境）静默退化为默认表格，不影响功能
  const stepViewStorage = typeof localStorage !== 'undefined' ? localStorage : null
  const viewMode = ref(stepViewStorage?.getItem(VIEW_MODE_KEY) === 'card' ? 'card' : 'table')
  watch(viewMode, (v) => stepViewStorage?.setItem(VIEW_MODE_KEY, v))

  // debug 游标行 id（卡片视图游标标识，语义同 isDebugCursorRow）
  const debugCursorId = computed(() => {
    if (!debugActive.value || !debugSnap.value) return null
    if (['ended', 'recycled'].includes(debugSnap.value.status)) return null
    return stepList.value[debugSnap.value.cursor]?.id ?? null
  })

  // 卡片黄标建议数（与表格列同数据源 suggestionsMap）
  const suggestionCountOf = (row) => suggestionsMap.value[row.id]?.length

  // 卡片「去处理」：切回表格 → 目标行高亮渐隐 + 滚动定位（定位方式对齐 VERIFY-03 游标滚动）
  const gotoHighlightId = ref(null)
  let gotoRequest = 0
  let gotoHighlightTimer
  const handleGotoStep = (step) => {
    const request = ++gotoRequest
    clearTimeout(gotoHighlightTimer)
    try {
      viewMode.value = 'table'
      // #65 守卫：目标行可能在懒渲染窗口外——先全渲染再定位（#77/VIEW-01 去处理链路同走此处）
      forceRenderAll()
      gotoHighlightId.value = step.id
    const locate = (attempt = 0) => {
      if (request !== gotoRequest) return
      const idx = stepList.value.findIndex((s) => s.id === step.id)
      // 只取主表体行（.el-table__body-wrapper 下）——固定列副本行不参与定位
      const row = idx >= 0
        ? document.querySelectorAll('.list-card .el-table__body-wrapper .el-table__row')[idx]
        : null
      if (!row) {
        if (attempt < 3) {
          // 表格刚挂载/列表未就绪时重试（验收实测个别环境首 nextTick 行未上屏）
          setTimeout(() => locate(attempt + 1), 150)
        } else {
          ElMessage.info(`已切回表格视图，目标为第 ${step.seq} 步`)
        }
        return
      }
      // 滚动目标探测（验收实测钉案）：.layout-main 并非总是滚动容器（用户 Edge 环境
      // scrollable=false 被钳 0）——向上找第一个真实可滚祖先（overflow-y auto/scroll 且
      // 内容溢出），找不到则 window 双参数瞬时直滚（最老签名零兼容问题）
      const findScroller = (el) => {
        let p = el.parentElement
        while (p) {
          const oy = getComputedStyle(p).overflowY
          if ((oy === 'auto' || oy === 'scroll') && p.scrollHeight > p.clientHeight + 4) return p
          p = p.parentElement
        }
        return null
      }
      const scroller = findScroller(row)
      const doScroll = () => {
        if (request !== gotoRequest) return
        if (scroller) {
          const top = row.getBoundingClientRect().top - scroller.getBoundingClientRect().top
            + scroller.scrollTop - scroller.clientHeight / 2
          scroller.scrollTop = Math.max(0, top)
        } else {
          const top = row.getBoundingClientRect().top + window.scrollY - window.innerHeight / 2
          window.scrollTo(0, Math.max(0, top))  // 双参数瞬时形态（无 options 兼容性依赖）
        }
      }
      doScroll()
      setTimeout(doScroll, 150)  // 挂载期 scrollTop 重置竞态，末次写入胜出
      setTimeout(doScroll, 350)
    }
    nextTick(() => {
      if (request !== gotoRequest) return
      locate()
      gotoHighlightTimer = setTimeout(() => { gotoHighlightId.value = null }, 3200)
    })
    } catch (e) {
      console.error('[去处理 v3] 异常', e)
    }
  }

  // ============ 数据获取 ============
  // 只应用最新一次请求：旧序号/旧动作代际的响应到达后直接丢弃（旧 attempt/取消竞态不回填）
  const fetchSession = async () => {
    const seq = ++sessionReqSeq
    const epoch = sessionEpoch
    loadingSession.value = true
    try {
      const res = await getRecordSession(sessionId.value)
      if (seq !== sessionReqSeq || epoch !== sessionEpoch) return
      session.value = res.data
      sessionSyncFailed.value = false
    } catch (e) {
      // 拦截器统一提示；预备期间断线保持轮询，卡片提示仍在重试
      if (seq === sessionReqSeq && epoch === sessionEpoch) sessionSyncFailed.value = true
    } finally {
      if (seq === sessionReqSeq) loadingSession.value = false
    }
  }

  // #72：录制中轮询路径的「应用新步骤数据」经 300ms trailing 防抖合并 + 签名跳过——
  // 步数与末步 id 不变（录制只追加）则不替换 stepList，整表零重渲染（chips 步骤数绑定
  // stepList.length 同走该口径）；手动刷新/编辑后等非轮询路径保持立即应用
  const stepsSignature = (list) => `${list.length}:${list.length ? list[list.length - 1]?.id : ''}`
  let pendingPollSteps = null
  let pollApplyTimer = null

  const applyStepsNow = (list) => {
    stepList.value = list
    initSortable()  // tbody 可能被重建（空↔非空切换），守卫保证幂等不重复绑定
  }

  // trailing 边统一比对签名：窗口内多次轮询结果合并为最后一次
  const flushPollSteps = () => {
    pollApplyTimer = null
    const list = pendingPollSteps
    pendingPollSteps = null
    if (!list || stepsSignature(list) === stepsSignature(stepList.value)) return
    applyStepsNow(list)
  }

  const cancelPollApply = () => {
    if (pollApplyTimer) {
      clearTimeout(pollApplyTimer)
      pollApplyTimer = null
    }
    pendingPollSteps = null
  }

  const schedulePollApply = (list) => {
    pendingPollSteps = list
    if (pollApplyTimer) clearTimeout(pollApplyTimer)
    pollApplyTimer = setTimeout(flushPollSteps, 300)
  }

  const fetchSteps = async (fromPolling = false) => {
    loadingSteps.value = true
    try {
      const res = await getRecordSteps(sessionId.value)
      const list = res.data.results || []
      if (fromPolling === true) schedulePollApply(list)   // 轮询：防抖合并 + 签名跳过
      else applyStepsNow(list)                            // 手动/编辑后：立即应用
    } catch (e) {
      // 轮询失败不打扰用户
    } finally {
      loadingSteps.value = false
    }
  }

  // ============ 轮询 ============
  // 预备期只轮询会话详情（不拉步骤、不建录制 WS）；prep_failed 仅在 attempt 未清理完成时继续轮询，
  // 以便把 cleanup_pending→cleaned/lost 的变化及时透出并解锁重试。
  const shouldPollPrep = computed(() => session.value?.status === 'preparing'
    || (session.value?.status === 'prep_failed' && prepCleanupPending.value))
  const resumePrepPolling = () => {
    if (shouldPollPrep.value) startPolling()
    else stopPolling()
  }
  // 停止/重试失败后的同步恢复：录制态回到轮询+WS，预备态按 attempt 清理态决定是否继续轮询
  const resumeSessionSync = () => {
    if (session.value?.status === 'recording') {
      startPolling()
      connectRecordWs()
    } else {
      resumePrepPolling()
    }
  }
  const startPolling = () => {
    stopPolling()
    pollTimer = setInterval(async () => {
      const status = session.value?.status
      if (status === 'recording') {
        await fetchSteps(true)
        fetchSession()
        await pollMatchIncremental()  // 角标增量轮询（US-RECORDUX-01，纯只读）
      } else if (status === 'preparing' || (status === 'prep_failed' && prepCleanupPending.value)) {
        // US-RECORD-05/WP5：只轮询会话详情；进入 recording 后下一拍自动切正常录制态
        await fetchSession()
      } else {
        stopPolling()
      }
    }, POLL_INTERVAL)
  }

  const stopPolling = () => {
    if (pollTimer) {
      clearInterval(pollTimer)
      pollTimer = null
    }
    // 未落的防抖应用一并取消——否则拖拽中途（onStart 已停轮询）仍可能被 trailing
    // 应用替换 stepList，重演 BUG-025 的 splice 错位；停录路径随后有立即 fetchSteps 兜底
    cancelPollApply()
  }

  // ============ WS 推送（US-AGENT-03 PBI-05：录制步骤流 + 调试高亮） ============
  // 录制步骤流：WS 优先，连接成功即停既有 2s 轮询；连续失败 3 次降级回轮询；
  // 重连成功回切并以服务端快照对齐（按 seq 去重，不丢不重）。
  let recordWs = null
  const recordWsFailCount = ref(0)
  let wsMatchTimer = null
  // 拖拽重排期间挂起 WS 追加（BUG-025：中途替换 stepList 会让 onEnd 的 splice 错位）
  let wsPaused = false
  let pausedWsSteps = []

  // 契约 payload {session_id, seq, action, locator, value, screenshot_ref} 与序列化 RecordStep 两种形态归一
  const normalizeWsStep = (raw) => {
    if (!raw || typeof raw !== 'object') return null
    const seq = Number(raw.seq)
    if (!Number.isInteger(seq) || seq <= 0) return null
    const locator = raw.locator
    const locatorIsObject = locator && typeof locator === 'object'
    const hasMethod = raw.method !== undefined
    const method = raw.method ?? (locatorIsObject ? locator.method : '') ?? ''
    const value = hasMethod
      ? (raw.value ?? '')
      : (locatorIsObject ? (locator.value ?? '') : (typeof locator === 'string' ? locator : ''))
    // 序列化 RecordStep：value=定位值、input_value=输入值；契约 payload：locator=定位、value=输入值
    const inputValue = raw.input_value ?? (hasMethod ? '' : (raw.value ?? ''))
    return {
      id: raw.id ?? raw.step_id ?? -seq,
      seq,
      action: raw.action || '',
      label: raw.label || '',
      method: method || '',
      value: value || '',
      input_value: inputValue || '',
      element: raw.element ?? null,
      element_name: raw.element_name || '',
      locator_desc: raw.locator_desc || '',  // US-ELEM-04：编辑器定位区人话描述透出
      elem_index: raw.elem_index ?? 0,
      locators: raw.locators || [],
      extra: raw.extra || {},
    }
  }

  const hasStep = (list, step) => list.some((s) => s.seq === step.seq || (step.id != null && s.id === step.id))

  const scheduleWsMatchRefresh = () => {
    if (wsMatchTimer) clearTimeout(wsMatchTimer)
    wsMatchTimer = setTimeout(() => {
      wsMatchTimer = null
      if (session.value?.status === 'recording') pollMatchIncremental()
    }, 300)
  }

  const appendWsStep = (step) => {
    if (!step) return
    if (wsPaused) {
      if (!hasStep(pausedWsSteps, step)) pausedWsSteps.push(step)
      return
    }
    if (hasStep(stepList.value, step)) return   // 防重：轮询/对齐快照与 WS 事件交叉到达
    const next = [...stepList.value, step].sort((a, b) => a.seq - b.seq)  // 乱序按 seq 重排
    applyStepsNow(next)
    scheduleWsMatchRefresh()
  }

  const flushPausedWsSteps = () => {
    const pending = pausedWsSteps
    pausedWsSteps = []
    pending.forEach(appendWsStep)
  }

  // 重连/建连后对齐：以服务端快照为基，保留 WS 已追加但快照未含的步骤（按 seq 去重）
  const reconcileSteps = async () => {
    try {
      const res = await getRecordSteps(sessionId.value)
      const bySeq = new Map((res.data.results || []).map((s) => [s.seq, s]))
      stepList.value.forEach((s) => { if (!bySeq.has(s.seq)) bySeq.set(s.seq, s) })
      const merged = [...bySeq.values()].sort((a, b) => a.seq - b.seq)
      if (stepsSignature(merged) !== stepsSignature(stepList.value)) applyStepsNow(merged)
    } catch {
      // 对齐失败保留现有列表：后续 WS 事件/降级轮询继续补
    }
  }

  const handleRecordWsMessage = async (message) => {
    if (!message || typeof message !== 'object') return
    if (message.type === 'session_step') {
      appendWsStep(normalizeWsStep(message.payload?.step || message.payload))
      return
    }
    // 会话结束/异常：都按服务端状态刷新会话与步骤（browser_crashed 为 Agent 崩溃的同类收口事件）
    if (['session_closed', 'browser_crashed', 'session_error'].includes(message.type)) {
      stopRecordWs()
      stopPolling()
      if (message.type === 'session_error') {
        ElMessage.error(message.payload?.message || '录制会话异常，实时推送已中止')
      }
      await fetchSession()
      await fetchSteps()
    }
  }

  const connectRecordWs = () => {
    // 仅 Agent 会话有服务端 session_step 广播；平台本地录制仍走 2s 轮询。
    if (recordWs || session.value?.status !== 'recording' || !session.value?.agent) return
    recordWs = createWsClient({
      path: `/ws/record/${sessionId.value}/`,
      onOpen: () => {
        recordWsFailCount.value = 0
        stopPolling()      // WS 正常：停降级轮询，避免与推送重复行
        reconcileSteps()   // 断线期间/建连前可能漏步骤：对齐快照（按 seq 去重不重复）
        scheduleWsMatchRefresh()
      },
      onMessage: handleRecordWsMessage,
      onClose: ({ code, failCount }) => {
        recordWsFailCount.value = failCount
        // 鉴权拒绝（4403）：订阅不可用，停降级轮询，避免 HTTP 403 空转
        if (code === WS_CLOSE_FORBIDDEN) {
          stopPolling()
          return
        }
        if (failCount >= WS_FAIL_THRESHOLD) startPolling()  // 连续失败 3 次：降级既有轮询
      },
    })
    recordWs.connect()
  }

  const stopRecordWs = () => {
    if (recordWs) {
      recordWs.close()
      recordWs = null
    }
    recordWsFailCount.value = 0
    wsPaused = false
    pausedWsSteps = []
    if (wsMatchTimer) {
      clearTimeout(wsMatchTimer)
      wsMatchTimer = null
    }
  }

  // 调试高亮：step_highlight 只带步骤序号/状态，截图仍走既有 HTTP 接口
  let debugWs = null
  const wsHighlight = ref(null)   // { seq, status }

  const scrollToSeqRow = (seq) => {
    const index = stepList.value.findIndex((s) => s.seq === seq)
    if (index >= 0) scrollToCursorRow(index)
  }

  const connectDebugWs = () => {
    if (debugWs) return
    debugWs = createWsClient({
      path: `/ws/debug/${sessionId.value}/`,
      onMessage: (message) => {
        if (message?.type !== 'step_highlight') return
        const seq = Number(message.payload?.step_seq)
        if (!Number.isInteger(seq) || seq <= 0) return
        wsHighlight.value = { seq, status: message.payload?.status || '' }
        nextTick(() => scrollToSeqRow(seq))
      },
    })
    debugWs.connect()
  }

  const stopDebugWs = () => {
    if (debugWs) {
      debugWs.close()
      debugWs = null
    }
    wsHighlight.value = null
  }

  // 会话状态变化驱动订阅：只有 recording 才建立录制流/拉步骤；停止、预备、失败一律断开
  // （WS session_closed 回写状态同口径；preparing→recording 由这里补拉主用例步骤）
  watch(() => [session.value?.status, session.value?.agent], ([status], previous) => {
    if (status === 'recording' && session.value?.agent) {
      connectRecordWs()
    } else {
      stopRecordWs()
    }
    // 只在“预备/停止 → 录制”切换时补拉步骤；首次挂载由 onMounted 负责，避免重复请求
    const previousStatus = previous?.[0]
    if (status === 'recording' && previousStatus && previousStatus !== 'recording'
        && !stepList.value.length) {
      fetchSteps()
    }
    if (status === 'preparing' || (status === 'prep_failed' && prepCleanupPending.value)) {
      if (!pollTimer) startPolling()
    }
  })

  // ============ 停止录制 / 停止预备 ============
  const handleStopRecord = async () => {
    const statusBefore = session.value?.status
    const isPrep = statusBefore === 'preparing'
    try {
      await ElMessageBox.confirm(
        isPrep
          ? '确定停止前置预备吗？停止后将不再执行剩余前置用例，也不会进入录制。'
          : isAIMode.value
            ? '确定停止录制吗？停止后系统将自动调用 AI 生成脚本。'
            : '确定停止录制吗？停止后将无法继续捕获操作。',
        '提示',
        { confirmButtonText: isPrep ? '确定停止预备' : '确定停止', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
    stopping.value = true
    stopPolling()
    stopRecordWs()
    // 动作前发出的详情响应（可能是旧 attempt/preparing）一律失效，取消竞态不回填
    invalidateSessionResponses()
    try {
      await stopRecordSession(sessionId.value)
      ElMessage.success(isPrep ? '已停止前置预备' : '录制已停止')
      await fetchSession()
      if (!isPrep) await fetchSteps()
      // 前置中止不拉步骤、不自动匹配；只有真实录制停止且未落入 prep_failed 才触发生成
      if (isAIMode.value && !isPrep && session.value?.status !== 'prep_failed') {
        await handleAIGenerate()
      }
    } catch (e) {
      // 拦截器统一提示
    } finally {
      stopping.value = false
      resumeSessionSync()
    }
  }

  // ============ AI 生成（2.5.1 提交 + 轮询；2.5.2 成功开 diff 预览） ============
  const aiGenerating = ref(false)
  const aiTaskId = ref(null)
  const aiTaskStatus = ref('')

  // diff 对话框（2.5.2）
  const diffDialogVisible = ref(false)
  const aiGeneratedScript = ref('')
  const aiAttempts = ref(1)
  const aiError = ref('')
  const lastSuccessTask = ref(null)  // 最新成功任务数据（供「查看 AI 生成结果」重新打开）

  let aiPollTimer = null

  const handleAIGenerate = async () => {
    // WP5 5.8：前置未完成（preparing/prep_failed）不自动匹配、不生成；AI 失败不继续走生成
    if (PREP_STATUSES.includes(session.value?.status)) {
      ElMessage.warning('前置预备未完成，暂不能生成脚本')
      return
    }
    if (stepList.value.length === 0) {
      ElMessage.warning('无录制步骤，无法生成')
      return
    }
    aiGenerating.value = true
    try {
      const steps = stepList.value.map((s) => ({
        seq: s.seq,
        action: s.action,
        method: s.method || '',
        value: s.value || '',
        input_value: s.input_value || '',
        element_id: s.element || null,
        // 容器识别配套（US-SELECTOR-01）：text 步骤的容器内序号与容器范围随 payload 走，AI 链路不分叉
        elem_index: s.elem_index || 0,
        ...(s.extra && s.extra.container ? { container: s.extra.container } : {}),
      }))
      const res = await submitAITask(projectId.value, {
        // session_id 落 payload：by-session 回查的关联键（BUG-032 修复配套）
        input_payload: { session_id: sessionId.value, steps },
      })
      aiTaskId.value = res.data.task_id
      aiTaskStatus.value = res.data.status
      ElMessage.success(`AI 任务已提交（#${aiTaskId.value}），正在生成...`)
      pollAITask()
    } catch (e) {
      aiGenerating.value = false
      if (!e?.__handled) ElMessage.error(e.message || 'AI 任务提交失败')
    }
  }

  const stopAIPolling = () => {
    if (aiPollTimer) {
      clearInterval(aiPollTimer)
      aiPollTimer = null
    }
  }

  const pollAITask = () => {
    stopAIPolling()
    aiPollTimer = setInterval(async () => {
      try {
        const res = await getAITask(aiTaskId.value)
        aiTaskStatus.value = res.data.status
        if (['success', 'failed', 'timeout'].includes(aiTaskStatus.value)) {
          stopAIPolling()
          aiGenerating.value = false
          if (aiTaskStatus.value === 'success') {
            // 2.5.2：填充数据 + 自动打开 diff 预览对话框
            aiGeneratedScript.value = res.data.output_script || ''
            aiAttempts.value = res.data.attempts || 1  // 注：任务 API 暂不返回 attempts，恒为 1
            lastSuccessTask.value = res.data
            diffDialogVisible.value = true
          } else {
            aiError.value = res.data.error || aiTaskStatus.value
            ElMessage.error(`AI 生成失败: ${aiError.value}`)
          }
        }
      } catch {
        // 轮询失败静默（下趟重试）
      }
    }, 2000)
  }

  // 回填成功（2.5.2）：提示 + 刷新会话状态（转 generated）
  const handleScriptApplied = async (data) => {
    ElMessage.success(`脚本已回填到「${data.case_name}」`)
    await fetchSession()
  }

  // ============ 编辑步骤 ============
  const editDialogVisible = ref(false)
  const editSubmitting = ref(false)
  const editFormRef = ref(null)
  // extra 快照用于读改写合并（PATCH 整体替换语义）；fault* 三字段为 US-FAULT-01 容错表单；
  // element/elementName/syncScope 为 #51 已关联元素库步骤的二选一（step=仅改本步解绑 / library=同步改库）；
  // locatorDesc/locators 为 US-ELEM-04 定位区三态与高级展开透出（locatorDesc=步骤行 locator_desc 快照）；
  // methodOriginal/valueOriginal 为定位原值快照（US-ELEM-04 审查修复：定位未变时不带 sync_element，防误解绑）；
  // frameChain 为高级展开只读透出（extra.frame_chain）
  const editForm = reactive({
    id: null, action: '', method: '', value: '', input_value: '', seq: null,
    label: '', labelOriginal: '',
    extra: {}, faultTimeout: '', faultRetry: '', faultContinue: false,
    operator: '', attribute: '',
    element: null, elementName: '', syncScope: 'step',
    locatorDesc: '', locators: [],
    methodOriginal: '', valueOriginal: '', frameChain: [],
  })
  // US-ELEM-04：编辑中的步骤行快照（重新点选/换绑发起用）+ 高级展开折叠态（默认收起）
  const editRow = ref(null)
  const editAdvanced = ref([])

  // US-FAULT-01：容错范围与后端同口径（timeout 1~300 秒 / retry 0~5 整数）；
  // 不用 el-input-number :min/:max（静默钳制坑），非法值给中文提示并阻断提交
  const validateFaultTimeout = (rule, value, cb) => {
    const s = String(value ?? '').trim()
    if (!s) return cb()
    const n = Number(s)
    if (!Number.isFinite(n) || n < 1 || n > 300) return cb(new Error('超时需在 1~300 秒之间'))
    cb()
  }
  const validateFaultRetry = (rule, value, cb) => {
    const s = String(value ?? '').trim()
    if (!s) return cb()
    const n = Number(s)
    if (!Number.isInteger(n) || n < 0 || n > 5) return cb(new Error('重试次数需在 0~5 之间'))
    cb()
  }

  const editRules = {
    value: [{ required: true, message: '定位值必填', trigger: 'blur' }],
    faultTimeout: [{ validator: validateFaultTimeout, trigger: 'blur' }],
    faultRetry: [{ validator: validateFaultRetry, trigger: 'blur' }],
  }

  // open/switch_tab 步不允许「失败继续」（与后端校验同口径）
  const faultContinueAllowed = computed(() => !['open', 'switch_tab'].includes(editForm.action))

  const openEditDialog = (row) => {
    const fault = (row.extra && row.extra.fault) || {}
    Object.assign(editForm, {
      id: row.id, action: row.action, method: row.method,
      value: row.value, input_value: row.input_value, seq: row.seq,
      label: row.label || '',
      labelOriginal: row.label || '',
      extra: row.extra || {},
      faultTimeout: fault.timeout ?? '',
      faultRetry: fault.retry ?? '',
      faultContinue: fault.continue_on_fail === true && !['open', 'switch_tab'].includes(row.action),
      operator: (row.extra && row.extra.operator) || '',
      attribute: (row.extra && row.extra.attribute) || '',
      element: row.element || null,
      elementName: row.element_name || '',
      syncScope: 'step',
      locatorDesc: row.locator_desc || '',
      locators: row.locators || [],
      methodOriginal: row.method || '',
      valueOriginal: row.value || '',
      frameChain: (row.extra && row.extra.frame_chain) || [],
    })
    editRow.value = row
    editAdvanced.value = []
    bindCandidates.value = []
    editDialogVisible.value = true
  }

  // US-FAULT-01：范围兜底校验（与 editRules 自定义规则同口径；form validate 在部分
  // 环境下可能静默通过，此处保证非法值必阻断提交，沿用断言对话框的 ElMessage 提示惯例）
  const faultValidationError = () => {
    const t = String(editForm.faultTimeout ?? '').trim()
    if (t) {
      const n = Number(t)
      if (!Number.isFinite(n) || n < 1 || n > 300) return '超时需在 1~300 秒之间'
    }
    const r = String(editForm.faultRetry ?? '').trim()
    if (r) {
      const n = Number(r)
      if (!Number.isInteger(n) || n < 0 || n > 5) return '重试次数需在 0~5 之间'
    }
    return ''
  }

  const handleEditSubmit = async () => {
    try {
      await editFormRef.value.validate()
    } catch {
      return
    }
    if (editForm.action !== 'dialog') {
      const faultError = faultValidationError()
      if (faultError) {
        ElMessage.warning(faultError)
        return
      }
    }
    editSubmitting.value = true
    try {
      // extra 读改写合并（PATCH 整体替换语义）：保留 param_name/sensitive 等既有键，
      // 三参数全空/默认 → 删除 fault 键；否则只写有值的键（continue_on_fail 仅在 True 时写）
      const extra = { ...(editForm.extra || {}) }
      delete extra.fault
      if (editForm.action !== 'dialog') {
        const fault = {}
        const timeoutText = String(editForm.faultTimeout ?? '').trim()
        if (timeoutText) fault.timeout = Number(timeoutText)
        const retryText = String(editForm.faultRetry ?? '').trim()
        if (retryText && Number(retryText) !== 0) fault.retry = Number(retryText)
        if (editForm.faultContinue && faultContinueAllowed.value) fault.continue_on_fail = true
        if (Object.keys(fault).length) extra.fault = fault
      }
      // #112：断言操作符/属性名随 extra 读改写（整体替换语义，空值删除）
      if (String(editForm.action || '').startsWith('assert')) {
        if (String(editForm.operator || '').trim()) extra.operator = String(editForm.operator).trim()
        else delete extra.operator
        if (editForm.action === 'assert_attribute' && String(editForm.attribute || '').trim()) {
          extra.attribute = String(editForm.attribute).trim()
        } else {
          delete extra.attribute
        }
      }
      // #51/US-ELEM-04 审查修复：定位与打开对话框时的原值比对，未实际改动时不带
      // sync_element（后端幂等双保险：值未变也保持绑定）——仅改输入值等非定位字段不再误解绑
      const locatorChanged = editForm.method !== editForm.methodOriginal
        || editForm.value !== editForm.valueOriginal
      await updateRecordStep(editForm.id, {
        // US-ELEM-04：动作下拉可编辑（value 英文存储红线，选项受 ACTION_CHOICES 约束）；
        // 系统动作（dialog 等不在可编辑选项内）不提交 action——后端 choices 不收，提交必 400
        ...(STEP_ACTION_OPTIONS.some((opt) => opt.value === editForm.action)
          ? { action: editForm.action } : {}),
        method: editForm.method,
        value: editForm.value,
        input_value: editForm.input_value,
        // #114：仅在标签变更时带字段（未变更不带，保持既有 PATCH 载荷零回归）
        ...(String(editForm.label || '').trim() !== String(editForm.labelOriginal || '').trim()
          ? { label: String(editForm.label || '').trim() } : {}),
        extra,
        // #51：已关联元素库且定位真改动时必须显式二选一（后端缺省 400）；定位未变不带
        ...(editForm.element && locatorChanged ? { sync_element: editForm.syncScope } : {}),
      })
      ElMessage.success(
        !editForm.element || !locatorChanged ? '步骤已更新'
          : (editForm.syncScope === 'library' ? '步骤已更新，元素库定位已同步' : '步骤已更新，已解除与元素库的关联'))
      editDialogVisible.value = false
      await fetchSteps()
      await rematchFromSeq(editForm.seq)  // BR-10：该步角标重算（水位覆盖不到 PATCH 变更）
      scheduleScriptRegen()  // US-VIEW-02：源码区展开时防抖重生成
    } catch (e) {
      // 拦截器统一提示
    } finally {
      editSubmitting.value = false
    }
  }

  // 容错 chip 摘要（US-FAULT-01）：只拼接已配置的键，如「10s·重试2·继续」
  const faultChipText = (fault) => {
    const parts = []
    if (fault.timeout != null) parts.push(`${fault.timeout}s`)
    if (fault.retry) parts.push(`重试${fault.retry}`)
    if (fault.continue_on_fail) parts.push('继续')
    return parts.join('·')
  }

  // ============ US-ELEM-04：元素绑定 / 换绑（编辑器内嵌，N2 单步反查 + A6 搜索） ============
  // 绑定尝试后的歧义/建议列表（exact 多命中或相似建议；disabled 置灰不可选，E3）
  const bindMatching = ref(false)
  const bindCandidates = ref([])
  const bindCandidatesHint = ref('')

  // 「绑定到元素库」：A5 单步模式（step_id 互斥批量）；唯一命中自动绑，否则展开列表人工挑
  const handleBindElement = async () => {
    bindMatching.value = true
    try {
      const res = await matchRecordElements(sessionId.value, true, null, editForm.id)
      const data = res.data || {}
      if (data.bound) {
        const el = (data.exact || [])[0] || {}
        editForm.element = el.id ?? editForm.element
        editForm.elementName = el.name || editForm.elementName
        editForm.locatorDesc = el.name || editForm.locatorDesc
        bindCandidates.value = []
        ElMessage.success('已绑定元素')
        await fetchSteps()
        scheduleScriptRegen()  // US-VIEW-02：绑定影响生成脚本，源码区展开时防抖重生成
        return
      }
      // 统一候选形态：exact=_element_brief（id/name）；suggestions=element_id/element_name+similarity
      const exacts = (data.exact || []).map((el) => ({ ...el, similarity: null }))
      const sugs = (data.suggestions || []).map((s) => ({
        id: s.element_id, name: s.element_name, method: s.method, value: s.value,
        disabled: s.disabled, similarity: s.similarity,
      }))
      bindCandidates.value = [...exacts, ...sugs]
      bindCandidatesHint.value = exacts.length > 1
        ? '存在多个同定位元素，请点击选择'
        : (bindCandidates.value.length ? '无精确命中，点击相似元素可绑定' : '')
      if (!bindCandidates.value.length) {
        ElMessage.info('元素库无匹配元素，可「重新点选」或返回列表「入库」')
      }
    } catch (e) {
      // 拦截器统一提示（step_id 非法 400 等）
    } finally {
      bindMatching.value = false
    }
  }

  // 歧义/建议列表人工选定：走既有 A2 PATCH element（disabled 项不可选）
  const handlePickCandidate = async (cand) => {
    if (cand.disabled) return
    try {
      await updateRecordStep(editForm.id, { element: cand.id })
      editForm.element = cand.id
      editForm.elementName = cand.name
      editForm.locatorDesc = cand.name
      bindCandidates.value = []
      ElMessage.success(`已绑定元素「${cand.name}」`)
      await fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02：绑定影响生成脚本，源码区展开时防抖重生成
    } catch (e) {
      // 拦截器统一提示（element 不属于该项目 400 等）
    }
  }

  // V4 换绑选择器：A6 按名搜索（keyword 服务端 icontains；disabled 置灰不可选）
  const rebindDialogVisible = ref(false)
  const rebindKeyword = ref('')
  const rebindList = ref([])
  const rebindLoading = ref(false)
  let rebindSearchTimer = null

  const fetchRebindList = async () => {
    rebindLoading.value = true
    try {
      const res = await getElements(projectId.value, {
        keyword: rebindKeyword.value.trim() || undefined,
        page: 1,
        page_size: 50,
      })
      rebindList.value = res.data?.results || []
    } catch (e) {
      // 拦截器统一提示
    } finally {
      rebindLoading.value = false
    }
  }

  const openRebindDialog = () => {
    rebindKeyword.value = ''
    rebindDialogVisible.value = true
    fetchRebindList()
  }

  // 搜索输入防抖（300ms，沿用站内轮询防抖节奏）
  const handleRebindSearch = () => {
    if (rebindSearchTimer) clearTimeout(rebindSearchTimer)
    rebindSearchTimer = setTimeout(fetchRebindList, 300)
  }

  const handleRebindPick = async (el) => {
    if (el.disabled) return
    try {
      await updateRecordStep(editForm.id, { element: el.id })
      editForm.element = el.id
      editForm.elementName = el.name
      editForm.locatorDesc = el.name
      rebindDialogVisible.value = false
      ElMessage.success(`已换绑元素「${el.name}」`)
      await fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02：换绑影响生成脚本，源码区展开时防抖重生成
    } catch (e) {
      // 拦截器统一提示
    }
  }

  // 高级展开候选链透出：JSON 压缩单行（只读，调试不断路）
  const formatLocators = (locators) => JSON.stringify(locators)

  // ============ 参数/变量标记（US-REUSE-02：数据驱动参数化 + 运行时变量提取） ============
  const markDialogVisible = ref(false)
  const markSubmitting = ref(false)
  const markMode = ref('param')   // 'param'=input 步参数标记 | 'var'=定位步变量提取
  const markRow = ref(null)
  const markName = ref('')
  // 占位语法说明（字面值经数据渲染，避开模板 mustache 解析）
  const markHint = computed(() => markMode.value === 'param'
    ? `该步输入值将渲染为 {{param.${markName.value.trim() || '参数名'}}} 占位，执行时按用例数据表逐组替换`
    : `执行时将该元素文本提取为运行时变量，后续步骤可用 {{var.${markName.value.trim() || '变量名'}}} 引用`)

  const openParamMarkDialog = (row) => {
    markRow.value = row
    markMode.value = 'param'
    markName.value = ''
    markDialogVisible.value = true
  }

  const openExtractVarDialog = (row) => {
    markRow.value = row
    markMode.value = 'var'
    markName.value = ''
    markDialogVisible.value = true
  }

  const handleMarkSubmit = async () => {
    const name = markName.value.trim()
    if (!name) {
      ElMessage.warning(markMode.value === 'param' ? '参数名必填' : '变量名必填')
      return
    }
    markSubmitting.value = true
    try {
      // extra 读改写合并：保留 sensitive/tab_id/container 等既有键
      const key = markMode.value === 'param' ? 'param_name' : 'extract_var'
      await updateRecordStep(markRow.value.id, { extra: { ...(markRow.value.extra || {}), [key]: name } })
      ElMessage.success('标记已保存')
      markDialogVisible.value = false
      await fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02
    } catch (e) {
      // 拦截器统一提示
    } finally {
      markSubmitting.value = false
    }
  }

  // 取消标记：移除 extra 中对应键（其余键保留）
  const handleUnmark = async (row, key) => {
    const extra = { ...(row.extra || {}) }
    delete extra[key]
    try {
      await updateRecordStep(row.id, { extra })
      ElMessage.success('标记已取消')
      await fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02
    } catch (e) {
      // 拦截器统一提示
    }
  }
  const handleUnmarkParam = (row) => handleUnmark(row, 'param_name')
  const handleUnmarkExtract = (row) => handleUnmark(row, 'extract_var')

  // ============ 添加断言（US-ASSERT-02：停录后追加/插入断言步骤） ============
  const assertDialogVisible = ref(false)
  const assertSubmitting = ref(false)
  const assertElementOptions = ref([])   // 项目元素列表（「关联元素库」下拉）
  const assertElementLoading = ref(false)
  const assertForm = reactive({
    action: 'assert_text', method: '', value: '', elem_index: 0,
    input_value: '', expect_count: 1, element: null,
    attribute: '', operator: 'contains',
    position: 'append', after_seq: 1,
  })

  // #112：URL/标题断言是页面级断言，不需要元素定位
  const isPageAssert = computed(() => ['assert_url', 'assert_title'].includes(assertForm.action))
  // #112：按断言类型给出可用操作符（缺省 contains/eq 零回归）
  const assertOperatorOptions = computed(() => ({
    assert_text: [['contains', '包含'], ['eq', '等于'], ['not_contains', '不包含'], ['regex', '正则']],
    assert_count: [['eq', '等于'], ['ge', '≥'], ['le', '≤']],
    assert_attribute: [['eq', '等于'], ['contains', '包含']],
    assert_url: [['contains', '包含'], ['eq', '等于'], ['regex', '正则']],
    assert_title: [['contains', '包含'], ['eq', '等于'], ['regex', '正则']],
  })[assertForm.action] || [])

  const openAssertDialog = async (row = null) => {
    Object.assign(assertForm, {
      action: 'assert_text', method: '', value: '', elem_index: 0,
      input_value: '', expect_count: 1, element: null,
      attribute: '', operator: 'contains',
      position: row ? 'after' : 'append', after_seq: row?.seq || stepList.value.length || 1,
    })
    assertDialogVisible.value = true
    assertElementLoading.value = true
    try {
      const res = await getElements(projectId.value, { page: 1, page_size: 200 })
      assertElementOptions.value = res.data.results || []
    } catch (e) {
      // 拦截器统一提示；元素列表加载失败不阻塞纯内联断言
    } finally {
      assertElementLoading.value = false
    }
  }

  // US-ELEM-01：断言步骤沿用会话最近一步的页面标题（录制器采集 extra.page_title），
  // 自动建库才能命名「页面标题-元素角色」；无标题时后端按「未命名元素-序号」降级
  const assertPageTitle = computed(() => {
    for (let i = stepList.value.length - 1; i >= 0; i -= 1) {
      const title = stepList.value[i]?.extra?.page_title
      if (title) return title
    }
    return ''
  })

  // 选中元素后回填其定位（仍可手改；清空 = 纯内联定位，保留已填定位）
  watch(() => assertForm.element, (id) => {
    const el = assertElementOptions.value.find((x) => x.id === id)
    if (el) {
      assertForm.method = el.method || ''
      assertForm.value = el.value || ''
    }
  })

  const handleAssertSubmit = async () => {
    if (!isPageAssert.value && (!assertForm.method || !assertForm.value.trim())) {
      ElMessage.warning('定位方式与定位值必填')
      return
    }
    if (['assert_text', 'assert_attribute', 'assert_url', 'assert_title'].includes(assertForm.action)
        && !assertForm.input_value.trim()) {
      ElMessage.warning(assertForm.action === 'assert_attribute' ? '期望属性值必填' : '期望值必填')
      return
    }
    if (assertForm.action === 'assert_attribute' && !assertForm.attribute.trim()) {
      ElMessage.warning('属性名必填（如 disabled/checked/value）')
      return
    }
    if (assertForm.action === 'assert_count') {
      const n = Number(assertForm.expect_count)
      if (!Number.isInteger(n) || n < 0) {
        ElMessage.warning('期望数量须为非负整数')
        return
      }
    }
    let afterSeq = null
    if (assertForm.position === 'after') {
      const n = Number(assertForm.after_seq)
      if (!Number.isInteger(n) || n < 1 || n > stepList.value.length) {
        ElMessage.warning('插入位置须在当前步骤序号范围内')
        return
      }
      afterSeq = n
    }
    assertSubmitting.value = true
    try {
      const extra = {}
      if (assertForm.attribute.trim()) extra.attribute = assertForm.attribute.trim()
      const defaultOperator = assertForm.action === 'assert_count'
        || assertForm.action === 'assert_attribute' ? 'eq' : 'contains'
      if (assertForm.operator && assertForm.operator !== defaultOperator) {
        extra.operator = assertForm.operator
      }
      const expectedValue = ['assert_text', 'assert_attribute', 'assert_url', 'assert_title']
        .includes(assertForm.action)
        ? assertForm.input_value.trim()
        : (assertForm.action === 'assert_count' ? String(assertForm.expect_count) : '')
      const payload = {
        action: assertForm.action,
        method: isPageAssert.value ? '' : assertForm.method,
        value: isPageAssert.value ? '' : assertForm.value.trim(),
        elem_index: isPageAssert.value ? 0 : (assertForm.elem_index ?? 0),
        // assert_count 期望值承载于 input_value 字符串（与 ASSERT-01 解释器 int(step.input_value) 口径一致）
        input_value: expectedValue,
        element: isPageAssert.value ? null : (assertForm.element || null),
        after_seq: afterSeq,
      }
      if (Object.keys(extra).length) payload.extra = extra
      if (assertPageTitle.value) payload.page_title = assertPageTitle.value
      await createRecordStep(sessionId.value, payload)
      ElMessage.success('断言步骤已添加')
      assertDialogVisible.value = false
      await fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02
    } catch (e) {
      // 拦截器统一提示
    } finally {
      assertSubmitting.value = false
    }
  }

  // ============ 删除步骤 ============
  const handleDelete = async (row) => {
    try {
      await ElMessageBox.confirm(
        `确定删除步骤 #${row.seq}（${actionText(row.action)}）吗？`,
        '警告',
        { confirmButtonText: '确定删除', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
    try {
      await deleteRecordStep(row.id)
      ElMessage.success('步骤已删除')
      // P3：删除的恰是对照选中步时清选中，防重生成后误报「已合并/丢弃」
      if (selectedStepId.value === row.id) selectedStepId.value = null
      fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02
    } catch (e) {
      // 拦截器统一提示
    }
  }

  // ============ 返回 ============
  const goBack = () => {
    router.push(nav.toCases(projectId.value))
  }

  // ============ 放弃重录（#33：解绑 bound_case + 清理重录试跑残留） ============
  const abandoning = ref(false)
  const handleAbandonRerecord = async () => {
    const caseLabel = session.value?.bound_case_name || `用例 #${session.value?.bound_case}`
    try {
      await ElMessageBox.confirm(
        `放弃本次重录将解除与「${caseLabel}」的绑定，并清理本次重录的试跑残留数据（会话保留为普通会话）。是否继续？`,
        '放弃重录',
        { confirmButtonText: '放弃重录', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return  // 取消：不解绑不清除，会话维持现状
    }
    abandoning.value = true
    try {
      await abandonRerecord(sessionId.value)
      ElMessage.success('已放弃本次重录，用例来源关联已恢复')
      await fetchSession()  // bound_case 已置空，绑定标记消失
    } catch (e) {
      // 拦截器统一提示
    } finally {
      abandoning.value = false
    }
  }

  // ============ 拖拽排序（1.7.3：SortableJS 挂 tbody） ============
  // 拖拽结束是否恢复轮询：拖拽前轮询在跑，或 WS 已降级（连续失败达阈值）
  let dragHadPolling = false
  const resumePollingAfterDrag = () => {
    if (session.value?.status !== 'recording') return
    if (dragHadPolling || recordWsFailCount.value >= WS_FAIL_THRESHOLD) startPolling()
  }

  const initSortable = () => {
    nextTick(() => {
      const tbody = document.querySelector('.list-card .el-table__body tbody')
      if (!tbody || tbody.__sortableBound) return
      try {
        Sortable.create(tbody, {
          handle: '.drag-handle',
          // US-SESSION-01 PBI-04：拾取中（picking）步骤流冻结只读——拖拽手柄带 picking-frozen 时禁止拖起
          filter: '.picking-frozen',
          animation: 150,
          onStart: () => {
            // BUG-025：拖拽期间暂停轮询——否则 2s 轮询可能在拖拽中途用后端数据替换
            // stepList，onEnd 拿着旧数组的 oldIndex/newIndex 去 splice 新数组，
            // 错把别的步骤挪位（显示乱序，甚至把错误顺序存库）
            dragHadPolling = !!pollTimer
            stopPolling()
            // WS 追加同样会替换 stepList，拖拽期间挂起、结束后回放
            wsPaused = true
            pausedWsSteps = []
          },
          onEnd: async ({ oldIndex, newIndex }) => {
            if (oldIndex === newIndex) {
              wsPaused = false
              flushPausedWsSteps()
              resumePollingAfterDrag()
              return
            }
            const arr = [...stepList.value]
            const [moved] = arr.splice(oldIndex, 1)
            arr.splice(newIndex, 0, moved)
            stepList.value = arr
            try {
              await reorderRecordSteps(sessionId.value, arr.map((s) => s.id))
              ElMessage.success('顺序已保存')
            } catch (e) {
              if (!e?.__handled) ElMessage.error('顺序保存失败，已回滚')
            }
            await fetchSteps()
            scheduleScriptRegen()  // US-VIEW-02：拖拽重排后行区间变化
            wsPaused = false
            flushPausedWsSteps()     // 快照已含落库步骤，回放时按 seq 去重
            resumePollingAfterDrag()
          },
        })
        tbody.__sortableBound = true
      } catch (e) {
        // jsdom 等无布局环境下拖拽初始化失败不影响功能
      }
    })
  }

  // ============ 批量匹配（1.7.3） ============
  const matching = ref(false)
  const suggestionsMap = ref({})  // step_id -> [suggestions]

  // ============ 实时匹配角标（US-RECORDUX-01） ============
  // 四态派生（BR-4/BR-9）：绿=element 关联 / 待定=录制中 / 黄=有建议 / 灰=无；无定位动作=null 不挂
  const badgeOf = (row) => resolveMatchBadge(row, session.value?.status, suggestionsMap.value)

  // 增量水位（BR-5）：只匹配 seq > 水位的步骤；录制中轮询纯只读（auto_apply=false，BR-7）
  const matchWatermark = ref(0)

  // 匹配结果合并（BR-6：已手工确认 element 非空的步骤不覆盖；空建议清掉旧黄态）
  const mergeMatchDetails = (details) => {
    const map = { ...suggestionsMap.value }
    for (const d of details) {
      const row = stepList.value.find((s) => s.id === d.step_id)
      if (row && row.seq > matchWatermark.value) matchWatermark.value = row.seq
      if (row?.element) continue  // BR-6：已确认不覆盖（水位照常推进，已匹配无需重扫）
      if (d.suggestions && d.suggestions.length > 0) {
        map[d.step_id] = d.suggestions
      } else {
        delete map[d.step_id]
      }
    }
    suggestionsMap.value = map
  }

  // 增量轮询（复用步骤列表既有轮询节拍；失败静默下轮重试，边界 3）
  const pollMatchIncremental = async () => {
    try {
      const res = await matchRecordElements(sessionId.value, false, matchWatermark.value)
      mergeMatchDetails(res.data.details || [])
    } catch (e) {
      // 轮询失败静默降级
    }
  }

  // 单步重算（BR-10）：PATCH 修改定位后 seq 不变，水位覆盖不到——用 since_seq=seq-1 复扫该步
  const rematchFromSeq = async (seq) => {
    try {
      const res = await matchRecordElements(sessionId.value, false, Math.max(0, seq - 1))
      const details = res.data.details || []
      const keep = matchWatermark.value  // 重算不回退水位
      mergeMatchDetails(details)
      matchWatermark.value = keep
    } catch (e) {
      // 静默（PBI-05-FE 起工具栏批量匹配按钮消亡，失败等待下次入库联动或重算触发）
    }
  }

  // ============ 定位体检（US-VERIFY-02） ============
  // probeMap：step_id -> {hit_count, elem_index, page_url, detail}（BR-6 瞬态不落库，页面生命周期内有效）
  // detail（US-VIEW-03）：命中元素明细快照 {hits, total, truncated}，红态或采集失败为 null
  const probeMap = ref({})
  const probingId = ref(null)   // 逐步试定位进行中的 step_id
  const probingAll = ref(false) // 全部体检进行中
  const isMatchableAction = (action) => MATCHABLE_ACTIONS.includes(action)
  // US-REUSE-02 验收修订：提取标记仅开放给纯读取断言步（提取行替代原动作，副作用动作被吞会破坏流程）
  const isExtractableAction = (action) => EXTRACTABLE_ACTIONS.includes(action)

  const mergeProbeResult = (stepId, hitCount, elemIndex, pageUrl, detail = null) => {
    probeMap.value = {
      ...probeMap.value,
      [stepId]: { hit_count: hitCount, elem_index: elemIndex, page_url: pageUrl, detail },
    }
  }

  const handleProbeStep = async (row) => {
    probingId.value = row.id
    try {
      const res = await probeLocator(sessionId.value, row.id)
      const d = res.data
      mergeProbeResult(d.step_id, d.hit_count, d.elem_index, d.page_url, d.detail ?? null)
    } catch (e) {
      // 拦截器统一提示（无 host/浏览器回收/环境不可达均为明确文案，不染红）
    } finally {
      probingId.value = null
    }
  }

  // ============ 批量任务进度（#60：el-progress 浮层 + 取消旗标 + 完成汇总） ============
  // 全部体检=前端逐条循环（done/total 确定进度）；批量匹配=后端一次性接口（不定态进度，取消=在途响应到达后丢弃结果）
  const batchProgress = reactive({ visible: false, title: '', done: 0, total: 0, indeterminate: false })
  const batchCancelFlag = ref(false)
  const batchElapsed = ref(0)
  let batchStartedAt = 0
  let batchTickTimer = null

  const batchPercent = computed(() =>
    batchProgress.total > 0 ? Math.round((batchProgress.done / batchProgress.total) * 100) : 0)
  const batchSecs = () => ((Date.now() - batchStartedAt) / 1000).toFixed(1)

  const beginBatch = (title, { total = 0, indeterminate = false } = {}) => {
    if (batchProgress.visible) return false  // #60 P2-2：批量任务互斥（防并发踩踏浮层态）
    batchProgress.visible = true
    batchProgress.title = title
    batchProgress.done = 0
    batchProgress.total = total
    batchProgress.indeterminate = indeterminate
    batchCancelFlag.value = false
    batchElapsed.value = 0
    batchStartedAt = Date.now()
    batchTickTimer = setInterval(() => {
      batchElapsed.value = Math.floor((Date.now() - batchStartedAt) / 1000)
    }, 500)
    return true
  }
  const endBatch = () => {
    batchProgress.visible = false
    if (batchTickTimer) {
      clearInterval(batchTickTimer)
      batchTickTimer = null
    }
  }
  // 取消=前端置旗标：循环模式下未发出的请求不再发；单请求模式下在途响应到达后丢弃不应用
  const cancelBatch = () => { batchCancelFlag.value = true }

  const handleProbeAll = async () => {
    // #60：改为逐条前端循环（逐步调 probe 接口），换得真实进度（已处理/总数）与可取消
    const targets = stepList.value.filter((s) => isMatchableAction(s.action))
    if (!targets.length) {
      ElMessage.warning('没有可体检的步骤')
      return
    }
    probingAll.value = true
    if (!beginBatch('全部体检', { total: targets.length })) {
      probingAll.value = false
      return  // 另一批量任务进行中（按钮互斥已挡，此处双保险）
    }
    let ok = 0
    let fail = 0
    try {
      for (const s of targets) {
        if (batchCancelFlag.value) break  // 取消：剩余步骤的请求不再发出
        try {
          const res = await probeLocator(sessionId.value, s.id)
          const d = res.data
          mergeProbeResult(d.step_id ?? s.id, d.hit_count, d.elem_index, d.page_url, d.detail ?? null)
          ok += 1
        } catch {
          fail += 1  // 单步失败不阻断后续（拦截器已统一提示）
        }
        batchProgress.done += 1
      }
    } finally {
      probingAll.value = false
      endBatch()
    }
    const summary = `成功 ${ok}/失败 ${fail}，耗时 ${batchSecs()}s`
    if (batchCancelFlag.value) ElMessage.info(`体检已取消：${summary}`)
    else ElMessage.success(`体检完成：${summary}`)
  }

  // ============ 命中详情抽屉（US-VIEW-03：表格/卡片双视图共用） ============
  const hitDetailVisible = ref(false)
  const hitDetailStep = ref(null)
  const hitDetailProbe = ref(null)
  const openHitDetail = (row) => {
    hitDetailStep.value = row
    hitDetailProbe.value = probeMap.value[row.id] || null
    hitDetailVisible.value = true
  }

  // ============ 步骤详情（#76：简洁视图 + 技术细节折叠，表格行操作列眼睛图标打开） ============
  const stepDetailVisible = ref(false)
  const stepDetailRow = ref(null)
  const stepDetailTechOpen = ref([])  // el-collapse 激活面板；空数组=技术细节默认收起
  const openStepDetail = (row) => {
    stepDetailRow.value = row
    stepDetailTechOpen.value = []
    stepDetailVisible.value = true
  }
  const stepDetailExtraSummary = computed(() => {
    const extra = stepDetailRow.value?.extra || {}
    const keys = Object.keys(extra)
    if (!keys.length) return '-'
    return keys
      .map((k) => `${k}: ${typeof extra[k] === 'object' ? JSON.stringify(extra[k]) : extra[k]}`)
      .join('，')
  })

  // ============ 单步 debug（US-VERIFY-03） ============
  const debugActive = ref(false)
  const debugId = ref(null)
  const debugSnap = ref(null)      // A-2 快照：status/cursor/running_continuous/paused/page_url/results
  const pickShot = ref('')         // debug 实时画面（停驻主动取帧；连续执行复用逐步截图）
  const debugStarting = ref(false)
  const debugActing = ref(false)   // 执行类操作进行中（防连击，AC-边界 4 前端层）
  const secretDialogVisible = ref(false)
  const secretValue = ref('')
  let debugPollTimer = null

  const hasMaskedSteps = computed(() =>
    stepList.value.some((s) => s.action === 'input' && ((s.extra || {}).sensitive || s.input_value === '***')))

  const startDebug = async () => {
    if (hasMaskedSteps.value) {
      secretValue.value = ''
      secretDialogVisible.value = true
      return
    }
    await createDebug({})
  }

  const confirmSecretAndCreate = async () => {
    secretDialogVisible.value = false
    const secrets = secretValue.value ? { 登录密码: secretValue.value } : {}
    secretValue.value = ''
    await createDebug(secrets)
  }

  const createDebug = async (secrets) => {
    debugStarting.value = true
    try {
      const res = await createDebugSession(sessionId.value, secrets)
      debugId.value = res.data.debug_id
      debugActive.value = true
      startDebugPolling()
      connectDebugWs()
      ElMessage.success('debug 会话已创建')
    } catch (e) {
      // 409 幂等：接管进行中的 debug（AC-边界 9 刷新恢复范式）
      const data = e?.response?.data?.data
      if (e?.response?.status === 409 && data?.debug_id) {
        debugId.value = data.debug_id
        debugActive.value = true
        startDebugPolling()
        connectDebugWs()
        ElMessage.info('已接管进行中的 debug 会话')
      }
    } finally {
      debugStarting.value = false
    }
  }

  // 刷新接管（AC-边界 9）：重进会话页发现进行中 debug 即接管
  const recoverDebug = async () => {
    try {
      const res = await getActiveDebug(sessionId.value)
      if (res.data?.debug_id) {
        debugId.value = res.data.debug_id
        debugActive.value = true
        startDebugPolling()
        connectDebugWs()
      }
    } catch (e) { /* 静默 */ }
  }

  const startDebugPolling = () => {
    stopDebugPolling()
    debugPollTimer = setInterval(pollDebug, 2000)
    pollDebug()
  }
  const stopDebugPolling = () => {
    if (debugPollTimer) {
      clearInterval(debugPollTimer)
      debugPollTimer = null
    }
  }
  const pollDebug = async () => {
    if (!debugActive.value || !debugId.value) return
    try {
      const res = await getDebugStatus(debugId.value)
      const prevCursor = debugSnap.value?.cursor
      debugSnap.value = res.data
      if (res.data.running_continuous) {
        if (res.data.live_shot) pickShot.value = res.data.live_shot
      } else if (!['ended', 'recycled'].includes(res.data.status)) {
        try {
          const shotRes = await debugPickShot(debugId.value)
          pickShot.value = shotRes.data?.screenshot || ''
        } catch (e2) { /* 画面刷新静默，下拍重试 */ }
      }
      if (res.data.cursor !== prevCursor) {
        nextTick(() => scrollToCursorRow(res.data.cursor))
      }
      if (['ended', 'recycled'].includes(res.data.status)) {
        pickShot.value = ''
        stopDebugPolling()
        stopDebugWs()
      }
    } catch (e) { /* 轮询静默 */ }
  }
  const scrollToCursorRow = (cursor) => {
    const rows = document.querySelectorAll('.el-table__row')
    const row = rows && rows[cursor]
    // jsdom 无 scrollIntoView，守卫跳过（WS 高亮/轮询同走本函数）
    if (row && typeof row.scrollIntoView === 'function') row.scrollIntoView({ block: 'nearest', behavior: 'smooth' })
  }

  const debugAtEnd = computed(() => stepList.value.length > 0
    && (debugSnap.value?.cursor ?? 0) >= stepList.value.length)
  const debugProgressText = computed(() => debugAtEnd.value
    ? `已到最后一步：${stepList.value.length}/${stepList.value.length}`
    : `游标：${(debugSnap.value?.cursor ?? 0) + 1}/${stepList.value.length}`)
  const debugAction = async (fn) => {
    if (debugActing.value) return
    debugActing.value = true
    try {
      await fn()
      await pollDebug()
    } catch (e) {
      // 拦截器统一提示
    } finally {
      debugActing.value = false
    }
  }
  const debugEndHint = () => {
    if (!debugAtEnd.value) return false
    ElMessage.info('已执行到最后一步，请点击“从头重跑”后再执行')
    return true
  }
  const handleDebugStep = () => {
    if (!debugEndHint()) return debugAction(() => debugStep(debugId.value))
  }
  const handleDebugRun = () => {
    if (!debugEndHint()) return debugAction(() => debugRun(debugId.value))
  }
  const handleDebugPause = () => debugAction(() => debugPause(debugId.value))
  const handleDebugRestart = () => debugAction(() => debugRestart(debugId.value))
  const handleDebugRerun = (row) => debugAction(() => debugRerunStep(debugId.value, row.id))
  const handleDebugResume = (row) => debugAction(() => debugResumeFrom(debugId.value, row.id))
  // US-SESSION-01 PBI-04：就地修复拾取（统一命令端点透传；picking/pick_result 由快照驱动面板卡片）
  const handleDebugEnterPick = (stepId) => debugAction(() => debugEnterPick(debugId.value, stepId))
  const handleDebugCancelPick = () => debugAction(() => debugCancelPick(debugId.value))
  // headless 拾取点选通道：画面坐标 → 服务端 mouse.click 触发 picker 捕获（picking 白名单命令）
  const handleDebugPickAt = ({ x, y }) => debugAction(() => debugPickAt(debugId.value, x, y))

  const handleDebugStop = async () => {
    try {
      await debugStop(debugId.value)
    } catch (e) { /* 已回收按幂等处理 */ }
    debugActive.value = false
    debugId.value = null
    debugSnap.value = null
    pickShot.value = ''
    stopDebugPolling()
    stopDebugWs()
  }

  // #34：离页收口——debug 激活时主动销毁调试浏览器（否则服务端浏览器/worker 挂起 30 分钟，再进必 409）
  const teardownDebugOnLeave = () => {
    stopDebugPolling()
    stopDebugWs()
    if (!debugActive.value || !debugId.value) return
    const id = debugId.value
    debugActive.value = false
    debugId.value = null
    debugSnap.value = null
    pickShot.value = ''
    debugStop(id).catch(() => { /* 已回收按幂等处理 */ })
  }

  // 路由守卫：debug 激活时确认离开（返回用例/侧栏导航/浏览器后退同口径），确认即停 debug
  onBeforeRouteLeave(async () => {
    if (!debugActive.value) return true
    try {
      await ElMessageBox.confirm(
        'debug 会话进行中，离开将结束 debug 并关闭调试浏览器。确定离开吗？',
        '提示',
        { confirmButtonText: '结束并离开', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return false
    }
    teardownDebugOnLeave()
    return true
  })

  // ============ 提取登录态（US-AUTH-01 备选路径：停录后重放提取） ============
  const extractDialogVisible = ref(false)
  const extractPhase = ref('form')   // form | polling
  const extractForm = reactive({ name: '', password: '' })
  const extractSubmitting = ref(false)
  const extractStatus = ref('running')
  const extractError = ref('')
  const extractId = ref(null)
  const extractLoginHint = ref(false)   // #24：未检测到登录特征时的非阻断引导
  let extractPollTimer = null

  // #24 登录特征检测：密码输入步（method/value 含 'password' 或「密码」）或登录页 URL 步
  // （open 动作 value 的路径段命中 login/signin/sso/passport/auth）。路径段口径与后端 #29
  // 一致：段去扩展名后等值比对、域名不参与，避免 auth.x.com 首页这类误命中
  const LOGIN_PATH_KEYWORDS = ['login', 'signin', 'sso', 'passport', 'auth']
  const PASS_TOKEN_RE = /(^|[^a-z])(pass|pwd)(?=[^a-z]|$)/i  // #24 P3：词边界——#fm-pass 命中，compass/passage 不误命中
  const hasLoginFeature = (steps) => steps.some((s) => {
    const loc = `${s.method || ''} ${s.value || ''}`.toLowerCase()
    // 密码步：password 全词或中文「密码」，及 id/name 式简写 pass/pwd（如 #fm-pass、input[name=pwd]）
    if (loc.includes('password') || loc.includes('密码') || PASS_TOKEN_RE.test(loc)) return true
    if (s.action === 'open' && s.value) {
      try {
        const path = new URL(s.value, 'https://placeholder.local').pathname.toLowerCase()
        return path.split('/').filter(Boolean).some((seg) =>
          LOGIN_PATH_KEYWORDS.includes(seg.includes('.') ? seg.slice(0, seg.lastIndexOf('.')) : seg))
      } catch {
        return false
      }
    }
    return false
  })

  const openExtractDialog = () => {
    extractForm.name = session.value?.name ? `${session.value.name}` : 'admin'
    extractForm.password = ''
    extractPhase.value = 'form'
    extractStatus.value = 'running'
    extractError.value = ''
    extractLoginHint.value = !hasLoginFeature(stepList.value)   // #24：无命中仅提示不阻断
    extractDialogVisible.value = true
  }

  const handleExtractSubmit = async () => {
    if (!extractForm.name) {
      ElMessage.warning('登录态名称必填')
      return
    }
    extractSubmitting.value = true
    try {
      const res = await extractAuth(sessionId.value, {
        name: extractForm.name,
        ...(extractForm.password ? { password: extractForm.password } : {}),
      })
      extractId.value = res.data.extraction_id
      extractForm.password = ''   // 即用即弃：前端也不留
      extractPhase.value = 'polling'
      startExtractPolling()
    } catch (e) {
      // 拦截器统一提示（无密码/撞维度 400 等）
    } finally {
      extractSubmitting.value = false
    }
  }

  const startExtractPolling = () => {
    stopExtractPolling()
    extractPollTimer = setInterval(async () => {
      try {
        const res = await getAuthExtractionStatus(extractId.value)
        const st = res.data.status
        if (st !== 'running') {
          extractStatus.value = st
          extractError.value = res.data.error || ''
          stopExtractPolling()
        }
      } catch (e) {
        stopExtractPolling()
      }
    }, 2000)
  }

  const stopExtractPolling = () => {
    if (extractPollTimer) {
      clearInterval(extractPollTimer)
      extractPollTimer = null
    }
  }

  const handleExtractDialogClose = () => {
    stopExtractPolling()
    extractId.value = null
  }

  // ============ 刷新登录态（US-AUTH-02：失效后一键重放刷新 / 引导手工重新捕获） ============
  const authRefreshDialogVisible = ref(false)
  const authRefreshPhase = ref('requesting')   // requesting | replay | manual | failed
  const authRefreshStatus = ref('running')     // replay 分支轮询态：running | success | failed
  const authRefreshError = ref('')
  const authRefreshMessage = ref('')           // manual 分支的后端提示
  const authRefreshExtractionId = ref(null)
  let authRefreshPollTimer = null

  const openAuthRefreshDialog = () => {
    if (!session.value?.auth_profile) {
      ElMessage.warning('本会话未关联登录态，无法刷新')
      return
    }
    authRefreshDialogVisible.value = true
    requestAuthRefresh()
  }

  const requestAuthRefresh = async () => {
    stopAuthRefreshPolling()
    authRefreshPhase.value = 'requesting'
    authRefreshStatus.value = 'running'
    authRefreshError.value = ''
    authRefreshMessage.value = ''
    try {
      const res = await refreshAuthProfile(session.value.auth_profile)
      const data = res.data || {}
      if (data.mode === 'replay') {
        // 一键重放刷新已启动：轮询提取状态
        authRefreshPhase.value = 'replay'
        authRefreshExtractionId.value = data.extraction_id
        startAuthRefreshPolling()
      } else {
        // manual：该登录态无来源会话，引导去登录态管理手工重新捕获
        authRefreshPhase.value = 'manual'
        authRefreshMessage.value = res.message || ''
      }
    } catch (e) {
      const status = e?.response?.status
      const respData = e?.response?.data?.data
      if (status === 400 && respData?.mode === 'manual') {
        // 400：一键重放不可用，按 manual 分支处理并展示后端 message
        authRefreshPhase.value = 'manual'
        authRefreshMessage.value = e?.response?.data?.message || ''
      } else {
        // 409（已有进行中的刷新/提取任务）及其他错误：拦截器已提示，弹窗内展示可重试
        authRefreshPhase.value = 'failed'
        authRefreshError.value = e?.response?.data?.message || e?.message || '刷新请求失败'
      }
    }
  }

  const startAuthRefreshPolling = () => {
    stopAuthRefreshPolling()
    authRefreshPollTimer = setInterval(async () => {
      try {
        const res = await getAuthExtractionStatus(authRefreshExtractionId.value)
        const st = res.data.status
        if (st !== 'running') {
          authRefreshStatus.value = st
          authRefreshError.value = res.data.error || ''
          stopAuthRefreshPolling()
          if (st === 'success') {
            ElMessage.success('登录态已刷新，重新开录即可生效')
            if (session.value) session.value.auth_status = 'normal'
          }
        }
      } catch (e) {
        stopAuthRefreshPolling()
        authRefreshStatus.value = 'failed'
        authRefreshError.value = '刷新状态查询失败，请重试'
      }
    }, 2000)
  }

  const stopAuthRefreshPolling = () => {
    if (authRefreshPollTimer) {
      clearInterval(authRefreshPollTimer)
      authRefreshPollTimer = null
    }
  }

  const handleAuthRefreshDialogClose = () => {
    stopAuthRefreshPolling()
    authRefreshExtractionId.value = null
  }

  const rerecordStarting = ref(false)
  const handleRerecordSession = async () => {
    if (rerecordStarting.value) return
    rerecordStarting.value = true
    try {
      const res = await rerecordRecordSession(sessionId.value, {
        operation_id: genOperationId(),
      })
      authRefreshDialogVisible.value = false
      ElMessage.success('已按原会话配置重新开录')
      await router.push(
        `/ui-auto/projects/${projectId.value}/record-sessions/${res.data.id}?mode=${session.value?.mode || 'manual'}`,
      )
    } finally {
      rerecordStarting.value = false
    }
  }

  const goAuthProfileManage = () => {
    authRefreshDialogVisible.value = false
    router.push(nav.toAuthProfiles(projectId.value))
  }

  // 行状态查询（步骤结果流按 step_id 索引）
  const debugRowState = (row) =>
    (debugSnap.value?.results || []).find((x) => x.step_id === row.id) || null

  // 当前执行步高亮（C3）：游标步 = stepList 中第 cursor 行
  const isDebugCursorRow = (row) => {
    if (!debugActive.value || !debugSnap.value) return false
    if (['ended', 'recycled'].includes(debugSnap.value.status)) return false
    const idx = stepList.value.findIndex((s) => s.id === row.id)
    return idx === debugSnap.value.cursor
  }

  const debugRowClass = ({ row }) => {
    const cls = []
    if (row.id === gotoHighlightId.value) cls.push('goto-highlight')  // US-VIEW-01 去处理定位行
    if (sourceOpen.value && row.id === selectedStepId.value) cls.push('source-selected-row')  // US-VIEW-02 源码区选中行
    // US-AGENT-03：WS step_highlight 推送的当前步骤行（调试页高亮，截图仍走 HTTP）
    if (wsHighlight.value && row.seq === wsHighlight.value.seq) cls.push('ws-highlight-row')
    if (debugActive.value) {
      if (isDebugCursorRow(row)) cls.push('debug-cursor-row')
      const st = debugRowState(row)
      if (st) cls.push(st.ok ? 'debug-ok-row' : 'debug-fail-row')
    }
    return cls.join(' ')
  }

  const handleBatchMatch = async () => {
    // #60：后端一次性匹配接口（无逐步口径）——不定态进度浮层；取消=在途响应到达后丢弃结果不应用
    matching.value = true
    if (!beginBatch('批量匹配元素', { indeterminate: true })) {
      matching.value = false
      return  // 另一批量任务进行中（按钮互斥已挡，此处双保险）
    }
    try {
      const res = await matchRecordElements(sessionId.value, true)
      if (batchCancelFlag.value) {
        ElMessage.info('已取消：匹配结果未应用')
        return
      }
      const data = res.data
      ElMessage.success(
        `匹配完成：精确 ${data.exact_matched}，建议 ${data.has_suggestions}，未匹配 ${data.unmatched}，耗时 ${batchSecs()}s`,
      )
      const map = {}
      ;(data.details || []).forEach((d) => {
        if (d.suggestions && d.suggestions.length > 0) {
          map[d.step_id] = d.suggestions
        }
      })
      suggestionsMap.value = map
      await fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02：元素关联变化影响脚本与 warnings
    } catch (e) {
      // 拦截器统一提示
    } finally {
      matching.value = false
      endBatch()
    }
  }

  // 采纳相似建议：PATCH 步骤 element 关联（后端校验同项目）
  const handleApplySuggestion = async (row, sug) => {
    try {
      await updateRecordStep(row.id, { element: sug.element_id })
      ElMessage.success('已关联到建议元素')
      const map = { ...suggestionsMap.value }
      delete map[row.id]
      suggestionsMap.value = map
      fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02
    } catch (e) {
      // 拦截器统一提示
    }
  }

  // ============ 步骤一键入库（1.7.3） ============
  const saveAsElementDialogVisible = ref(false)
  const saveAsElementSubmitting = ref(false)
  const saveAsElementFormRef = ref(null)
  const saveAsElementForm = reactive({ stepId: null, name: '', page: '', method: '', value: '' })
  const saveAsElementRules = {
    name: [{ required: true, message: '元素名称必填', trigger: 'blur' }],
    page: [{ required: true, message: '所属页面必填', trigger: 'blur' }],
  }

  const openSaveAsElementDialog = (row) => {
    Object.assign(saveAsElementForm, {
      stepId: row.id,
      name: `${row.action}_${row.id}`,
      page: 'recorded',
      method: row.method,
      value: row.value,
    })
    saveAsElementDialogVisible.value = true
  }

  const handleSaveAsElement = async () => {
    try {
      await saveAsElementFormRef.value.validate()
    } catch {
      return
    }
    saveAsElementSubmitting.value = true
    try {
      const res = await saveStepAsElement(saveAsElementForm.stepId, {
        name: saveAsElementForm.name,
        page: saveAsElementForm.page,
      })
      ElMessage.success(res.data.created ? '已创建并关联元素' : '已关联到已有元素')
      saveAsElementDialogVisible.value = false
      await handleBatchMatch()
    } catch (e) {
      // 拦截器统一提示
    } finally {
      saveAsElementSubmitting.value = false
    }
  }

  // BR（防孤儿浏览器）：卸载后创建类响应不得再写状态/起轮询，只能按返回 id 补发取消
  let pageDisposed = false

  // ============ 点选式重新拾取（US-REPAIR-02：弹干净浏览器点选新元素 → 定位回填） ============
  const repickDialogVisible = ref(false)
  const repickId = ref(null)
  const repickRow = ref(null)          // 发起拾取的步骤行（对话框标题展示）
  const repickStatus = ref('choose')   // choose | waiting | picked；completed/cancelled/timeout/failed 即终态关窗
  const repickPicked = ref(null)       // picked 载荷预览 {method, value, elem_index, locators, text, frame_chain, page_url}
  const repickConfirming = ref(false)
  const repickStarting = ref(false)
  const repickAgent = ref(null)        // 执行设备（null=服务器本地）

  // 项目内在线 Agent（执行设备候选；无可用时仍可服务器本地拾取）
  const repickAgents = ref([])
  const repickAgentLabel = (agent) => (
    agent.host_info?.device_name ? `${agent.name}（${agent.host_info.device_name}）` : agent.name
  )
  const repickDeviceHint = computed(() => {
    if (repickAgent.value) return '浏览器将在所选设备上打开'
    return repickAgents.value.length ? '默认使用服务器本地浏览器' : '暂无在线 Agent，将使用服务器本地浏览器'
  })
  const fetchRepickAgents = async () => {
    try {
      const res = await listAgents(projectId.value, { page_size: 100 }, { silent: true })
      repickAgents.value = (res.data?.results || []).filter((agent) => agent.status === 'online')
    } catch {
      repickAgents.value = []  // 拉取失败按无 Agent 处理，不阻塞本地拾取
    }
  }
  let repickPollTimer = null

  const stopRepickPolling = () => {
    if (repickPollTimer) {
      clearInterval(repickPollTimer)
      repickPollTimer = null
    }
  }

  const pollRepickOnce = async () => {
    if (!repickId.value) return
    try {
      const res = await getRepickStatus(repickId.value)
      const st = res.data?.status
      if (st === 'picked') {
        repickStatus.value = 'picked'
        repickPicked.value = res.data.picked || null
        stopRepickPolling()  // 预览态停轮询：浏览器保持等待，等用户确认/重拾/取消
      } else if (['cancelled', 'timeout', 'failed'].includes(st)) {
        // 终态（用户直接关浏览器/超时/失败）：浏览器服务端已收口，关窗提示不兜底 cancel
        repickStatus.value = st
        stopRepickPolling()
        repickDialogVisible.value = false
        ElMessage.warning(
          { cancelled: '拾取已取消（浏览器已关闭）', timeout: '拾取超时，已自动取消', failed: '拾取失败，请重试' }[st],
        )
      }
      // waiting：继续等用户点选
    } catch (e) {
      // 轮询失败静默（下趟重试）
    }
  }

  const startRepickPolling = () => {
    stopRepickPolling()
    repickPollTimer = setInterval(pollRepickOnce, 2000)
  }

  const openRepick = (row) => {
    repickRow.value = row
    repickId.value = null
    repickAgent.value = null
    repickStatus.value = 'choose'
    repickPicked.value = null
    repickDialogVisible.value = true
    fetchRepickAgents()
  }

  // 选择态「开始拾取」：带上所选执行设备发起，成功后进入 waiting
  const startRepick = async () => {
    const stepId = repickRow.value?.id
    repickStarting.value = true
    try {
      const res = await repickStep(stepId, {
        ...(repickAgent.value ? { agent: repickAgent.value } : {}),
      })
      const newRepickId = res.data.repick_id
      // 卸载/关窗晚于响应：服务端已开浏览器，按 id 补发取消（幂等收口），不再写状态也不起轮询
      if (pageDisposed || !repickDialogVisible.value) {
        if (newRepickId) cancelRepick(newRepickId).catch(() => {})
        return
      }
      repickId.value = newRepickId
      repickStatus.value = 'waiting'
      repickPicked.value = null
      startRepickPolling()
    } catch (e) {
      // 拦截器统一提示（录制中 400 / 同步骤进行中或并发超限 409 / 非成员 403）；留在选择态可重试
    } finally {
      repickStarting.value = false
    }
  }

  // 预览态「重新拾取」：浏览器仍在原会话等待点击——本地回 waiting 恢复轮询，提示去浏览器再点一次
  const handleRepickAgain = () => {
    repickStatus.value = 'waiting'
    repickPicked.value = null
    ElMessage.info('请在弹出的浏览器中重新点击目标元素')
    startRepickPolling()
  }

  const handleRepickConfirm = async () => {
    repickConfirming.value = true
    try {
      const res = await confirmRepick(repickId.value)
      repickStatus.value = 'completed'  // 已确认：关窗不再兜底 cancel（服务端已收口浏览器）
      repickDialogVisible.value = false
      // 影响摘要由后端 message 承载（改库=「该元素被 N 个步骤引用」/ 回填步骤=「步骤定位已回填」/ 幂等=「已更新为相同定位」）
      ElMessage.success(res.message || '步骤定位已回填')
      await fetchSteps()
      scheduleScriptRegen()  // US-VIEW-02：定位回填影响生成脚本
    } catch (e) {
      // 拦截器统一提示（元素已被删除 400 引导等）；对话框保持预览态可重试或取消
    } finally {
      repickConfirming.value = false
    }
  }

  const handleRepickCancel = async () => {
    const id = repickId.value
    repickStatus.value = 'cancelled'  // 先置终态：关窗 @close 不再兜底重复 cancel
    repickDialogVisible.value = false
    stopRepickPolling()
    if (id) {
      try {
        await cancelRepick(id)
      } catch (e) { /* 已收口按幂等处理 */ }
    }
  }

  // 兜底收口（BR：防孤儿浏览器）：非终态关窗 → 自动 cancel（幂等，终态/已确认跳过）
  const repickFallbackCancel = () => {
    if (repickId.value && !['completed', 'cancelled', 'timeout', 'failed'].includes(repickStatus.value)) {
      const id = repickId.value
      repickStatus.value = 'cancelled'
      cancelRepick(id).catch(() => {})
    }
  }

  // 用户主动关窗（X/Esc）走 before-close：同步钩子不依赖过渡动画；程序化关窗（取消/确认/终态轮询）不经过此钩
  const handleRepickBeforeClose = (hide) => {
    repickFallbackCancel()
    stopRepickPolling()
    hide()
    // jsdom 等无过渡环境下 afterLeave 的 update:modelValue 可能不到达——主动同步 v-model（幂等）
    repickDialogVisible.value = false
  }

  // @close 双保险：生产环境过渡关闭时也会触发；before-close 已兜底则幂等跳过
  const handleRepickDialogClose = () => {
    repickFallbackCancel()
    stopRepickPolling()
    repickId.value = null
    repickRow.value = null
    repickPicked.value = null
    repickAgent.value = null
  }

  // ============ 保存面板源码区（US-SESSION-01 PBI-05：US-VIEW-02 对照语义 + 1.8 脚本生成收拢进
  // 保存面板「高级/源码」折叠区）——生成（step_map 行号槽）/ 双向联动 / 唯一化开关 / 可编辑 /
  // 步骤变更后 500ms 防抖重生成。脚本内容唯一载体是 scriptContent（保存面板可编辑，提交即取此值）。
  const sourceOpen = ref(false)          // 折叠区展开态（默认收起；收起时不生成不联动）
  const scriptContent = ref('')          // 生成的脚本（保存面板可编辑）
  const scriptStepMap = ref([])          // [{step_id, seq, start_line, end_line}]（1-based，含头注释偏移）
  const scriptStats = ref(null)          // {step_count, element_linked, unique_fields}
  const scriptWarnings = ref([])         // 未匹配元素库警告
  const scriptLoading = ref(false)
  const scriptError = ref('')            // 生成失败文案（面板内联展示，不阻断步骤区）
  const uniqueInput = ref(true)          // 输入值唯一化开关
  const selectedStepId = ref(null)       // 双向联动共享选中（表格行/卡片/源码行同源）
  let scriptRegenTimer = null
  let regenSeq = 0                       // P2 竞态防护：只采纳最后一次请求的响应
  let scriptStale = true                 // 步骤变化后旧脚本不得再用于保存/连续跑

  // 生成（不落盘）并填充源码区状态；失败仅内联 alert，不弹阻断
  const regenScript = async () => {
    const mySeq = ++regenSeq
    scriptLoading.value = true
    scriptError.value = ''
    try {
      const res = await generateScript(sessionId.value, { unique_input: uniqueInput.value, include_header: true })
      if (mySeq !== regenSeq) return  // 已有更新请求在途：丢弃旧响应防 step_map 错位覆盖
      const d = res.data || {}
      scriptContent.value = d.script || ''
      scriptStepMap.value = d.step_map || []
      scriptStats.value = {
        step_count: d.step_count ?? 0,
        element_linked: d.element_linked ?? 0,
        unique_fields: d.unique_fields || [],
      }
      scriptWarnings.value = d.warnings || []
      scriptStale = false
    } catch (e) {
      if (mySeq !== regenSeq) return
      // 拦截器已统一弹 toast（reject Error.message 即后端中文提示）
      scriptError.value = e?.message || '脚本生成失败'
      scriptContent.value = ''
      scriptStepMap.value = []
    } finally {
      if (mySeq === regenSeq) scriptLoading.value = false
    }
  }

  // 步骤变更后旧脚本立即过期；源码区展开时再防抖 500ms 自动重生成
  const scheduleScriptRegen = () => {
    scriptStale = true
    if (!sourceOpen.value) return
    if (scriptRegenTimer) clearTimeout(scriptRegenTimer)
    scriptRegenTimer = setTimeout(() => {
      scriptRegenTimer = null
      regenScript()
    }, 500)
  }

  const openSource = () => {
    if (sourceOpen.value) return
    sourceOpen.value = true
    regenScript()  // 展开即自动生成一次
  }

  // 收起：停联动、取消未触发的防抖重生成；scriptContent 保留，过期后由出口重新生成
  const closeSource = () => {
    sourceOpen.value = false
    regenSeq += 1  // P2 尾巴：作废在途响应
    if (scriptRegenTimer) {
      clearTimeout(scriptRegenTimer)
      scriptRegenTimer = null
    }
    selectedStepId.value = null
  }

  watch(uniqueInput, () => {
    scriptStale = true
    if (sourceOpen.value) regenScript()
  })

  // 保存/连续跑共用：仅在脚本过期或为空时重生成，保留未发生步骤变更的手工源码
  const ensureScript = async () => {
    if (!scriptStale && scriptContent.value.trim()) return
    if (scriptRegenTimer) {
      clearTimeout(scriptRegenTimer)
      scriptRegenTimer = null
    }
    await regenScript()
  }

  // 步骤→源码：表格行点击同步选中（行内编辑/删除等按钮不 stop 也无害，选中副作用无害）
  const handleStepRowClick = (row) => {
    if (sourceOpen.value) selectedStepId.value = row.id
  }
  // 卡片视图点卡片同样联动（源码区展开时 selectOnly 只联动不开详情浮层，见 StepCardFlow）
  const handleCardSelectStep = (step) => {
    if (sourceOpen.value) selectedStepId.value = step.id
  }

  // 源码→步骤：选中 + 滚动定位（表格复用「去处理」高亮定位；卡片视图滚动到对应卡片）
  const handleSourceSelectStep = (stepId) => {
    selectedStepId.value = stepId
    const step = stepList.value.find((s) => s.id === stepId)
    if (!step) return
    if (viewMode.value === 'card') {
      nextTick(() => {
        const el = document.querySelector(`.list-card .step-card[data-step-id="${stepId}"]`)
        if (el && typeof el.scrollIntoView === 'function') {  // jsdom 无此方法，守卫跳过
          el.scrollIntoView({ block: 'center', behavior: 'smooth' })
        }
      })
    } else {
      handleGotoStep(step)  // #65：内部已先置「渲染全部」再定位，目标行未渲染也能命中
    }
  }

  // ============ 生命周期 ============
  onMounted(async () => {
    await fetchSession()
    // WP5 5.8：preparing/prep_failed 不拉主用例步骤；进入 recording 后由状态 watch 补拉
    if (!prepLocked.value) await fetchSteps()
    // #77：报告失败行「去修链」直达——按 seq 找步骤并复用「去处理」高亮定位
    const gotoSeq = Number(route.query.goto_step)
    if (gotoSeq) {
      const step = stepList.value.find((s) => s.seq === gotoSeq)
      if (step) {
        handleGotoStep(step)
      } else {
        ElMessage.info(`未找到第 ${gotoSeq} 步（可能已删除），请手动定位`)  // #77 P3：步骤缺失不静默
      }
      router.replace({ query: { ...route.query, goto_step: undefined } })  // #77 P3：消费后清参，防刷新重复触发
    }
    initSortable()
    if (isAIMode.value && !prepLocked.value) {
      await restoreAITask()  // BUG-032：重进会话页恢复 AI 任务卡（此前任务态只存内存，重进即丢）
    }
    if (session.value?.status === 'recording' || shouldPollPrep.value) {
      startPolling()
      // 只有 recording 才连录制 WS；preparing 仅轮询会话详情等待 attempt 进展/清理
      connectRecordWs()
    }
    recoverDebug()  // US-VERIFY-03 AC-边界 9：重进接管进行中 debug
  })

  // 重进会话页恢复 AI 任务态：按会话回查最近任务，重建状态卡与「查看 AI 生成结果」入口
  const restoreAITask = async () => {
    try {
      const res = await getAITaskBySession(sessionId.value)
      const task = res.data
      if (!task) return
      aiTaskId.value = task.id
      aiTaskStatus.value = task.status
      if (task.status === 'success') {
        aiGeneratedScript.value = task.output_script || ''
        aiAttempts.value = 1  // 任务 API 暂不返回 attempts（同轮询路径口径）
        lastSuccessTask.value = task
      } else if (['queued', 'running'].includes(task.status)) {
        pollAITask()  // 任务还在跑：接上轮询（终态自动开 diff）
      } else {
        aiError.value = task.error || task.status
      }
    } catch {
      // 静默：无任务或接口异常不影响会话页主流程
    }
  }

  onBeforeUnmount(() => {
    gotoRequest++
    clearTimeout(gotoHighlightTimer)
    pageDisposed = true
    stopPolling()
    stopRecordWs()
    stopDebugWs()
    stopAIPolling()
    stopDebugPolling()
    stopExtractPolling()
    stopAuthRefreshPolling()
    stopRepickPolling()
    repickFallbackCancel()  // 卸载兜底：独立重新拾取未终态时收口（与 ElementRepairDialog 同口径，幂等）
    batchCancelFlag.value = true  // #60 P2-1：卸载即取消在途批量循环（剩余请求不再发、不弹汇总）
    endBatch()  // #60：进度浮层计时器随卸载清理（浮层一并隐藏）
    if (scriptRegenTimer) clearTimeout(scriptRegenTimer)  // US-VIEW-02：防卸载后重生成回调
    teardownDebugOnLeave()  // #34 兜底：守卫之外的卸载路径（如 v-if 摘除）也停 debug
  })

  // 模板绑定透出（壳与步骤流/后续面板共用同一上下文实例）
  return {
    STEP_ACTION_OPTIONS,
    abandoning,
    actionText,
    actionType,
    applyChainPlaceholder,
    handlePrepAcceptDrift,
    handlePrepRetry,
    aiAttempts,
    aiError,
    aiGeneratedScript,
    aiGenerating,
    aiTaskId,
    aiTaskStatus,
    artifactDrawerVisible,
    assertDialogVisible,
    assertElementLoading,
    assertElementOptions,
    assertForm,
    assertOperatorOptions,
    assertSubmitting,
    authRefreshDialogVisible,
    authRefreshError,
    authRefreshMessage,
    authRefreshPhase,
    authRefreshStatus,
    badgeOf,
    batchCancelFlag,
    batchElapsed,
    batchPercent,
    batchProgress,
    bindCandidates,
    bindCandidatesHint,
    bindMatching,
    cancelBatch,
    closeSource,
    confirmSecretAndCreate,
    debugActing,
    debugActive,
    debugCursorId,
    debugProgressText,
    debugRowClass,
    debugRowState,
    debugSnap,
    debugStarting,
    diffDialogVisible,
    displayedSteps,
    editAdvanced,
    editDialogVisible,
    editForm,
    editFormRef,
    editRow,
    editRules,
    editSubmitting,
    ensureScript,
    extractDialogVisible,
    extractError,
    extractForm,
    extractLoginHint,
    extractPhase,
    extractStatus,
    extractSubmitting,
    faultChipText,
    faultContinueAllowed,
    fetchSession,
    fetchSteps,
    formatArtifactSize,
    formatArtifactTime,
    formatLocators,
    getArtifactUrl,
    goAuthProfileManage,
    goBack,
    goBoundCase,
    handleAIGenerate,
    handleAbandonRerecord,
    handleApplySuggestion,
    handleArtifactDownload,
    handleAssertSubmit,
    handleAuthRefreshDialogClose,
    handleBatchMatch,
    handleBindElement,
    handleCardSelectStep,
    handleDebugCancelPick,
    handleDebugEnterPick,
    handleDebugPause,
    handleDebugPickAt,
    handleDebugRerun,
    handleDebugRestart,
    handleDebugResume,
    handleDebugRun,
    handleDebugStep,
    handleDebugStop,
    handleDelete,
    handleEditSubmit,
    handleExtractDialogClose,
    handleExtractSubmit,
    handleGotoStep,
    handleMarkSubmit,
    handlePickCandidate,
    handleProbeAll,
    handleProbeStep,
    handleRebindPick,
    handleRebindSearch,
    handleRepickAgain,
    handleRepickBeforeClose,
    handleRepickCancel,
    handleRepickConfirm,
    handleRepickDialogClose,
    handleRerecordSession,
    handleSaveAsElement,
    handleScriptApplied,
    handleSourceSelectStep,
    handleStepRowClick,
    handleStopRecord,
    handleUnmarkExtract,
    handleUnmarkParam,
    hasMaskedSteps,
    hitDetailProbe,
    hitDetailStep,
    hitDetailVisible,
    isAIMode,
    isDebugCursorRow,
    isExtractableAction,
    isMatchableAction,
    isPageAssert,
    lastSuccessTask,
    lazyHasMore,
    loadMoreSteps,
    loadingArtifacts,
    loadingSession,
    loadingSteps,
    markDialogVisible,
    markHint,
    markMode,
    markName,
    markSubmitting,
    matching,
    mode,
    openArtifactDrawer,
    openAssertDialog,
    openAuthRefreshDialog,
    openEditDialog,
    openExtractDialog,
    openExtractVarDialog,
    openHitDetail,
    openParamMarkDialog,
    openPrepChainDialog,
    openRebindDialog,
    openRepick,
    openSaveAsElementDialog,
    openSource,
    openStepDetail,
    pickShot,
    prepCaseItems,
    prepChainDialogVisible,
    prepChainLoading,
    prepChainOptions,
    prepChainPlanText,
    prepChainSelected,
    prepChainSubmitting,
    prepChainVisibleOptions,
    prepAttemptId,
    prepAttemptShortId,
    prepCleanupPending,
    prepCompletedIds,
    prepCurrentSeq,
    prepDrift,
    prepError,
    prepErrorCategoryLabel,
    prepErrorCode,
    prepErrorMessage,
    prepEstimatedText,
    prepExecutionLabel,
    prepLocked,
    prepPageUrl,
    prepPercent,
    prepPhaseLabel,
    prepProgress,
    prepRecoveryText,
    prepRecoveryType,
    prepRetrying,
    prepTotal,
    probeMap,
    probingAll,
    probingId,
    projectId,
    rebindDialogVisible,
    rebindKeyword,
    rebindList,
    rebindLoading,
    regenScript,
    repickAgent,
    repickAgentLabel,
    repickAgents,
    repickConfirming,
    repickDeviceHint,
    repickDialogVisible,
    repickPicked,
    repickRow,
    repickStarting,
    repickStatus,
    rerecordStarting,
    requestAuthRefresh,
    saveAsElementDialogVisible,
    searchPrepCases,
    saveAsElementForm,
    saveAsElementFormRef,
    saveAsElementRules,
    saveAsElementSubmitting,
    scriptContent,
    scriptError,
    scriptLoading,
    scriptStats,
    scriptStepMap,
    scriptWarnings,
    secretDialogVisible,
    secretValue,
    selectedStepId,
    session,
    sessionArtifacts,
    sessionId,
    sessionSyncFailed,
    sourceOpen,
    startDebug,
    startRepick,
    statusText,
    statusType,
    submitPrepChain,
    stepDetailExtraSummary,
    stepDetailRow,
    stepDetailTechOpen,
    stepDetailVisible,
    stepList,
    stopping,
    suggestionCountOf,
    suggestionsMap,
    tipExpanded,
    tipSummary,
    uniqueInput,
    viewMode,
    viewportText,
  }
}
