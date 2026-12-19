import { enterProjectPage, projectOrigin } from '../../../components/shell/navigationMotion'
import { h, render as renderVue } from 'vue'
import NodeSchedule from './NodeSchedule.vue'
import AssignedTasks from './AssignedTasks.vue'
import { assignedProjects } from './assigned'
import FlowOrbit from '../FlowOrbit.vue'
import PortfolioOverview from './PortfolioOverview.vue'
import { assignmentConsent } from '@/utils/confirmImpact'
import * as D from './metrics.js'
import { briefProjection, compareProjectBrief, selectProjectBrief } from './projectBrief'
import './projectBrief.css'
import { phaseCountdown, riskLabels } from './phases.js'
import { canWrite, manages, ownsTask, participates, projectRole } from './access.js'
import { icon } from './icons.js'
import { inboxActionLabel, inboxControlId, inboxRows, matchesInboxDue } from './inbox.js'
import { compareQualityItems, projectQualityItems } from './projectQuality'
import './content.css'
import './projectPages.css'
import './inbox.css'
import './projectTwin.css'
import './portfolio.css'
import lifecycleBoard from './projectLifecycleTwin.svg'

const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const attr = values => Object.entries(values || {}).map(([k, v]) => `data-${k}="${esc(v)}"`).join(' ');
const button = (label, action, name = '', kind = '', data = {}) => `<button type="button" class="btn ${kind}" aria-label="${esc(label)}" data-action="${action}" ${attr(data)}>${name ? icon(name) : ''}<span>${esc(label)}</span></button>`;
const linkButton = (label, action, data = {}, name = '') => `<button type="button" class="text-link" data-action="${action}" ${attr(data)}>${esc(label)}${name ? icon(name) : ''}</button>`;
const pill = (label, kind = '') => `<span class="pill ${kind}">${esc(label)}</span>`;
const labels = { PLANNED: ['计划中', ''], READY: ['可执行', 'teal'], EXECUTING: ['执行中', 'blue'], PAUSED: ['已暂停', 'amber'], COMPLETED: ['已完成', 'green'], CANCELLED: ['已裁剪', ''], OPEN: ['待处理', 'amber'], IN_PROGRESS: ['处理中', 'blue'], PENDING_REVIEW: ['待复核', 'blue'], CLOSED: ['已闭环', 'green'], DRAFT: ['草稿', ''], MISSING: ['未关联', 'amber'], IN_REVIEW: ['待评审', 'blue'], CHANGES_REQUESTED: ['待整改', 'amber'], APPROVED: ['评审通过', 'green'], TODO: ['待接收', ''], DONE: ['验证完成', 'green'], PASS: ['通过', 'green'], FAIL: ['失败', 'red'], BLOCKED: ['阻塞', 'amber'], NOT_RUN: ['未执行', ''], PENDING: ['待核对', 'amber'], MATCH: ['一致', 'green'], PROBLEM: ['存在问题', 'red'], REGRESSION_PENDING: ['待回归', 'blue'], RUNNING: ['执行中', 'blue'] };
const status = value => pill(...(Object.hasOwn(labels,value) ? labels[value] : [value, '']));
const date = (value, time = false) => value ? new Date(value.length === 10 ? value + 'T12:00:00+08:00' : value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', ...(time ? { hour: '2-digit', minute: '2-digit', hour12: false } : {}) }).replaceAll('/', '.') : '待登记';
const risk = value => pill(riskLabels[value] || '正常', { normal: 'teal', warning: 'amber', critical: 'red' }[value] || 'teal');
const nowLocal = () => { const t = new Date(); return new Date(t.getTime() + 8 * 3600000).toISOString().slice(0, 16); };
const idLabel = x => x?.code || String(x?.id || '').replace(/^.*-(issue|defect|check|impact)-/, '$1-').toUpperCase() || '—';
const notice = (text, type = '', name = 'info') => `<div class="notice ${type}">${icon(name)}<div>${text}</div></div>`;
const empty = (title, text, action = '', actionLabel = '开始登记') => `<div class="empty">${icon('folder-open')}<h3>${esc(title)}</h3><p>${esc(text)}</p>${action ? button(actionLabel, action, 'plus', 'primary') : ''}</div>`;
const info = (label, value) => `<div class="info-item"><label>${esc(label)}</label><p>${esc(value || '待补齐')}</p></div>`;
const table = (headers, rows, emptyLabel = '暂无记录', countLabel = '') => `<div class="card"><div class="table-wrap"><table><thead><tr>${headers.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.length ? rows.join('') : `<tr><td colspan="${headers.length}">${empty(emptyLabel, '完成本环节办理后，记录会显示在这里。')}</td></tr>`}</tbody></table></div>${countLabel ? `<div class="table-footer">${icon('list-filter')} ${esc(countLabel)}</div>` : ''}</div>`;
function statsCard(label, value, note, name, kind = '', unit = '', action = 'project-detail-stat', valueKey = label, pressed = null) {
  return `<button type="button" class="card stat-card" data-action="${esc(action)}" data-value="${esc(valueKey)}" ${pressed === null ? '' : `aria-pressed="${pressed}"`} aria-label="查看${esc(label)} ${esc(value)}${esc(unit)}相关明细"><span class="stat-label">${esc(label)}</span><span class="stat-value">${esc(value)}${unit ? `<small>${esc(unit)}</small>` : ''}</span><span class="stat-note">${esc(note)}</span><span class="stat-icon ${kind}">${icon(name)}</span></button>`;
}
function head(title, description, actions = '', eyebrow = 'PROJECT WORKSPACE') { return `<div class="page-head"><div><div class="eyebrow">${eyebrow}</div><h1>${esc(title)}</h1><p>${esc(description)}</p></div><div class="page-actions">${actions}</div></div>`; }
function field(f) {
  const [name, label, type = 'text', value = '', required = false, options = null, hint = '', full = false] = f;
  const attrs = `${required ? 'required' : ''} ${type === 'number' ? 'min="1" step="1"' : ''}`;
  let input;
  if (type === 'textarea') input = `<textarea name="${esc(name)}" ${attrs} rows="3">${esc(value)}</textarea>`;
  else if (type === 'select') input = `<select name="${esc(name)}" ${attrs}>${(options || []).map(opt => { const [v, text] = Array.isArray(opt) ? opt : [opt, opt]; return `<option value="${esc(v)}" ${String(value) === String(v) ? 'selected' : ''}>${esc(text)}</option>`; }).join('')}</select>`;
  else if (type === 'members') {
    const choices = options.map(([id, text]) => `<label class="checkbox"><input type="checkbox" name="${esc(name)}" value="${esc(id)}"><span>${esc(text)}</span></label>`).join('')
    return `<fieldset class="stage-choices full"><legend>${esc(label)}</legend><div class="check-options">${choices || '暂无可分配的测试人员'}</div></fieldset>`
  }
  else if (type === 'file') input = `<input name="${esc(name)}" type="file" ${attrs} accept="${esc(options || '.png,.jpg,.jpeg,.pdf,.txt,.docx,.xlsx,.zip,.json')}" >`;
  else input = `<input name="${esc(name)}" type="${esc(type)}" value="${esc(value)}" ${attrs} ${name === 'code' ? 'maxlength="64"' : ''}>`;
  return `<label class="field ${full || type === 'textarea' || type === 'file' || type === 'multiselect' ? 'full' : ''}"><span>${esc(label)}${required ? '<b class="required">*</b>' : ''}</span>${input}${hint ? `<small>${esc(hint)}</small>` : ''}</label>`;
}

// The host owns routing, session identity and authenticated requests; a mount owns its DOM and listeners.
export function mountPm(root, options) {
  const doc = root.ownerDocument
  const $ = selector => root.querySelector(selector)
  const byId = id => { const el = id && doc.getElementById(id); return el && root.contains(el) ? el : null }
  const listeners = new doc.defaultView.AbortController()
  const on = (type, fn) => root.addEventListener(type, fn, { signal: listeners.signal })
  const state = { query: '', filter: 'all', layout: globalThis.matchMedia?.('(max-width: 720px)').matches ? 'grid' : 'list', selectedCase: null, batchId: null, issueFilter: 'all', taskLayout: 'list', busy: false }
  let model = options.model, identity = options.actor, route = options.route, modalContext, toastTimer, focusTimer, refreshTimer, disposed = false
  let inspectedPhase = null
  let timers = [], nextRiskCheck = Infinity, refreshingRisk = false
  function watchRisk(item) {
    nextRiskCheck = Math.min(nextRiskCheck, Date.parse(item.nextRiskAt) || Infinity)
  }
  function countdown(phase) {
    watchRisk(phase)
    const index = timers.push(phase) - 1
    return '<span data-phase-clock="' + index + '">' + esc(phaseCountdown(phase)) + '</span>'
  }
  async function tick() {
    const now = Date.now()
    for (const element of root.querySelectorAll('[data-phase-clock]')) {
      const value = phaseCountdown(timers[Number(element.dataset.phaseClock)], now)
      if (element.textContent !== value) element.textContent = value
    }
    if (now < nextRiskCheck || refreshingRisk || state.busy || modalContext || options.hasOpenDialog?.() || !options.fetchRiskSnapshot) return
    const previous = model
    refreshingRisk = true
    try {
      const result = await options.fetchRiskSnapshot()
      if (!disposed && model === previous && !state.busy && !modalContext && !options.hasOpenDialog?.()) {
        applyResult(result)
        options.onRiskSnapshot?.(result)
        render()
      }
    } catch { nextRiskCheck = now + 10000 }
    finally { refreshingRisk = false }
  }
  const repository = options.repository || {}
  const actor = (pid = route.projectId) => ({...identity, role: pid == null ? identity?.role : projectRole(identity, {id:pid})})
  const project = () => model?.projects.find(p => String(p.id) === String(route.projectId))
  const stage = () => { const p = project(); return p?.stages.find(s => s.key === route.stageKey) || (p && (D.currentStage(p) || p.stages[0])) }
  const canCreateProject = () => Boolean(identity?.id)
  const hasBackup = () => model.projects.some(p => participates(identity, p) && p.classification !== 'CONTROLLED')
  const canRestore = () => identity?.role === 'SUPERVISOR'
  const progressView = p => !participates(identity, p)
  const workAllowed = (p, t) => canWrite(identity, p) && (t.canRecord ?? ownsTask(identity, t))
  const reviewAllowed = (p, t) => canWrite(identity, p) && manages(identity, p) && (t.canReview ?? (!ownsTask(identity,t) && !t.contributors?.includes(identity.id)))
  const mayWithdraw = (p, task) => canWrite(identity,p) && task.status === 'IN_REVIEW' && (task.canWithdraw ?? (!!identity.id && task.submittedBy === identity.id))
  function requiresReview(action, kind) {
    if (['project-pause','phase-complete','stage-start','stage-pause','stage-complete','stage-reopen','document-review','document-opinion','approve-case','external-verify'].includes(action)) return true
    if (action === 'defect-action') return ['close', 'fail', 'reopen'].includes(kind)
    return ['issue-action','opinion-action','collab-action','impact-action','task-action'].includes(action) && ['verify','reject','reopen'].includes(kind)
  }
  function actionButton(label, action, name, kind, data = {}) {
    const p = data.project ? model.projects.find(p => p.id === data.project) : project()
    return requiresReview(action, data.actionkind) && !manages(identity,p) ? '' : button(label, action, name, kind, data)
  }
  const stagePath = (p, s, tab = 'overview') => '#/project/' + encodeURIComponent(p.id) + (s ? '?' + new URLSearchParams({stage:s.key,tab}) : '')
  const K = { data: m => m.knowledge || {versions: [], references: []} }
  const applyResult = result => {
    if (!result || !Array.isArray((result.model || result).projects)) throw new Error('服务未返回最新项目数据，请刷新后重试。')
    if (result.actor) identity = result.actor
    model = result.model || result
    return model
  }
  // 旧渲染器会重建列表，保留摘要挂载点以便筛选时只更新图表数值。
  const orbit = doc.createElement('div')
  orbit.className = 'signal-orbit'
  const assigned = doc.createElement('div')
  const schedule = doc.createElement('div')
  let scheduleRows
  const portfolio = doc.createElement('section')
  portfolio.className = 'portfolio-summary'
  portfolio.setAttribute('aria-label', '项目范围与最高风险')
  root.classList.add('pm-content')
  root.innerHTML = '<div data-pm-page></div><div id="modal-root"></div><div id="toast-root" aria-live="polite" role="status"></div>'
  function go(path, force = false, navigate = options.navigate) {
    if (disposed || !force && !canLeave()) return
    closeModal(true); return navigate(path)
  }
  function canLeave() { return (!state.busy || !modalContext) && (!modalContext?.dirty || window.confirm('尚有未保存输入，确认放弃并离开吗？')) }
  function focusAfter(selector) { clearTimeout(focusTimer); focusTimer = setTimeout(() => $(selector)?.focus(), 0) }
  let lastView, launch
  function render() {
    if (disposed || !model) return
    const focus = doc.activeElement, key = root.contains(focus) && focus.id, caret = focus?.selectionStart
    const page = $('[data-pm-page]')
    const openSections = new Set([...page.querySelectorAll('details[id][open]')].map(section => section.id))
    const qualityOrigin = focus?.closest?.('#priority-todo')
    const oldPlan = $('.node-plan[open]')
    const expandedProject = oldPlan?.dataset.project
    timers = []
    nextRiskCheck = Infinity
    try { page.innerHTML = (route.page === 'project' ? projectPage : route.page === 'tasks' ? taskInbox : projectList)() }
    catch { page.innerHTML = head('页面数据无法展示', '项目记录结构异常，请重新加载。', button('重新加载', 'reload', 'refresh-cw')) }
    const slot = page.querySelector('[data-portfolio]')
    if (slot) slot.replaceWith(portfolio)
    else renderVue(null, portfolio)
    const scheduleSlot = page.querySelector('[data-node-schedule]')
    if (scheduleSlot) {
      renderVue(h(NodeSchedule, {rows:scheduleRows}), schedule)
      scheduleSlot.replaceWith(schedule)
    } else renderVue(null, schedule)
    const dial = page.querySelector('[data-flow-orbit]')
    if (dial) {
      renderVue(h(FlowOrbit, { value: Number(dial.dataset.flowOrbit), label: '流程进度' }), orbit)
      dial.replaceWith(orbit)
    } else renderVue(null, orbit)
    const tasksSlot = page.querySelector('[data-assigned]')
    if (tasksSlot) {
      const projects = model.projects.filter(p => route.projectId == null || String(p.id) === route.projectId)
      const rows = assignedProjects(projects, identity)
      renderVue(h(AssignedTasks, {
        key:route.projectId || 'all', rows, inbox:true,
        onOpen:row => action('task-detail', { dataset:{project:row.project_id, id:row.id} }),
        onHandle:row => action('task-action', { dataset:{
          project:row.project_id, id:row.id, actionkind:row.status === 'pending' ? 'start' : 'submit',
        } }),
        onRecord:row => action('wl-new', { dataset:{project:row.project_id, task:row.id, stage:row.stageId} }),
      }), assigned)
      tasksSlot.replaceWith(assigned)
    } else renderVue(null, assigned)
    // 筛选、轮询、重新渲染表格时保留用户的阅读位置。
    const view = [route.page, route.projectId].join('/')
    if (view !== lastView) {
      const origin = launch && launch.id === route.projectId && performance.now() - launch.at < 900 ? launch.origin : null
      enterProjectPage(page, route.page === 'project', origin)
      launch = null
    }
    lastView = view
    const plan = $('.node-plan')
    if (plan && plan.dataset.project === expandedProject) plan.open = true
    for (const section of page.querySelectorAll('details[id]')) if (openSections.has(section.id)) section.open = true
    const next = (key && byId(key)) || (qualityOrigin && $('#priority-todo'))
    if (next && next !== focus) { next.focus({preventScroll:true}); if (caret != null && ['search','text'].includes(next.type)) next.setSelectionRange(caret, caret) }
  }
  async function perform(type, data, config = {}) {
    const p = type === 'PROJECT_CREATE' ? null : config.project || project(), s = config.stage === null ? null : config.stage || stage()
    if (type === 'PROJECT_CREATE' ? !canCreateProject() : !canWrite(identity, p)) throw new Error('当前项目不允许此操作。')
    const assigning = ['TASK_CREATE', 'COLLAB_CREATE'].includes(type)
    if (assigning && !manages(identity, p)) throw new Error('任务派发仅限测试主管。')
    if (type === 'STAGE_SETTINGS' && Object.hasOwn(data, 'owner') && !manages(identity, p)) throw new Error('阶段负责人派发仅限测试主管。')
    const external = assigning && p.assignees?.find(person => person.id === data.ownerId && person.external)
    if (external) {
      const consent = await assignmentConsent(external)
      if (!consent) return
      data = { ...data, ...consent }
    }
    const cmd = { id: modalContext?.commandId || crypto.randomUUID(), type, projectId: p?.id || null, stageId: s?.id || null, expectedRevision: p?.revision || 0, data }
    const file = config.file?.name ? config.file : null
    const result = await options.command(cmd, file ? [file] : [])
    if (disposed) return
    applyResult(result)
    closeModal(true)
    render()
    const updated = type === 'TASK_ACTION' && model.projects.find(item => item.id === p.id)?.tasks?.find(item => item.id === data.id)
    if (updated) {
      const messages = {
        TODO: '等待负责人接收', IN_PROGRESS: '可继续记录进展或提交成果',
        IN_REVIEW: '等待独立验证', DONE: '已计入完成的交付任务',
      }
      toast(labels[updated.status]?.[0] || '已更新', [updated.title, messages[updated.status]].filter(Boolean).join(' · '))
    } else toast(config.success || '已保存', '业务变更与操作记录已一并保存。')
    return model
  }
  const hoursText = n => n == null ? '未填工时' : `${Number(n)} 小时`
  const hourTotal = list => Number(list.reduce((n, x) => n + (Number(x.hours) || 0), 0).toFixed(2))
    function taskRecords(p,task) {const list=(model.worklogs || []).filter(x=>x.projectId===p.id&&x.taskId===task.id&&x.status==='ACTIVE');return `<section class="wl-related"><div class="section-title"><h3>关联工作记录 <span class="pill outline">${list.length}</span></h3>${workAllowed(p,task)?button('记录进展','wl-new','plus','mini',{project:p.id,task:task.id,stage:task.stageId||''}):''}</div>${list.map(x=>`<div class="wl-related-row">${linkButton(x.content,'wl-detail',{id:x.id})}<small>${date(x.date)} · ${esc(x.recorderName)} · ${hoursText(x.hours)}</small><p>${esc(x.result)}</p></div>`).join('')||'<p class="muted small">暂无过程记录。工作记录与任务提交、独立验证分别办理。</p>'}</section>`;}
    function projectSummary(p,s) {const list=(model.worklogs || []).filter(x=>x.projectId===p.id&&x.status==='ACTIVE'&&(!s||x.stageId===s.id));return `<div class="wl-project-summary"><div>${icon('notebook-tabs')}<span><b>${list.length} 条工作记录</b><small>已填工时 ${hourTotal(list)} 小时 · 未填 ${list.filter(x=>x.hours===null).length} 条</small></span></div><span class="spacer"></span>${button('工作日历','wl-context-calendar','calendar-days','mini',{project:p.id,stage:s?.key||''})}${canWrite(identity,p)?button('记录工作','wl-new','plus','mini',{project:p.id,stage:s?.id||''}):''}${linkButton('查看记录','wl-context-records',{project:p.id,stage:s?.key||''})}</div>`;}
  const W = { projectSummary, taskRecords, logCount: (p,t) => (model.worklogs || []).filter(x => x.projectId === p.id && x.taskId === t.id && x.status === 'ACTIVE').length }
  function toast(title, detail = '', error = false) {
    if (disposed) return;
    clearTimeout(toastTimer); $('#toast-root').innerHTML = `<div class="toast ${error ? 'error' : ''}">${icon(error ? 'circle-alert' : 'circle-check')}<div><strong>${esc(title)}</strong>${detail ? `<p>${esc(detail)}</p>` : ''}</div><button class="icon-button" data-action="dismiss-toast" aria-label="关闭消息">${icon('x')}</button></div>`;
    toastTimer = setTimeout(() => { $('#toast-root').innerHTML = ''; }, error ? 12000 : 5500);
  }
  function scopedStats(p) {
    if (!progressView(p)) return D.projectStats(p)
    const {total = 0, done = 0, percent = null} = p.taskProgress || {}
    return {stages:total, complete:done, progress:percent}
  }
  function scheduleLine(item) {
    const end = item.deadlineAt || item.end
    if (!end) return item.completed || item.status === 'COMPLETED' ? '已完成' : '截止待设置'
    const time = end.length === 10 ? end + 'T23:59:59+08:00' : end
    return `截止 ${date(time, true)} · ${countdown(item)}`
  }
  function delayLevel(item) {
    if (!item || item.completed || item.applicable === false || ['CANCELLED', 'COMPLETED'].includes(item.status)) return ''
    return ['warning', 'critical'].includes(item.riskLevel) ? item.riskLevel : ''
  }
  function projectBrief(p, variant = '') {
    if (p.classification === 'CONTROLLED') return '<p class="brief-restricted">受控项目 · 仅展示授权目录</p>'
    const readOnly = progressView(p)
    const summary = selectProjectBrief(briefProjection(p,readOnly))
    const {state:statusText, node, risk:top} = summary
    const progress = readOnly ? p.taskProgress?.percent : scopedStats(p).progress
    for (const item of [p.currentPhaseInfo, ...(p.stages || [])]) if (item && !p.archived) watchRisk(item)
    const name = node?.nodeName || node?.name
    const riskTitle = top && !readOnly ? linkButton(top.title, top.kind === 'phase' ? 'brief-phase' : top.kind === 'stage' ? 'open-item' : 'quality-source',
      {project:p.id, stage:top.stage || '', kind:top.kind, id:top.id || '', tab:'overview'}) : esc(top?.title)
    const facts = top ? `${pill(top.label,top.tone)} ${riskTitle}<small>影响 · ${esc(top.scope)}</small>`
      : p.archived ? '已归档' : readOnly ? '可见进度暂无延期' : '暂无已识别风险'
    const progressLabel = readOnly ? '交付任务完成率' : '项目流程进度'
    const progressValue = progress == null ? '—' : progress + '%'
    const meter = ['twin', 'compact'].includes(variant) && Number.isFinite(progress)
      ? `<progress class="twin-summary-progress" max="100" value="${progress}" aria-label="${progressLabel}">${progress}%</progress>` : ''
    return `<dl class="project-brief ${variant === 'compact' ? 'brief-compact' : ''}">
      <div><dt>${variant === 'twin' ? icon('blocks') : ''}项目状态</dt><dd><strong>${esc(statusText)}</strong>${readOnly ? pill('进度只读','outline') : ''}
        <small>${progressLabel} ${variant === 'twin' ? `<b class="twin-progress-value">${progressValue}</b>` : progressValue}</small>${meter}</dd></div>
      <div><dt>${variant === 'twin' ? icon('git-branch') : ''}关键节点</dt><dd>${esc(name || (p.archived ? '已归档' : '暂无适用节点'))}${node ? `<small>${scheduleLine(node)}</small>` : ''}</dd></div>
      <div><dt>${variant === 'twin' ? icon('shield-check') : ''}最高风险</dt><dd>${facts}</dd></div></dl>`
  }
  function phasePanel(p, twin = false) {
    const current = p.currentPhaseInfo
    if (!current) return ''
    const phases = p.phases?.length ? p.phases : [current]
    const selected = twin && inspectedPhase?.project === p.id && inspectedPhase.current === current.key
      ? phases.find(phase => phase.key === inspectedPhase.key) || current : current
    const isCurrent = selected.key === current.key
    const editable = canWrite(identity, p)
    const configure = editable ? button('设置节点计划', 'phase-settings', twin ? 'calendar' : '', 'primary', {phase:selected.key}) : ''
    const confirm = editable && manages(identity, p) && isCurrent && !current.completed
      ? button('确认节点完成', 'phase-complete', '', '', {phase:current.key}) : ''
    const level = !p.archived && delayLevel(selected)
    const steps = phases.map(phase => {
      const active = phase.key === current.key
      const chosen = phase.key === selected.key
      const stateText = phase.completed ? '已完成' : active ? '当前节点' : '待完成'
      const marker = `<span class="node-dot" aria-hidden="true">${phase.completed ? '✓' : ''}</span>`
      const content = twin ? `<button type="button" class="twin-step" id="twin-step-${esc(phase.key)}" data-action="inspect-phase" data-phase-key="${esc(phase.key)}" aria-controls="twin-node-detail" aria-pressed="${chosen}">
          ${marker}<span class="twin-step-text"><b>${esc(phase.name)}</b><small>${stateText}</small></span></button>`
        : marker + esc(phase.name) + (phase.completed ? '<small>已完成</small>' : '')
      return `<li ${active ? 'aria-current="step"' : ''} class="${phase.completed ? 'is-done' : ''}">${content}</li>`
    }).join('')
    const rows = phases.map(phase => `<tr><td>${esc(phase.name)}</td><td>${esc(phase.nodeName)}</td>
      <td>${phase.start ? date(phase.start, phase.start.length > 10) : '待设置'}</td>
      <td>${scheduleLine(phase)}</td><td>${phase.completed ? '已完成' : '未完成'}</td></tr>`)
    const nodeStatus = pill(selected.completed ? '已完成' : isCurrent ? '当前节点' : '待完成', selected.completed ? 'green' : isCurrent ? 'blue' : 'outline')
    const badges = nodeStatus + (level ? risk(level) : '')
    const inspector = `<div ${twin ? `id="twin-node-detail" data-current="${isCurrent}"` : ''} class="node-summary${twin ? ' twin-inspector' : ''}"><div>
        ${twin ? `<div class="twin-inspector-meta"><span class="twin-phase-name">${icon('git-branch')} ${esc(selected.name)}</span>${badges}</div>` : ''}
        <div class="node-title"><h3>${esc(selected.nodeName || selected.name)}</h3>${twin ? '' : badges}</div>
        <p class="schedule-time">${twin ? icon('clock') : ''}${scheduleLine(selected)}</p></div><div class="node-actions">${configure}${confirm}</div></div>`
    const stationKeys = ['requirement','development','testing','acceptance']
    const canMap = twin && phases.every(phase => stationKeys.includes(phase.key))
    const light = current.completed ? '' : '#' + encodeURIComponent(current.key)
    const board = canMap ? `<div class="twin-scene" role="group" aria-label="选择生命周期节点">
      <div class="twin-map"><img src="${lifecycleBoard}${light}" alt="" width="840" height="350" decoding="async">
        ${phases.map(phase => `<button type="button" id="twin-phase-${esc(phase.key)}" class="twin-hotspot${phase.key === current.key ? ' is-current' : ''}" data-action="inspect-phase" data-phase-key="${esc(phase.key)}" aria-controls="twin-node-detail" aria-pressed="${phase.key === selected.key}" aria-label="查看${esc(phase.name)}节点">
          <span class="twin-pin" aria-hidden="true"></span><span class="twin-pin-label"><span>${esc(phase.name)}</span><span class="twin-pin-short" aria-hidden="true">${esc(phase.name?.replace(/阶段$/, '') || phase.name)}</span></span></button>`).join('')}
      </div></div>` : ''
    return `<section id="project-phases" class="project-phases schedule-panel">
      <h2>项目节点${twin ? `<small class="twin-node-count">已完成 <b>${phases.filter(phase => phase.completed).length}</b> / ${phases.length}</small>` : ''}</h2>
      ${board ? `<div class="twin-topology">${inspector}${board}</div>` : inspector}
      <ol class="node-steps" aria-label="项目生命周期">${steps}</ol>
      <details class="node-plan" data-project="${esc(p.id)}"><summary id="node-plan-toggle"><span class="when-closed">查看全部节点</span><span class="when-open">收起节点明细</span></summary>
        ${table(['项目阶段','完成节点','开始时间','截止与偏差','节点状态'], rows)}</details>
    </section>`
  }

  function stagePanel(p, s, stats, progress) {
    const writable = canWrite(identity,p)
    const canSchedule = writable && s.applicable && !['CANCELLED','COMPLETED','EXECUTING'].includes(s.status)
    const entries = p.stages.map(stage => {
      if (!p.archived) watchRisk(stage)
      const level = !p.archived && delayLevel(stage)
      const text = level ? riskLabels[level] : !stage.applicable ? '已裁剪' : stage.status === 'COMPLETED' ? '已完成' : ''
      return { stage, level, text }
    })
    const links = entries.map(({stage, level, text}) => `<button type="button" class="test-stage-link" id="stage-nav-${esc(stage.key)}" data-action="stage" data-stage="${esc(stage.key)}" aria-pressed="${s.id === stage.id}">
      ${(icon(D.STAGES.find(def => def.key === stage.key)?.icon) || icon({system:'cpu', third:'contact', range:'route'}[stage.key]))}${esc(stage.name)}${level ? risk(level) : text ? `<small>${esc(text)}</small>` : ''}</button>`).join('')
    const choices = entries.map(({stage, text}) => `<option value="${esc(stage.key)}" ${stage.id === s.id ? 'selected' : ''}>${esc(stage.name)}${text ? ' · ' + esc(text) : ''}</option>`).join('')
    const alerts = entries.filter(entry => entry.level).sort((a,b) => Number(b.level === 'critical') - Number(a.level === 'critical'))
    const summary = alerts.map(({stage, level}) => {
      const downstream = p.stages.filter(target => target.applicable && target.status !== 'COMPLETED' && D.effectiveDependencies(p,target).some(dep => dep.id === stage.id))
      const scope = downstream.map(target => target.name + '准入').join('、') || stage.name
      return `<div class="schedule-alert">${risk(level)}${linkButton(stage.name, 'open-item', {stage:stage.key, tab:'overview'})}<span>影响范围 · ${esc(scope)}</span></div>`
    }).join('')
    const schedule = s.applicable ? scheduleLine(s) : '不适用'
    return `<section id="project-stage-strip" class="schedule-panel test-stages" aria-label="测试执行阶段">
      <header class="test-stage-head"><h2>测试执行阶段</h2><span>已完成 ${stats.complete} / ${stats.stages}</span>
        ${writable ? linkButton('裁剪测试阶段','stage-scope') : ''}</header>
      ${summary ? `<div class="schedule-alerts" aria-label="阶段延期风险">${summary}</div>` : ''}
      <nav class="test-stage-nav" aria-label="选择测试阶段">${links}</nav>
      <select class="select test-stage-select" id="test-stage-select" aria-label="选择测试阶段">${choices}</select>
      <div class="selected-stage"><div class="node-title"><h3>${esc(s.name)}</h3>${status(s.status)}</div>
        <div class="selected-schedule"><span>阶段进度 <b>${progress == null ? '不适用' : progress + '%'}</b></span>
          ${progress == null ? '' : `<progress value="${progress}" max="100" aria-label="阶段进度">${progress}%</progress>`}
          ${s.start ? `<span>开始 ${date(s.start,s.start.length > 10)}</span>` : ''}<span>${schedule}</span>
          ${canSchedule ? linkButton('设置阶段时间','stage-time',{stage:s.key}) : ''}</div></div>
    </section>`
  }
  function progressPage(p) {
    const logs = (model.worklogs || []).filter(l => l.projectId === p.id)
    return head(p.name, '进度只读 · 未参加此项目，可查看团队进度，不能办理或执行。', button('返回项目列表','all-projects','arrow-left')) +
      projectBrief(p) +
      phasePanel(p) + '<h2 id="project-progress-tasks">交付任务</h2>' + table(['任务','责任人','状态','计划完成'],p.tasks.map(t => `<tr><td>${linkButton(t.title,'task-detail',{project:p.id,id:t.id})}</td><td>${esc(t.owner)}</td><td>${status(t.status)}</td><td>${date(t.due)}</td></tr>`),'暂无交付任务') +
      '<h2>工作记录</h2>' + table(['日期','记录人','工作内容','成果','工时','状态'],logs.map(l => `<tr><td>${date(l.date)}</td><td>${esc(l.recorderName)}</td><td>${esc(l.content)}</td><td>${esc(l.result)}</td><td>${esc(hoursText(l.hours))}</td><td>${l.status === 'VOIDED' ? '已作废' : '有效'}</td></tr>`),'暂无工作记录')
  }
  function qualityRow({project:p, stage:s, kind, item}) {
    const tag = kind === 'defect' ? 'Bug' : kind === 'issue' ? '一致性问题' : '变更影响'
    const stateLabel = kind === 'impact' && item.status === 'PENDING' ? pill('待评估','amber') : status(item.status)
    const source = {project:p.id, stage:s.key, kind, id:item.id}
    return `<li class="quality-row"><div><button type="button" class="text-link" id="quality-${esc(encodeURIComponent(JSON.stringify(Object.values(source))))}" data-action="quality-source" ${attr(source)}>${esc(item.title)}</button>
      <p>${esc(p.name)} · ${esc(s.name)} · ${esc(item.owner || s.owner || '责任人待分派')}</p></div>
      <div class="quality-labels">${pill(tag,'outline')}${item.severity ? pill(item.severity,item.severity === 'S1' ? 'red' : '') : ''}${stateLabel}</div></li>`
  }

  function projectList() {
    const all = model.projects
    const available = all.filter(p => p.classification !== 'CONTROLLED')
    const business = available.filter(p => !p.archived && participates(identity,p))
    const quality = business.flatMap(projectQualityItems).sort((a,b) => compareQualityItems(a.item,b.item))
    const activeQuality = quality.filter(row => !row.cleanup)
    const withQuality = new Set(activeQuality.map(row => row.project.id))
    const docCounts = new Map(business.map(p => [p.id, p.stages.filter(s => s.applicable).reduce((n,s) =>
      n + s.docs.filter(doc => !D.docCurrent(doc,s)).length, 0)]))
    const query = state.query.trim().toLowerCase()
    const matches = p => {
      if (query && ![p.code,p.name,p.classification === 'CONTROLLED' ? '' : p.tester].join(' ').toLowerCase().includes(query)) return false
      if (state.filter === 'quality') return withQuality.has(p.id)
      if (state.filter === 'documents') return docCounts.get(p.id) > 0
      return state.filter === 'active' ? !p.archived : state.filter === 'archived' ? !!p.archived : true
    }
    const list = all.filter(matches).sort((a,b) => compareProjectBrief(briefProjection(a,progressView(a)),briefProjection(b,progressView(b))))
    const listed = new Set(list.map(p => p.id))
    const items = activeQuality.filter(row => listed.has(row.project.id))
    const cleanup = quality.filter(row => row.cleanup && listed.has(row.project.id))
    const preview = state.qualityExpanded ? items : items.slice(0,4)
    const covered = list.filter(p => p.classification !== 'CONTROLLED')
    const active = covered.filter(p => !p.archived)
    const risks = active.map(p => selectProjectBrief(briefProjection(p, progressView(p))).risk)
    const delay = risks.filter(r => r?.kind === 'phase' || r?.kind === 'stage').length
    const category = risk => !risk ? 'clear' : ['phase','stage'].includes(risk.kind) ? 'delay' : 'quality'
    const leads = {}
    risks.forEach((risk, i) => { leads[category(risk)] ??= active[i] })
    renderVue(h(PortfolioOverview, {
      leads,
      points: active.slice(0,6).map(({id,code,name},i) => ({id,code,name,risk:risks[i]})),
      coverage: covered.length, active: active.length, delay,
      quality: risks.filter(Boolean).length - delay, highest: risks[0], top: active[0],
    }), portfolio)
    const secondary = hasBackup() ? `<details id="project-backup-menu" class="project-menu"><summary>备份与恢复</summary><div>${button('导出项目备份','backup','download')}${canRestore() ? button('导入 / 恢复','restore','upload') : ''}</div></details>` : ''
    if (state.layout === 'schedule') {
      scheduleRows = list.map(p => {
        const { state, node, deadline } = selectProjectBrief(briefProjection(p, progressView(p)))
        if (!p.archived && p.classification !== 'CONTROLLED') {
          for (const item of [p.currentPhaseInfo, ...(p.stages || [])]) if (item) watchRisk(item)
        }
        return {
          id:p.id, name:p.name, code:p.code, state,
          node:node?.nodeName || node?.name, late:!!delayLevel(node),
          deadline:node && !node.completed && node.status !== 'COMPLETED' ? deadline : Infinity,
        }
      })
    }
    const projectItem = p => {
      const title = linkButton(p.name,'open-project',{project:p.id})
      const name = `<div class="project-identity"><span class="project-glyph" aria-hidden="true">${icon(p.classification === 'CONTROLLED' ? 'shield-check' : p.archived ? 'archive' : 'folders')}</span>${title}<small class="mono">${esc(p.code)}</small></div>`
      const owner = p.classification === 'CONTROLLED' ? '受控目录' : esc(p.tester || '待分派')
      const next = assignedProjects([p], identity)[0]
      const shortcut = next ? button(next.status === 'in_progress' ? '继续任务' : '查看我的任务','task-detail','arrow-right','mini',{project:p.id,id:next.id})
        : canWrite(identity,p) && D.currentStage(p) ? linkButton('阶段任务','open-item',{project:p.id,tab:'tasks'}) : ''
      const record = next && next.status === 'in_progress'
        ? button('记进展','wl-new','plus','mini',{project:p.id,task:next.id,stage:next.stageId}) : ''
      const actions = shortcut || record ? `<div class="signal-actions">${next ? `<span class="next-task-name">${esc(next.title)}</span>` : ''}${shortcut}${record}</div>` : ''
      const brief = projectBrief(p,'compact')
      const phases = state.layout === 'grid' && p.classification !== 'CONTROLLED' && participates(identity, p) ? p.phases : null
      const plan = phases?.length ? `<details id="card-plan-${esc(p.id)}"><summary>项目节点 · 已完成 ${phases.filter(item => item.completed).length} / ${phases.length}</summary>
        ${phases.map(item => `<p>${esc(item.name)} · ${item.completed ? '已完成' : scheduleLine(item)}</p>`).join('')}</details>` : ''
      return state.layout === 'list' ? `<tr><td class="title-cell">${name}</td><td>${brief}</td><td>${owner}</td><td><div class="project-shortcut">${actions || '—'}</div></td></tr>`
        : `<article class="card project-card">${name}<div class="project-shortcut"><small>测试负责人 · ${owner}</small>${actions}</div>${brief}${plan}</article>`
    }
    const filters = [['all','全部项目',all.length],['active','未归档',all.filter(p => !p.archived).length],
      ['archived','已归档',all.filter(p => p.archived).length],['quality','待处理质量',withQuality.size],
      ['documents','待完成文档',[...docCounts.values()].filter(n => n > 0).length]]
    const stat = (label,count,key) => `<button type="button" class="stat-card" data-action="project-stat" data-value="${key}" aria-pressed="${state.filter === key}">${label} <b>${count}</b></button>`
    const stats = `<details id="project-counts" class="project-counts"><summary>项目统计</summary><div>${stat('管理中的项目',available.filter(p => !p.archived).length,'active')}
      ${stat('待处理质量事项',items.length,'quality')}${stat('待完成文档要求',[...docCounts.values()].reduce((a,b) => a+b,0),'documents')}
      ${stat('已归档项目',available.filter(p => p.archived).length,'archived')}</div></details>`
    const emptyResult = query || state.filter !== 'all' ? empty('没有符合条件的项目','可清除筛选或更换搜索词。') : empty('暂无项目','当前账号没有可展示的项目。')
    return `${head('项目管理','按最高风险和节点期限排序。',(canCreateProject() ? button('新建项目','new-project','plus','primary') : '') + secondary)}
      <div data-portfolio></div><section id="project-results" class="project-results" aria-labelledby="project-results-title">
      <div class="project-results-heading"><h2 id="project-results-title">项目进度</h2><span class="pill outline" role="status">${list.length} 个项目</span>${state.query || state.filter !== 'all' ? button('清除筛选','reset-project-filters','x','mini') : ''}${stats}</div>
      <div class="toolbar"><div class="filter-tabs" role="group" aria-label="项目范围">${filters.map(([key,text,n]) => `<button class="filter-tab ${key === state.filter ? 'active' : ''}" data-action="filter-project" data-value="${key}" aria-pressed="${key === state.filter}">${text}<small>${n}</small></button>`).join('')}</div>
      <span class="spacer"></span><label class="search">${icon('search')}<input id="project-search" type="search" aria-label="搜索项目" placeholder="名称、编号或负责人" value="${esc(state.query)}"></label>
      <div class="view-toggle" aria-label="项目显示方式">${[['list','列表显示','list'],['grid','卡片显示','layout-grid'],['schedule','节点时间轴','git-branch']].map(([key,label,ico]) => `<button data-action="layout" data-value="${key}" class="${state.layout === key ? 'active' : ''}" aria-label="${label}" title="${label}" aria-pressed="${state.layout === key}">${icon(ico)}${key === 'schedule' ? '<span>时间轴</span>' : ''}</button>`).join('')}</div></div>
      ${!list.length ? `<div class="card">${emptyResult}</div>` : state.layout === 'schedule' ? '<div data-node-schedule></div>' : state.layout === 'list' ? `<div class="project-ledger">${table(['项目名称 / 编号','<div class="ledger-head"><span>项目状态</span> <span>关键节点</span> <span>最高风险</span></div>','测试负责人','我的下一步'],list.map(projectItem))}</div>` : `<div class="grid3 project-tiles">${list.map(projectItem).join('')}</div>`}</section>
      <div class="overview-bottom"><section id="priority-todo" tabindex="-1" class="card" aria-label="待处理质量事项"><div class="card-head"><div><h2>待处理质量事项</h2><p>共 ${items.length} 项${items.length > 4 && !state.qualityExpanded ? ' · 显示前 4 项' : ''}</p></div>
      ${items.length > 4 ? `<button id="quality-expand" class="text-link" data-action="quality-expand" aria-expanded="${!!state.qualityExpanded}">${state.qualityExpanded ? '收起' : '查看全部'}</button>` : ''}</div>
      ${items.length ? `<ul class="quality-list">${preview.map(qualityRow).join('')}</ul>` : empty('暂无待处理质量事项','当前范围内没有未闭环的问题、Bug 或变更影响。')}</section>
      <section class="card"><div class="card-head"><h2>最近动态</h2><a class="text-link" href="#/audit">全部记录 ${icon('arrow-right')}</a></div><div class="card-pad">${model.audit.filter(a => listed.has(a.projectId)).slice(0,4).map(a => `<div class="activity"><div>${esc(a.action)}<p>${esc(all.find(p => p.id === a.projectId)?.name)} · ${esc(a.actor)}</p></div><time>${date(a.at,true)}</time></div>`).join('') || '<p class="muted">当前项目范围暂无操作记录。</p>'}</div></section></div>
      ${cleanup.length ? `<details class="card project-disclosure" id="project-cleanup"><summary>裁剪阶段待收尾事项 · ${cleanup.length} 项</summary><ul class="quality-list">${cleanup.map(qualityRow).join('')}</ul></details>` : ''}`
  }
  function projectPage() {
    const p = project(), s = stage();
    if (!p) return head('未找到项目', '该链接中的项目不存在，请返回项目列表。') + `<div class="card">${empty('请选择有效项目', '不会自动使用其他项目替代。', 'all-projects', '返回项目列表')}</div>`;
    if (p.classification === 'CONTROLLED') return head(p.name, '受控项目脱敏目录', button('返回项目列表', 'all-projects', 'arrow-left')) + notice('此处仅显示受控项目身份，不保存其需求、文档正文、执行证据或审批资料。正式办理需进入获准的受控系统。', 'amber', 'shield-lock') + `<div class="card card-pad mt"><div class="info-grid">${info('项目编号', p.code)}${info('目录性质', '受控项目索引')}${info('业务资料', '未载入本平台')}</div></div>`;
    if (!participates(identity, p)) return progressPage(p)
    if (!s) return head(p.name,p.code,button('返回项目列表','all-projects','arrow-left')) + projectBrief(p) +
      empty('暂无测试阶段','当前项目尚未登记测试阶段。') + button('项目档案','project-profile','folder-cog')
    const stats = scopedStats(p), progress = D.stageProgress(p, s), g = D.gates(p, s);
    const tabs = [['overview', '流程总览'], ...(s.key === 'config' ? [['checks', '指标核对', D.openIssues(s).length]] : []), ['documents', '阶段文档', s.docs.filter(d => !D.docCurrent(d, s)).length], ...(s.key === 'third' ? [['collaboration', '第三方协同']] : [['execution', '测试执行']]), ['defects', 'Bug 闭环', D.openDefects(s).length], ['tasks', '交付任务'], ['changes', '变更影响', s.impacts.filter(x => x.status !== 'CLOSED').length], ['history', '操作记录']];
    if (s.key === 'third') tabs.splice(tabs.findIndex(x => x[0] === 'documents'), 1);
    const tab = tabs.some(x => x[0] === route.tab) ? route.tab : 'overview';
    const contextBar = `<div class="context-bar"><a class="back" href="#/projects" aria-label="返回项目列表">${icon('arrow-left')}</a><span>项目详情</span>
      <select id="project-switch" class="select" aria-label="切换项目">${model.projects.map(x => `<option value="${esc(x.id)}" ${x.id === p.id ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select></div>`
    const management = button('项目成员','project-members','users') + button('项目档案','project-profile','folder-cog') +
      (manages(identity,p) && !p.archived ? button(p.paused ? '恢复项目' : '暂停项目','project-pause',p.paused ? 'play' : 'pause') : '') +
      (p.archived || manages(identity,p) ? button(p.archived ? '归档详情' : '归档核验','archive','archive') : '')
    const todos = inboxRows(model,identity).filter(row => row.project.id === p.id), first = todos[0]
    const inboxHref = '#/tasks?' + new URLSearchParams({project:p.id})
    const firstHref = first && (first.task || first.record) ? '#/tasks?' + new URLSearchParams({project:p.id,detail:first.task ? 'task' : 'source',itemProject:p.id,taskType:first.type,task:first.task,worklog:first.record,itemStage:first.stage}) : inboxHref
    const taskLine = p.archived ? '' : `<div class="project-todo-line"><a class="text-link" href="${esc(inboxHref)}">我的待办 ${todos.length} 项</a>
      ${first ? `<span>${esc(first.title)} · ${esc(first.owner)}</span><a class="text-link" href="${esc(firstHref)}">${esc(first.task ? inboxActionLabel(first) : first.record ? '查看来源记录' : '查看项目待办')}</a>` : ''}</div>`
    const quickLog = s.applicable && !['COMPLETED','CANCELLED'].includes(s.status) && canWrite(identity,p) ? button('记录阶段工作','wl-new','plus','mini',{project:p.id,stage:s.id}) : ''
    const projectHeader = `${contextBar}<header class="project-title"><h1>${esc(p.name)}</h1><span class="mono">${esc(p.code)}</span>
      <div class="signal-actions">${quickLog}${linkButton('阶段记录','wl-context-records',{project:p.id,stage:s.key})}
        ${linkButton('阶段功能 · ' + tabs.length + ' ↓','jump-stage-tabs',{project:p.id})}</div>
      ${Number.isFinite(stats.progress) ? `<div data-flow-orbit="${stats.progress}"></div>` : ''}</header>
      ${projectBrief(p,'twin')}<div class="twin-tools">${taskLine}<details id="project-tools-${esc(p.id)}" class="project-management project-disclosure"><summary>更多项目操作</summary><div class="project-tools">${management}</div>
      ${p.description ? `<p>${esc(p.description)}</p>` : ''}</details></div>
      ${p.archived ? `<div class="archived-banner">${icon('archive')}已归档 · ${esc(p.archived.evidence)} · ${date(p.archived.at,true)}</div>` : p.paused ? notice('项目已暂停。暂停期间保留历史进度，暂停新的执行。','amber','pause') : ''}
      ${p.legacySummary ? notice('已保留旧原型数据。' + linkButton('查看原始资料','legacy-records'),'amber') : ''}`
    const stageActions = `${canWrite(identity,p) ? button('阶段配置', 'stage-settings', 'sliders-horizontal') : ''}${!p.archived && s.applicable && manages(identity,p) ? s.status === 'COMPLETED' ? button('申请重开', 'stage-reopen', 'rotate-ccw') : `${['EXECUTING', 'PAUSED'].includes(s.status) ? button(s.status === 'PAUSED' ? '恢复阶段' : '暂停阶段', 'stage-pause', s.status === 'PAUSED' ? 'play' : 'pause') : button('核验并启动', 'stage-start', 'play', 'primary')}${s.status === 'EXECUTING' ? button('阶段准出', 'stage-complete', 'badge-check', 'primary') : ''}` : ''}`;
    const legacyNotice=(p.legacyImpactBacklog||[]).length?notice(`${p.legacyImpactBacklog.length} 项历史事项的来源阶段尚待确认，确认并闭环前不能归档。${linkButton('查看并确认归属','legacy-impact-list')}`,'amber'):'';
    return `<div class="pm-twin-detail">${projectHeader}<div class="stage-quick"><strong>当前测试阶段 · ${esc(s.name)}</strong>${button('查看阶段任务','jump-tasks','arrow-right','primary',{project:p.id})}</div><details class="node-fold" id="timeline-${esc(p.id)}"><summary>项目节点与完整时间线 · ${esc(p.currentPhaseInfo?.name || '查看计划')}</summary>${phasePanel(p,true)}</details>${legacyNotice}${stagePanel(p,s,stats,progress)}<div class="stage-heading"><div>${pill(`第 ${esc(s.cycle)} 周期`, 'outline')}<p>${esc(D.STAGES.find(x => x.key === s.key).description)} · 负责人 ${esc(s.owner)} · 流程 v${esc(s.configVersion)}</p></div><div class="page-actions">${stageActions}</div></div><div class="stage-tabs" role="navigation" aria-label="阶段工作区">${tabs.map(([key, name, n]) => `<button id="stage-tab-${key}" data-action="tab" data-tab="${key}" ${tab === key ? 'aria-current="page"' : ''} class="${tab === key ? 'active' : ''}">${name}${n ? `<span class="tab-count">${n}</span>` : ''}</button>`).join('')}</div><section class="stage-content" aria-labelledby="stage-tab-${tab}">${({ overview: overviewPanel, checks: checksPanel, documents: documentsPanel, execution: executionPanel, defects: defectsPanel, tasks: tasksPanel, collaboration: collaborationPanel, changes: changesPanel, history: historyPanel })[tab](p, s, g, progress)}</section><div class="project-work-summary">${W.projectSummary(p, s)}</div></div>`;
  }
  function gateRows(rows, p, s) {
    const quality = projectQualityItems(p).filter(row => row.stage.id === s.id)
    const writable = canWrite(identity,p) && s.applicable && s.status !== 'COMPLETED'
    return rows.map(x => {
      let action = 'open-item', label = '查看依据', owner = s.owner
      const target = {project:p.id,stage:s.key,tab:x.tab}
      const kinds = {impact:['impact'],consistency:['issue'],defects:['defect','issue']}[x.key]
      const source = !x.ok && kinds && quality.find(row => kinds.includes(row.kind))
      if (source) {
        action = 'quality-source'; label = source.item.title; owner = source.item.owner || owner
        Object.assign(target,{kind:source.kind,id:source.item.id})
      } else if (x.tab === 'overview') {
        action = 'gate-evidence'; target.gate = x.key
        if (x.key === 'projectFacts') action = x.ok || !writable ? 'project-profile' : 'edit-project'
        if (!x.ok && ['scope','sources','site'].includes(x.key) && writable) action = 'stage-input'
      } else if (!x.ok && x.key === 'consistency') {
        const check = s.checks.find(c => c.status === 'PENDING' || c.revision !== s.inputRevision || ['MISSING','PROBLEM'].includes(c.status) && !s.issues.some(i => i.checkId === c.id))
        if (check) { action = 'edit-check'; target.id = check.id; label = check.metric || '核对指标' }
      } else if (!x.ok && ['documents','finalDocs'].includes(x.key)) {
        const doc = s.docs.find(d => ['RECORD','REPORT'].includes(d.type) === (x.key === 'finalDocs') && !D.docCurrent(d,s))
        if (doc) { action = doc.version ? 'document-detail' : 'assistant'; target.type = doc.type; label = doc.label }
      } else if (!x.ok && x.key === 'tasks') {
        const task = p.tasks.find(t => t.stageId === s.id && t.status !== 'DONE')
        if (task) { action = 'task-detail'; target.id = task.id; label = task.title; owner = task.owner }
      } else if (!x.ok && x.key === 'cases') {
        const c = s.cases.find(c => c.status !== 'APPROVED' || c.revision !== s.inputRevision)
        if (c) { action = 'case-detail'; target.id = c.id; label = c.code || c.title }
      } else if (!x.ok && x.key === 'results' && s.key === 'third') {
        const item = s.external.items.find(i => i.status !== 'CLOSED')
        if (item) { action = 'collab-detail'; target.id = item.id; label = item.title; owner = item.owner }
      }
      return `<div class="gate-row"><span class="gate-indicator ${x.ok ? '' : 'pending'}">${icon(x.ok ? 'check' : 'minus')}</span>
        <div class="gate-copy"><span>${esc(x.label)}</span><p>${x.ok ? '已满足' : '待补齐'} · ${esc(x.detail)}</p><small>责任人 · ${esc(owner || '待分派')}</small></div>
        ${linkButton(label,action,target,'arrow-up-right')}</div>`
    }).join('')
  }
  function overviewPanel(p, s, g) {
    const batch = D.activeBatch(s), before = s.docs.filter(d => !['RECORD', 'REPORT'].includes(d.type));
    const steps = s.key === 'third' ? [
      { title: '协同准备', text: '明确委托机构、联系人、范围与测试计划', tab: 'collaboration', ok: !!s.external.organization && !!s.scope, tags: [s.external.organization || '机构待登记'] },
      { title: '送测与资料交接', text: '交接版本清单，核验前置阶段与启动条件', tab: 'collaboration', ok: !!s.external.handover, tags: [s.external.handover || '交接未确认'] },
      { title: '配合测试与问题整改', text: '跟踪配合事项，逐项提交并验证处理证据', tab: 'collaboration', ok: s.external.items.length && s.external.items.every(i => i.status === 'CLOSED'), tags: [`${s.external.items.filter(i => i.status === 'CLOSED').length} / ${s.external.items.length} 项闭环`] },
      { title: '外部报告与结论确认', text: '接收最终报告，独立确认范围与结论后准出', tab: 'collaboration', ok: s.external.verified, tags: [s.external.verified ? '内部已确认' : '待接收与确认'] }
    ] : [
      { title: s.key === 'config' ? '输入核对与问题闭环' : '测试范围与输入确认', text: s.key === 'config' ? '对照合同、需求与原型，整改后由独立人员复核' : '明确本阶段范围、适用输入及环境条件', tab: s.key === 'config' ? 'checks' : 'overview', ok: g.preparation.filter(x => !['documents', 'impact'].includes(x.key)).every(x => x.ok), tags: s.key === 'config' ? [`${s.checks.length} 项指标`, `${D.openIssues(s).length} 项未闭环`] : [s.source || '输入待确认'] },
      { title: '材料准备与评审', text: '在文档助手办理材料，用例版本独立审核', tab: 'documents', ok: before.every(d => D.docCurrent(d, s)), tags: before.map(d => `${D.DOCS[d.type]} ${D.docCurrent(d, s) ? '已评审' : '待办理'}`) },
      { title: '测试执行与缺陷回归', text: '每次交付独立成批，执行证据与回归结果可追溯', tab: 'execution', ok: g.completion.find(x => x.key === 'results').ok && !D.openDefects(s).length, tags: [batch ? `${batch.build} / ${batch.code}` : '送测待登记', `${D.openDefects(s).length} 个未关 Bug`] },
      { title: '结论评审与阶段准出', text: '核验测试记录、报告和交付任务，满足条件后完成', tab: 'documents', ok: s.status === 'COMPLETED', tags: [s.status === 'COMPLETED' ? '已完成' : '记录与报告待核验'] }
    ];
    const checkingExit=s.status==='EXECUTING', startRows=[...g.global,...g.preparation,...g.execution,...(checkingExit?g.completion:[])], blocked=startRows.filter(x=>!x.ok);
    return `<div class="grid2"><section class="card"><div class="card-head"><h2>本阶段工作流程</h2>${pill('四环节 · 三道门', 'outline')}</div><div class="flow-list">${steps.map((x, i) => `<div class="flow-step"><span class="step-number ${x.ok ? 'done' : !steps.slice(0, i).some(v => !v.ok) ? 'active' : ''}">${x.ok ? icon('check') : i + 1}</span><div class="step-content"><h3>${x.title}</h3><p>${x.text}</p><div class="step-tags">${x.tags.map(t => pill(t, 'outline')).join('')}</div></div>${button(x.ok ? '查看' : '进入办理', x.tab === 'overview' ? (x.ok ? 'gate-evidence' : 'stage-input') : 'tab', 'arrow-right', 'mini', { tab: x.tab, gate:'scope' })}</div>`).join('')}</div><div class="card-foot">${icon('git-branch')}准备工作可并行 · 执行时严格核验前置与当前版本</div></section><section class="card"><div class="card-head"><h2>当前阻塞</h2>${pill(blocked.length ? `${blocked.length} 项待处理` : checkingExit?'准出条件齐备':'准入条件齐备', blocked.length ? 'amber' : 'green')}</div>${blocked.length?`<div class="gate-list">${gateRows(blocked,p,s)}</div>`:`<div class="card-pad muted">当前阶段的检查条件均已满足，可继续办理。</div>`}<details id="stage-gates-${esc(s.id)}" class="gate-details"><summary>查看全部 ${startRows.length} 项${checkingExit?'准出':'准入'}条件</summary><div class="gate-list">${gateRows(startRows,p,s)}</div></details><div class="card-foot">${icon('shield-check')}准入判断读取各业务记录，任务完成不等于门禁通过</div></section></div><section class="card mt"><div class="card-head"><div><h2>本阶段输入与安排</h2><p>明确引用版本，后续变更进入影响评估</p></div>${!p.archived && s.applicable && s.status !== 'COMPLETED' ? button('维护输入', 'stage-input', 'square-pen', 'mini') : ''}</div><div class="card-pad"><div class="info-grid">${info('测试范围', s.scope)}${info('输入资料及版本', s.source)}${info('阶段计划', s.start || s.end ? `${date(s.start, true)} — ${date(s.deadlineAt || s.end, true)}` : '计划草案，待确认')}${s.key === 'config' ? info('合同指标版本', s.contract) + info('需求文档版本', s.requirement) + info('原型版本', s.prototype) : info('前置阶段', D.effectiveDependencies(p, s).map(x => x.name).join('、') || '无执行依赖') + info('实际开始', s.actualStart ? date(s.actualStart, true) : '') + info('实际完成', s.actualEnd ? date(s.actualEnd, true) : '')}${s.key === 'range' ? info('靶场与环境', s.location) + info('保障条件', s.safeguards) : ''}</div></div></section>`;
  }
  function checksPanel(p, s) {
    if (s.key !== 'config') return empty('本阶段无需三方一致性核对', '可在配置项测试阶段查看核对问题。');
    const unclosed = D.openIssues(s), pending = s.checks.filter(x => x.status === 'PENDING').length;
    const issueList = [...s.issues].sort(compareQualityItems).filter(i => state.issueFilter === 'all' || state.issueFilter === 'open' && i.status !== 'CLOSED' || state.issueFilter === 'closed' && i.status === 'CLOSED');
    return `${notice('配置项核心管控点：未核对范围或未闭环不一致项将阻止正式测试准入。数量由明细实时计算。', unclosed.length || pending ? 'amber' : 'green', 'scan-line')}<div class="metric-line">${[[s.checks.length, '合同指标总数', ''], [pending, '待核对', 'amber'], [unclosed.length, '未闭环不一致项', 'red'], [s.issues.filter(x => x.status === 'CLOSED').length, '已闭环问题', 'green']].map(([n, label, c]) => `<div class="mini-metric"><div class="number ${c}">${n}</div><label>${label}</label></div>`).join('')}</div><div class="section-title"><div><h2>合同指标 — 需求 — 原型核对矩阵</h2><p>每一项结果都固定到具体的来源版本</p></div>${!p.archived && s.applicable && s.status !== 'COMPLETED' ? button('登记核对项', 'new-check', 'plus') : ''}</div>${table(['合同指标 / 内容', '对应需求及版本', '原型位置及版本', '核对结果', '问题关联', ''], s.checks.map(x => `<tr><td class="title-cell"><strong>${esc(x.description)}</strong><small class="mono">${esc(x.contract)} / ${esc(x.metric)}</small></td><td>${esc(x.requirement || '缺失 / 待确认')}</td><td><span class="line-clamp">${esc(x.prototype || '缺失 / 待确认')}</span></td><td>${x.status === 'MISSING' ? pill('缺失', 'red') : status(x.status)}${x.revision !== s.inputRevision ? '<small class="red" style="display:block">依据过期</small>' : ''}</td><td>${s.issues.filter(i => i.checkId === x.id).length} 项</td><td>${linkButton('查看 / 核对', 'edit-check', { id: x.id })}</td></tr>`), '尚未登记合同指标')}<div class="section-title mt"><div><h2>一致性问题单</h2><p>整改、解决事实与测试复核分别留痕</p></div><div class="flex"><select id="issue-filter" class="select" aria-label="问题闭环筛选">${[['all', '全部问题'], ['open', '未闭环'], ['closed', '已闭环']].map(([k, v]) => `<option value="${k}" ${state.issueFilter === k ? 'selected' : ''}>${v}</option>`).join('')}</select>${!p.archived && s.applicable && s.status !== 'COMPLETED' ? button('提出问题', 'new-issue', 'plus', 'primary') : ''}</div></div>${table(['问题 / 合同指标', '问题类型', '闭环状态', '整改责任人', '计划关闭', '操作'], issueList.map(x => `<tr><td class="title-cell">${linkButton(x.title, 'issue-detail', { id: x.id })}<small class="mono">${esc(x.contract)} / ${esc(x.metric)}</small></td><td>${pill(x.kind === 'MISSING' ? '缺失' : '存在问题', x.kind === 'MISSING' ? 'amber' : 'red')}</td><td>${status(x.status)}</td><td>${esc(x.owner)}</td><td class="muted">${date(x.due)}</td><td>${linkButton(!canWrite(identity,p) || !s.applicable || s.status === 'COMPLETED' || x.status === 'CLOSED' ? '查看记录' : x.status === 'PENDING_REVIEW' ? '查看复核' : '整改', 'issue-detail', { id: x.id }, 'arrow-up-right')}</td></tr>`), '暂无一致性问题', `共 ${issueList.length} 条 · 问题关闭必须有解决事实、证据及独立复核`)}`;
  }
  function documentsPanel(p, s) {
    const current = s.docs.filter(doc => D.docCurrent(doc,s)).length
    const cards = s.docs.map(d => {
      const ledger = d.version ? `<p><b class="mono">${esc(d.documentId)} · v${esc(d.version)}</b></p>
        <p>输入修订 ${esc(d.sourceRevision)} · 第 ${esc(d.cycle)} 周期 · ${(d.opinions || []).filter(o => o.status !== 'CLOSED').length} 条意见待闭环</p>`
        : '<p>当前版本未关联</p>'
      return `<article class="card stage-document"><header><h3>${esc(d.label)}</h3>${docStatus(d,s)}</header>${ledger}
        <small>${['RECORD','REPORT'].includes(d.type) ? '阶段准出必需' : '测试准入必需'}${d.template ? ' · ' + esc(d.template) : ''}</small>
        <div class="actions">${d.version ? linkButton('版本与评审','document-detail',{type:d.type}) : ''}
        ${linkButton(d.version ? '查看关联文档' : '前往文档助手','assistant',{type:d.type},'arrow-up-right')}</div></article>`
    }).join('')
    return `<div class="section-title"><div><h2>阶段文档要求</h2><p>${s.docs.length} 项必需文档 · ${current} 项当前版本评审有效</p></div>
      ${button('进入文档助手','assistant','external-link')}</div>${cards ? `<div class="doc-grid">${cards}</div>` : empty('本阶段暂无文档要求','已登记的阶段文档要求会在这里显示。')}`
  }
  function docStatus(d, s) { return d.version && (!D.docCurrent(d, s) && d.status === 'APPROVED' || d.sourceRevision !== s.inputRevision || d.cycle !== s.cycle) ? pill('依据待更新', 'amber') : status(d.status); }
  function executionPanel(p, s) {
    const current = D.activeBatch(s), b = state.batchId ? s.batches.find(x => x.id === state.batchId) || current : current;
    const list = b?.cases || s.cases, c = list.find(x => x.id === state.selectedCase) || list[0], result = b?.results[c?.id];
    const readonly = !canWrite(identity,p) || !s.applicable || s.status === 'COMPLETED' || b?.id !== current?.id;
    const canExecute = !readonly && !!b && s.status === 'EXECUTING' && !p.paused && b.inputRevision === s.inputRevision
    const blocked = b?.cases.filter(c => ['FAIL','BLOCKED'].includes(b.results[c.id]?.result)) || []
    return `<div class="section-title"><div><h2>用例、送测与执行</h2><p>固定交付身份，每个批次保存独立的用例与结果快照</p></div><div class="flex">${!p.archived && s.applicable && s.status !== 'COMPLETED' ? button('新增用例', 'new-case', 'plus') + button('登记新送测', 'new-batch', 'package-plus', 'primary') : ''}</div></div>${b ? `<div class="engine-banner"><span class="object-icon">${icon('package-check')}</span><div><h3>${esc(b.code)} · ${esc(b.build)} ${b.id !== current?.id ? pill('历史快照，只读', 'outline') : ''}</h3><p>${esc(b.baseline)} · ${esc(b.environment)} · 第 ${esc(b.cycle)} 周期 · 输入修订 ${esc(b.inputRevision)}</p></div><div class="engine-status">批次通过 ${b.cases.filter(c => b.results[c.id]?.result === 'PASS').length} / ${b.cases.length}<div class="progress" style="width:130px"><span style="width:${b.cases.length ? 100 * b.cases.filter(c => b.results[c.id]?.result === 'PASS').length / b.cases.length : 0}%"></span></div></div></div>${blocked.length ? notice('当前批次失败或阻塞 ' + blocked.length + ' 条 · ' + blocked.map(c => linkButton(c.code || c.title,'select-case',{id:c.id})).join('、'),'amber') : ''}` : notice('尚未登记送测批次。先编写并审核用例，再登记构建、环境与基线。', 'amber')}<div class="flex mb"><span class="muted small">当前阶段 ${s.cases.length} 条用例 · ${s.batches.length} 个独立批次</span><span class="spacer"></span>${s.batches.length ? `<select id="batch-select" class="select" aria-label="查看测试批次">${[...s.batches].reverse().map(x => `<option value="${esc(x.id)}" ${x.id === b?.id ? 'selected' : ''}>${esc(x.code)} / ${esc(x.build)}${x.cycle !== s.cycle ? ' / 历史周期' : ''}</option>`).join('')}</select>` : ''}</div>${c ? `<div class="card split-workspace"><div class="case-list">${list.map(x => `<button class="case-option ${c.id === x.id ? 'active' : ''}" data-action="select-case" data-id="${esc(x.id)}"><div class="flex"><span class="mono muted">${esc(x.code)}</span><span class="spacer"></span>${status(b?.results[x.id]?.result || 'NOT_RUN')}</div><p>${esc(x.title)}</p></button>`).join('')}</div><div class="workspace-content"><div class="flex"><span class="mono muted">${esc(c.code)} · v${esc(c.version)}</span><span class="spacer"></span>${status(c.status)}${!readonly ? linkButton('用例办理', 'case-detail', { id: c.id }) : ''}</div><h2 style="margin-top:12px">${esc(c.title)}</h2><div class="detail-section"><h4>前置条件</h4><p>${esc(c.precondition)}</p></div><div class="grid2 equal"><div class="detail-section"><h4>操作步骤</h4><p>${esc(c.steps)}</p></div><div class="detail-section"><h4>预期结果</h4><p>${esc(c.expected)}</p></div></div><div class="detail-section"><h4>来源与版本</h4><p>${esc(c.source)}</p></div><div class="result-box"><div class="flex"><h4>本批次实际结果</h4><span class="spacer"></span>${status(result?.result || 'NOT_RUN')}</div><p>${esc(result?.actual || '尚未登记本批次执行结果，历史结果不会自动替代。')}</p>${result ? `<small class="muted">${esc(result.evidence)} · ${esc(result.actor)} · ${date(result.at, true)}</small>${result.attachmentId ? `<div>${linkButton('查看执行附件', 'attachment', { id: result.attachmentId }, 'paperclip')}</div>` : ''}` : ''}</div>${!readonly ? `<div class="flex mt">${canExecute ? button('登记执行结果', 'record-result', 'clipboard-pen-line', 'primary', { id: c.id }) : ''}${button('登记 Bug', 'new-defect', 'bug', '', { case: c.id })}<span class="spacer"></span>${!canExecute ? `<span class="muted small">${p.paused ? '项目已暂停' : s.status !== 'EXECUTING' ? '须先通过准入并启动阶段' : '须登记当前修订的送测批次'}</span>` : ''}</div>` : ''}</div></div>` : `<div class="card">${empty('本阶段尚无测试用例', '从来源测试点编写前置、步骤与预期，审核后才可冻结到正式批次。', readonly ? '' : 'new-case', '编写第一条用例')}</div>`}${s.cases.some(x => x.status !== 'APPROVED' || x.revision !== s.inputRevision) ? `<section class="card mt"><div class="card-head"><h2>待审核用例</h2></div><div class="gate-list">${s.cases.filter(x => x.status !== 'APPROVED' || x.revision !== s.inputRevision).map(x => `<div class="gate-row"><span class="gate-indicator pending">${icon('clock')}</span><div class="gate-copy">${esc(x.code)} · ${esc(x.title)}<p>${x.revision !== s.inputRevision ? '输入依据过期，需编制新版本' : '须由非贡献人审核'}</p></div>${linkButton('办理', 'case-detail', { id: x.id })}</div>`).join('')}</div></section>` : ''}`;
  }
  function defectsPanel(p, s) {
    return `<div class="section-title"><div><h2>Bug 闭环管理</h2><p>发现阶段固定，修复交付、回归批次和关闭证据连续追溯</p></div>${!p.archived && s.applicable && s.status !== 'COMPLETED' ? button('登记 Bug', 'new-defect', 'plus', 'primary') : ''}</div><div class="metric-line">${[[s.defects.length, '缺陷总数', ''], [D.openDefects(s).length, '未关闭', 'red'], [s.defects.filter(x => x.status === 'REGRESSION_PENDING').length, '待回归', 'amber'], [s.defects.filter(x => x.status === 'CLOSED').length, '已关闭', 'green']].map(([n, label, cls]) => `<div class="mini-metric"><div class="number ${cls}">${n}</div><label>${label}</label></div>`).join('')}</div>${table(['缺陷 / 发现版本', '严重度', '处理状态', '责任人', '修复构建', '操作'], [...s.defects].sort(compareQualityItems).map(x => `<tr><td class="title-cell">${linkButton(x.title, 'defect-detail', { id: x.id })}<small class="mono">${esc(idLabel(x))} · ${esc(x.discoveredBuild || '外部发现')} · ${esc(s.name)}</small></td><td>${pill(x.severity || '严重度未登记', x.severity === 'S1' ? 'red' : 'amber')}</td><td>${status(x.status)}</td><td>${esc(x.owner)}</td><td class="mono">${esc(x.fixBuild || '待交付')}</td><td>${linkButton(!canWrite(identity,p) || !s.applicable || s.status === 'COMPLETED' ? '查看记录' : x.status === 'REGRESSION_PENDING' ? '查看回归' : x.status === 'CLOSED' ? '查看关闭记录' : '登记修复', 'defect-detail', { id: x.id }, 'arrow-up-right')}</td></tr>`), '本阶段暂无缺陷', '未关闭缺陷将阻断阶段完成；外部状态不能替代平台验证')}`;
  }
  function tasksPanel(p, s) {
    const closeout = p.tasks.filter(t => !t.stageId)
    return taskTable(p,p.tasks.filter(t => t.stageId === s.id)) + (closeout.length ? `<details class="card project-disclosure mt"><summary>项目收尾任务 · ${closeout.length} 项</summary>${taskTable(p,closeout,true)}</details>` : '')
  }
  function workdays(from, to) {
    const start = new Date((from || '').slice(0, 10) + 'T12:00:00Z'), end = new Date((to || '').slice(0, 10) + 'T12:00:00Z');
    if (!Number.isFinite(start.getTime()) || !Number.isFinite(end.getTime())) return null;
    const direction = end >= start ? 1 : -1; let days = 0, cursor = new Date(start);
    while (direction * (end - cursor) > 0) { cursor.setUTCDate(cursor.getUTCDate() + direction); if (![0, 6].includes(cursor.getUTCDay())) days += direction; if (Math.abs(days) > 30000) break; }
    return days;
  }
  function duePill(task) {
    if (task.status === 'DONE') return '';
    const today = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10), n = workdays(today, task.due);
    return n === null ? pill('日期待确认', 'outline') : n < 0 ? pill(`逾期 ${Math.abs(n)} 工作日`, 'red') : n <= 5 ? pill(n === 0 ? '本日到期' : `${n} 工作日后到期`, 'amber') : '';
  }
  function taskTable(p, tasks, closeout = false) {
    const heading = `<div class="section-title"><div><h2>${closeout ? '项目收尾' : '交付任务与节点'}</h2><p>任务、时间线和阶段流程读取同一份记录；完成须有成果及独立验证</p></div><div class="flex"><div class="view-toggle"><button class="${state.taskLayout === 'list' ? 'active' : ''}" data-action="task-layout" data-value="list" aria-label="任务列表">${icon('list')}</button><button class="${state.taskLayout === 'timeline' ? 'active' : ''}" data-action="task-layout" data-value="timeline" aria-label="任务时间线">${icon('git-branch')}</button></div>${!closeout && !p.archived && stage()?.applicable && stage()?.status !== 'COMPLETED' && manages(identity,p) ? button('新增任务', 'new-task', 'plus') : ''}</div></div>`;
    if (state.taskLayout === 'timeline' && !tasks.length) return heading + empty('该阶段暂无交付任务','任务列表和时间线会同步显示已派发的任务。')
    if (state.taskLayout === 'timeline') return heading + `<section class="card card-pad"><div class="timeline">${[...tasks].sort((a, b) => (a.due || '9999').localeCompare(b.due || '9999')).map(t => `<div class="timeline-item"><div class="flex">${linkButton(t.title, 'task-detail', { id: t.id, project: p.id })}<span class="spacer"></span>${status(t.status)}${duePill(t)}</div><time>计划 ${date(t.due)} · ${esc(t.owner)}${t.completedAt ? ' · 完成 ' + date(t.completedAt, true) : ''}</time><p class="muted small" style="margin-top:5px">${esc(t.evidence || '待提交交付成果')}</p></div>`).join('')}</div></section>`;
    return heading + table(['任务 / 交付物', '责任人', '办理状态', '计划完成', '完成依据', '操作'], tasks.map(t => `<tr><td class="title-cell">${linkButton(t.title, 'task-detail', {id:t.id, project:p.id})}<small>${esc(p.stages.find(x => x.id === t.stageId)?.name || '项目收尾')}</small></td><td>${esc(t.owner)}</td><td>${status(t.status)}</td><td class="muted">${date(t.due)}<div style="margin-top:4px">${duePill(t)}</div></td><td><span class="line-clamp muted">${esc(t.evidence || '待提交成果')}</span><small class="wl-cell-note">${W.logCount(p, t)} 条工作记录</small></td><td>${linkButton(t.status === 'IN_REVIEW' && reviewAllowed(p,t) ? '验证' : ['TODO','IN_PROGRESS'].includes(t.status) && workAllowed(p,t) ? '办理' : '查看', 'task-detail', { id: t.id, project: p.id })}</td></tr>`), '该阶段暂无交付任务', `${tasks.length} 项任务 · 初始日期为草案 · 提醒按周一至周五估算，不含调休配置`);
  }
  function collaborationPanel(p, s) {
    const x = s.external;
    return `<div class="collab-handover"><section class="card"><div class="card-head"><h2>第三方机构与送测交接</h2>${!p.archived && s.applicable && s.status !== 'COMPLETED' ? button('维护协同信息', 'external-edit', 'square-pen', 'mini') : ''}</div><div class="card-pad"><div class="info-grid two">${info('测评机构', x.organization)}${info('联系人 / 渠道', x.contact)}${info('委托测试范围', x.scope)}${info('计划测试日期', x.planned ? date(x.planned) : '')}${info('送测交接及版本清单', x.handover)}${info('当前内部确认', x.verified ? '已独立核验' : '待核验')}</div></div></section></div><div class="section-title mt"><div><h2>配合事项与问题整改</h2><p>逐项记录负责人、处理证据和独立核验</p></div>${!p.archived && s.applicable && s.status !== 'COMPLETED' && manages(identity,p) ? button('新增协同事项', 'new-collab', 'plus', 'primary') : ''}</div>${table(['协同事项', '性质', '责任人', '状态', '处理证据', '操作'], [...x.items].sort(compareQualityItems).map(i => `<tr><td class="title-cell"><strong>${esc(i.title)}</strong></td><td>${esc(i.kind || '配合事项')}</td><td>${esc(i.owner)}</td><td>${status(i.status)}</td><td class="muted"><span class="line-clamp">${esc(i.evidence || '待办理')}</span></td><td>${linkButton('办理 / 追溯', 'collab-detail', { id: i.id })}</td></tr>`), '暂无第三方协同事项')}<section class="card"><div class="card-head"><h2>外部报告与最终结论</h2>${x.verified ? pill('已确认', 'green') : pill('待确认', 'amber')}</div><div class="card-pad"><div class="info-grid two">${info('外部报告及版本', x.report)}${info('内部结论与依据', x.conclusion)}</div>${!p.archived && s.applicable && s.status !== 'COMPLETED' ? `<div class="flex mt">${button('登记报告 / 结论', 'external-edit', 'file-input', 'mini')}${actionButton('独立确认', 'external-verify', 'badge-check', 'mini')}</div>` : ''}<p class="form-note">第三方不创建平台账号。报告为外来材料，保留提供方、版本与交接事实。</p></div></section>`;
  }
  function changesPanel(p, s) {
    const open=s.impacts.filter(x=>x.status!=='CLOSED').length;
    const rows=[...s.impacts].sort(compareQualityItems).map(i=>`<tr><td class="title-cell"><strong>${esc(i.title)}</strong><small>${esc(i.reason)}</small></td><td>${esc(({KNOWLEDGE_CHANGE:'知识版本变更',INPUT_CHANGE:'输入变更',CUSTOMER_SUGGESTION:'甲方整改建议',OTHER:'其他影响',LEGACY_IMPACT:'历史影响'})[i.sourceType]||'阶段影响')}<small>${esc(i.requester||'')}</small></td><td class="mono">v${esc(i.revision||1)}</td><td>${i.status==='PENDING'?pill('待评估','amber'):status(i.status)}</td><td>${esc(({REVISE_CASE:'修订用例',RETEST:'重新测试',REVISE_TEMPLATE:'修订模板',NEW_REPORT:'新建报告',NO_IMPACT:'确认不受影响',REUSE:'有据沿用',REWORK:'重新编制 / 重测'})[i.decision]||'待核清')}</td><td><div class="flex">${linkButton('详情','impact-detail',{id:i.id})}${!p.archived&&s.applicable&&s.status!=='COMPLETED'?(i.status==='PENDING'?linkButton('提交处置','impact-action',{id:i.id,actionkind:'resolve'}):i.status==='IN_REVIEW'&&manages(identity,p)&&![i.createdBy,i.resolvedBy].includes(identity.id)?linkButton('独立复核','impact-action',{id:i.id,actionkind:'verify'}):''):''}</div></td></tr>`);
    return `${notice('输入版本变更会自动生成影响项；甲方临时整改建议也登记在本阶段。处置结论经独立复核后关闭，未闭环影响阻断阶段准入与准出。','','git-compare-arrows')}<div class="section-title mt"><div><h2>阶段变更影响</h2><p>输入修订 v${esc(s.inputRevision)} · ${open} 项未闭环</p></div>${!p.archived&&s.applicable&&s.status!=='COMPLETED'?button('登记甲方整改建议','impact-create','plus','primary'):''}</div><div class="impact-ledger">${table(['影响事项 / 依据','来源','修订','状态','处置方式','操作'],rows,'当前阶段没有变更影响事项','影响项随本阶段留痕，不建立项目级重复主单；窄屏可左右滑动查看完整字段。')}</div>${s.history.length?`<details id="stage-history-${esc(s.id)}" class="card mt project-disclosure stage-history"><summary>历史周期 · ${s.history.length} 条</summary><div class="card-pad timeline">${s.history.map(h=>`<div class="timeline-item">第 ${esc(h.cycle)} 周期 · ${esc(h.reason)}<time>${date(h.start,true)} — ${date(h.end,true)} · 重开 ${date(h.reopenedAt,true)}</time></div>`).join('')}</div></details>`:''}`;
  }

  function historyPanel(p,s) {
    const entries = model.audit.filter(a => a.projectId === p.id && a.stageId === s.id).sort((a,b) => Date.parse(b.at) - Date.parse(a.at))
    return `<div class="section-title"><h2>阶段操作记录</h2><span>${entries.length} 条</span></div>` + auditTable(entries.slice(0,1))
      + (entries.length > 1 ? `<details class="card project-disclosure mt"><summary>更早的操作 · ${entries.length - 1} 条</summary>${auditTable(entries.slice(1))}</details>` : '')
  }
  function auditTable(list) { return table(['时间 / 操作者', '操作', '所属项目 / 阶段', '对象', ''], list.map(a => `<tr><td><span class="mono">${date(a.at, true)}</span><small class="muted" style="display:block;margin-top:4px">${esc(a.actor)} · ${esc(a.role)}</small></td><td style="min-width:230px">${esc(a.action)}</td><td><span class="small">${esc(model.projects.find(p => p.id === a.projectId)?.name || '工作空间')}</span><small class="muted" style="display:block">${esc(model.projects.flatMap(p => p.stages).find(s => s.id === a.stageId)?.name || '项目级操作')}</small></td><td><span class="mono muted clip" style="display:block;max-width:170px">${esc(a.objectId || '—')}</span></td><td>${linkButton('查看详情', 'audit-detail', { id: a.id })}</td></tr>`), '暂无操作记录', `${list.length} 条业务操作记录 · 包含前后值与办理依据，不截断历史`); }
  function taskInbox() {
    const projects = model.projects.filter(p => canWrite(identity, p))
    const selected = projects.find(p => String(p.id) === route.projectId)
    const all = inboxRows(model, identity)
    const inScope = route.projectId == null ? all : all.filter(row => row.project === selected)
    const statusFilter = route.status || 'all', dueFilter = route.due || 'all', now = Date.now()
    const counts = {all:inScope.length, pending:0, doing:0, review:0, waiting:0}
    const statusOf = row => row.state === 'review' && !row.review ? 'waiting' : row.state
    for (const row of inScope) counts[statusOf(row)]++
    const states = [['all','全部'],['pending','待接收'],['doing','处理中'],['review','可复核'],['waiting','等待复核']]
    const deadlines = [['all','全部期限'],['overdue','已到期'],['week','未来 7 天'],['unset','未设置期限']]
    const title = '<h1>我的待办</h1>'
    if (route.projectId != null && !selected) return `<section class="inbox-page">${title}<div class="card inbox-alert" role="alert"><h2>所选项目不可用</h2><p>项目可能已归档、已移除，或当前账号已无参与权限。</p>${button('清除项目筛选','clear-inbox-project')}</div></section>`
    if (!Object.hasOwn(counts, statusFilter) || !deadlines.some(([key]) => key === dueFilter)) return `<section class="inbox-page">${title}<div class="card inbox-alert" role="alert"><h2>筛选条件无效</h2>${button('清除状态和期限筛选','clear-inbox-filters')}</div></section>`
    const visible = inScope.filter(row => (statusFilter === 'all' || statusFilter === statusOf(row)) && matchesInboxDue(row, dueFilter, now))
    const groups = new Map()
    for (const row of visible) {
      if (!groups.has(row.project)) groups.set(row.project, [])
      groups.get(row.project).push(row)
    }
    function rowHtml(row) {
      const primary = inboxActionLabel(row)
      const action = (label, detail) => `<button id="${esc(inboxControlId(row, detail))}" class="${detail === 'source' ? 'text-link' : 'btn'}" type="button" data-action="inbox-${detail}" ${attr({project:row.project.id, type:row.type, task:row.task, record:row.record})} aria-label="${esc(label + '：' + row.title)}">${esc(label)}</button>`
      return `<li class="todo-row"><div class="todo-copy"><h3>${esc(row.title)}</h3><div class="todo-meta">${pill(states.find(([key]) => key === statusOf(row))[1],row.state === 'review' ? 'amber' : 'outline')}<span>${row.type === 'pm' ? '交付任务' : '普通待办'}</span><span>负责人：${esc(row.owner)}</span><span class="todo-date">${row.due ? (row.deadline <= now ? '已到期 · ' : '截止 ') + esc(date(row.due,row.due.length > 10)) : '期限未设置'}</span></div></div><div class="todo-actions">${row.task ? action(primary,'task') : ''}${row.record ? action('查看来源记录','source') : '<span>来源未登记</span>'}</div></li>`
    }
    let featured = null
    if (!selected) {
      for (const project of projects) {
        for (const item of [project.currentPhaseInfo, ...(project.stages || [])]) if (item) watchRisk(item)
        const summary = selectProjectBrief(project)
        if (!featured || summary.rank > featured.summary.rank ||
            (summary.rank === featured.summary.rank && summary.deadline < featured.summary.deadline)) {
          featured = {project, summary}
        }
      }
    }
    const globalRisk = featured ? `<section class="card inbox-highest"><p class="risk-caption">项目最高风险 · 独立于个人待办计数</p><header><h2>${esc(featured.project.name)}</h2>${linkButton('筛选该项目','todo-project',{project:featured.project.id})}</header>${projectBrief(featured.project)}</section>` : ''
    const groupHtml = [...groups].map(([p, rows]) => `<section class="card todo-project-group" aria-labelledby="todo-project-${esc(p.id)}"><header class="todo-project-head"><h2 id="todo-project-${esc(p.id)}">${esc(p.name)}</h2><span>${rows.length} 项</span></header>${selected || featured?.project === p ? '' : projectBrief(p)}<ul class="todo-items">${rows.map(rowHtml).join('')}</ul></section>`).join('')
    const optionsHtml = (items, value) => items.map(([id,label]) => `<option value="${esc(id)}" ${id === value ? 'selected' : ''}>${esc(label)}</option>`).join('')
    const filters = `<section class="card inbox-filters" aria-label="待办筛选"><div class="inbox-selects"><label for="todo-project">项目<select id="todo-project">${optionsHtml([['','全部项目'],...projects.map(p => [String(p.id),p.name])],route.projectId || '')}</select></label><label for="todo-due">期限<select id="todo-due">${optionsHtml(deadlines,dueFilter)}</select></label></div><div class="inbox-status" role="group" aria-label="按办理状态筛选">${states.map(([key,label]) => `<button type="button" id="todo-filter-${key}" aria-pressed="${key === statusFilter}" data-action="todo-filter" data-value="${key}">${label} <b>${counts[key]}</b></button>`).join('')}</div></section>`
    const emptyBody = inScope.length ? empty('没有符合筛选的待办','可调整状态或期限。','clear-inbox-filters','清除状态和期限筛选') : empty('暂无待处理事项',selected ? '本项目没有关联有效工作记录的活动任务。' : '当前参与的项目中没有关联有效工作记录的活动任务。')
    return `<section class="inbox-page"><header class="inbox-heading">${title}<p>${selected ? esc(selected.name) : '全部项目 · ' + projects.length + ' 个可参与项目'} · <button type="button" class="text-link" data-action="jump-record-queue">工作记录待办 ${inScope.length} 项</button></p></header><div data-assigned></div><h2 class="record-queue">工作记录待办</h2>${filters}<div id="todo-list" class="todo-list" tabindex="-1"><p class="todo-count-label" role="status">当前筛选显示 ${visible.length} 项，项目范围内共 ${inScope.length} 项待办</p>${groupHtml || `<div class="card">${emptyBody}</div>`}</div>${selected ? projectBrief(selected) : globalRisk}<details class="inbox-guide"><summary>状态办理说明</summary><p>负责人接收并办理任务。待评审的交付由有资格的测试主管独立审核；本人提交的交付显示为等待复核。</p></details></section>`
  }
  function showForm(title, subtitle, fields, submit, options = {}) {
    closeModal(true); modalContext = { submit, commandId: crypto.randomUUID(), dirty: false, returnFocus: doc.activeElement };
    $('#modal-root').innerHTML = `<div class="modal-overlay"><section class="modal ${options.wide ? 'wide' : ''}" role="dialog" aria-modal="true" aria-labelledby="modal-title"><div class="modal-header"><div><h2 id="modal-title">${esc(title)}</h2>${subtitle ? `<p>${esc(subtitle)}</p>` : ''}</div><button class="icon-button" data-action="close-modal" aria-label="关闭对话框">${icon('x')}</button></div><form id="pm-form" novalidate><div class="modal-body">${options.before || ''}<div class="form-grid">${fields.map(field).join('')}</div>${options.note ? `<p class="form-note">${esc(options.note)}</p>` : ''}<div id="form-error" role="alert" hidden></div></div><div class="modal-foot"><small>${options.foot || '保存成功后追加操作记录'}</small>${button('取消', 'close-modal')}<button type="submit" class="btn primary" id="form-submit">${icon(options.icon || 'check')}${esc(options.label || '确认保存')}</button></div></form></section></div>`;
     focusAfter('#pm-form input:not([type="file"]):not([disabled]),#pm-form textarea,#pm-form select,#form-submit');
  }
  function showDetail(title, subtitle, body, actions = '', wide = false) {
    closeModal(true); modalContext = { dirty: false, returnFocus: doc.activeElement };
    $('#modal-root').innerHTML = `<div class="modal-overlay"><section class="modal ${wide ? 'wide' : ''}" role="dialog" aria-modal="true" aria-labelledby="modal-title"><div class="modal-header"><div><h2 id="modal-title">${esc(title)}</h2>${subtitle ? `<p>${esc(subtitle)}</p>` : ''}</div><button class="icon-button" data-action="close-modal" aria-label="关闭对话框">${icon('x')}</button></div><div class="modal-body">${body}</div><div class="modal-foot">${actions}${button('关闭', 'close-modal')}</div></section></div>`;
     focusAfter('.modal-header button');
  }
  function dismissModal() {
    const back = modalContext?.back
    if (!closeModal()) return
    if (back) back()
    else returnToSource()
  }
  function returnToSource() {
    if (route.page === 'tasks') options.closeInboxItem?.()
    else if (route.page === 'project') options.returnToWorkbench?.()
  }
  function closeModal(force = false) { if (!force && state.busy) return false; if (!force && modalContext?.dirty && !window.confirm('输入尚未保存，确认放弃吗？')) return false; const focus = modalContext?.returnFocus; $('#modal-root').innerHTML = ''; clearTimeout(focusTimer); modalContext = null; if (focus?.isConnected) focus.focus({preventScroll:true}); return true; }
  function readOnly() { const p = project(), s = stage(); if (p?.archived || s?.status === 'COMPLETED' || s && !s.applicable) { toast('当前记录只读', '归档项目、已完成阶段或已裁剪阶段不能直接修改。', true); return true; } return false; }
  function formError(error) { const box = $('#form-error'); if (box) { box.hidden = false; box.className = 'form-error'; box.textContent = error.message || String(error); box.scrollIntoView?.({ block: 'nearest' }); } else toast('本次未保存', error.message || String(error), true); }
  const fileField = ['attachment', '脱敏证据附件（可选）', 'file', '', false, null, '附件随业务记录保存；最大 10 MB，不接收可执行文件。'];
  function issueOwnerField(p, label, defaultOwner) {
    if (manages(identity, p)) return ['owner', label, 'text', defaultOwner || '', true]
    return ['owner', label, 'select', identity.name, true, [identity.name]]
  }
  function localTime(value, end = false) {
    if (!value) return ''
    if (value.length === 10) return value + (end ? 'T23:59' : 'T00:00')
    return new Date(Date.parse(value) + 8 * 3600000).toISOString().slice(0,16)
  }
  function stageTimeFields(s) {
    return [['start','开始时间（北京时间）','datetime-local',localTime(s.start)],
      ['end','截止时间（北京时间）','datetime-local',localTime(s.end,true)]]
  }
  function stageTimes(v,s) {
    const stored = (key, end) => v[key] === localTime(s[key],end) ? s[key] || '' : v[key] ? v[key] + ':00+08:00' : ''
    return {start:stored('start',false), end:stored('end',true)}
  }
  function phaseFields(phases, currentKey) {
    if (!phases.length) return []
    const fields = [['currentPhase', '当前项目阶段', 'select', currentKey || phases[0].key, true, phases.map(x => [x.key, x.name])]]
    for (const phase of phases.filter(x => !x.completed)) {
      const prefix = phase.key + '-'
      const time = phase.deadlineAt || (phase.end && phase.end + 'T23:59:59+08:00')
      const start = phase.start?.length === 10 ? phase.start + 'T00:00:00+08:00' : phase.start
      fields.push([prefix + 'name', phase.name + '名称', 'text', phase.name, true],
        [prefix + 'start', phase.name + '开始时间（北京时间）', 'datetime-local', localTime(start)],
        [prefix + 'deadlineAt', phase.name + '截止时间（北京时间）', 'datetime-local', localTime(time)],
        [prefix + 'nodeName', phase.name + '完成节点', 'text', phase.nodeName, true])
    }
    return fields
  }
  function takePlan(values, phases) {
    return phases.filter(phase => !phase.completed).map(phase => {
      const plan = { key: phase.key }
      for (const field of ['name','start','deadlineAt','nodeName']) {
        const key = phase.key + '-' + field
        plan[field] = values[key]
        delete values[key]
      }
      plan.end = plan.deadlineAt ? plan.deadlineAt.slice(0, 10) : ''
      if (plan.start) plan.start += ':00+08:00'
      if (plan.deadlineAt) plan.deadlineAt = new Date(plan.deadlineAt + '+08:00').toISOString()
      return plan
    })
  }
  function profileSections(creating) {
    const jumps = doc.createElement('nav')
    jumps.className = 'form-jumps'
    jumps.setAttribute('aria-label','档案分区')
    for (const [name,label] of [[creating ? 'code' : 'name','基本信息'],['chief','责任分工'],['basis','依据与时间'],['currentPhase','阶段计划']]) {
      const field = $('#pm-form')?.elements.namedItem(name)?.closest('.field')
      if (!field) continue
      const heading = doc.createElement('h3')
      heading.className = 'form-section'
      heading.id = 'profile-section-' + name
      heading.tabIndex = -1
      heading.textContent = label
      field.before(heading)
      const jump = doc.createElement('button')
      jump.type = 'button'
      jump.textContent = label
      jump.setAttribute('aria-controls',heading.id)
      jump.addEventListener('click', () => {
        heading.focus({ preventScroll:true })
        heading.scrollIntoView?.({ block:'start' })
      })
      jumps.append(jump)
    }
    $('.modal-header').append(jumps)
  }
  function profileForm(p) {
    const value = p || {}, creating = !p;
    const phases = creating ? (model.phaseDefinitions || []) : [];
    const memberOptions = (model.assignees || []).map(person => [person.id, person.username ? `${person.name}（${person.username}）` : person.name]);
    showForm(creating ? '新建项目' : '维护项目档案', creating ? '登记项目与责任人，再设置项目时间。' : p.name, [
      ...(creating ? [['code', '项目编号', 'text', '', true, null, '项目编号唯一，最多 64 字符']] : []),
      ['name', '项目名称', 'text', value.name || '', true], ['description', '项目描述', 'textarea', value.description || ''],
      ['chief', '项目总师', 'text', value.chief || ''], ['product', '产品负责人', 'text', value.product || ''], ['technical', '技术负责人', 'text', value.technical || ''], ['tester', '测试负责人', 'text', value.tester || ''],
      ...(creating && identity?.role === 'SUPERVISOR' ? [['memberIds', '项目成员（分配测试人员）', 'members', [], false, memberOptions, '可多选测试人员，项目创建后会同步到对应工作空间。']] : []),
      ['basis', '合同 / 任务依据', 'text', value.basis || ''], ['knownAt', '得知项目时间', 'datetime-local', value.knownAt ? new Date(new Date(value.knownAt).getTime() + 8 * 3600000).toISOString().slice(0, 16) : ''],
      ['knownEvidence', '知悉来源与依据', 'text', value.knownEvidence || ''], ['start', '开始项目时间（计划）', 'date', value.start || ''], ['end', '结束项目时间（计划）', 'date', value.end || ''],
      ...phaseFields(phases)
    ], async values => {
      if (values.knownAt) values.knownAt = new Date(values.knownAt + ':00+08:00').toISOString()
      if (phases.length) values.phases = takePlan(values, phases)
      const result = await perform(creating ? 'PROJECT_CREATE' : 'PROJECT_EDIT', values, { project: p, stage: null })
      if (creating) {
        const created = result?.projects.find(item => item.code === values.code.trim())
        if (created) go(stagePath(created, D.currentStage(created)), true)
      }
    }, { wide: true, before:info('项目负责人（平台账号）', creating ? identity.name : value.lead), label: creating ? '保存项目草案' : '保存档案', note: '草稿允许先登记已知事实；正式准入前需要补齐依据、计划及责任。现实外部角色不因此创建平台账号。' });
    profileSections(creating)
  }
  function inputForm(p, s) {
    if (readOnly()) return;
    showForm('阶段输入与测试范围', `${esc(s.name)} · 输入修订 ${esc(s.inputRevision)}`, [
      ['scope', '本阶段测试范围', 'textarea', s.scope, true], ['source', '输入资料及具体版本', 'text', s.source, true, null, '例如：需求 SRS v2.3 / 设计 v1.6'],
      ...(s.key === 'config' ? [['contract', '合同指标版本', 'text', s.contract, true], ['requirement', '需求文档版本', 'text', s.requirement, true], ['prototype', '原型版本', 'text', s.prototype, true]] : []),
      ...(s.key === 'range' ? [['location', '靶场 / 测试环境', 'text', s.location, true], ['safeguards', '现场保障条件', 'textarea', s.safeguards, true]] : []),
      ['reason', '登记 / 变更原因', 'textarea', '', true]
    ], v => perform('STAGE_INPUT', v), { note: '已有文档、核对项或批次后修改输入，会产生独立影响项并要求重新核验，历史依据不被覆盖。' });
  }
  function issueDetail(p, s, id) {
    const x = s.issues.find(i => i.id === id); if (!x) return;
    showDetail(x.title, `${idLabel(x)} · ${s.name}`, `<div class="flex mb">${pill(x.kind === 'MISSING' ? '缺失' : '存在问题', 'amber')}${status(x.status)}</div><div class="info-grid two">${info('合同编号 / 指标', `${x.contract} / ${x.metric}`)}${info('需求编号与版本', x.requirement || x.missingReason)}${info('原型位置与版本', x.prototype || x.missingReason)}${info('提出人 / 提出时间', `${x.raisedBy} / ${date(x.raisedAt, true)}`)}${info('登记时间', date(x.registeredAt, true))}${info('解决人 / 解决时间', x.resolvedBy ? `${x.resolvedBy} / ${date(x.resolvedAt, true)}` : '')}${info('整改责任人 / 期限', `${x.owner} / ${date(x.due)}`)}${info('整改证据', x.evidence)}${info('复核人 / 结论', x.reviewer ? `${x.reviewer} / ${x.conclusion}` : '')}${info('闭环状态', labels[x.status]?.[0])}</div>${x.attachmentId ? `<div class="mt">${linkButton('查看问题附件', 'attachment', { project:p.id, stage:s.key, id:x.attachmentId }, 'paperclip')}</div>` : ''}${x.history?.length ? `<details class="project-disclosure mt"><summary>办理历史 · ${x.history.length} 条</summary><div class="timeline">${x.history.map(h => `<div class="timeline-item">${esc(h.detail)}<time>${esc(h.actor)} · ${date(h.at, true)}</time></div>`).join('')}</div></details>` : ''}`, !p.archived && s.applicable && s.status !== 'COMPLETED' ? x.status === 'PENDING_REVIEW' ? x.contributors?.includes(identity.id) ? pill('等待独立复核','outline') : actionButton('退回整改', 'issue-action', 'undo-2', '', { project:p.id, stage:s.key, id, actionkind: 'reject' }) + actionButton('复核关闭', 'issue-action', 'check', 'primary', { project:p.id, stage:s.key, id, actionkind: 'verify' }) : x.status === 'CLOSED' ? actionButton('重开问题', 'issue-action', 'rotate-ccw', '', { project:p.id, stage:s.key, id, actionkind: 'reopen' }) : actionButton('提交整改', 'issue-action', 'clipboard-check', 'primary', { project:p.id, stage:s.key, id, actionkind: 'resolve' }) : '');
  }
  function documentDetail(p, s, type) {
    const doc = s.docs.find(d => d.type === type); if (!doc?.version) return;
    const locked = p.archived || !s.applicable || s.status === 'COMPLETED';
    const refs = K.data(model).references.filter(r => r.projectId === p.id && ['DocumentVersion', 'ReportVersion'].includes(r.targetRef.type) && r.targetRef.id === doc.documentId && r.targetRef.version === doc.version);
    const trace = refs.length ? `<section class="kb-detail-section"><div class="section-title"><div><h3>知识依据</h3><p>固定到本文档版本的知识章节</p></div></div>${refs.map(r => { const source = K.data(model).versions.find(v => v.id === r.knowledgeVersionId); return `<div class="kb-reference"><span>${icon('book-open-check')} ${esc(r.sectionTitle)}</span><strong>${esc(source?.title || r.knowledgeVersionId)} · v${esc(r.knowledgeRevision)}</strong>${linkButton('查看来源', 'knowledge-detail', { id: r.knowledgeVersionId })}</div>`; }).join('')}</section>` : '';
    showDetail(doc.label, `文档助手引用 · ${doc.documentId} / v${doc.version}`, `${notice('此处评审当前项目引用的文档版本。正文编写与新版本修订仍在文档助手中办理。', '', 'file-check-2')}<div class="info-grid two mt">${info('模板来源', doc.template)}${info('来源 / 周期', `输入修订 ${doc.sourceRevision} / 第 ${doc.cycle} 周期`)}${info('当前状态', labels[doc.status]?.[0])}${info('评审结论', doc.conclusion)}${info('关联批次', doc.batchId ? s.batches.find(b => b.id === doc.batchId)?.code : '准备材料，不绑定执行批次')}${info('历史版本', `${doc.history.length} 个回执或版本保留`)}</div>${trace}<div class="section-title mt"><h3>评审意见</h3>${!locked && ['IN_REVIEW', 'CHANGES_REQUESTED'].includes(doc.status) ? actionButton('提出意见', 'document-opinion', 'plus', 'mini', { type }) : ''}</div>${doc.opinions.length ? doc.opinions.map(o => `<div class="opinion"><div class="flex"><span class="mono muted">${esc(idLabel(o))}</span><span class="spacer"></span>${status(o.status)}</div><p>${esc(o.text)}</p>${o.evidence ? `<div class="reply">整改答复：${esc(o.evidence)}</div>` : ''}${o.conclusion ? `<div class="reply">复核结论：${esc(o.conclusion)}</div>` : ''}${!locked && o.status !== 'CLOSED' ? `<div class="flex mt">${o.status === 'OPEN' ? actionButton('提交整改答复', 'opinion-action', 'message-square', 'mini', { type, id: o.id, actionkind: 'resolve' }) : actionButton('复核通过', 'opinion-action', 'check', 'mini', { type, id: o.id, actionkind: 'verify' }) + actionButton('退回', 'opinion-action', 'undo-2', 'mini', { type, id: o.id, actionkind: 'reject' })}</div>` : ''}</div>`).join('') : '<p class="muted small">尚无评审意见；送审后可由独立身份提出。</p>'}${doc.history.length ? `<details class="mt"><summary class="muted small">查看历史版本与回执</summary><pre class="audit-json">${esc(JSON.stringify(doc.history, null, 2))}</pre></details>` : ''}`, button('前往文档助手', 'assistant', 'external-link', '', { type }) + (!locked ? ['DRAFT', 'CHANGES_REQUESTED'].includes(doc.status) ? button('提交评审', 'document-submit', 'send', 'primary', { type }) : doc.status === 'IN_REVIEW' ? actionButton('独立评审', 'document-review', 'clipboard-check', 'primary', { type }) : '' : ''), true);
  }
  function caseForm(p, s, existing) {
    const c = existing || {};
    showForm(existing ? '编制用例新版本' : '新增测试用例', `${esc(s.name)} · 前置、动作与预期分别维护`, [
      ...(!existing ? [['code', '用例编号', 'text', `TC-${String(s.cases.length + 1).padStart(3, '0')}`, true]] : []),
      ['title', '用例名称', 'text', c.title || '', true], ['source', '来源测试点及版本', 'text', c.source || '', true], ['precondition', '前置条件', 'textarea', c.precondition || '', true], ['steps', '操作步骤', 'textarea', c.steps || '', true], ['expected', '预期结果', 'textarea', c.expected || '', true],
      ...(existing ? [['reason', '换版原因', 'textarea', '', true]] : [])
    ], v => perform(existing ? 'CASE_EDIT' : 'CASE_CREATE', { ...v, ...(existing ? { id: c.id } : {}) }), { label: '保存待审核版本', note: '新版本需独立审核。已有批次继续引用原用例快照，不受本次编辑覆盖。' });
  }
  function taskDetail(p, id) {
    const t = p.tasks.find(x => x.id === id); if (!t) return;
    const s = p.stages.find(x => x.id === t.stageId), locked = !canWrite(identity,p) || s?.status === 'COMPLETED' || s?.applicable === false;
    const actions = []
    if (!locked && t.status === 'IN_REVIEW') {
      if (mayWithdraw(p,t)) actions.push(button('撤回提交', 'task-action', 'undo-2', '', {project:p.id, id, actionkind:'withdraw'}))
      if (reviewAllowed(p,t)) actions.push(button('退回', 'task-action', 'undo-2', '', {project:p.id, id, actionkind:'reject'}), button('独立验证', 'task-action', 'check', 'primary', {project:p.id, id, actionkind:'verify'}))
    } else if (!locked && ['TODO','IN_PROGRESS'].includes(t.status) && workAllowed(p,t)) {
      if (t.status === 'TODO') actions.push(button('接收并开始', 'task-action', 'play', 'primary', {project:p.id, id, actionkind:'start'}))
      actions.push(button('提交交付成果', 'task-action', 'send', t.status === 'TODO' ? '' : 'primary', {project:p.id, id, actionkind:'submit'}))
    }
    const history = model.audit.filter(a => a.type === 'TASK_ACTION' && a.projectId === p.id && a.objectId === id)
      .sort((a,b) => Date.parse(b.at) - Date.parse(a.at))
    const trail = history.length ? `<details class="task-trail"><summary>办理记录 · ${history.length}</summary><ol>${history.map(a =>
      `<li><strong>${esc(a.action)}</strong><span>${esc(a.actor)} · ${esc(date(a.at,true))}</span>${a.details?.conclusion ? `<p>${esc(a.details.conclusion)}</p>` : ''}</li>`
    ).join('')}</ol></details>` : ''
    showDetail(t.title, `${p.name} · ${s?.name || '项目收尾'}`, `<div class="info-grid two">${info('任务状态', labels[t.status]?.[0])}${info('责任人', t.owner)}${info('计划完成', date(t.due))}${info('交付成果', t.evidence)}${info('独立验证人', t.verifiedBy)}${info('实际完成', t.completedAt ? date(t.completedAt, true) : '')}</div>${trail}${W.taskRecords(p, t)}`, actions.join(''));
    modalContext.task = t
  }

  function taskActionForm(p, t, kind) {
    const steps = {
      start: ['接收并开始任务', '开始任务', 'IN_PROGRESS', '开始后可记录进展，准备好成果后再提交。'],
      submit: ['提交交付成果', '提交验证', 'IN_REVIEW', '提交后由独立验证人复核。待审期间可撤回本次提交。'],
      withdraw: ['撤回待审提交', '确认撤回', 'IN_PROGRESS', '撤回后可补充成果并再次提交。'],
      reject: ['退回任务', '退回修改', 'IN_PROGRESS', '退回后由负责人补充成果，再次提交验证。'],
      verify: ['独立验证任务', '验证通过', 'DONE', '请核对交付成果。验证通过后任务将计入已完成。'],
    }
    if (!Object.hasOwn(steps, kind)) return
    const [heading, label, next, hint] = steps[kind]
    const fromDetail = modalContext?.task === t
    const stage = p.stages.find(s => s.id === t.stageId) || null
    const fields = ['start','withdraw'].includes(kind) ? [] : [kind === 'submit'
      ? ['evidence','交付成果与证据','textarea','',true]
      : ['conclusion',kind === 'reject' ? '退回原因' : '验证结论','textarea','',true]]
    const before = `<div class="task-transition"><div>${status(t.status)} ${icon('arrow-right')} ${status(next)}</div>
      <p>${esc(hint)}</p>${t.evidence ? `<blockquote><strong>已提交成果</strong>${esc(t.evidence)}</blockquote>` : ''}</div>`
    showForm(heading, t.title, fields, v => perform('TASK_ACTION', { ...v, id:t.id, action:kind }, { project:p, stage }), { label, before })
    if (fromDetail) {
      modalContext.back = () => {
        taskDetail(p, t.id)
        focusAfter(`[data-actionkind="${kind}"]`)
      }
    }
  }
  function defectDetail(p, s, id) {
    const x = s.defects.find(x => x.id === id); if (!x) return;
    const c = s.cases.find(c => c.id === x.caseId);
    const locked = !canWrite(identity,p) || !s.applicable || s.status === 'COMPLETED';
    showDetail(x.title, `${idLabel(x)} · ${s.name}`, `<div class="flex mb">${pill(x.severity || '严重度未登记', 'amber')}${status(x.status)}</div><div class="info-grid two">${info('发现阶段 / 构建', `${s.name} / ${x.discoveredBuild || '外部发现'}`)}${info('来源用例', c ? `${c.code} / ${c.title}` : '外部协同问题')}${info('责任人', x.owner)}${info('复现步骤', x.steps)}${info('原始证据', x.evidence)}${info('修复构建 / 依据', x.fixBuild ? `${x.fixBuild} / ${x.fixEvidence}` : '')}${info('回归验证', x.regression ? x.regression.externalReport || `${s.batches.find(b => b.id === x.regression.batchId)?.code} / PASS` : '')}${info('验证人 / 关闭时间', x.verifiedBy ? `${x.verifiedBy} / ${date(x.closedAt, true)}` : '')}</div>${x.attachmentId ? `<div class="mt">${linkButton('查看缺陷附件', 'attachment', { project:p.id, stage:s.key, id:x.attachmentId }, 'paperclip')}</div>` : ''}${x.history?.length ? `<details class="project-disclosure mt"><summary>办理历史 · ${x.history.length} 条</summary><div class="timeline">${x.history.map(h => `<div class="timeline-item">${esc(h.detail)}<time>${esc(h.actor)} · ${date(h.at, true)}</time></div>`).join('')}</div></details>` : ''}`, locked ? '' : x.status === 'REGRESSION_PENDING' ? x.fixedBy === identity.id ? pill('等待独立回归验证','outline') : `${s.key !== 'third' ? button('前往回归执行', 'defect-execute', 'play', '', { project:p.id, stage:s.key, id }) : ''}${actionButton('验证关闭', 'defect-action', 'check', 'primary', { project:p.id, stage:s.key, id, actionkind: 'close' })}${s.key !== 'third' ? actionButton('回归失败', 'defect-action', 'x', '', { project:p.id, stage:s.key, id, actionkind: 'fail' }) : ''}` : x.status === 'CLOSED' ? actionButton('重开 Bug', 'defect-action', 'rotate-ccw', '', { project:p.id, stage:s.key, id, actionkind: 'reopen' }) : button('登记修复交付', 'defect-action', 'package-check', 'primary', { project:p.id, stage:s.key, id, actionkind: 'fix' }));
  }
  async function handle(action, element) {
        const data = element.dataset;
    const p = data.project ? model.projects.find(x => x.id === data.project) : project();
    const s = p ? p.stages.find(x => x.key === (data.stage || route.stageKey)) || D.currentStage(p) || p.stages[0] : null;
    const id = data.id;
    if (data.project && !p) return
    if (action === 'new-project' && !canCreateProject()) return
    if (['backup','restore'].includes(action) && (!hasBackup() || p && !participates(identity,p))) return
    if (action === 'restore' && !canRestore()) return
    if (['new-task','new-collab'].includes(action) && !manages(identity,p)) return
    if (p && !participates(identity,p) && !['clear-inbox-project','open-project','all-projects','task-detail','wl-detail','audit-detail','project-detail-stat','close-modal','dismiss-toast','reload'].includes(action)) return
    if (['edit-project','stage-settings','stage-time','stage-scope','phase-settings','phase-complete','legacy-impact-assign'].includes(action) && !canWrite(identity,p)) return
    if ((requiresReview(action, data.actionkind) || action === 'archive' && !p?.archived) && !manages(identity,p)) return
    if (action === 'task-action' || action === 'wl-new' && data.task) {
      const task = p?.tasks.find(t => t.id === (data.task || id))
      if (!task || (data.actionkind === 'withdraw' ? !mayWithdraw(p,task) : ['verify','reject'].includes(data.actionkind) ? !reviewAllowed(p,task) : !workAllowed(p,task))) return
    }
    switch (action) {
      case 'inspect-phase': {
        if (!p?.currentPhaseInfo || !p.phases?.some(phase => phase.key === data.phaseKey)) break
        inspectedPhase = { project:p.id, current:p.currentPhaseInfo.key, key:data.phaseKey }
        render()
        break
      }
      case 'brief-phase': {
        if (route.page === 'project' && String(route.projectId) === String(p.id)) {
          const fold = $('.node-fold')
          if (fold) fold.open = true
          $('#project-phases')?.scrollIntoView?.({block:'start'})
          $('#node-plan-toggle')?.focus({preventScroll:true})
        } else go('#/project/' + encodeURIComponent(p.id) + '?focus=nodes')
        break
      }
      case 'all-projects': go('#/projects'); break;
      case 'open-project':
        launch = { id:p.id, origin:projectOrigin(element), at:performance.now() }
        go(stagePath(p,p.classification === 'CONTROLLED' ? null : D.currentStage(p)))
        break
      case 'open-item': go(stagePath(p, s, data.tab || 'overview')); break;
      case 'quality-source': {
        const collection = {issue:'issues', defect:'defects', impact:'impacts'}[data.kind]
        const target = p?.stages.find(stage => stage.key === data.stage)
        const item = target?.[collection]?.find(x => String(x.id) === String(id))
        if (!p || !participates(identity,p) || p.classification === 'CONTROLLED' || !item) {
          toast('该来源当前不可查看', '请重新加载项目进度。', true)
          break
        }
        await handle(data.kind + '-detail', {dataset:{project:p.id,stage:target.key,id:item.id}})
        break
      }
      case 'quality-expand':
        state.qualityExpanded = !state.qualityExpanded
        render()
        $('#quality-expand')?.focus({preventScroll:true})
        break
      case 'project-stat':
        if (data.value === 'quality' && $('#priority-todo')) {
          state.qualityExpanded = true
          render()
          $('#project-counts').open = false
          $('#priority-todo').focus()
          break
        }
        state.filter = data.value;
        render();
        $('#project-counts').open = false
        $('#project-results')?.scrollIntoView?.({ block: 'start' });
        $('.filter-tab.active')?.focus({ preventScroll: true });
        break;
      case 'project-detail-stat': {
        const value = ({ '项目流程进度': 'progress', '团队任务完成率': 'progress', '未闭环一致性问题': 'issues', '未关闭 Bug': 'defects', '文档评审待完成': 'documents' })[data.value] || data.value;
        if (value === 'progress') {
          $(progressView(p) ? '#project-progress-tasks' : '#project-stage-strip')?.scrollIntoView?.({ block: 'start' });
          break;
        }
        const targetStage = p?.stages.find(x => value === 'issues' ? x.issues.some(item => item.status !== 'CLOSED')
          : value === 'defects' ? x.defects.some(item => item.status !== 'CLOSED')
            : x.docs.some(item => !D.docCurrent(item, x))) || s;
        const targetTab = value === 'issues' ? targetStage?.key === 'config' ? 'checks' : 'overview'
          : value === 'defects' ? 'defects' : 'documents';
        if (p && targetStage) go(stagePath(p, targetStage, targetTab));
        break;
      }
      case 'stage': state.batchId = null; state.selectedCase = null; return go(stagePath(p, s, 'overview'), false, options.navigateStage);
      case 'jump-record-queue':
        $('#todo-list')?.focus({preventScroll:true})
        $('#todo-list')?.scrollIntoView?.({block:'start'})
        break
      case 'jump-stage-tabs':
        $('.stage-tabs .active')?.focus({preventScroll:true})
        $('.stage-tabs')?.scrollIntoView?.({block:'start'})
        break
      case 'jump-tasks':
        if (route.tab !== 'tasks') await go(stagePath(p, stage(), 'tasks'))
        $('#stage-tab-tasks')?.focus({preventScroll:true})
        $('.stage-tabs')?.scrollIntoView?.({block:'start'})
        break
      case 'tab': go(stagePath(p, s, data.tab)); break;
      case 'todo-project': return options.filterInbox({project:data.project})
      case 'todo-filter': return options.filterInbox({status:data.value})
      case 'clear-inbox-project': return options.filterInbox({project:''})
      case 'clear-inbox-filters': return options.filterInbox({status:'all', due:'all'})
      case 'layout':
        state.layout = data.value;
        render();
        $('[data-action="layout"][aria-pressed="true"]')?.focus({ preventScroll: true });
        break;
      case 'task-layout': state.taskLayout = data.value; render(); break;
      case 'filter-project':
        state.filter = data.value;
        render();
        $('.filter-tab.active')?.focus({ preventScroll: true });
        break;
      case 'reset-project-filters':
        state.query = '';
        state.filter = 'all';
        render();
        byId('project-search')?.focus({ preventScroll: true });
        break;
      case 'dismiss-toast': $('#toast-root').innerHTML = ''; break;
      case 'close-modal': dismissModal(); break;
      case 'new-project': profileForm(); break;
      case 'project-members': options.openMembers?.(); break;
      case 'gate-evidence': {
        const rows = D.gates(p,s)
        const gate = [...rows.global,...rows.preparation,...rows.execution].find(row => row.key === data.gate)
        if (!gate) break
        let body = ''
        if (gate.key === 'project') body = info('项目状态', p.archived ? '已归档' : p.paused ? '已暂停' : '可办理') + info('阶段适用性', s.applicable ? '适用' : '已裁剪')
        if (gate.key === 'scope') body = info('测试范围', s.scope) + info('输入资料及版本', s.source)
        if (gate.key === 'sources') body = info('合同指标版本', s.contract) + info('需求文档版本', s.requirement) + info('原型版本', s.prototype)
        if (gate.key === 'site') body = info('靶场与环境', s.location) + info('保障条件', s.safeguards)
        if (gate.key === 'predecessor') body = D.effectiveDependencies(p,s).map(prior => linkButton(prior.name + ' · ' + labels[prior.status][0], 'open-item', {project:p.id,stage:prior.key,tab:'overview'})).join('') || info('执行前置', '无执行前置依赖')
        showDetail(gate.label, p.name + ' · ' + s.name, `<div class="info-grid two">${body}</div>`)
        break
      }
      case 'stage-time': {
        showForm(s.name + ' · 设置时间', p.name, stageTimeFields(s), v => perform('STAGE_SETTINGS', {...stageTimes(v,s), reason:'调整阶段计划时间'}, {stage:s}))
        break
      }
      case 'project-profile': showDetail(p.name, `${p.code} · 项目档案`, `<div class="info-grid two">${info('得知项目时间', date(p.knownAt, true))}${info('平台登记时间', date(p.registeredAt, true))}${info('知悉依据', p.knownEvidence)}${info('合同 / 任务依据', p.basis)}${info('计划开始', date(p.start))}${info('计划结束', date(p.end))}${info('项目总师', p.chief)}${info('项目负责人', p.lead)}${info('产品负责人', p.product)}${info('技术负责人', p.technical)}${info('测试负责人', p.tester)}${info('阶段及档案', p.archived ? '已归档，只读' : '项目安排及阶段计划可追溯')}</div>`, canWrite(identity,p) ? button('维护项目档案', 'edit-project', 'square-pen', 'primary') : ''); break;
      case 'edit-project': profileForm(p); break;
      case 'phase-settings': {
        const planned = p.phases.find(phase => phase.key === data.phase && !phase.completed) || p.currentPhaseInfo
        showForm('配置项目阶段', p.name, phaseFields(p.phases, p.currentPhase), values =>
          perform('PROJECT_PHASE_SETTINGS', {currentPhase:values.currentPhase, phases:takePlan(values, p.phases)}, {stage:null}), {wide:true})
        if (planned && !planned.completed) focusAfter('#pm-form [name="' + CSS.escape(planned.key) + '-nodeName"]')
        break;
      }
      case 'phase-complete': {
        const phase = p.currentPhaseInfo
        if (!phase || phase.completed || phase.key !== data.phase) break
        showForm('确认节点完成', p.name, [], () => perform('PROJECT_PHASE_COMPLETE', {phaseKey:phase.key}, {stage:null}),
          {before:info(phase.name, phase.nodeName), label:'确认已完成'})
        break;
      }
      case 'project-pause': showForm(p.paused ? '恢复项目' : '暂停项目', '项目级限制覆盖所有阶段的新执行', [['reason', '办理原因与依据', 'textarea', '', true]], v => perform('PROJECT_PAUSE', v, { stage: null })); break;
      case 'stage-input': inputForm(p, s); break;
      case 'stage-scope': {
        if (!canLeave()) break
        const boxes = p.stages.map(stage => {
          const locked = ['EXECUTING','COMPLETED'].includes(stage.status)
          return '<label class="checkbox"><input type="checkbox" name="excludedStageIds" value="' + esc(stage.id) + '" ' + (stage.applicable ? '' : 'checked ') + (locked ? 'disabled' : '') + '><span>' + esc(stage.name) + (locked ? '（' + labels[stage.status][0] + '）' : '') + '</span></label>'
        }).join('')
        showForm('裁剪测试阶段', p.name, [['reason','调整 / 裁剪依据','textarea','',true]], (v, fd) =>
          perform('PROJECT_STAGE_SCOPE', {reason:v.reason, excludedStageIds:fd.getAll('excludedStageIds')}, {stage:null}),
          {before:'<fieldset class="stage-choices"><legend>勾选本项目要裁剪的测试阶段</legend><div class="check-options">' + boxes + '</div></fieldset>'})
        break;
      }
      case 'stage-settings': {
        if (p.archived) { toast('项目已归档，只读', '', true); break; }
        const downstream = new Set([s.id])
        for (let n = 0; n < p.stages.length; n++) {
          for (const item of p.stages) if (item.dependencies?.some(id => downstream.has(id))) downstream.add(item.id)
        }
        const choices = p.stages.filter(x => x.id !== s.id).map(x => {
          const locked = downstream.has(x.id)
          return '<label class="checkbox"><input type="checkbox" name="dependencies" value="' + esc(x.id) + '" ' + (s.dependencies.includes(x.id) ? 'checked ' : '') + (locked ? 'disabled' : '') + '><span>' + esc(x.name) + (locked ? '（依赖本阶段）' : '') + '</span></label>'
        }).join('')
        const deps = button('裁剪测试阶段', 'stage-scope', 'sliders-horizontal') + '<fieldset class="stage-choices"><legend>执行前置阶段</legend><div class="check-options">' + choices + '</div></fieldset>';
        const fields = [...(manages(identity,p) ? [['owner', '阶段负责人', 'text', s.owner, true]] : []), ['applicable', '阶段适用性', 'select', String(s.applicable), true, [['true', '适用'], ['false', '经确认不适用 / 裁剪']]], ...stageTimeFields(s), ['reason', '调整 / 裁剪依据', 'textarea', '', true]];
        showForm('阶段流程配置', `${esc(s.name)} · 当前配置 v${esc(s.configVersion)}`, fields, (v, fd) => perform('STAGE_SETTINGS', { ...v, ...stageTimes(v,s), applicable: v.applicable === 'true', dependencies: fd.getAll('dependencies') }), { before: deps, note: '准备可并行，执行前置按此配置核验；进行中阶段先暂停，已完成阶段先重开。' }); break;
      }
      case 'stage-start': case 'stage-complete': {
        const complete = action === 'stage-complete', g = D.gates(p, s), rows = [...g.global, ...g.preparation, ...g.execution, ...(complete ? g.completion : [])];
        showForm(complete ? '阶段准出核验' : '阶段执行准入核验', `${esc(s.name)} · ${rows.filter(x => !x.ok).length} 项未满足`, [], () => perform(complete ? 'STAGE_COMPLETE' : 'STAGE_START', {}), { before: `<div class="gate-list">${gateRows(rows, p, s)}</div>`, label: complete ? '核验并完成阶段' : '核验并启动', note: '所有检查读取当前业务记录。缺少依据时拒绝办理，不通过勾选伪造已完成状态。' }); break;
      }
      case 'stage-pause': showForm(s.status === 'PAUSED' ? '恢复阶段' : '暂停阶段', s.name, [['reason', '原因与依据', 'textarea', '', true]], v => perform('STAGE_PAUSE', v)); break;
      case 'stage-reopen': showForm('重开阶段', `${esc(s.name)} · 新建第 ${s.cycle + 1} 周期`, [['reason', '重开原因与批准依据', 'textarea', '', true]], v => perform('STAGE_REOPEN', v), { note: '保留旧周期结论和原批次。新周期须重新关联文档与送测批次，不直接恢复执行。' }); break;
      case 'new-check': case 'edit-check': {
        const x = s.checks.find(x => x.id === id) || {};
        if (p.archived || !s.applicable || s.status === 'COMPLETED') { showDetail(x.description || '核对记录', '历史核对依据', `<pre class="audit-json">${esc(JSON.stringify(x, null, 2))}</pre>`); break; }
        showForm(x.id ? '核对合同指标' : '登记合同指标核对项', '固定合同、需求和原型位置的具体版本', [['contract', '合同编号', 'text', x.contract || s.contract, true], ['metric', '合同指标 / 条款编号', 'text', x.metric || '', true], ['description', '合同指标内容', 'textarea', x.description || '', true], ['requirement', '对应需求编号及版本', 'text', x.requirement || ''], ['prototype', '原型位置及版本', 'text', x.prototype || ''], ['status', '核对结果', 'select', x.status || 'PENDING', true, [['PENDING', '待核对'], ['MATCH', '一致'], ['MISSING', '缺失'], ['PROBLEM', '存在问题']]], ['missingReason', '缺失对象与原因', 'textarea', x.missingReason || '', false, null, '存在缺失时必填，不伪造不存在的需求编号']], v => perform('CHECK_SAVE', { ...v, ...(x.id ? { id: x.id } : {}) }), { note: '发现缺失或存在问题后，应建立关联问题单。未核对或缺少问题闭环依据将阻止正式准入。' }); break;
      }
      case 'new-issue': {
        if (readOnly()) break;
        showForm('提出一致性问题', '完整记录合同、需求、原型及整改责任', [['title', '问题说明', 'textarea', '', true], ['checkId', '关联核对指标', 'select', '', false, [['', '独立问题 / 暂未关联'], ...s.checks.map(c => [c.id, `${c.metric} · ${c.description}`])]], ['kind', '问题类型', 'select', 'PROBLEM', true, [['PROBLEM', '存在问题'], ['MISSING', '缺失']]], ['contract', '合同编号', 'text', s.contract, true], ['metric', '合同指标 / 条款编号', 'text', '', true], ['requirement', '对应需求编号及版本', 'text', ''], ['prototype', '原型位置及版本', 'text', ''], ['missingReason', '缺失对象及原因', 'textarea', ''], ['raisedBy', '提出人', 'text', actor().name, true], ['raisedAt', '提出时间', 'datetime-local', nowLocal(), true], issueOwnerField(p, '整改责任人', p.product), ['due', '计划关闭时间', 'date', ''], fileField], (v, fd) => { v.raisedAt = new Date(v.raisedAt + ':00+08:00').toISOString(); return perform('ISSUE_CREATE', v, { file: fd.get('attachment') }); }, { wide: true, note: '缺失问题允许不存在的需求/原型编号为空，但须填写缺失对象；存在问题则须明确需求及原型位置。' }); break;
      }
      case 'issue-detail': issueDetail(p, s, id); break;
      case 'issue-action': {
        const x = s.issues.find(x => x.id === id), kind = data.actionkind;
        const fields = kind === 'resolve' ? [['resolvedBy', '解决人', 'text', p.product || '', true], ['resolvedAt', '解决时间', 'datetime-local', nowLocal(), true], ['evidence', '整改内容与证据索引', 'textarea', '', true]] : kind === 'reopen' ? [['reason', '重开原因', 'textarea', '', true]] : [['conclusion', kind === 'verify' ? '复核结论与关闭依据' : '退回原因', 'textarea', '', true]];
        showForm(({ resolve: '提交问题整改', verify: '独立复核并关闭', reject: '退回问题整改', reopen: '重开问题' })[kind], x.title, fields, v => { if (v.resolvedAt) v.resolvedAt = new Date(v.resolvedAt + ':00+08:00').toISOString(); return perform('ISSUE_ACTION', { ...v, id, action: kind }, {project:p, stage:s}); }); break;
      }
      case 'document-submit': showForm('提交文档版本评审', s.docs.find(d => d.type === data.type).label, [], () => perform('DOC_SUBMIT', { docType: data.type }), { label: '确认送审', note: '送审只针对当前文档版本，生成完成不表示审核通过。' }); break;
      case 'document-review': showForm('文档独立评审', s.docs.find(d => d.type === data.type).label, [['action', '评审决定', 'select', 'approve', true, [['approve', '通过'], ['reject', '退回整改']]], ['conclusion', '评审结论与依据', 'textarea', '', true]], v => perform('DOC_REVIEW', { ...v, docType: data.type }), { note: '贡献者不能自审；意见尚未全部闭环、依据过期时拒绝通过。' }); break;
      case 'document-opinion': showForm('提出文档评审意见', '绑定当前助手文档版本', [['text', '意见内容与定位', 'textarea', '', true], ['owner', '整改责任人', 'text', s.owner || actor().name, true]], v => perform('DOC_OPINION', { ...v, docType: data.type })); break;
      case 'opinion-action': { const kind = data.actionkind; showForm(kind === 'resolve' ? '提交评审意见整改' : '复核整改答复', '意见闭环不会自动代替整份文档的评审', [[kind === 'resolve' ? 'evidence' : 'conclusion', kind === 'resolve' ? '整改答复与证据' : '复核结论', 'textarea', '', true]], v => perform('DOC_OPINION_ACTION', { ...v, id, docType: data.type, action: kind })); break; }
      case 'document-detail': documentDetail(p, s, data.type); break;
      case 'assistant': go(`#/documents?project=${encodeURIComponent(p.id)}&stage=${s.key}${data.type ? '&type=' + data.type : ''}`); break;
      case 'assistant-select': go(`#/documents?project=${encodeURIComponent(p.id)}&stage=${s.key}&type=${data.type}`); break;
      case 'new-case': if (!readOnly()) caseForm(p, s); break;
      case 'case-detail': { const c = s.cases.find(x => x.id === id); if (!c) break; const refs = K.data(model).references.filter(r => r.projectId === p.id && r.targetRef.type === 'CaseVersion' && r.targetRef.id === c.id && r.targetRef.version === c.version); const trace = refs.length ? `<section class="kb-detail-section"><div class="section-title"><div><h3>知识依据</h3><p>固定到本用例版本的知识章节</p></div></div>${refs.map(r => { const source = K.data(model).versions.find(v => v.id === r.knowledgeVersionId); return `<div class="kb-reference"><span>${icon('book-open-check')} ${esc(r.sectionTitle)}</span><strong>${esc(source?.title || r.knowledgeVersionId)} · v${esc(r.knowledgeRevision)}</strong>${linkButton('查看来源', 'knowledge-detail', { id: r.knowledgeVersionId })}</div>`; }).join('')}</section>` : ''; showDetail(c.title, `${esc(c.code)} / v${esc(c.version)} · 输入修订 ${c.revision}`, `<div class="info-grid two">${info('前置条件', c.precondition)}${info('来源测试点', c.source)}${info('操作步骤', c.steps)}${info('预期结果', c.expected)}${info('当前状态', labels[c.status]?.[0])}${info('评审依据', c.evidence)}</div>${trace}`, !p.archived && s.applicable && s.status !== 'COMPLETED' ? button('编制新版本', 'edit-case', 'square-pen', '', { id }) + (c.status !== 'APPROVED' ? actionButton('独立审核', 'approve-case', 'check', 'primary', { id }) : '') : ''); break; }
      case 'edit-case': caseForm(p, s, s.cases.find(x => x.id === id)); break;
      case 'approve-case': showForm('独立审核用例', s.cases.find(x => x.id === id).title, [['evidence', '评审结论与依据', 'textarea', '', true]], v => perform('CASE_APPROVE', { ...v, id })); break;
      case 'select-case': state.selectedCase = id; render(); break;
      case 'new-batch': if (!readOnly()) showForm('登记送测与独立批次', `${esc(s.name)} · 第 ${esc(s.cycle)} 周期`, [['build', '构建 / 修复版本', 'text', '', true], ['baseline', '基线编号及版本', 'text', '', true], ['environment', '环境及版本', 'text', '', true], ['deliveryEvidence', '交付事实与清单依据', 'textarea', '', true], fileField], (v, fd) => perform('BATCH_CREATE', v, { file: fd.get('attachment') }), { note: '冻结当前已审核用例和输入版本；新修复构建使用独立批次，旧结果保留。材料未就绪时只保存交付事实，正式执行仍需准入。' }); break;
      case 'record-result': {
        if (readOnly()) break; const b = D.activeBatch(s), c = b?.cases.find(x => x.id === id); if (!c) { toast('没有可执行批次', '请先审核用例并登记送测。', true); break; }
        showForm('登记执行结果', `${b.code} / ${b.build} · ${esc(c.code)}`, [['result', '人工确认结果', 'select', 'PASS', true, [['PASS', '通过'], ['FAIL', '失败'], ['BLOCKED', '阻塞']]], ['actual', '实际观察 / 失败或阻塞原因', 'textarea', '', true], ['evidence', '证据索引与说明', 'textarea', '', true], fileField], (v, fd) => perform('RESULT_SAVE', { ...v, caseId: c.id, batchId: b.id }, { file: fd.get('attachment') }), { note: '实际与证据必填。未启动、准入失效或历史批次不能提交当前正式结果。' }); break;
      }
      case 'new-defect': {
        if (readOnly()) break;
        showForm('登记阶段 Bug', '记录发现事实，后续通过新交付与回归关闭', [['title', '缺陷标题', 'text', '', true], ['severity', '严重度', 'select', 'S2', true, [['S1', 'S1 严重'], ['S2', 'S2 高'], ['S3', 'S3 一般'], ['S4', 'S4 建议']]], issueOwnerField(p, '处理责任人', p.technical), ['caseId', '关联用例', 'select', data.case || '', s.key !== 'third', [...(s.key === 'third' ? [['', '第三方外部发现']] : []), ...s.cases.map(c => [c.id, `${esc(c.code)} · ${c.title}`])]], ['steps', '复现步骤与实际表现', 'textarea', '', true], ['evidence', '缺陷证据', 'textarea', '', true], fileField], (v, fd) => perform('DEFECT_CREATE', v, { file: fd.get('attachment') })); break;
      }
      case 'defect-detail': defectDetail(p, s, id); break;
      case 'defect-execute': { const defect = s.defects.find(x => x.id === id); state.selectedCase = defect.caseId; state.batchId = null; go(stagePath(p, s, 'execution')); break; }
      case 'defect-action': {
        const kind = data.actionkind, x = s.defects.find(x => x.id === id);
        const fields = kind === 'fix' ? [['fixBuild', '修复构建编号', 'text', '', true], ['evidence', '修复交付依据', 'textarea', '', true]] : kind === 'close' ? s.key === 'third' ? [['evidence', '外部回归及内部复核证据', 'textarea', '', true]] : [] : [['reason', kind === 'fail' ? '回归失败说明' : '重开原因', 'textarea', '', true]];
        showForm(({ fix: '登记修复交付', close: '回归验证并关闭', fail: '回归失败退回', reopen: '重开缺陷' })[kind], x.title, fields, v => perform('DEFECT_ACTION', { ...v, id, action: kind }, {project:p, stage:s}), { note: '关闭须由非修复登记者办理，且有修复版本新批次的当前通过结果；第三方采用已核验外部报告及回归证据。' }); break;
      }
      case 'new-task': if (!p?.archived && s?.status !== 'COMPLETED' && s?.applicable) showForm('新增交付任务', '计划与完成证据分别记录', [['title', '任务标题', 'text', '', true], ['ownerId', '负责人账号', 'select', identity.id, true, (p.assignees || [identity]).map(a => [a.id, a.username ? `${a.name}（${a.username}）` : a.name])], ['stageId', '所属阶段', 'select', s?.id || '', false, [['', '项目收尾'], ...p.stages.filter(x => x.applicable && x.status !== 'COMPLETED').map(x => [x.id, x.name])]], ['due', '计划完成', 'date', '']], v => perform('TASK_CREATE', v, { stage: null })); break;
      case 'task-detail': taskDetail(p, id); break;
      case 'task-action': taskActionForm(p, p.tasks.find(x => x.id === id), data.actionkind); break;
      case 'external-edit': if (!readOnly()) showForm('维护第三方协同信息', '外部联系人为文本登记，不创建平台账号', [['organization', '测评机构', 'text', s.external.organization, true], ['contact', '联系人与沟通渠道', 'text', s.external.contact, true], ['scope', '委托范围', 'textarea', s.external.scope, true], ['planned', '计划测试时间', 'date', s.external.planned], ['handover', '交接确认 / 版本清单', 'text', s.external.handover], ['report', '最终外部报告编号及版本', 'text', s.external.report], ['conclusion', '内部确认结论及依据', 'textarea', s.external.conclusion]], v => perform('EXTERNAL_SAVE', v), { note: '修改外部报告或结论后需重新独立确认。第三方报告为外来资料，不在项目管理内生成。' }); break;
      case 'external-verify': showForm('独立确认第三方报告', '核对最终外部报告与内部结论，保存确认记录', [], () => perform('EXTERNAL_VERIFY', {})); break;
      case 'new-collab': showForm('新增第三方协同事项', '配合事项和整改问题逐项闭环', [['title', '事项 / 问题内容', 'textarea', '', true], ['kind', '事项性质', 'select', '配合事项', true, ['配合事项', '送测交接', '整改问题']], ['ownerId', '负责人账号', 'select', identity.id, true, (p.assignees || [identity]).map(a => [a.id, a.username ? `${a.name}（${a.username}）` : a.name])], ['due', '计划完成', 'date', '']], v => perform('COLLAB_CREATE', v)); break;
      case 'collab-detail': { const x = s.external.items.find(x => x.id === id); showDetail(x.title, `${x.kind || '配合事项'} · ${esc(s.name)}`, `<div class="info-grid two">${info('责任人', x.owner)}${info('状态', labels[x.status]?.[0])}${info('处理证据', x.evidence)}${info('核验结论', x.conclusion)}</div>`, !p.archived && s.applicable && s.status !== 'COMPLETED' && x.status !== 'CLOSED' ? x.status === 'OPEN' ? actionButton('提交处理证据', 'collab-action', 'send', 'primary', { id, actionkind: 'resolve' }) : actionButton('核验关闭', 'collab-action', 'check', 'primary', { id, actionkind: 'verify' }) + actionButton('退回', 'collab-action', 'undo-2', '', { id, actionkind: 'reject' }) : ''); break; }
      case 'collab-action': { const kind = data.actionkind; showForm(kind === 'resolve' ? '提交协同处理' : '独立核验协同事项', s.external.items.find(x => x.id === id).title, [[kind === 'resolve' ? 'evidence' : 'conclusion', kind === 'resolve' ? '处理内容与证据' : '核验结论', 'textarea', '', true]], v => perform('COLLAB_ACTION', { ...v, id, action: kind })); break; }
      case 'legacy-impact-list': showDetail('历史事项待确认归属','核对原始材料后确认，不自动猜测阶段', (p.legacyImpactBacklog||[]).map(x=>`<div class="opinion"><h3>${esc(x.title)}</h3><p>${esc(x.originalText||x.reason||'原文见迁移档案')}</p>${canWrite(identity,p)?button('确认所属阶段','legacy-impact-assign','', 'mini',{id:x.id}):''}</div>`).join(''));break;
      case 'legacy-impact-assign': showForm('确认历史事项所属阶段','依据原始函件或会议记录确认来源', [['stageId','所属阶段','select',s.id,true,p.stages.filter(x=>x.applicable&&x.status!=='COMPLETED').map(x=>[x.id,x.name])],['evidence','阶段归属依据','textarea','',true]],v=>perform('LEGACY_IMPACT_ASSIGN',{id,evidence:v.evidence},{stage:p.stages.find(x=>x.id===v.stageId)}),{note:'只展示尚未完成的适用阶段。已完成阶段须先由主管有据重开。'});break;
      case 'impact-create': if (!readOnly()) showForm('登记甲方整改建议', `${esc(s.name)} · 事项进入本阶段影响评估与复核`, [['title', '建议事项', 'text', '', true], ['reason', '甲方原始意见与影响说明', 'textarea', '', true], ['requester', '甲方提出人 / 对接人', 'text', '', true], ['sourceReference', '书面渠道与原始记录索引', 'text', '', true]], v => perform('IMPACT_CREATE', { ...v, sourceType: 'CUSTOMER_SUGGESTION' }), { note: '此处只登记阶段影响事项，不代表变更已批准。影响评估、执行处置并由独立主管复核后才闭环。' }); break;
      case 'impact-detail': { const x = s.impacts.find(x => x.id === id); showDetail(x.title, `${s.name} · 输入修订 v${x.revision||1}`, `<div class="info-grid two">${info('事项来源', ({KNOWLEDGE_CHANGE:'知识版本变更',INPUT_CHANGE:'输入变更',CUSTOMER_SUGGESTION:'甲方整改建议',OTHER:'其他影响',LEGACY_IMPACT:'历史影响'})[x.sourceType]||'阶段影响')}${info('状态', x.status === 'PENDING' ? '待评估' : labels[x.status]?.[0])}${info('提出人 / 原始记录', [x.requester,x.sourceReference].filter(Boolean).join(' · '))}${info('影响说明', x.reason)}${info('处置方式', ({REVISE_CASE:'修订用例',RETEST:'重新测试',REVISE_TEMPLATE:'修订模板',NEW_REPORT:'新建报告',NO_IMPACT:'确认不受影响',REUSE:'有据沿用',REWORK:'重新编制 / 重测'})[x.decision]||'待评估')}${info('处置证据', x.evidence)}${info('独立复核', x.conclusion)}${info('来源历史快照', x.sourceRecord ? '已保留，可从完整备份迁移档案核查' : '')}</div>`, !p.archived && s.applicable && s.status !== 'COMPLETED' && x.status !== 'CLOSED' ? x.status === 'PENDING' ? actionButton('提交影响评估', 'impact-action', 'git-compare-arrows', 'primary', { project:p.id, stage:s.key, id, actionkind: 'resolve' }) : [x.createdBy,x.resolvedBy].includes(identity.id) ? pill('等待独立复核','outline') : actionButton('独立复核', 'impact-action', 'check', 'primary', { project:p.id, stage:s.key, id, actionkind: 'verify' }) : ''); break; }
      case 'impact-action': { const impact = s.impacts.find(i => i.id === id); if (impact?.sourceType === 'KNOWLEDGE_CHANGE') { closeModal(true); await handle(data.actionkind === 'resolve' ? 'knowledge-resolve-impact' : 'knowledge-review-impact', element); break; } const kind = data.actionkind; showForm(kind === 'resolve' ? '提交影响评估' : '独立复核影响处置', '原结论保留，当前依据重新确认', kind === 'resolve' ? [['decision', '处置方式', 'select', 'REWORK', true, [['REWORK', '重新编制文档 / 用例并重测'], ['REUSE', '有据沿用，用例重新审核']]], ['evidence', '影响对象、范围与处置证据', 'textarea', '', true]] : [['action', '复核决定', 'select', 'verify', true, [['verify', '通过'], ['reject', '退回']]], ['conclusion', '复核结论', 'textarea', '', true]], v => perform(kind === 'resolve' ? 'IMPACT_RESOLVE' : 'IMPACT_VERIFY', { ...v, id }, {project:p, stage:s})); break; }
      case 'archive': {
        const unmet = p.stages.filter(x => x.applicable && x.status !== 'COMPLETED');
        if (p.archived) { showDetail('项目只读归档', `${p.code} · ${p.archived.id}`, `<div class="info-grid two">${info('归档时间', date(p.archived.at, true))}${info('办理人', p.archived.actor)}${info('归档依据', p.archived.evidence)}${info('阶段范围', `${p.stages.filter(s => s.applicable).length} 个适用阶段`)}</div><div class="gate-list mt">${p.stages.map(s => `<div class="gate-row"><span class="gate-indicator">${icon('check')}</span><div class="gate-copy">${esc(s.name)}<p>第 ${esc(s.cycle)} 周期 · ${s.batches.length} 个历史批次 · ${s.docs.length} 项文档引用</p></div>${status(s.status)}</div>`).join('')}</div>`, manages(identity,p) ? button('导出项目完整备份', 'backup', 'download') : ''); }
        else showForm('项目归档核验', `${p.name} · ${unmet.length} 个阶段尚未完成`, [['evidence', '归档批准与交付清单依据', 'textarea', '', true]], v => perform('PROJECT_ARCHIVE', v, { stage: null }), { before: `<div class="gate-list">${p.stages.map(s => `<div class="gate-row"><span class="gate-indicator ${s.status === 'COMPLETED' || !s.applicable ? '' : 'pending'}">${icon(s.status === 'COMPLETED' || !s.applicable ? 'check' : 'minus')}</span><div class="gate-copy">${esc(s.name)}<p>${D.openIssues(s).length} 项问题 · ${D.openDefects(s).length} 个 Bug · ${s.impacts.filter(i => i.status !== 'CLOSED').length} 项影响未决</p></div>${status(s.status)}</div>`).join('')}</div>`, label: '核验并归档', note: '所有适用阶段、遗留质量义务、变更影响及归档任务完成后才能归档。裁剪不会删除历史问题。' }); break;
      }
      case 'audit-detail': { const a = model.audit.find(x => x.id === id); showDetail(a.action, `${date(a.at, true)} · ${a.actor} / ${a.role}`, `<div class="info-grid two mb">${info('业务命令', a.type)}${info('操作 ID', a.commandId || a.id)}</div>${a.before === undefined ? '<p>仅展示当前权限范围内的操作摘要。</p>' : `<h3>修改前</h3><pre class="audit-json">${esc(JSON.stringify(a.before, null, 2))}</pre><h3 class="mt">修改后</h3><pre class="audit-json">${esc(JSON.stringify(a.after, null, 2))}</pre><h3 class="mt">办理输入与依据</h3><pre class="audit-json">${esc(JSON.stringify(a.details, null, 2))}</pre>`}`, '', true); break; }
      case 'legacy-records': showDetail('旧原型资料待归属', '只读保留，不推断阶段状态或历史批准', `<pre class="audit-json">${esc(JSON.stringify({ summary: p.legacySummary, records: p.legacyRecords }, null, 2))}</pre>`, '', true); break;
      case 'attachment': { const f = await repository.getFile(id, p?.id); if (!f) throw new Error('附件未找到，请检查完整备份是否包含此文件。'); download(f.blob, f.name); break; }
      case 'backup': {
        const backup = await repository.backup(model); download(backup instanceof Blob ? backup : new Blob([JSON.stringify(backup, null, 2)], { type: 'application/json' }), `项目管理备份_${new Date().toISOString().slice(0, 10)}.json`); toast('完整备份已导出', '包含可恢复的项目记录、操作历史及附件引用。'); break;
      }
      case 'restore': showForm('核验并恢复备份', '恢复将替换备份中由您管理的项目流程，请先导出已有数据', [['backup', '选择完整备份 JSON', 'file', '', true, '.json']], async (_, fd) => { const f = fd.get('backup'); if (f.size > 60 * 1024 * 1024) throw new Error('备份文件超过 60 MB，请缩减附件后重试。'); let backup; try { backup = JSON.parse(await f.text()) } catch { throw new Error('备份不是有效的 JSON 文件，请重新选择。') } applyResult(await repository.restore(backup, model, actor())); closeModal(true); go('#/projects', true); render(); toast('完整备份已核验并恢复'); }, { before: `${notice('恢复前先导出当前备份。签名、归属或附件不符时拒绝恢复，不改写当前数据。', 'amber')}<div class="flex mt mb">${button('先导出当前备份', 'backup', 'download', 'mini')}</div><label class="checkbox mb"><input type="checkbox" required>我已备份需要保留的数据，确认恢复所选备份中的项目流程。</label>`, label: '核验并恢复' }); break;

      case 'wl-context-calendar': case 'wl-context-records': case 'wl-detail': case 'wl-new': {
        const log = (model.worklogs || []).find(x => x.id === data.id)
        const query = new URLSearchParams({tab: action === 'wl-context-calendar' ? 'calendar' : 'records', project: data.project || log?.projectId || p?.id || ''})
        const stageKey = p?.stages.find(x => x.id === data.stage || x.key === data.stage)?.key
        if (stageKey) query.set('stage',stageKey)
        if (data.task) query.set('task',data.task)
        if (action === 'wl-detail') query.set('record',id)
        if (action === 'wl-new') query.set('compose','1')
        go('#/workspace?' + query); break
      }
      case 'knowledge-detail': case 'knowledge-review-impact': case 'knowledge-resolve-impact': go('#/knowledge?' + new URLSearchParams({project:p?.id || '',record:id || ''})); break
      case 'inbox-task': case 'inbox-source': {
        const row = inboxRows(model,identity).find(item => String(item.project.id) === data.project && item.type === data.type && item.task === data.task && item.record === data.record)
        if (row) return options.openTodo(row, action === 'inbox-task' ? 'task' : 'source')
        break
      }
      case 'reload': applyResult(await options.reload()); render(); break
      default: toast('当前操作不可用', '', true)
    }
  }
  async function action(name, element = {dataset:{}}) { if (disposed || state.busy) return; try { await handle(name, element) } catch(error) { if (!disposed) formError(error) } }
  function download(blob, name) { const url = URL.createObjectURL(blob), a = doc.createElement('a'); a.href = url; a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(url), 30000); }
  on('click', async event => {
    const target = event.target.closest('[data-action]');
    if (!target) {
      const anchor = event.target.closest('a[href^="#/"]');
      if (anchor) { event.preventDefault(); go(anchor.getAttribute('href')); }
      return;
    }
    if (target.disabled || state.busy) return
    event.preventDefault()
    const changedSelection = event.detail > 0 && target.getAttribute('aria-pressed') === 'false'
      && target.matches('.twin-hotspot, .twin-step, .test-stage-link')
    const projectId = route.projectId
    await action(target.dataset.action, target)
    if (changedSelection && !disposed && route.projectId === projectId) {
      const selected = byId(target.id)
      if (selected?.getAttribute('aria-pressed') === 'true') selected.closest('.schedule-panel')?.classList.add('twin-selection-changed')
    }
  })
  on('submit', async event => {
    if (event.target.id !== 'pm-form') return;
    event.preventDefault(); if (state.busy || !modalContext?.submit) return;
    const form = event.target;
    const invalid = [...form.elements].filter(control => control.willValidate && !control.validity.valid);
    form.querySelectorAll('[aria-errormessage]').forEach(clearFieldError);
    if (invalid.length) {
      invalid.forEach((control, index) => {
        const message = doc.createElement('small');
        message.id = `pm-field-error-${index}`;
        message.className = 'field-error';
        message.textContent = control.validity.valueMissing ? '请填写此必填项。' : control.validationMessage;
        (control.closest('.field') || form.querySelector('.modal-body')).append(message);
        control.setAttribute('aria-invalid', 'true');
        control.setAttribute('aria-errormessage', message.id);
      });
      invalid[0].focus();
      return;
    }
    const fd = new doc.defaultView.FormData(form), values = Object.fromEntries([...fd].filter(([, v]) => typeof v === 'string'));
    if (form.elements.memberIds) values.memberIds = fd.getAll('memberIds');
    const submit = form.querySelector('#form-submit');
    const submitLabel = submit?.innerHTML;
    const errorBox = form.querySelector('#form-error');
    if (errorBox) errorBox.hidden = true;
    state.busy = true;
    if (submit) {
      submit.disabled = true;
      submit.setAttribute('aria-busy', 'true');
      submit.textContent = '正在处理…';
    }
    try { await modalContext.submit(values, fd); }
    catch (error) { if (!disposed) formError(error); }
    finally {
      state.busy = false;
      if (submit?.isConnected) {
        submit.innerHTML = submitLabel;
        submit.removeAttribute('aria-busy');
        submit.disabled = false;
      }
    }
  });
  function clearFieldError(control) {
    byId(control.getAttribute('aria-errormessage'))?.remove();
    control.removeAttribute('aria-errormessage');
    control.removeAttribute('aria-invalid');
  }
  function trackFormEdit(control) {
    if (!modalContext || !control.closest('#pm-form')) return;
    modalContext.dirty = true;
    if (control.validity?.valid && control.hasAttribute('aria-errormessage')) clearFieldError(control);
  }
  on('input', event => {
    const el = event.target;
    trackFormEdit(el);
    if (el.id === 'project-search') { state.query = el.value; render(); }
  });
  on('change', async event => {
    const el = event.target;
    trackFormEdit(el);
    if (el.id === 'todo-project' || el.id === 'todo-due') return options.filterInbox({[el.id === 'todo-project' ? 'project' : 'due']:el.value})
    if (el.id === 'test-stage-select') await action('stage', {dataset:{stage:el.value}})
    if (el.id === 'project-switch') { state.selectedCase = null; state.batchId = null; const p = model.projects.find(p => p.id === el.value); go(stagePath(p, D.currentStage(p), route.tab==='changes'?'changes':'overview')); }
    if (el.id === 'batch-select') { state.batchId = el.value; state.selectedCase = null; render(); }
    if (el.id === 'issue-filter') { state.issueFilter = el.value; render(); }
    if (el.name === 'checkId' && el.value) { const check = stage()?.checks.find(c => c.id === el.value), form = el.closest('form'); if (check && form) for (const key of ['contract', 'metric', 'requirement', 'prototype', 'missingReason']) if (form.elements[key]) form.elements[key].value = check[key] || ''; if (check && form.elements.kind) form.elements.kind.value = check.status === 'MISSING' ? 'MISSING' : 'PROBLEM'; }
  });
  on('keydown', event => {
    if (event.key === 'Escape') {
      if (modalContext) dismissModal()
    }
    if (event.key === 'Tab' && $('.modal')) { const els = [...root.querySelectorAll('.modal button:not([disabled]),.modal input,.modal textarea,.modal select,.modal a[href]')].filter(x => x.getClientRects().length), first = els[0], last = els.at(-1); if (event.shiftKey && doc.activeElement === first) { event.preventDefault(); last?.focus(); } else if (!event.shiftKey && doc.activeElement === last) { event.preventDefault(); first?.focus(); } }
  });

  const beforeUnload = e => { if (modalContext?.dirty) { e.preventDefault(); e.returnValue = '' } }
  window.addEventListener('beforeunload',beforeUnload,{signal:listeners.signal})
  function update(next) {
    if (disposed) return
    if (next.model && next.model !== model || next.actor && next.actor !== identity ||
        next.route && ['page','projectId','stageKey','tab','inboxItem'].some(k => next.route[k] !== route[k])) {
      closeModal(true); state.selectedCase = null; state.batchId = null
    }
    if ('model' in next) model = next.model
    if ('actor' in next) identity = next.actor
    if ('route' in next) route = next.route
    render()
  }
  function destroy() { disposed = true; renderVue(null, schedule); renderVue(null, orbit); renderVue(null, assigned); renderVue(null, portfolio); listeners.abort(); clearTimeout(toastTimer); clearTimeout(focusTimer); clearInterval(refreshTimer); root.replaceChildren(); root.classList.remove('pm-content') }
  render(); refreshTimer = setInterval(tick, 1000); return { update, destroy, action, canLeave }
}
