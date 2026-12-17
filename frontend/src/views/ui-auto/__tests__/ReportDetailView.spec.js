import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createRouter, createWebHistory } from 'vue-router'
import ElementPlus, { ElMessage, ElMessageBox } from 'element-plus'

import ReportDetailView from '../ReportDetailView.vue'
import ReportTimeline from '@/components/ui-auto/ReportTimeline.vue'
import { exportReportWord } from '@/api/uiAuto'

const mocks = vi.hoisted(() => ({
  detail: {
    data: {
      id: 9, case: 5, case_name: '登录流程', host: 'https://example.com', status: 'success',
      total: 3, passed: 3, failed: 0,
      started_at: '2026-09-16T10:00:00', finished_at: '2026-09-16T10:01:00',
      run_pid: 4321, html_path: 'project_1/run_9.html', html_url: '/api/v1/ui/reports/9/html/',
    },
  },
}))

vi.mock('@/api/uiAuto', () => ({
  getReportDetail: vi.fn().mockResolvedValue(structuredClone(mocks.detail)),
  exportReportWord: vi.fn().mockResolvedValue(new Blob(['docx-content'])),
  getCase: vi.fn().mockResolvedValue({ data: { id: 5, auth_profile: 42 } }),
  // #77：用例列表行（来源会话注解来源；默认空，各用例按需覆盖）
  getCases: vi.fn().mockResolvedValue({ data: { results: [], total: 0 } }),
  getReportHtml: vi.fn().mockResolvedValue('<html><body>全部通过</body></html>'),
  refreshAuthProfile: vi.fn(),
  getAuthExtractionStatus: vi.fn().mockResolvedValue({ data: { status: 'success', error: '' } }),
  // US-REPAIR-03：自愈候选（默认无留痕；各用例按需覆盖）
  getReportHealCandidates: vi.fn().mockResolvedValue({ data: { results: [] } }),
  applyHealCandidate: vi.fn().mockResolvedValue({ message: '', data: { affected_steps: 0 } }),
  runCase: vi.fn().mockResolvedValue({ message: '已提交执行', data: { run_id: 55 } }),
  // #50：终止执行（默认成功；各用例按需覆盖拒绝）
  abortRun: vi.fn().mockResolvedValue({ message: '已终止执行', data: { run_id: 9, status: 'failed' } }),
  // US-REPORT-01：时间线（默认有步骤流；各用例按需覆盖 has_trace=false/拒绝）
  getReportTimeline: vi.fn().mockResolvedValue({
    data: {
      has_trace: true,
      steps: [
        { seq: 1, action: 'open', target: 'https://example.com/login', result: '已打开登录页', ok: true, screenshot: 'reports/run_9/screenshots/step_001.png', time: '10:00:00' },
        { seq: 2, action: 'click', target: '#submit', result: '点击成功', ok: true, screenshot: 'reports/run_9/screenshots/step_002.png', time: '10:00:02' },
      ],
    },
  }),
}))

const testRouter = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/ui-auto/projects/:projectId/reports/:reportId/detail', component: ReportDetailView },
    { path: '/ui-auto/projects/:projectId/reports', component: { template: '<div>reports</div>' } },
    { path: '/ui-auto/projects/:projectId/auth-profiles', component: { template: '<div>auth</div>' } },
    // #77：「去修链」跳转目标（来源录制会话页）
    { path: '/ui-auto/projects/:projectId/record-sessions/:sessionId', component: { template: '<div>session</div>' } },
  ],
})

const mountView = async () => {
  await testRouter.push('/ui-auto/projects/1/reports/9/detail')  // 等待本次导航完成再挂载（isReady 仅覆盖首次就绪，前序用例跳走后会竞态）
  await testRouter.isReady()
  const wrapper = mount(ReportDetailView, { global: { plugins: [testRouter, ElementPlus] } })
  await flushPromises()
  return wrapper
}

describe('ReportDetailView 导出能力（A5 补齐）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('有 html_url 时渲染「下载 HTML 报告」链接且 href 正确', async () => {
    const wrapper = await mountView()
    const link = wrapper.find('a[download]')
    expect(link.exists()).toBe(true)
    expect(link.attributes('href')).toBe('/api/v1/ui/reports/9/html/')
    expect(link.text()).toContain('下载 HTML 报告')
  })

  it('点击「导出 Word 报告」以 reportId 调用 exportReportWord 并触发下载（按条导出，非汇总）', async () => {
    const createUrlSpy = vi.fn().mockReturnValue('blob:mock-url')
    const revokeSpy = vi.fn()
    global.URL.createObjectURL = createUrlSpy
    global.URL.revokeObjectURL = revokeSpy
    const wrapper = await mountView()
    const btn = wrapper.findAll('button').find((b) => b.text().includes('导出 Word 报告'))
    expect(btn).toBeTruthy()
    await btn.trigger('click')
    await flushPromises()
    expect(exportReportWord).toHaveBeenCalledWith(9)
    expect(createUrlSpy).toHaveBeenCalled()
    expect(revokeSpy).toHaveBeenCalledWith('blob:mock-url')
  })

  it('无 html_url 时不显示下载链接（空态不报错）', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValueOnce({
      data: { ...structuredClone(mocks.detail.data), html_url: '' },
    })
    const wrapper = await mountView()
    expect(wrapper.find('a[download]').exists()).toBe(false)
    expect(wrapper.text()).toContain('暂无 HTML 报告内容')
  })
  it('失败报告展示 error_info.message 失败原因（无 HTML 报告也能看到原因）', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValueOnce({
      data: {
        ...structuredClone(mocks.detail.data),
        status: 'failed', passed: 0, failed: 3, html_url: '',
        error_info: { reason: 'other', message: '客户端进程已退出（exit_code=1）但未回传执行结果' },
      },
    })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('失败原因')
    expect(wrapper.text()).toContain('未回传执行结果')
  })

  it('成功报告不渲染失败原因块', async () => {
    const wrapper = await mountView()
    expect(wrapper.text()).not.toContain('失败原因')
  })
})

describe('ReportDetailView 技术诊断与不存在空态（US-NAV-04）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('技术诊断默认折叠，展开后展示 run_pid 与原始 html_path 链接', async () => {
    const wrapper = await mountView()
    const item = wrapper.find('.diagnostic-card .el-collapse-item')
    expect(item.classes()).not.toContain('is-active')
    await item.find('.el-collapse-item__header').trigger('click')
    await flushPromises()
    expect(item.classes()).toContain('is-active')
    const content = item.find('.el-collapse-item__content')
    expect(content.text()).toContain('4321')
    const link = content.find('a')
    expect(link.text()).toBe('project_1/run_9.html')
    expect(link.attributes('href')).toBe('/api/v1/ui/reports/9/html/')
    expect(link.attributes('target')).toBe('_blank')
  })

  it('详情加载失败时展示报告不存在而非空白元信息卡', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockRejectedValueOnce({ response: { status: 404 } })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('报告不存在')
    expect(wrapper.find('.meta-card').exists()).toBe(false)
    expect(wrapper.find('.diagnostic-card').exists()).toBe(false)
  })

  it('500 显示加载失败和重试入口，重试成功后恢复详情', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockRejectedValueOnce({ response: { status: 500 } })
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('报告加载失败')
    expect(wrapper.text()).not.toContain('报告不存在')
    expect(wrapper.find('.meta-card').exists()).toBe(false)
    const retry = wrapper.findAll('button').find((button) => button.text() === '重试')
    expect(retry).toBeTruthy()
    await retry.trigger('click')
    await flushPromises()
    expect(getReportDetail).toHaveBeenCalledTimes(2)
    expect(wrapper.find('.meta-card').exists()).toBe(true)
  })

  it('网络错误显示加载失败而非报告不存在', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockRejectedValueOnce(new Error('Network Error'))
    const wrapper = await mountView()
    expect(wrapper.text()).toContain('报告加载失败')
    expect(wrapper.text()).not.toContain('报告不存在')
    expect(wrapper.findAll('button').some((button) => button.text() === '重试')).toBe(true)
  })
})

describe('ReportDetailView 登录态失效刷新（US-AUTH-02）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  // 失败报告（auth_inject 失败场景：failed=1 + HTML 含「登录态失效」标记）
  const mockFailedAuthReport = async () => {
    const { getReportDetail, getReportHtml } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValueOnce({
      data: { ...structuredClone(mocks.detail.data), status: 'failed', total: 1, passed: 0, failed: 1 },
    })
    getReportHtml.mockResolvedValueOnce(
      '<html><body>auth_inject 失败: 登录态失效——首次导航被重定向回登录页</body></html>')
  }

  it('报告含「登录态失效」步骤错误时显示刷新入口，点击以用例绑定的 profile id 调 refreshAuthProfile', async () => {
    const { getCase, refreshAuthProfile } = await import('@/api/uiAuto')
    await mockFailedAuthReport()
    refreshAuthProfile.mockResolvedValueOnce({
      code: 0, message: '一键重放刷新已启动', data: { mode: 'replay', extraction_id: 77 },
    })
    const wrapper = await mountView()
    const btn = wrapper.findAll('button').find((b) => b.text().includes('刷新登录态'))
    expect(btn).toBeTruthy()
    expect(getCase).toHaveBeenCalledWith(5)  // report.case 为 id，拉用例详情取 auth_profile
    await btn.trigger('click')
    await flushPromises()
    expect(refreshAuthProfile).toHaveBeenCalledWith(42)
    expect(wrapper.text()).toContain('一键重放刷新进行中')
    wrapper.unmount()  // 清轮询定时器
  })

  it('replay 模式轮询提取状态至 success 后提示「登录态已刷新，重新执行即可生效」', async () => {
    const { getAuthExtractionStatus, refreshAuthProfile } = await import('@/api/uiAuto')
    await mockFailedAuthReport()
    refreshAuthProfile.mockResolvedValueOnce({
      code: 0, message: '一键重放刷新已启动', data: { mode: 'replay', extraction_id: 77 },
    })
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountView()
    vi.useFakeTimers()  // 点击前切假时钟：轮询 interval 注册到假时钟上
    const btn = wrapper.findAll('button').find((b) => b.text().includes('刷新登录态'))
    await btn.trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(2100)
    expect(getAuthExtractionStatus).toHaveBeenCalledWith(77)
    expect(successSpy).toHaveBeenCalledWith('登录态已刷新，重新执行即可生效')
    wrapper.unmount()
    vi.useRealTimers()
  })

  it('manual 模式弹引导框，确认后跳转登录态管理页', async () => {
    const { refreshAuthProfile } = await import('@/api/uiAuto')
    await mockFailedAuthReport()
    refreshAuthProfile.mockResolvedValueOnce({
      code: 0, message: '该登录态无来源会话，请经半自动捕获手工刷新',
      data: { mode: 'manual', profile: { id: 42 } },
    })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()
    const btn = wrapper.findAll('button').find((b) => b.text().includes('刷新登录态'))
    await btn.trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledOnce()
    expect(confirmSpy.mock.calls[0][0]).toContain('无来源会话')
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/auth-profiles')
    wrapper.unmount()
  })

  it('失败报告但无「登录态失效」标记时不展示刷新入口', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValueOnce({
      data: { ...structuredClone(mocks.detail.data), status: 'failed', total: 1, passed: 0, failed: 1 },
    })
    const wrapper = await mountView()
    expect(wrapper.find('.auth-alert').exists()).toBe(false)
    expect(wrapper.findAll('button').some((b) => b.text().includes('刷新登录态'))).toBe(false)
  })
})

describe('ReportDetailView 自愈候选（US-REPAIR-03）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  // 一条执行期自愈失败留痕：元素 #7 登录按钮，两个相似候选 + 失败现场图
  const healRecord = {
    id: 31, element_id: 7, element_name: '登录按钮',
    old_method: 'xpath', old_value: '//button[@id="login"]',
    candidates: [
      { method: 'css', value: '#login-btn', similarity: 0.92 },
      { method: 'xpath', value: '//button[text()="登录"]', similarity: 0.81 },
    ],
    confidence: 0.92, screenshot_b64: 'aGVsbG8=', created_at: '2026-09-16T10:00:30',
    applied_at: null, applied_by: '',
  }

  it('有留痕时渲染自愈候选卡（元素名/原定位/相似度/失败现场图/一键改库/引导文案）', async () => {
    const { getReportHealCandidates } = await import('@/api/uiAuto')
    getReportHealCandidates.mockResolvedValueOnce({ data: { results: [structuredClone(healRecord)] } })
    const wrapper = await mountView()
    expect(getReportHealCandidates).toHaveBeenCalledWith(9)
    const card = wrapper.find('.heal-card')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('登录按钮')
    expect(card.text()).toContain('xpath=//button[@id="login"]')
    expect(card.text()).toContain('css=#login-btn')
    expect(card.text()).toContain('相似度 92%')
    expect(card.text()).toContain('相似度 81%')
    expect(card.text()).toContain('重新拾取')
    expect(card.text()).toContain('元素库')
    const img = card.find('.heal-shot img')
    expect(img.exists()).toBe(true)
    expect(img.attributes('src')).toBe('data:image/png;base64,aGVsbG8=')
    expect(card.findAll('button').filter((b) => b.text() === '一键改库')).toHaveLength(2)
  })

  it('一键改库：调 applyHealCandidate，成功弹影响摘要（含重跑按钮），确认后调 runCase 且该留痕就地标记已采纳', async () => {
    const { applyHealCandidate, getReportHealCandidates, runCase } = await import('@/api/uiAuto')
    getReportHealCandidates.mockResolvedValueOnce({ data: { results: [structuredClone(healRecord)] } })
    applyHealCandidate.mockResolvedValueOnce({ message: '元素定位已改库', data: { affected_steps: 3 } })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountView()
    const btn = wrapper.find('.heal-card').findAll('button').find((b) => b.text() === '一键改库')
    await btn.trigger('click')
    await flushPromises()
    // run_id 即本报告 id（HealCandidate.run → TestReport）；confidence 取候选相似度
    expect(applyHealCandidate).toHaveBeenCalledWith(7, {
      new_method: 'css', new_value: '#login-btn', confidence: 0.92, run_id: 9,
    })
    expect(confirmSpy).toHaveBeenCalledOnce()
    expect(confirmSpy.mock.calls[0][0]).toBe('已更新元素「登录按钮」主定位，该元素被 3 个步骤引用')
    expect(confirmSpy.mock.calls[0][1]).toBe('改库成功')
    expect(confirmSpy.mock.calls[0][2].confirmButtonText).toBe('重跑该用例')
    await flushPromises()  // confirm 回调：以报告执行环境 host 重跑该用例
    expect(runCase).toHaveBeenCalledWith(5, 'https://example.com')
    expect(successSpy).toHaveBeenCalledWith(expect.stringContaining('已提交重跑'))
    // #44：改库成功后该条留痕不消失——就地灰显标记已采纳 + 按钮禁用（刷新由后端 applied_at 维持）
    const card = wrapper.find('.heal-card')
    expect(card.exists()).toBe(true)
    expect(card.find('.heal-item').classes()).toContain('heal-item--applied')
    expect(card.text()).toContain('已采纳')
    const btns = card.findAll('button').filter((b) => b.text() === '一键改库')
    expect(btns.length).toBe(2)
    btns.forEach((b) => expect(b.attributes('disabled')).toBeDefined())
    wrapper.unmount()
  })

  it('#44：后端返回已采纳留痕（applied_at 非空）→ 卡片灰显 + 已采纳徽章 + 按钮禁用 + 不再弹改库', async () => {
    const { applyHealCandidate, getReportHealCandidates } = await import('@/api/uiAuto')
    const appliedRecord = {
      ...structuredClone(healRecord),
      applied_at: '2026-10-09T03:00:00', applied_by: 'tester',
    }
    getReportHealCandidates.mockResolvedValueOnce({ data: { results: [appliedRecord] } })
    const wrapper = await mountView()
    const card = wrapper.find('.heal-card')
    expect(card.exists()).toBe(true)
    expect(card.find('.heal-item').classes()).toContain('heal-item--applied')
    expect(card.text()).toContain('已采纳（tester）')
    expect(card.text()).not.toContain('候选都不合适')  // 已采纳卡片不再展示改库引导
    const btns = card.findAll('button').filter((b) => b.text() === '一键改库')
    expect(btns.length).toBe(2)
    btns.forEach((b) => expect(b.attributes('disabled')).toBeDefined())
    await btns[0].trigger('click')  // 禁用态点击不发起请求
    await flushPromises()
    expect(applyHealCandidate).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('改库接口失败时留痕保留且不弹影响摘要（拦截器统一提示）', async () => {
    const { applyHealCandidate, getReportHealCandidates } = await import('@/api/uiAuto')
    getReportHealCandidates.mockResolvedValueOnce({ data: { results: [structuredClone(healRecord)] } })
    applyHealCandidate.mockRejectedValueOnce(Object.assign(new Error('元素不存在'), { __handled: true }))
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm')
    const wrapper = await mountView()
    const btn = wrapper.find('.heal-card').findAll('button').find((b) => b.text() === '一键改库')
    await btn.trigger('click')
    await flushPromises()
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(wrapper.find('.heal-card').exists()).toBe(true)
    wrapper.unmount()
  })

  it('无留痕（空 results）不渲染自愈候选卡', async () => {
    const { getReportHealCandidates } = await import('@/api/uiAuto')
    const wrapper = await mountView()
    expect(getReportHealCandidates).toHaveBeenCalledWith(9)
    expect(wrapper.find('.heal-card').exists()).toBe(false)
  })

  it('拉取候选接口失败时静默不渲染卡片（不额外弹错误）', async () => {
    const { getReportHealCandidates } = await import('@/api/uiAuto')
    getReportHealCandidates.mockRejectedValueOnce(Object.assign(new Error('请求异常'), { __handled: true }))
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    const wrapper = await mountView()
    expect(wrapper.find('.heal-card').exists()).toBe(false)
    expect(errorSpy).not.toHaveBeenCalled()
  })

  // US-REPAIR-04：排序依据透明度（stats 历史统计小字）
  it('有 stats 的候选显示成功率/人工采纳/权重小字；stats=null（冷启动）不显示排序依据行', async () => {
    const { getReportHealCandidates } = await import('@/api/uiAuto')
    const record = structuredClone(healRecord)
    record.candidates[0].stats = { success: 7, fail: 3, manual: 2, samples: 10, rate: 0.7, weight: 1.4 }
    record.candidates[1].stats = null
    getReportHealCandidates.mockResolvedValueOnce({ data: { results: [record] } })
    const wrapper = await mountView()
    const cands = wrapper.findAll('.heal-cand')
    expect(cands).toHaveLength(2)
    const stats0 = cands[0].find('.cand-stats')
    expect(stats0.exists()).toBe(true)
    expect(stats0.text()).toContain('成功率 7/10')
    expect(stats0.text()).toContain('人工采纳 2 次')
    expect(stats0.text()).toContain('权重 1.4')
    expect(stats0.text()).not.toContain('样本不足')  // samples=10 充足
    expect(cands[1].find('.cand-stats').exists()).toBe(false)  // null 不显示
    wrapper.unmount()
  })

  it('样本不足标记：samples=0 或（samples<3 且 manual=0）追加「样本不足」，manual>0 不追加', async () => {
    const { getReportHealCandidates } = await import('@/api/uiAuto')
    const record = structuredClone(healRecord)
    record.candidates = [
      { method: 'css', value: '#a', similarity: 0.9, stats: { success: 0, fail: 0, manual: 0, samples: 0, rate: 0, weight: 1 } },
      { method: 'css', value: '#b', similarity: 0.8, stats: { success: 1, fail: 1, manual: 0, samples: 2, rate: 0.5, weight: 1.1 } },
      { method: 'css', value: '#c', similarity: 0.7, stats: { success: 1, fail: 1, manual: 1, samples: 2, rate: 0.5, weight: 1.2 } },
    ]
    getReportHealCandidates.mockResolvedValueOnce({ data: { results: [record] } })
    const wrapper = await mountView()
    const statsLines = wrapper.findAll('.cand-stats')
    expect(statsLines).toHaveLength(3)
    expect(statsLines[0].text()).toContain('成功率 0/0')
    expect(statsLines[0].find('.cand-low').exists()).toBe(true)
    expect(statsLines[0].text()).toContain('样本不足')
    expect(statsLines[1].find('.cand-low').exists()).toBe(true)  // samples=2 且 manual=0
    expect(statsLines[2].find('.cand-low').exists()).toBe(false)  // samples=2 但人工采纳过
    wrapper.unmount()
  })

  it('候选数组保持服务端下发序（相似度×权重加权序），前端不按相似度重排', async () => {
    const { getReportHealCandidates } = await import('@/api/uiAuto')
    const record = structuredClone(healRecord)
    // 服务端加权序：低相似度+高权重排在前；若前端误按相似度排序则顺序反转
    record.candidates = [
      { method: 'xpath', value: '//button[text()="登录"]', similarity: 0.81, stats: { success: 9, fail: 1, manual: 4, samples: 10, rate: 0.9, weight: 2 } },
      { method: 'css', value: '#login-btn', similarity: 0.92, stats: null },
    ]
    getReportHealCandidates.mockResolvedValueOnce({ data: { results: [record] } })
    const wrapper = await mountView()
    const locators = wrapper.findAll('.cand-locator').map((n) => n.text())
    expect(locators).toEqual(['xpath=//button[text()="登录"]', 'css=#login-btn'])
    wrapper.unmount()
  })

  it('改库请求在途时切到别的报告：A 的迟到响应不得改 B 的候选、不弹成功框、不重跑 B', async () => {
    const { applyHealCandidate, getReportDetail, getReportHealCandidates, runCase } = await import('@/api/uiAuto')
    getReportDetail.mockReset().mockImplementation((id) => Promise.resolve({
      data: {
        ...structuredClone(mocks.detail.data), id, case: id === 9 ? 5 : 6,
        case_name: id === 9 ? '登录流程' : '报告 B 用例',
        host: id === 9 ? 'https://example.com' : 'https://b.example.com',
      },
    }))
    getReportHealCandidates.mockReset().mockImplementation((id) => Promise.resolve({
      data: { results: id === 9 ? [structuredClone(healRecord)] : [] },
    }))
    applyHealCandidate.mockReset()
    runCase.mockReset().mockResolvedValue({ message: '已提交执行', data: { run_id: 55 } })
    let release
    const pending = new Promise((resolve) => { release = resolve })
    applyHealCandidate.mockReturnValueOnce(pending)
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('cancel')
    const wrapper = await mountView()
    expect(getReportHealCandidates).toHaveBeenCalledWith(9)

    const btn = wrapper.find('.heal-card').findAll('button').find((b) => b.text() === '一键改库')
    await btn.trigger('click')
    await flushPromises()

    await testRouter.push('/ui-auto/projects/1/reports/10/detail')
    await flushPromises()

    release({ message: '元素定位已改库', data: { affected_steps: 3 } })
    await flushPromises()

    expect(applyHealCandidate).toHaveBeenCalledWith(7, expect.objectContaining({ run_id: 9 }))
    expect(confirmSpy).not.toHaveBeenCalled()
    expect(runCase).not.toHaveBeenCalled()
    expect(wrapper.find('.heal-item--applied').exists()).toBe(false)
    wrapper.unmount()
  })

  it('改库请求在途时卸载：迟到响应不得弹成功框、不得发起重跑', async () => {
    const { applyHealCandidate, getReportHealCandidates, runCase } = await import('@/api/uiAuto')
    getReportHealCandidates.mockReset()
    applyHealCandidate.mockReset()
    runCase.mockReset().mockResolvedValue({ message: '已提交执行', data: { run_id: 55 } })
    let release
    const pending = new Promise((resolve) => { release = resolve })
    applyHealCandidate.mockReturnValueOnce(pending)
    getReportHealCandidates.mockResolvedValue({ data: { results: [structuredClone(healRecord)] } })
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const wrapper = await mountView()

    const btn = wrapper.find('.heal-card').findAll('button').find((b) => b.text() === '一键改库')
    await btn.trigger('click')
    await flushPromises()

    wrapper.unmount()
    release({ message: '元素定位已改库', data: { affected_steps: 3 } })
    await flushPromises()

    expect(confirmSpy).not.toHaveBeenCalled()
    expect(runCase).not.toHaveBeenCalled()
  })

})

describe('ReportDetailView 时间线回看（US-REPORT-01）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  // 报告卡头部唯一 el-radio-group = 步骤表/时间线切换；按 class 精确取
  const viewSwitch = (wrapper) =>
    wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((g) => g.classes().includes('report-view-switch'))

  it('默认步骤表视图：iframe 渲染且不拉取时间线', async () => {
    const { getReportTimeline } = await import('@/api/uiAuto')
    const wrapper = await mountView()
    expect(viewSwitch(wrapper)).toBeTruthy()
    expect(wrapper.find('iframe.report-iframe').exists()).toBe(true)
    expect(wrapper.findComponent(ReportTimeline).exists()).toBe(false)
    expect(getReportTimeline).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('报告 iframe 随主题拼参：深色 ?theme=dark，浅色原样（US-VIEW-05 审核追加）', async () => {
    const { resolvedTheme } = await import('@/utils/theme')
    resolvedTheme.value = 'light'
    const wrapper = await mountView()
    expect(wrapper.find('iframe.report-iframe').attributes('src')).toBe('/api/v1/ui/reports/9/html/')
    resolvedTheme.value = 'dark'
    await flushPromises()
    expect(wrapper.find('iframe.report-iframe').attributes('src')).toBe('/api/v1/ui/reports/9/html/?theme=dark')
    resolvedTheme.value = 'light'
    wrapper.unmount()
  })


  it('切到时间线才调 getReportTimeline 并渲染时间线组件（steps/reportId 透传）', async () => {
    const { getReportTimeline } = await import('@/api/uiAuto')
    const wrapper = await mountView()
    viewSwitch(wrapper).vm.$emit('update:modelValue', 'timeline')
    await flushPromises()
    expect(getReportTimeline).toHaveBeenCalledWith(9)
    expect(wrapper.find('iframe.report-iframe').exists()).toBe(false)
    const timeline = wrapper.findComponent(ReportTimeline)
    expect(timeline.exists()).toBe(true)
    expect(timeline.props('reportId')).toBe(9)
    expect(timeline.props('steps')).toHaveLength(2)
    expect(wrapper.text()).toContain('#submit')
    wrapper.unmount()
  })

  it('has_trace=false 显示降级提示且可切回步骤表', async () => {
    const { getReportTimeline } = await import('@/api/uiAuto')
    getReportTimeline.mockResolvedValueOnce({ data: { has_trace: false, steps: [] } })
    const wrapper = await mountView()
    viewSwitch(wrapper).vm.$emit('update:modelValue', 'timeline')
    await flushPromises()
    expect(wrapper.findComponent(ReportTimeline).exists()).toBe(false)
    expect(wrapper.text()).toContain('该报告无时间线数据（历史报告或未开埋点）')
    // 切回步骤表：iframe 恢复，降级提示消失
    viewSwitch(wrapper).vm.$emit('update:modelValue', 'steps')
    await flushPromises()
    expect(wrapper.find('iframe.report-iframe').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('该报告无时间线数据')
    wrapper.unmount()
  })

  it('拉取失败静默回步骤表视图，再次切换可重试', async () => {
    const { getReportTimeline } = await import('@/api/uiAuto')
    getReportTimeline.mockRejectedValueOnce(Object.assign(new Error('请求异常'), { __handled: true }))
    const errorSpy = vi.spyOn(ElMessage, 'error').mockImplementation(() => {})
    const wrapper = await mountView()
    viewSwitch(wrapper).vm.$emit('update:modelValue', 'timeline')
    await flushPromises()
    expect(errorSpy).not.toHaveBeenCalled()  // 静默（拦截器已统一提示）
    expect(wrapper.findComponent(ReportTimeline).exists()).toBe(false)
    expect(wrapper.find('iframe.report-iframe').exists()).toBe(true)
    // 再次切时间线重试：默认 mock 成功，时间线渲染
    viewSwitch(wrapper).vm.$emit('update:modelValue', 'timeline')
    await flushPromises()
    expect(getReportTimeline).toHaveBeenCalledTimes(2)
    expect(wrapper.findComponent(ReportTimeline).exists()).toBe(true)
    wrapper.unmount()
  })
})


describe('ReportDetailView 终止执行（#50）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  // 进行态报告（无 HTML 报告内容，避免 iframe 干扰断言）
  const mockActiveReport = async (status) => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValueOnce({
      data: { ...structuredClone(mocks.detail.data), status, html_url: '' },
    })
  }

  it('running 报告显示「终止执行」：确认后调 abortRun、提示成功并刷新报告', async () => {
    const { abortRun, getReportDetail } = await import('@/api/uiAuto')
    await mockActiveReport('running')
    const confirmSpy = vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
    const successSpy = vi.spyOn(ElMessage, 'success').mockImplementation(() => {})
    const wrapper = await mountView()
    const btn = wrapper.findAll('button').find((b) => b.text().includes('终止执行'))
    expect(btn).toBeTruthy()
    await btn.trigger('click')
    await flushPromises()
    expect(confirmSpy).toHaveBeenCalledOnce()
    expect(confirmSpy.mock.calls[0][0]).toContain('浏览器进程将被强制结束')
    expect(abortRun).toHaveBeenCalledWith(9)
    expect(successSpy).toHaveBeenCalledWith('已终止执行')
    expect(getReportDetail).toHaveBeenCalledTimes(2)  // 初次加载 + 终止成功后刷新
    wrapper.unmount()
  })

  it('queued 报告同样显示「终止执行」按钮', async () => {
    await mockActiveReport('queued')
    const wrapper = await mountView()
    expect(wrapper.findAll('button').some((b) => b.text().includes('终止执行'))).toBe(true)
    wrapper.unmount()
  })

  it('取消确认不调用 abortRun', async () => {
    const { abortRun } = await import('@/api/uiAuto')
    await mockActiveReport('running')
    vi.spyOn(ElMessageBox, 'confirm').mockRejectedValue('cancel')
    const wrapper = await mountView()
    const btn = wrapper.findAll('button').find((b) => b.text().includes('终止执行'))
    await btn.trigger('click')
    await flushPromises()
    expect(abortRun).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('终态报告不显示「终止执行」按钮（默认 success 详情）', async () => {
    const wrapper = await mountView()
    expect(wrapper.findAll('button').some((b) => b.text().includes('终止执行'))).toBe(false)
    wrapper.unmount()
  })
})


describe('ReportDetailView 前置执行（US-REUSE-01）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  const PRE_RUNS = [
    { run_id: 51, case_id: 8, name: '公共登录', status: 'success', error: '' },
    { run_id: 52, case_id: 9, name: '公共数据准备', status: 'failed', error: '断言失败：页面未出现目标元素' },
    { run_id: 53, case_id: 10, name: '公共清理', status: 'blocked', error: '' },
  ]

  const mockDetailWithPreRuns = async (overrides = {}) => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValueOnce({
      data: { ...structuredClone(mocks.detail.data), pre_runs: structuredClone(PRE_RUNS), ...overrides },
    })
  }

  it('有 pre_runs 时渲染「前置执行」块：名称 + 状态 tag + 失败原因 + 跳转对应 run 详情链接', async () => {
    await mockDetailWithPreRuns()
    const wrapper = await mountView()
    const card = wrapper.find('.pre-card')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('公共登录')
    expect(card.text()).toContain('公共数据准备')
    expect(card.text()).toContain('公共清理')
    // 状态 tag 映射：success 绿 / failed 红 / blocked 灰
    const tags = card.findAll('.pre-item .el-tag')
    expect(tags[0].classes()).toContain('el-tag--success')
    expect(tags[1].classes()).toContain('el-tag--danger')
    expect(tags[2].classes()).toContain('el-tag--info')
    // 失败前置展示错误原因
    expect(card.text()).toContain('断言失败：页面未出现目标元素')
    // 每条留痕链接到对应 run 的报告详情
    const links = card.findAll('a.pre-link')
    expect(links).toHaveLength(3)
    expect(links[0].attributes('href')).toBe('/ui-auto/projects/1/reports/51/detail')
    expect(links[1].attributes('href')).toBe('/ui-auto/projects/1/reports/52/detail')
    expect(links[2].attributes('href')).toBe('/ui-auto/projects/1/reports/53/detail')
    wrapper.unmount()
  })

  it('报告 status=blocked 时整块 danger 红边 + 失败原因显示，元信息状态为「前置失败」', async () => {
    await mockDetailWithPreRuns({
      status: 'blocked',
      pre_runs: [
        { run_id: 51, case_id: 8, name: '公共登录', status: 'failed', error: '前置执行失败：登录超时' },
      ],
    })
    const wrapper = await mountView()
    const card = wrapper.find('.pre-card')
    expect(card.exists()).toBe(true)
    expect(card.classes()).toContain('pre-card--blocked')
    expect(card.text()).toContain('前置执行失败：登录超时')
    // 元信息卡状态 tag：blocked='前置失败' + danger
    const metaTag = wrapper.find('.meta-title .el-tag')
    expect(metaTag.text()).toBe('前置失败')
    expect(metaTag.classes()).toContain('el-tag--danger')
    wrapper.unmount()
  })

  it('非 blocked 报告不挂红边', async () => {
    await mockDetailWithPreRuns()
    const wrapper = await mountView()
    expect(wrapper.find('.pre-card').classes()).not.toContain('pre-card--blocked')
    wrapper.unmount()
  })

  it('无 pre_runs 时不渲染「前置执行」块', async () => {
    const wrapper = await mountView()  // 默认详情无 pre_runs 字段
    expect(wrapper.find('.pre-card').exists()).toBe(false)
    wrapper.unmount()
  })

  it('pre_runs 为空数组时不渲染「前置执行」块', async () => {
    await mockDetailWithPreRuns({ pre_runs: [] })
    const wrapper = await mountView()
    expect(wrapper.find('.pre-card').exists()).toBe(false)
    wrapper.unmount()
  })
})

describe('ReportDetailView 路由参数变化（前置执行块跳转场景）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('报告 A → 报告 B 同组件跳转时重新拉取新报告数据', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    const wrapper = await mountView()
    expect(getReportDetail).toHaveBeenCalledWith(9)
    const callsBefore = getReportDetail.mock.calls.length

    // 模拟点「查看前置报告」跳转到另一报告详情（同路由记录仅参数变化）
    await testRouter.push('/ui-auto/projects/1/reports/10/detail')
    await flushPromises()

    expect(getReportDetail).toHaveBeenCalledWith(10)
    expect(getReportDetail.mock.calls.length).toBeGreaterThan(callsBefore)
    // 时间线依赖态已复位（可在新报告上重新拉取）
    const radio = wrapper.find('.report-view-switch')
    expect(radio.exists()).toBe(true)
    wrapper.unmount()
  })
})


describe('ReportDetailView 用户终止标签（#50）', () => {
  beforeEach(async () => {
    setActivePinia(createPinia())
    // mockReset 清掉前序用例残留未消费的 mockResolvedValueOnce 队列，避免首帧渲染取到别处的数据
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockReset()
    getReportDetail.mockResolvedValue(structuredClone(mocks.detail))
  })

  it('aborted=true 时状态标签旁追加灰色「用户终止」标签', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValue({
      data: { ...structuredClone(mocks.detail.data), status: 'failed', aborted: true },
    })
    const wrapper = await mountView()
    const tags = wrapper.findAll('.meta-title .el-tag')
    const abortTag = tags.find((t) => t.text() === '用户终止')
    expect(abortTag).toBeTruthy()
    expect(abortTag.classes()).toContain('el-tag--info')
    wrapper.unmount()
  })

  it('aborted=false 时不显示「用户终止」标签', async () => {
    const { getReportDetail } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValue({
      data: { ...structuredClone(mocks.detail.data), aborted: false },
    })
    const wrapper = await mountView()
    const tags = wrapper.findAll('.meta-title .el-tag')
    expect(tags.some((t) => t.text() === '用户终止')).toBe(false)
    wrapper.unmount()
  })

  it('aborted 缺省（旧契约无字段）时不显示「用户终止」标签', async () => {
    const wrapper = await mountView()  // 默认详情无 aborted 字段
    const tags = wrapper.findAll('.meta-title .el-tag')
    expect(tags.some((t) => t.text() === '用户终止')).toBe(false)
    wrapper.unmount()
  })
})

describe('ReportDetailView 失败步骤快速修复（#77）', () => {
  beforeEach(async () => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    // mockReset 清掉前序用例残留实现/Once 队列后显式重建默认（本组用持久 impl 不用 Once：
    // 前序 describe 未 unmount 的存活 wrapper 会在路由回跳时跟随 refetch，Once 会被它们抢先消费）
    const { getReportDetail, getReportTimeline, getCases } = await import('@/api/uiAuto')
    getReportDetail.mockReset()
    getReportDetail.mockResolvedValue(structuredClone(mocks.detail))
    getReportTimeline.mockReset()
    getReportTimeline.mockResolvedValue({
      data: { has_trace: true, steps: [
        { seq: 1, action: 'open', target: 'https://example.com/login', result: '已打开登录页', ok: true, screenshot: 'reports/run_9/screenshots/step_001.png', time: '10:00:00' },
        { seq: 2, action: 'click', target: '#submit', result: '点击成功', ok: true, screenshot: 'reports/run_9/screenshots/step_002.png', time: '10:00:02' },
      ] },
    })
    getCases.mockReset()
    getCases.mockResolvedValue({ data: { results: [], total: 0 } })
  })

  // 失败报告的混合步骤流：第 1 步成功 / 第 2 步失败（定位失效）
  const FAILED_STEPS = [
    { seq: 1, source_step_id: 101, source_step_seq: 1, action: 'open', action_label: '打开页面 https://example.com/login', target: 'https://example.com/login', result: '已打开登录页', ok: true, screenshot: '', time: '10:00:00' },
    { seq: 2, source_step_id: 102, source_step_seq: 2, action: 'click', action_label: '点击「#submit」', target: '#submit', result: '元素定位失效：未命中 #submit', ok: false, screenshot: '', time: '10:00:02' },
  ]

  // 失败报告 + 有步骤流 + 用例列表行带 source_session_id 注解（后端口径：详情端点不注解，列表行才有）
  const mockFailedReportWithSteps = async ({ sourceSessionId = 123 } = {}) => {
    const { getReportDetail, getReportTimeline, getCases } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValue({
      data: { ...structuredClone(mocks.detail.data), status: 'failed', total: 2, passed: 1, failed: 1 },
    })
    getReportTimeline.mockResolvedValue({
      data: { has_trace: true, steps: structuredClone(FAILED_STEPS) },
    })
    getCases.mockResolvedValue({
      data: { results: [{ id: 5, name: '登录流程', source_session_id: sourceSessionId }], total: 1 },
    })
  }

  it('失败报告渲染步骤修复表：失败行露出「去修链」，成功行不显示', async () => {
    const { getCases } = await import('@/api/uiAuto')
    await mockFailedReportWithSteps()
    const wrapper = await mountView()
    const card = wrapper.find('.fix-card')
    expect(card.exists()).toBe(true)
    expect(card.text()).toContain('#submit')
    expect(card.text()).toContain('点击「#submit」')  // US-METRICS-03：动作列消费 action_label
    expect(card.text()).toContain('元素定位失效')
    expect(getCases).toHaveBeenCalledWith(1, { page: 1, page_size: 100 })
    // 混合两行仅失败行（seq 2）出按钮
    const gotoBtns = card.findAll('button').filter((b) => b.text() === '去修链')
    expect(gotoBtns).toHaveLength(1)
    expect(gotoBtns[0].attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })

  it('US-ELEM-04 审查修复：目标列消费 locator_desc（人话优先，「自定义定位」/缺省回退 target，title 保留技术值）', async () => {
    const { getReportDetail, getReportTimeline, getCases } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValue({
      data: { ...structuredClone(mocks.detail.data), status: 'failed', total: 2, passed: 0, failed: 2 },
    })
    getReportTimeline.mockResolvedValue({
      data: { has_trace: true, steps: [
        { seq: 1, action: 'click', action_label: '点击「登录按钮」', target: 'css selector=#login', locator_desc: '登录按钮', result: '元素定位失效：未命中 #login', ok: false, screenshot: '', time: '10:00:00' },
        { seq: 2, action: 'click', action_label: '点击「#x」', target: 'css selector=#x', locator_desc: '自定义定位', result: '元素定位失效：未命中 #x', ok: false, screenshot: '', time: '10:00:01' },
      ] },
    })
    getCases.mockResolvedValue({ data: { results: [], total: 0 } })
    const wrapper = await mountView()
    const card = wrapper.find('.fix-card')
    expect(card.exists()).toBe(true)
    const rows = card.findAll('.el-table__row')
    // 人话描述优先，title 保留技术定位值
    expect(rows[0].text()).toContain('登录按钮')
    expect(rows[0].find('span[title="css selector=#login"]').exists()).toBe(true)
    // 「自定义定位」回退原始 target
    expect(rows[1].text()).toContain('css selector=#x')
    wrapper.unmount()
  })

  it('点击「去修链」跳来源录制会话页并携带步骤定位参数（goto_step=失败步骤 seq）', async () => {
    await mockFailedReportWithSteps({ sourceSessionId: 123 })
    const wrapper = await mountView()
    const btn = wrapper.find('.fix-card').findAll('button').find((b) => b.text() === '去修链')
    await btn.trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/123')
    expect(testRouter.currentRoute.value.query.goto_step).toBe('2')
    wrapper.unmount()
  })

  it('报告执行 seq=8 时按真实映射跳来源 seq=12，而不是误用执行序号', async () => {
    const { getReportTimeline } = await import('@/api/uiAuto')
    await mockFailedReportWithSteps({ sourceSessionId: 123 })
    getReportTimeline.mockResolvedValue({
      data: { has_trace: true, steps: [
        { seq: 8, source_step_id: 456, source_step_seq: 12, action: 'assert_title', target: 'title', result: '标题不符合', ok: false },
      ] },
    })
    const wrapper = await mountView()
    const btn = wrapper.find('.fix-card').findAll('button').find((b) => b.text() === '去修链')
    await btn.trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/record-sessions/123')
    expect(testRouter.currentRoute.value.query.goto_step).toBe('12')
    wrapper.unmount()
  })

  it('旧报告缺来源映射时禁用去修链，不按执行 seq 误跳', async () => {
    const { getReportTimeline } = await import('@/api/uiAuto')
    await mockFailedReportWithSteps({ sourceSessionId: 123 })
    getReportTimeline.mockResolvedValue({
      data: { has_trace: true, steps: [
        { seq: 2, action: 'click', target: '#submit', result: '元素定位失效', ok: false },
      ] },
    })
    const wrapper = await mountView()
    const btn = wrapper.find('.fix-card').findAll('button').find((b) => b.text() === '去修链')
    expect(btn.attributes('disabled')).toBeDefined()
    expect(btn.attributes('title')).toContain('缺少来源步骤映射')
    await btn.trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/reports/9/detail')
    wrapper.unmount()
  })

  it('来源会话缺失时「去修链」禁用 + title 说明（降级不跳转）', async () => {
    await mockFailedReportWithSteps({ sourceSessionId: null })
    const wrapper = await mountView()
    const btn = wrapper.find('.fix-card').findAll('button').find((b) => b.text() === '去修链')
    expect(btn).toBeTruthy()
    expect(btn.attributes('disabled')).toBeDefined()
    expect(btn.attributes('title')).toContain('来源录制会话未找到')
    await btn.trigger('click')
    await flushPromises()
    expect(testRouter.currentRoute.value.path).toBe('/ui-auto/projects/1/reports/9/detail')  // 未跳转
    wrapper.unmount()
  })

  it('成功报告不渲染步骤修复卡且不拉取步骤流（failed=0 直接短路）', async () => {
    const { getReportTimeline, getCases } = await import('@/api/uiAuto')
    const wrapper = await mountView()  // 默认 success 详情（failed=0）
    expect(wrapper.find('.fix-card').exists()).toBe(false)
    expect(getReportTimeline).not.toHaveBeenCalled()
    expect(getCases).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('失败报告但无步骤流（has_trace=false）不渲染卡片', async () => {
    const { getReportDetail, getReportTimeline, getCases } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValue({
      data: { ...structuredClone(mocks.detail.data), status: 'failed', total: 1, passed: 0, failed: 1 },
    })
    getReportTimeline.mockResolvedValue({ data: { has_trace: false, steps: [] } })
    const wrapper = await mountView()
    expect(wrapper.find('.fix-card').exists()).toBe(false)
    expect(getCases).not.toHaveBeenCalled()  // 无失败行：不再追问来源会话
    wrapper.unmount()
  })
})

describe('ReportDetailView 去壳（US-NAV-01 B1）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('可独立挂载：不渲染 旧壳 壳（无左菜单/顶栏），根节点为页面容器', async () => {
    const wrapper = await mountView()
    expect(wrapper.find('.subsystem-layout').exists()).toBe(false)
    expect(wrapper.findAll('.el-menu-item')).toHaveLength(0)
    expect(wrapper.find('.report-detail').exists()).toBe(true)
    expect(wrapper.text()).toContain('登录流程')
    wrapper.unmount()
  })
})

describe('ReportDetailView 生命周期收口（US-NAV-01 B1）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
  })

  it('卸载后登录态刷新轮询停止（life.onDispose 清理定时器）', async () => {
    const { getAuthExtractionStatus, getReportDetail, getReportHtml, refreshAuthProfile } = await import('@/api/uiAuto')
    getReportDetail.mockResolvedValueOnce({
      data: { ...structuredClone(mocks.detail.data), status: 'failed', total: 1, passed: 0, failed: 1 },
    })
    getReportHtml.mockResolvedValueOnce('<html><body>登录态失效</body></html>')
    refreshAuthProfile.mockResolvedValueOnce({
      code: 0, message: '一键重放刷新已启动', data: { mode: 'replay', extraction_id: 77 },
    })
    getAuthExtractionStatus.mockImplementationOnce(() => new Promise(() => {}))  // 首次轮询挂起
    const wrapper = await mountView()
    vi.useFakeTimers()
    const btn = wrapper.findAll('button').find((b) => b.text().includes('刷新登录态'))
    await btn.trigger('click')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(2100)
    expect(getAuthExtractionStatus).toHaveBeenCalledTimes(1)
    wrapper.unmount()
    await vi.advanceTimersByTimeAsync(6000)
    expect(getAuthExtractionStatus).toHaveBeenCalledTimes(1)  // 卸载后不再发起轮询
    vi.useRealTimers()
  })

  it('主详情加载后切时间线，在途自愈候选/修复链请求仍回填（不判过期）', async () => {
    const { getCases, getReportDetail, getReportHealCandidates, getReportTimeline } = await import('@/api/uiAuto')
    const steps = [
      { seq: 1, action: 'open', action_label: '打开页面 https://example.com/login', target: 'https://example.com/login', result: '已打开登录页', ok: true, screenshot: '', time: '10:00:00' },
      { seq: 2, source_step_seq: 2, action: 'click', action_label: '点击「#submit」', target: '#submit', result: '元素定位失效：未命中 #submit', ok: false, screenshot: '', time: '10:00:02' },
    ]
    const healRecord = {
      id: 31, element_id: 7, element_name: '登录按钮',
      old_method: 'xpath', old_value: '//button[@id="login"]',
      candidates: [{ method: 'css', value: '#login-btn', similarity: 0.92 }],
      applied_at: null, applied_by: '',
    }
    let resolveHeal
    let resolveFixTimeline
    getReportDetail.mockReset().mockResolvedValue({
      data: { ...structuredClone(mocks.detail.data), status: 'failed', total: 2, passed: 1, failed: 1 },
    })
    getReportHealCandidates.mockReset().mockImplementationOnce(
      () => new Promise((resolve) => { resolveHeal = resolve }),
    )
    getReportTimeline.mockReset()
      .mockImplementationOnce(() => new Promise((resolve) => { resolveFixTimeline = resolve }))
      .mockResolvedValue({ data: { has_trace: true, steps: structuredClone(steps) } })
    getCases.mockReset().mockResolvedValue({
      data: { results: [{ id: 5, name: '登录流程', source_session_id: 123 }], total: 1 },
    })

    const wrapper = await mountView()
    expect(wrapper.find('.heal-card').exists()).toBe(false)  // 候选仍在途（未回填）

    const viewSwitch = wrapper.findAllComponents({ name: 'ElRadioGroup' })
      .find((group) => group.classes().includes('report-view-switch'))
    viewSwitch.vm.$emit('update:modelValue', 'timeline')
    await flushPromises()
    expect(wrapper.findComponent(ReportTimeline).exists()).toBe(true)

    resolveHeal({ data: { results: [healRecord] } })
    resolveFixTimeline({ data: { has_trace: true, steps: structuredClone(steps) } })
    await flushPromises()

    expect(wrapper.find('.heal-card').exists()).toBe(true)
    const fixCard = wrapper.find('.fix-card')
    expect(fixCard.exists()).toBe(true)
    expect(fixCard.text()).toContain('#submit')
    const gotoBtn = fixCard.findAll('button').find((btn) => btn.text() === '去修链')
    expect(gotoBtn.attributes('disabled')).toBeUndefined()
    wrapper.unmount()
  })
})

describe('ReportDetailView 切换报告作废旧通道（US-NAV-01 F1）', () => {
  const detailOf = (id) => ({
    data: { ...structuredClone(mocks.detail.data), id, html_url: `/api/v1/ui/reports/${id}/html/` },
  })
  const failedDetailOf = (id) => ({
    data: {
      ...structuredClone(mocks.detail.data), id, status: 'failed', total: 2, passed: 1, failed: 1,
      html_url: `/api/v1/ui/reports/${id}/html/`,
    },
  })
  const viewSwitch = (wrapper) => wrapper.findAllComponents({ name: 'ElRadioGroup' })
    .find((group) => group.classes().includes('report-view-switch'))

  beforeEach(async () => {
    setActivePinia(createPinia())
    vi.clearAllMocks()
    const api = await import('@/api/uiAuto')
    api.getReportDetail.mockReset().mockImplementation((id) => Promise.resolve(detailOf(id)))
    api.getReportHealCandidates.mockReset().mockResolvedValue({ data: { results: [] } })
    api.getReportHtml.mockReset().mockResolvedValue('<html><body>全部通过</body></html>')
    api.getCases.mockReset().mockResolvedValue({ data: { results: [], total: 0 } })
    api.getReportTimeline.mockReset().mockResolvedValue({ data: { has_trace: true, steps: [] } })
  })

  it('A 的时间线在途时切到 B：A 的步骤不写入 B，B 切时间线需重新请求且不显示 A 的步骤', async () => {
    const { getReportTimeline } = await import('@/api/uiAuto')
    const aSteps = [{ seq: 1, action: 'click', target: '#a-only', result: 'A 的步骤', ok: true, screenshot: '', time: '10:00:01' }]
    const bSteps = [{ seq: 1, action: 'click', target: '#b-only', result: 'B 的步骤', ok: true, screenshot: '', time: '10:05:01' }]
    // 按报告 id 应答（不依赖调用次序）：A 的时间线先挂起，释放后同一报告再拉取直接成功
    const pendingA = []
    let aReleased = false
    const releaseTimelineA = () => {
      aReleased = true
      pendingA.splice(0).forEach((resolve) => resolve({ data: { has_trace: true, steps: structuredClone(aSteps) } }))
    }
    getReportTimeline.mockImplementation((id) => {
      if (id !== 10 && !aReleased) return new Promise((resolve) => { pendingA.push(resolve) })
      const steps = id === 10 ? bSteps : aSteps
      return Promise.resolve({ data: { has_trace: true, steps: structuredClone(steps) } })
    })

    const wrapper = await mountView()
    viewSwitch(wrapper).vm.$emit('update:modelValue', 'timeline')
    await flushPromises()
    expect(pendingA.length).toBeGreaterThan(0)  // A 的时间线在途

    // 同组件切换到报告 B（如前置执行块跳转）：A 的响应此时才回来
    await testRouter.push('/ui-auto/projects/1/reports/10/detail')
    await flushPromises()
    expect(wrapper.find('a[download]').attributes('href')).toBe('/api/v1/ui/reports/10/html/')
    releaseTimelineA()
    await flushPromises()
    expect(wrapper.text()).not.toContain('#a-only')

    // A 的响应不得置真「已加载」：B 切时间线必须重新请求，且渲染 B 自己的步骤
    const callsBefore = getReportTimeline.mock.calls.length
    viewSwitch(wrapper).vm.$emit('update:modelValue', 'timeline')
    await flushPromises()
    expect(getReportTimeline.mock.calls.length).toBeGreaterThan(callsBefore)
    expect(getReportTimeline).toHaveBeenCalledWith(10)
    expect(wrapper.findComponent(ReportTimeline).props('steps')).toEqual(bSteps)
    expect(wrapper.text()).toContain('#b-only')
    expect(wrapper.text()).not.toContain('#a-only')

    // 切回 A 同样要重新请求（旧报告的加载态不得残留）
    await testRouter.push('/ui-auto/projects/1/reports/9/detail')
    await flushPromises()
    viewSwitch(wrapper).vm.$emit('update:modelValue', 'timeline')
    await flushPromises()
    expect(wrapper.findComponent(ReportTimeline).props('steps')).toEqual(aSteps)
    expect(wrapper.text()).toContain('#a-only')
    expect(wrapper.text()).not.toContain('#b-only')
    wrapper.unmount()
  })

  it('A 的自愈候选/修复链响应在途时切到 B：不得写入 B', async () => {
    const { getReportDetail, getReportHealCandidates, getReportTimeline } = await import('@/api/uiAuto')
    const heal = {
      data: {
        results: [{
          id: 31, element_id: 7, element_name: '登录按钮',
          old_method: 'xpath', old_value: '//button[@id="login"]',
          candidates: [{ method: 'css', value: '#login-btn', similarity: 0.92 }],
          applied_at: null, applied_by: '',
        }],
      },
    }
    const fixTimeline = {
      data: {
        has_trace: true,
        steps: [{ seq: 2, action: 'click', target: '#a-fail', result: '元素定位失效', ok: false, screenshot: '', time: '10:00:02' }],
      },
    }
    // 按报告 id 应答：A（9）的候选/修复链挂起；B（10）详情也挂起（AUX 代次尚未来得及刷新）
    const pendingHeal = []
    const pendingFix = []
    const pendingDetailB = []
    getReportHealCandidates.mockImplementation((id) => (id === 9
      ? new Promise((resolve) => { pendingHeal.push(resolve) })
      : Promise.resolve({ data: { results: [] } })))
    getReportTimeline.mockImplementation((id) => (id === 9
      ? new Promise((resolve) => { pendingFix.push(resolve) })
      : Promise.resolve({ data: { has_trace: true, steps: [] } })))
    getReportDetail.mockImplementation((id) => (id === 9
      ? Promise.resolve(failedDetailOf(id))
      : new Promise((resolve) => { pendingDetailB.push(resolve) })))

    const wrapper = await mountView()
    expect(wrapper.find('.heal-card').exists()).toBe(false)  // A 的候选在途

    await testRouter.push('/ui-auto/projects/1/reports/10/detail')
    await flushPromises()
    expect(pendingDetailB.length).toBeGreaterThan(0)  // B 详情在途

    pendingHeal.splice(0).forEach((resolve) => resolve(structuredClone(heal)))
    pendingFix.splice(0).forEach((resolve) => resolve(structuredClone(fixTimeline)))
    await flushPromises()

    expect(wrapper.find('.heal-card').exists()).toBe(false)
    expect(wrapper.find('.fix-card').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('#a-fail')

    // B 详情返回（成功报告，不再拉 aux）后旧报告数据同样不得出现
    pendingDetailB.splice(0).forEach((resolve) => resolve(detailOf(10)))
    await flushPromises()
    expect(wrapper.find('a[download]').attributes('href')).toBe('/api/v1/ui/reports/10/html/')
    expect(wrapper.find('.heal-card').exists()).toBe(false)
    expect(wrapper.find('.fix-card').exists()).toBe(false)
    wrapper.unmount()
  })
})
