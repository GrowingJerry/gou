import request from './request'

export const getCases = (projectId, params, config = {}) =>
  request.get(`/ui/projects/${projectId}/cases/`, { ...config, params })

// 用例详情（US-AUTH-02：报告详情页经 case id 取 auth_profile 绑定）
export const getCase = (caseId) =>
  request.get(`/ui/cases/${caseId}/`)

export const createCase = (projectId, data) =>
  request.post(`/ui/projects/${projectId}/cases/`, data)

export const updateCase = (caseId, data) =>
  request.patch(`/ui/cases/${caseId}/`, data)

// US-REUSE-01：被绑定为前置时 DELETE 返回 400+bound_count，二次确认后带 { force: 1 } 强删
export const deleteCase = (caseId, params) =>
  request.delete(`/ui/cases/${caseId}/`, { params })

// #126：前置软失效标记清除（编辑对话框展示前置绑定区即视为知情）
export const ackPreCaseStale = (caseId) =>
  request.post(`/ui/cases/${caseId}/ack-pre-stale/`)

export const uploadScript = (caseId, file) => {
  const formData = new FormData()
  formData.append('file', file)
  return request.post(`/ui/cases/${caseId}/script/`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 60000,  // 60s 超时
  })
}

export const getElements = (projectId, params, config = {}) =>
  request.get(`/ui/projects/${projectId}/elements/`, { ...config, params })

export const createElement = (projectId, data) =>
  request.post(`/ui/projects/${projectId}/elements/`, data)

export const updateElement = (elementId, data) =>
  request.patch(`/ui/elements/${elementId}/`, data)

// 删除走静默：被引用时 400 由调用方弹「受影响用例」详情框，避免拦截器 toast 与弹窗重复
export const deleteElement = (elementId) =>
  request.delete(`/ui/elements/${elementId}/`, { silent: true })

// ---- 元素库治理（US-ELEM-02） ----

// 失效待处理分组：未采纳的自愈留痕按用例分组，同元素按最新一次留痕去重
export const getStaleElementGroups = (projectId) =>
  request.get(`/ui/projects/${projectId}/elements/stale-groups/`)

// 疑似重复扫描（只读不落库；truncated=true 表示结果被上限截断）
export const scanDuplicateElements = (projectId) =>
  request.post(`/ui/projects/${projectId}/elements/duplicates-scan/`)

// 合并预览：impact 为源元素引用面；blocked=脚本引用硬阻断（同 id/跨项目 400，目标不存在 404）
export const getMergePreview = (sourceId, targetId) =>
  request.get(`/ui/elements/${sourceId}/merge-preview/`, { params: { target: targetId } })

// 合并执行：逻辑退役源元素；双方版本与 operation UUID 必传，重试同 ID 幂等
export const mergeElements = (sourceId, payload) =>
  request.post(`/ui/elements/${sourceId}/merge/`, payload)

export const getElementMergeOperation = (operationId) =>
  request.get(`/ui/element-merge-operations/${operationId}/`)

// 孤儿候选预览（auto_created 且无步骤/自愈/候选引用、7 天未更新）
export const getOrphanPreview = (projectId) =>
  request.get(`/ui/projects/${projectId}/elements/orphan-preview/`)

// 孤儿清理（逐元素事务；返回 {deleted, skipped, ids}，重复执行幂等）
export const cleanupOrphans = (projectId) =>
  request.post(`/ui/projects/${projectId}/elements/orphan-cleanup/`)

// 元素变更留痕（分页；action/element_id 可选过滤，已删元素保留名称快照）
export const getElementChangeLogs = (projectId, params) =>
  request.get(`/ui/projects/${projectId}/element-change-logs/`, { params })

// ---- 扫描建库（US-ELEM-03） ----

// 开始扫描（202 返回 {scan_id, status}；地址非法/登录态不匹配 400，项目内已有扫描 409）
export const startElementScan = (projectId, data) =>
  request.post(`/ui/projects/${projectId}/elements/scan/`, data)

// 轮询扫描状态：scanning/ready/failed/cancelled/confirmed（config 透传如 { silent: true }）
export const getElementScan = (projectId, scanId, config = {}) =>
  request.get(`/ui/projects/${projectId}/elements/scan/${scanId}/`, { ...config })

// 暂存修改（仅 ready 可改）：data = { items: [{key, selected?, name?, deleted?}] }
export const updateElementScan = (projectId, scanId, data) =>
  request.patch(`/ui/projects/${projectId}/elements/scan/${scanId}/`, data)

// 确认入库：返回 {created, skipped, failed, idempotent}（重复确认回首次结果，不重复入库）
export const confirmElementScan = (projectId, scanId) =>
  request.post(`/ui/projects/${projectId}/elements/scan/${scanId}/confirm/`)

// 取消扫描并丢弃暂存（幂等）
export const cancelElementScan = (projectId, scanId) =>
  request.post(`/ui/projects/${projectId}/elements/scan/${scanId}/cancel/`)

// ---- 执行引擎（P4-H） ----

export const runCase = (caseId, host) =>
  request.post(`/ui/cases/${caseId}/run/`, { host })

export const runBatch = (projectId, host) =>
  request.post(`/ui/projects/${projectId}/run-batch/`, { host })

// config 为 axios 配置透传（如 { silent: true } 轮询静默）；缺省不传行为不变
export const getRunStatus = (runId, config) =>
  request.get(`/ui/runs/${runId}/`, config)

// 终止执行（#50：queued/running 可中止；后端按 failed 收口并吊销执行 Token）
export const abortRun = (runId) =>
  request.post(`/ui/reports/${runId}/abort/`)

// ---- 报告中心（P4-I） ----

export const getReports = (projectId, params) =>
  request.get(`/ui/projects/${projectId}/reports/`, { params })

// #115：报告中心三源聚合（单用例/测试集/测试计划）；config 透传 { signal }，路由离开即取消在途拉取
export const getAggregatedReports = (projectId, params, config = {}) =>
  request.get(`/ui/projects/${projectId}/reports/aggregate/`, { ...config, params })

// #116：失败截图端点 URL（img src 直接用；文件名后端白名单校验）
export const getReportScreenshotUrl = (reportId, name) =>
  `/api/v1/ui/reports/${reportId}/screenshot/${encodeURIComponent(name)}/`

export const getReportDetail = (reportId) =>
  request.get(`/ui/reports/${reportId}/`)

// HTML 报告访问端点（iframe src 用，带后端 CSP sandbox）
export const getReportHtmlUrl = (reportId) =>
  `/api/v1/ui/reports/${reportId}/html/`

// 报告 HTML 原文（同源 text/html；US-AUTH-02 前端扫描失败标记，如「登录态失效」）
export const getReportHtml = (reportId) =>
  request.get(`/ui/reports/${reportId}/html/`)

// 报告时间线（US-REPORT-01）：steps.jsonl 原样步骤流；has_trace=false 表示无时间线数据
export const getReportTimeline = (reportId) =>
  request.get(`/ui/reports/${reportId}/timeline/`)

// Word 汇总导出（成功返回 Blob；错误 JSON 也会被包成 Blob，由拦截器统一提示）
export const exportWord = (projectId) =>
  request.get(`/ui/projects/${projectId}/reports/export/`, { responseType: 'blob' })

// 单条报告 Word 导出（A5：详情页按条导出，返回 Blob）
export const exportReportWord = (reportId) =>
  request.get(`/ui/reports/${reportId}/export/`, { responseType: 'blob' })

// 下载客户端 zip（成功返回 Blob；60s 超时；错误处理同 exportWord）
export const downloadClient = (projectId) =>
  request.get(`/ui/projects/${projectId}/client/download/`, { responseType: 'blob', timeout: 60000 })

// 独立免环境 Agent 包：不经过客户端 Token 签发，仅项目成员可查询和下载
export const listAgentPackages = (projectId) =>
  request.get(`/ui/projects/${projectId}/agent-packages/`)

export const downloadAgentPackage = (projectId, platform) =>
  request.get(`/ui/projects/${projectId}/agent-packages/${platform}/download/`, {
    responseType: 'blob', timeout: 300000,
  })

// ---- 录制（v1.1 模块一） ----

// 创建录制会话（自动启动浏览器）
export const createRecordSession = (projectId, data) =>
  request.post(`/ui/projects/${projectId}/record-sessions/`, data)

// 获取项目下的录制会话列表
export const getRecordSessions = (projectId, params) =>
  request.get(`/ui/projects/${projectId}/record-sessions/`, { params })

// 获取会话详情
export const getRecordSession = (sessionId) =>
  request.get(`/ui/record-sessions/${sessionId}/`)

// 停止录制
export const stopRecordSession = (sessionId) =>
  request.post(`/ui/record-sessions/${sessionId}/stop/`)

// 录制创建编排 operation（#128 D1 批二）：状态查询 / 取消
export const getRecordOperation = (operationId) =>
  request.get(`/ui/record-operations/${operationId}/`)
export const cancelRecordOperation = (operationId) =>
  request.post(`/ui/record-operations/${operationId}/cancel/`)

// US-RECORD-05：重新发起前置预备（仅 prep_failed 可用；payload 支持 accept_drift / pre_cases）
export const prepRetryRecordSession = (sessionId, payload = {}) =>
  request.post(`/ui/record-sessions/${sessionId}/prep-retry/`, payload)

// 删除会话
export const deleteRecordSession = (sessionId) =>
  request.delete(`/ui/record-sessions/${sessionId}/`)

// 获取会话步骤列表
export const getRecordSteps = (sessionId) =>
  request.get(`/ui/record-sessions/${sessionId}/steps/`)

// 插入步骤（US-ASSERT-02：停录后追加/插入断言步骤，after_seq 缺省=末尾）
export const createRecordStep = (sessionId, data) =>
  request.post(`/ui/record-sessions/${sessionId}/steps/`, data)

// 更新步骤
export const updateRecordStep = (stepId, data) =>
  request.patch(`/ui/record-steps/${stepId}/`, data)

// 删除步骤
export const deleteRecordStep = (stepId) =>
  request.delete(`/ui/record-steps/${stepId}/`)

// 重排序步骤
export const reorderRecordSteps = (sessionId, stepIds) =>
  request.put(`/ui/record-sessions/${sessionId}/steps/reorder/`, { step_ids: stepIds })

// 批量匹配元素（sinceSeq 可选：US-RECORDUX-01 增量角标轮询，仅对 seq > 水位的步骤匹配；
// stepId 可选：US-ELEM-04 N2 单步反查绑定（步骤编辑器「绑定到元素库」），与批量模式互斥）
export const matchRecordElements = (sessionId, autoApply = true, sinceSeq = null, stepId = null) =>
  request.post(`/ui/record-sessions/${sessionId}/match-elements/`, {
    auto_apply: autoApply,
    ...(sinceSeq !== null ? { since_seq: sinceSeq } : {}),
    ...(stepId !== null ? { step_id: stepId } : {}),
  })

// 定位体检（US-VERIFY-02：stepId 传=逐步试定位，不传=全部体检）
export const probeLocator = (sessionId, stepId = null) =>
  request.post(`/ui/record-sessions/${sessionId}/probe-locator/`,
    stepId === null ? {} : { step_id: stepId })

// 单步 debug（US-VERIFY-03）
export const createDebugSession = (sessionId, secrets = {}) =>
  request.post(`/ui/record-sessions/${sessionId}/debug/`, { secrets })
export const getActiveDebug = (sessionId) =>
  request.get(`/ui/record-sessions/${sessionId}/debug/`)
export const getDebugStatus = (debugId) =>
  request.get(`/ui/debug-sessions/${debugId}/`)
export const debugStep = (debugId) =>
  request.post(`/ui/debug-sessions/${debugId}/step/`)
export const debugRun = (debugId) =>
  request.post(`/ui/debug-sessions/${debugId}/run/`)
export const debugPause = (debugId) =>
  request.post(`/ui/debug-sessions/${debugId}/pause/`)
export const debugRerunStep = (debugId, stepId) =>
  request.post(`/ui/debug-sessions/${debugId}/steps/${stepId}/rerun/`)
export const debugResumeFrom = (debugId, stepId) =>
  request.post(`/ui/debug-sessions/${debugId}/resume-from/${stepId}/`)
export const debugRestart = (debugId) =>
  request.post(`/ui/debug-sessions/${debugId}/restart/`)
export const debugStop = (debugId) =>
  request.post(`/ui/debug-sessions/${debugId}/stop/`)

// 统一 debug 命令端点（US-SESSION-01 PBI-01）：enter_pick/cancel_pick 拾取模式透传；
// 既有专用端点语义不变，拾取命令与 step/run 等走同一命令队列
export const debugEnterPick = (debugId, stepId) =>
  request.post(`/ui/debug-sessions/${debugId}/command/`, { action: 'enter_pick', step_id: stepId })
export const debugCancelPick = (debugId) =>
  request.post(`/ui/debug-sessions/${debugId}/command/`, { action: 'cancel_pick' })
// headless 拾取可视/点选通道（BR-7 截图回传口径）：pick_shot 拉实时画面；pick_at 画面坐标点选
export const debugPickShot = (debugId) =>
  request.post(`/ui/debug-sessions/${debugId}/command/`, { action: 'pick_shot' })
export const debugPickAt = (debugId, x, y) =>
  request.post(`/ui/debug-sessions/${debugId}/command/`, { action: 'pick_at', x, y })

// 登录态管理（US-AUTH-01）
export const getAuthProfiles = (projectId, params = {}, config = {}) =>
  request.get(`/ui/projects/${projectId}/auth-profiles/`, { ...config, params })
// 创建捕获会话；data 可带 agent（Agent id，不传=服务器本地浏览器）
export const createAuthCapture = (projectId, data) =>
  request.post(`/ui/projects/${projectId}/auth-profiles/captures/`, data)
export const getAuthCaptureStatus = (captureId) =>
  request.get(`/ui/auth-captures/${captureId}/`)
export const completeAuthCapture = (captureId) =>
  request.post(`/ui/auth-captures/${captureId}/complete/`)
export const cancelAuthCapture = (captureId) =>
  request.post(`/ui/auth-captures/${captureId}/cancel/`)
export const deleteAuthProfile = (profileId) =>
  request.delete(`/ui/auth-profiles/${profileId}/`)
export const setAuthProfileDefault = (profileId) =>
  request.post(`/ui/auth-profiles/${profileId}/set-default/`)
export const unsetAuthProfileDefault = (profileId) =>
  request.post(`/ui/auth-profiles/${profileId}/unset-default/`)
export const refreshAuthProfile = (profileId) =>
  request.post(`/ui/auth-profiles/${profileId}/refresh/`)
export const extractAuth = (sessionId, data) =>
  request.post(`/ui/record-sessions/${sessionId}/extract-auth/`, data)
export const getAuthExtractionStatus = (extractionId) =>
  request.get(`/ui/auth-extractions/${extractionId}/`)

// 步骤一键入库
export const saveStepAsElement = (stepId, data = {}) =>
  request.post(`/ui/record-steps/${stepId}/save-as-element/`, data)

// ---- 点选式元素重新拾取（US-REPAIR-02） ----

// 发起拾取：弹出干净浏览器等待点选（录制中 400；同步骤进行中/同项目并发超限 409；非项目成员 403）
// data 可带 agent（Agent id，不传=服务器本地浏览器）
export const repickStep = (stepId, data = {}) =>
  request.post(`/ui/record-steps/${stepId}/repick/`, data)

// 轮询拾取状态：waiting/picked/completed/cancelled/timeout/failed（picked 时带 picked 载荷预览）
export const getRepickStatus = (repickId) =>
  request.get(`/ui/repick/${repickId}/`)

// 确认回填（双落点）：步骤已关联元素→改库（返回影响摘要「该元素被 N 个步骤引用」）；未关联→回填步骤
export const confirmRepick = (repickId) =>
  request.post(`/ui/repick/${repickId}/confirm/`)

// 取消拾取（收口浏览器；幂等）
export const cancelRepick = (repickId) =>
  request.post(`/ui/repick/${repickId}/cancel/`)

// ---- 自愈候选留痕（US-REPAIR-03） ----

// 报告详情页拉取失败步骤的相似定位候选（仅执行期自愈失败留痕；无留痕返回空 results）
export const getReportHealCandidates = (reportId) =>
  request.get(`/ui/reports/${reportId}/heal-candidates/`)

// 一键改库：采纳候选为新主定位（旧主定位降级为候选；data={new_method,new_value,confidence,run_id}）
export const applyHealCandidate = (elementId, data) =>
  request.post(`/ui/elements/${elementId}/apply-heal-candidate/`, data)

// 生成脚本（不落盘，供预览）
export const generateScript = (sessionId, options = {}) =>
  request.post(`/ui/record-sessions/${sessionId}/generate/`, options)

// 回填脚本到用例
export const applyScript = (sessionId, data) =>
  request.post(`/ui/record-sessions/${sessionId}/apply/`, data)

// 录制后建用例（US-ENTRY-01）：命名 + 撞名阻断 + 创建用例 + 绑定
export const saveAsCase = (sessionId, data) =>
  request.post(`/ui/record-sessions/${sessionId}/save-as-case/`, data)

// 重新录制（US-ENTRY-02）：继承用例属性开新会话并绑定该用例（迭代正门）
export const rerecordCase = (caseId, data) =>
  request.post(`/ui/cases/${caseId}/rerecord/`, data)

// 按原会话配置重新开录（支持未绑定正式用例的会话）
export const rerecordRecordSession = (sessionId, data) =>
  request.post(`/ui/record-sessions/${sessionId}/rerecord/`, data)

// 放弃重录（#33）：解绑 bound_case + 清理重录试跑残留（用例来源回退历史有效会话）
export const abandonRerecord = (sessionId) =>
  request.post(`/ui/record-sessions/${sessionId}/abandon-rerecord/`)

// 试跑（US-VERIFY-01）：触发（409 时 data.data.run_id 为进行中任务）+ 轮询
export const dryRunSession = (sessionId, data) =>
  request.post(`/ui/record-sessions/${sessionId}/dry-run/`, data)

export const getDryRunStatus = (runId, config) =>
  request.get(`/ui/dry-runs/${runId}/`, config)

// 本会话最近一次试跑（状态签持久口径：刷新/重进后恢复结论；无记录 data=null）
export const getLatestDryRun = (sessionId, config) =>
  request.get(`/ui/record-sessions/${sessionId}/dry-run/latest/`, config)

// ---- AI 能力（v1.1 模块二） ----

// 获取 Provider 列表与当前配置
export const getAIProviders = () =>
  request.get('/core/ai/providers/')

// 切换 AI Provider（仅 is_staff 管理员）：payload = { current_provider, model?, base_url?, extra? }
export const switchAIProvider = (payload) =>
  request.put('/core/ai/provider/', payload)

// 提交 AI 生成任务：payload = { input_payload: { steps: [...] }, task_type?, provider_name? }
export const submitAITask = (projectId, payload) =>
  request.post('/core/ai/tasks/', { project_id: projectId, ...payload })

// 查询 AI 任务状态
export const getAITask = (taskId) =>
  request.get(`/core/ai/tasks/${taskId}/`)

// 按录制会话查最近 AI 任务（会话页重进时恢复任务卡；无任务返回 data=null）
export const getAITaskBySession = (sessionId) =>
  request.get('/core/ai/tasks/by-session/', { params: { session_id: sessionId } })

// US-AI-01：意图生成步骤草稿——提交 AI 任务（202 受理；429「生成任务排队中」等由拦截器统一提示）
// data = { project_id, task_type: 'intent_to_steps', input_payload: { intent, host, name } }
export const submitAIStepsTask = (data) =>
  request.post('/core/ai/tasks/', data)

// US-AI-01：AI 步骤草稿转正为录制会话（data={name?, host?, steps}，steps=审阅编辑后数组；409=已转正过）
export const confirmAISteps = (projectId, taskId, data) =>
  request.post(`/ui/projects/${projectId}/ai-step-tasks/${taskId}/confirm/`, data)

// ---- 测试集（US-SUITE-01） ----
// 列表/新建（后端暂无 keyword 过滤，搜索口径见列表页本地过滤）
export const getSuites = (projectId, params, config = {}) =>
  request.get(`/ui/projects/${projectId}/suites/`, { ...config, params })

export const createSuite = (projectId, data) =>
  request.post(`/ui/projects/${projectId}/suites/`, data)

// 详情（含 cases 成员；config 透传 { signal }，路由离开即取消在途拉取） / 编辑 / 删除（同项目重名 400 返回「同名测试集已存在」）
export const getSuite = (suiteId, config = {}) =>
  request.get(`/ui/suites/${suiteId}/`, { ...config })

export const updateSuite = (suiteId, data) =>
  request.patch(`/ui/suites/${suiteId}/`, data)

export const deleteSuite = (suiteId) =>
  request.delete(`/ui/suites/${suiteId}/`)

// 成员维护：批量加入返回 {added, skipped}；移除不影响历史运行
export const addSuiteCases = (suiteId, caseIds) =>
  request.post(`/ui/suites/${suiteId}/cases/`, { case_ids: caseIds })

export const removeSuiteCase = (suiteId, caseId) =>
  request.delete(`/ui/suites/${suiteId}/cases/${caseId}/`)

// 发起集运行：202 {suite_run_id, run_ids, run_no, total}；host 缺省按集环境/运行时环境解析
export const runSuite = (suiteId, host) =>
  request.post(`/ui/suites/${suiteId}/run/`, host ? { host } : {})

// 运行历史（run_no 倒序）/ 聚合详情（queued|running 时前端轮询；config 透传如 { silent: true }）
export const getSuiteRuns = (suiteId, params, config = {}) =>
  request.get(`/ui/suites/${suiteId}/runs/`, { ...config, params })

// AC3 预计耗时：历史成功报告耗时累加（无历史返回 estimated_seconds=null，不编造）
export const getSuiteEstimate = (suiteId) =>
  request.get(`/ui/suites/${suiteId}/estimate/`)

export const getSuiteRun = (suiteRunId) =>
  request.get(`/ui/suite-runs/${suiteRunId}/`)

// 集报告聚合（US-SUITE-02）：头部 + 用例矩阵分页 + 失败聚合全集；
// queued/running 返回 incomplete=true。config 透传（轮询用 { silent: true }）
export const getSuiteReport = (suiteRunId, params, config = {}) =>
  request.get(`/ui/suite-runs/${suiteRunId}/report/`, { ...config, params })

// ---- 失败修复闭环（US-SUITE-03） ----

// 影响面预览：该元素被哪些用例的哪些步骤引用（可展开到步骤）
export const getElementImpact = (elementId) =>
  request.get(`/ui/elements/${elementId}/impact/`)

// 候选定位双路：有自愈留痕返回 Top5，无留痕时服务端实时计算（params: {run_id,url}）
export const getElementCandidates = (elementId, params = {}, config = {}) =>
  request.get(`/ui/elements/${elementId}/heal-candidates/`, { ...config, params })

// 一键改库：带 expected_version 的乐观锁更新（冲突 409 回传最新快照）
export const updateElementLocator = (elementId, data) =>
  request.post(`/ui/elements/${elementId}/update-locator/`, data)

// 元素级手动拾取（无候选兜底）：返回 {repick_id}，轮询复用 getRepickStatus
// data 可带 agent（Agent id，不传=服务器本地浏览器）
export const repickElement = (elementId, data = {}) =>
  request.post(`/ui/elements/${elementId}/repick/`, data)

// 批量拾取：勾选失败步骤 → 按登录态拆批 → Agent 点选
export const createBatchPick = (suiteRunId, data) =>
  request.post(`/ui/suite-runs/${suiteRunId}/batch-pick/`, data)

export const getBatchPick = (taskId, config = {}) =>
  request.get(`/ui/batch-pick/${taskId}/`, config)

export const confirmBatchPick = (taskId) =>
  request.post(`/ui/batch-pick/${taskId}/confirm/`)

export const resumeBatchPick = (taskId) =>
  request.post(`/ui/batch-pick/${taskId}/resume/`)

export const cancelBatchPick = (taskId) =>
  request.post(`/ui/batch-pick/${taskId}/cancel/`)

// ---- 测试计划（US-PLAN-01） ----

// 列表（分页；行内含 stage_count 与最近运行四项注解字段；config 透传 { signal }，路由离开即取消在途拉取）
export const getPlans = (projectId, params, config = {}) =>
  request.get(`/ui/projects/${projectId}/plans/`, { ...config, params })

// 新建（body {name, goal}；同项目重名 400「同名计划已存在」）
export const createPlan = (projectId, data) =>
  request.post(`/ui/projects/${projectId}/plans/`, data)

// 详情（含有序 stages；config 透传 { signal }，路由离开即取消在途拉取）/ 编辑（仅 draft，否则 409）/ 删除（active 409 请先归档）
export const getPlan = (planId, config = {}) =>
  request.get(`/ui/plans/${planId}/`, { ...config })

export const updatePlan = (planId, data) =>
  request.patch(`/ui/plans/${planId}/`, data)

export const deletePlan = (planId) =>
  request.delete(`/ui/plans/${planId}/`)

// 状态机单向 draft→active→archived：激活校验失败 400 且 data.errors 为问题清单
export const activatePlan = (planId) =>
  request.post(`/ui/plans/${planId}/activate/`)

export const archivePlan = (planId) =>
  request.post(`/ui/plans/${planId}/archive/`)

// 复制为新草稿（active/archived 只读时唯一的迭代入口）
export const duplicatePlan = (planId) =>
  request.post(`/ui/plans/${planId}/duplicate/`)

// 阶段增删改：suite_id 必填、gate_rule 三档（strict/manual/auto）、name 可省（后端取集名）
export const addPlanStage = (planId, data) =>
  request.post(`/ui/plans/${planId}/stages/`, data)

export const updatePlanStage = (planId, stageId, data) =>
  request.patch(`/ui/plans/${planId}/stages/${stageId}/`, data)

export const deletePlanStage = (planId, stageId) =>
  request.delete(`/ui/plans/${planId}/stages/${stageId}/`)

// 拖拽重排（stage_ids 为新顺序全量，返回重排后的 stages）
export const reorderPlanStages = (planId, stageIds) =>
  request.post(`/ui/plans/${planId}/stages/reorder/`, { stage_ids: stageIds })

// 运行历史（只读分页，run_no 倒序；写入归 US-PLAN-02/03）
export const getPlanRuns = (planId, params) =>
  request.get(`/ui/plans/${planId}/runs/`, { params })

// ---- 计划执行（US-PLAN-02） ----

// 启动一轮计划（仅 active；已有 running/paused 时后端 409）
export const startPlan = (planId) =>
  request.post(`/ui/plans/${planId}/start/`)

// 运行进度快照（含 plan_run/plan/stages/gate_pending；轮询传 { silent: true }）
export const getPlanRun = (planRunId, config = {}) =>
  request.get(`/ui/plan-runs/${planRunId}/`, config)

// 人工门禁放行（仅 paused；非 paused 后端 409，返回最新进度快照）
export const continuePlanRun = (planRunId) =>
  request.post(`/ui/plan-runs/${planRunId}/continue/`)

// ---- 计划门禁动作与验收报告（US-PLAN-03） ----

// 重跑当前阶段失败/阻断用例（仅 paused；202 {suite_run_id, run_no, total}，已有重跑在跑 409）
export const retryFailedPlanRun = (planRunId) =>
  request.post(`/ui/plan-runs/${planRunId}/retry-failed/`)

// 带条件继续：把失败项标记为已知问题后放行（body {known_issue_case_ids}；缺项/多项后端 400）
export const continueConditionalPlanRun = (planRunId, caseIds) =>
  request.post(`/ui/plan-runs/${planRunId}/continue-conditional/`, { known_issue_case_ids: caseIds })

// 终止本轮执行（running/paused 可终止；已在跑的用例结果仅作历史，不再推进阶段）
export const abortPlanRun = (planRunId) =>
  request.post(`/ui/plan-runs/${planRunId}/abort/`)

// 验收报告（阶段合并概览 + 用例明细分页；incomplete=true 表示计划未结束、非最终结论）
export const getPlanReport = (planRunId, params) =>
  request.get(`/ui/plan-runs/${planRunId}/report/`, { params })

// 验收报告导出（word|pdf）：服务端同步生成，返回 Blob，60s 超时
export const exportPlanReport = (planRunId, format) =>
  request.get(`/ui/plan-runs/${planRunId}/export/`, {
    params: { format },
    responseType: 'blob',
    timeout: 60000,
  })

// ---- 项目文件与文件产物（PR-3） ----

// 项目文件列表（data {files:[{name,size,mtime}], usage, quota}，usage/quota 为字节数）
export const getProjectFiles = (projectId) =>
  request.get(`/ui/projects/${projectId}/files/`)

// 上传项目文件（multipart 字段名 file；413 分 file_too_large / quota_exceeded，由调用方给配额文案）
export const uploadProjectFile = (projectId, file) => {
  const formData = new FormData()
  formData.append('file', file)
  return request.post(`/ui/projects/${projectId}/files/`, formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 60000,
  })
}

// 删除项目文件（<path:name> 路由；文件名白名单限 ASCII，编码兜底特殊字符）
export const deleteProjectFile = (projectId, name) =>
  request.delete(`/ui/projects/${projectId}/files/${encodeURIComponent(name)}/`)

// 会话文件产物（data {results:[{id,name,size,sha256,ref,action,skipped,reason,created_at}], count}）
export const getSessionFileArtifacts = (sessionId) =>
  request.get(`/ui/record-sessions/${sessionId}/file-artifacts/`)

// 产物下载绝对地址（ref 形如 downloads/<sid>/<file>；文件过期清理后 410）
export const getArtifactUrl = (projectId, artifactRef) =>
  `/api/v1/ui/projects/${projectId}/artifacts/${artifactRef}/`

// 产物下载（返回 Blob；silent 让 410 由调用方提示「产物已过期清理」）
export const downloadArtifact = (projectId, artifactRef) =>
  request.get(`/ui/projects/${projectId}/artifacts/${artifactRef}/`, {
    responseType: 'blob',
    timeout: 60000,
    silent: true,
  })

// ---- US-METRICS-02：大报表（数据面来自 US-METRICS-01 指标接口族）----
// 首屏/切档：一次拉取五区块（C-1）
export const getMetricsDashboard = (projectId, days) =>
  request.get(`/ui/projects/${projectId}/metrics/dashboard/`, { params: { days } })

// 趋势局部刷新（C-2）：suiteId 有值时叠加该测试集
export const getMetricsTrend = (projectId, days, suiteId) =>
  request.get(`/ui/projects/${projectId}/metrics/trend/`, {
    params: { days, ...(suiteId ? { suite_id: suiteId } : {}) },
  })

export const getMetricsMatrix = (projectId, days) =>
  request.get(`/ui/projects/${projectId}/metrics/matrix/`, { params: { days } })

export const getMetricsHealth = (projectId, days) =>
  request.get(`/ui/projects/${projectId}/metrics/health/`, { params: { days } })

export const getMetricsStability = (projectId, days) =>
  request.get(`/ui/projects/${projectId}/metrics/stability/`, { params: { days } })

// 手动回填（A-1）：同步重算，按钮需 loading 禁用
export const aggregateMetrics = (projectId) =>
  request.post(`/ui/projects/${projectId}/metrics/aggregate/`)

// US-NAV-02 B2：全局工作台近期执行（仅当前用户 + 可访问项目）
export const getMyRecentRuns = (config = {}) =>
  request.get('/ui/my/recent-runs/', config)
