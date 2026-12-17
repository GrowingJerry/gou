// Product prototype PM 2.4.1 domain rules, adapted for authenticated platform commands.
'use strict';
const STAGES = [
  { key: 'config', name: '配置项测试', short: '配置项', icon: 'scan-line', description: '合同指标、需求与原型一致性核对', docs: ['PLAN', 'SPEC', 'RECORD', 'REPORT'] },
  { key: 'system', name: '系统测试', short: '系统', icon: 'layers-3', description: '系统级验证与缺陷回归', docs: ['PLAN', 'SPEC', 'RECORD', 'REPORT'] },
  { key: 'third', name: '第三方测试', short: '第三方', icon: 'handshake', description: '送测交接、协同整改与外部结论', docs: [] },
  { key: 'outbound', name: '出所测试', short: '出所', icon: 'package-check', description: '出所大纲、现场执行与结论', docs: ['OUTLINE', 'RECORD', 'REPORT'] },
  { key: 'acceptance', name: '验收测试', short: '验收', icon: 'badge-check', description: '验收验证、确认与交付', docs: ['OUTLINE', 'RECORD', 'REPORT'] },
  { key: 'range', name: '靶场测试', short: '靶场', icon: 'radar', description: '现场保障、靶场执行与证据', docs: ['OUTLINE', 'RECORD', 'REPORT'] }
];
const DOCS = { PLAN: '测试计划', SPEC: '测试说明', OUTLINE: '测试大纲', RECORD: '测试记录', REPORT: '测试报告' };
const TASKS = [
  ['登记介入事实', 'config'], ['参加项目启动会', 'config'], ['确认项目计划表', 'config'], ['参加需求评审', 'config'],
  ['接收合同、需求及原型', 'config'], ['完成合同指标一致性核对', 'config'], ['跟踪逐版整改并复核', 'config'], ['参加方案与设计评审', 'config'],
  ['编写及评审测试用例', 'system'], ['协调第三方送测与问题整改', 'third'], ['确认送测与测试就绪', 'system'], ['执行测试及缺陷回归', 'system'],
  ['完成出所测试与结论', 'outbound'], ['完成用户验收与签署登记', 'acceptance'], ['完成靶场测试与现场记录', 'range'], ['归档并结束项目', null]
];
const clone = x => JSON.parse(JSON.stringify(x));
const need = (condition, message, code = 'VALIDATION') => { if (!condition) throw new RuleError(code, message); };
class RuleError extends Error { constructor(code, message) { super(message); this.name = 'RuleError'; this.code = code; } }
const required = (v, label) => need(typeof v === 'string' && !!v.trim(), `${label}不能为空`);
const isSupervisor = actor => need(actor?.role === 'SUPERVISOR', '此操作需要项目主管权限', 'FORBIDDEN');
const independent = (actor, contributors) => need(!(contributors || []).includes(actor.id), '贡献者不能审核本人内容，请由另一位主管独立复核', 'SELF_REVIEW');
function dateOrder(start, end, label = '结束时间') { if (start && end) need(new Date(end).getTime() >= new Date(start).getTime(), `${label}不能早于开始时间`); }
function validDate(value, label, now, future = false) {
  required(value, label); const time = new Date(value).getTime();
  need(Number.isFinite(time), `${label}格式无效`);
  if (!future) need(time <= new Date(now).getTime() + 300000, `${label}不能晚于当前时间五分钟以上`);
}
function stageDefinition(key) { return STAGES.find(x => x.key === key); }
const PHASES = require('./phases.json');
function configurePhases(project, data) {
  const hasLifecycleState = Array.isArray(project.phases);
  const previous = project.phases || [];
  const previousCurrent = project.currentPhase || PHASES[0].key;
  const patches = data.phases || [];
  project.phases = PHASES.map(def => {
    const existing = previous.find(phase => phase.key === def.key);
    const phase = { ...def, start: '', end: '', deadlineAt: '', completed: false, ...existing };
    const patch = patches.find(row => row.key === def.key);
    if (!patch) return phase;
    if (Object.hasOwn(patch, 'completed')) need(patch.completed === phase.completed, '节点完成状态须由主管确认', 'FORBIDDEN');
    for (const key of ['name', 'nodeName', 'start', 'end', 'deadlineAt']) {
      if (!Object.hasOwn(patch, key)) continue;
      need(!phase.completed || phase[key] === patch[key], '已确认节点的配置不可修改', 'READ_ONLY');
      phase[key] = patch[key];
    }
    dateOrder(phase.start?.slice(0, 10), phase.end, '阶段预计结束日期');
    required(phase.name, '阶段名称');
    required(phase.nodeName, '节点名称');
    return phase;
  });
  const nextCurrent = data.currentPhase || previousCurrent;
  const previousIndex = PHASES.findIndex(phase => phase.key === previousCurrent);
  const nextIndex = PHASES.findIndex(phase => phase.key === nextCurrent);
  need(nextIndex >= 0, "项目当前阶段无效");
  if (hasLifecycleState && nextCurrent !== previousCurrent) {
    const current = project.phases.find(phase => phase.key === previousCurrent);
    need(current?.completed, "请先确认当前阶段节点完成后再推进");
    need(nextIndex === previousIndex + 1, "项目阶段须按顺序推进");
  }
  project.currentPhase = nextCurrent;
}
function setStageApplicable(stage, applicable) {
  if (stage.applicable === applicable) return;
  need(!['EXECUTING', 'COMPLETED'].includes(stage.status), stage.name + '须先暂停或重开后调整适用性');
  stage.applicable = applicable;
  stage.status = applicable ? 'PLANNED' : 'CANCELLED';
}
function createStage(projectId, def, index) {
  return { id: `${projectId}-${def.key}`, projectId, key: def.key, name: def.name, cycle: 1, configVersion: 1, inputRevision: 1,
    status: 'PLANNED', applicable: true, owner: '待分配', scope: '', source: '', contract: '', requirement: '', prototype: '',
    start: '', end: '', actualStart: null, actualEnd: null, dependencies: index ? [`${projectId}-${STAGES[index - 1].key}`] : [],
    checks: [], issues: [], docs: def.docs.map(type => ({ type, label: def.key === 'config' || def.key === 'system' ? `${def.name}${DOCS[type].replace(/^测试/, '')}` : `${def.name}${DOCS[type].replace(/^测试/, '')}`, status: 'MISSING', version: 0, history: [], opinions: [], contributors: [] })),
    cases: [], batches: [], defects: [], impacts: [], history: [], external: { organization: '', contact: '', scope: '', planned: '', handover: '', report: '', conclusion: '', verified: false, items: [] },
    location: '', safeguards: '' };
}
function createProject(values, id, now) {
  const project = { id, code: values.code || '', name: values.name || '', description: values.description || '', basis: values.basis || '',
    knownAt: values.knownAt || '', knownEvidence: values.knownEvidence || '', registeredAt: now, start: values.start || '', end: values.end || '',
    chief: values.chief || '', lead: values.lead || '', product: values.product || '', technical: values.technical || '', tester: values.tester || '',
    classification: values.classification || 'INTERNAL', lifecycle: 'PLANNED', paused: false, archived: null, demo: false,
    documentArtifacts: [], stages: STAGES.map((d, i) => createStage(id, d, i)), tasks: TASKS.map(([title, key], i) => ({ id: `${id}-task-${i + 1}`, title, stageId: key ? `${id}-${key}` : null, owner: '待分配', due: values.end || '', status: 'TODO', evidence: '', contributors: [] })) };
  configurePhases(project, values);
  return project;
}
function activeBatch(stage) { return stage.batches.filter(x => x.cycle === stage.cycle).at(-1); }
function openIssues(stage) { return stage.issues.filter(x => x.status !== 'CLOSED'); }
function openDefects(stage) { return stage.defects.filter(x => x.status !== 'CLOSED'); }
function docCurrent(doc, stage) { return doc.status === 'APPROVED' && doc.version >= (doc.requiredVersion || 1) && doc.sourceRevision === stage.inputRevision && doc.cycle === stage.cycle && doc.opinions.every(x => x.status === 'CLOSED') && (!['RECORD', 'REPORT'].includes(doc.type) || doc.batchId === activeBatch(stage)?.id); }
function effectiveDependencies(project, stage, seen = new Set()) {
  const result = [];
  for (const id of stage.dependencies) {
    need(!seen.has(id), '阶段依赖不能成环');
    const p = project.stages.find(x => x.id === id); need(p, '前置阶段不存在');
    if (p.applicable) result.push(p); else { const next = new Set(seen); next.add(id); result.push(...effectiveDependencies(project, p, next)); }
  }
  return [...new Map(result.map(x => [x.id, x])).values()];
}
function validateDependencies(project) {
  const visiting = new Set(), visited = new Set();
  function visit(stage) {
    need(!visiting.has(stage.id), '阶段依赖不能成环'); if (visited.has(stage.id)) return;
    visiting.add(stage.id);
    for (const id of stage.dependencies) { const parent = project.stages.find(s => s.id === id); need(parent, '前置阶段不存在'); visit(parent); }
    visiting.delete(stage.id); visited.add(stage.id);
  }
  project.stages.forEach(visit);
}
function gates(project, stage, options = {}) {
  const row = (key, label, ok, detail, tab) => ({ key, label, ok: !!ok, detail, tab });
  const pending = stage.impacts.filter(x => x.status !== 'CLOSED').length;
  const deps = effectiveDependencies(project, stage);
  const preparation = [row('scope', '测试范围与输入版本', stage.scope && stage.source, stage.scope ? `${stage.source || '缺少输入版本'}` : '请确认测试范围及输入版本', 'overview'),
    row('impact', '变更影响已核清', !pending, pending ? `${pending} 项影响待独立复核` : '当前无未决影响', 'changes')];
  if (stage.key === 'config') {
    preparation.push(row('sources', '合同、需求、原型版本齐全', stage.contract && stage.requirement && stage.prototype, '三类输入分别固定具体版本', 'overview'));
    const unchecked = stage.checks.filter(x => x.status === 'PENDING').length;
    const untracked = stage.checks.filter(c => ['MISSING', 'PROBLEM'].includes(c.status) && !stage.issues.some(i => i.checkId === c.id)).length;
    preparation.push(row('consistency', '一致性核对与问题闭环', stage.checks.length > 0 && !unchecked && !untracked && !openIssues(stage).length && stage.checks.every(c => c.revision === stage.inputRevision), `${unchecked} 项待核对 · ${openIssues(stage).length} 项未闭环${untracked ? ` · ${untracked} 项差异未建问题单` : ''}`, 'checks'));
  }
  if (stage.key === 'range') preparation.push(row('site', '靶场与保障条件', stage.location && stage.safeguards, '场地、环境和保障信息必须齐全', 'overview'));
  const beforeDocs = stage.docs.filter(d => !['RECORD', 'REPORT'].includes(d.type));
  if (beforeDocs.length) preparation.push(row('documents', '准备文档评审有效', beforeDocs.every(d => docCurrent(d, stage)), `${beforeDocs.filter(d => docCurrent(d, stage)).length} / ${beforeDocs.length} 项有效，文档由助手提供`, 'documents'));
  if (stage.key === 'third') {
    const x = stage.external;
    preparation.push(row('partner', '第三方信息与交接确认', x.organization && x.contact && x.scope && x.handover, '机构、联系人、委托范围及交接依据', 'collaboration'));
  }
  const batch = activeBatch(stage);
  const execution = [row('predecessor', '前置阶段完成', deps.every(x => x.status === 'COMPLETED'), deps.length ? deps.map(x => `${x.name}：${x.status === 'COMPLETED' ? '已完成' : '未完成'}`).join('；') : '无执行前置依赖', 'overview')];
  if (stage.key !== 'third') {
    execution.push(row('cases', '用例版本评审有效', stage.cases.length > 0 && stage.cases.every(c => c.status === 'APPROVED' && c.revision === stage.inputRevision), `${stage.cases.filter(c => c.status === 'APPROVED' && c.revision === stage.inputRevision).length} / ${stage.cases.length} 条可执行`, 'execution'));
    execution.push(row('batch', '本轮送测身份与基线', batch && batch.inputRevision === stage.inputRevision && batch.cases.length === stage.cases.length && batch.cases.every(c => stage.cases.some(v => v.id === c.id && v.version === c.version)) && batch.build && batch.environment && batch.baseline, batch ? `${batch.code} · ${batch.build} · ${batch.environment}` : '尚未登记本周期送测批次', 'execution'));
  }
  let resultOK = false; let resultDetail = '';
  if (stage.key === 'third') { resultOK = stage.external.items.length > 0 && stage.external.items.every(i => i.status === 'CLOSED'); resultDetail = `${stage.external.items.filter(i => i.status === 'CLOSED').length} / ${stage.external.items.length} 项协同事项已验证`; }
  else { const count = batch ? batch.cases.filter(c => batch.results[c.id]?.result === 'PASS').length : 0; resultOK = !!batch && !!batch.cases.length && count === batch.cases.length && batch.inputRevision === stage.inputRevision; resultDetail = `${count} / ${batch?.cases.length || 0} 条当前批次有效通过`; }
  const tasks = project.tasks.filter(t => t.stageId === stage.id);
  const completion = [row('results', stage.key === 'third' ? '协同配合事项闭环' : '必需测试全量通过', resultOK, resultDetail, stage.key === 'third' ? 'collaboration' : 'execution'),
    row('defects', '适用问题与缺陷关闭', !openDefects(stage).length && !openIssues(stage).length, `${openDefects(stage).length} 个未关闭 Bug · ${openIssues(stage).length} 个未闭环问题`, 'defects'),
    row('tasks', '阶段交付任务验证完成', tasks.every(t => t.status === 'DONE'), `${tasks.filter(t => t.status === 'DONE').length} / ${tasks.length} 项完成`, 'tasks')];
  if (stage.docs.length) completion.push(row('finalDocs', '记录与报告评审有效', stage.docs.filter(d => ['RECORD', 'REPORT'].includes(d.type)).every(d => docCurrent(d, stage)), '绑定本阶段当前周期、输入版本及有效批次', 'documents'));
  if (stage.key === 'third') completion.push(row('external', '外部报告与内部结论确认', stage.external.report && stage.external.conclusion && stage.external.verified, '接收最终报告后独立核验结论', 'collaboration'));
  const global = [row('project', '项目允许办理', !project.paused && !project.archived && stage.applicable, project.archived ? '项目已归档，只读' : project.paused ? '项目已暂停' : !stage.applicable ? '阶段已裁剪' : '项目范围有效', 'overview'), row('projectFacts', '项目依据与五类责任齐全', /^user-[1-9][0-9]*$/.test(project.leadId) && ['basis', 'knownAt', 'knownEvidence', 'start', 'end', 'chief', 'lead', 'product', 'technical', 'tester'].every(k => !!project[k]), '正式准入前补齐项目档案与介入事实', 'overview')];
  return { preparation, execution, completion, global, canStart: [...global, ...preparation, ...execution].every(x => x.ok), canComplete: [...global, ...preparation, ...execution, ...completion].every(x => x.ok) };
}
function stageProgress(project, stage) {
  if (!stage.applicable) return null;
  if (stage.status === 'PLANNED' && !stage.scope && !stage.source && !stage.checks.length && !stage.docs.some(d => d.version) && !stage.cases.length && !stage.external.organization) return 0;
  const g = gates(project, stage), batch = activeBatch(stage);
  const ratio = rows => rows.length ? rows.filter(x => x.ok).length / rows.length : 0;
  const done = stage.key === 'third' ? (stage.external.items.length ? stage.external.items.filter(x => x.status === 'CLOSED').length / stage.external.items.length : 0) : (batch?.cases.length ? batch.cases.filter(c => batch.results[c.id]?.result === 'PASS').length / batch.cases.length : 0);
  return stage.status === 'COMPLETED' ? 100 : Math.round(20 * ratio(g.preparation) + 20 * ratio(g.execution) + 40 * done + 20 * ratio(g.completion));
}
function projectProgress(project) { const s = project.stages.filter(x => x.applicable); return s.length ? Math.round(s.reduce((a, x) => a + stageProgress(project, x), 0) / s.length) : null; }
function currentStage(project) { return project.stages.find(x => x.applicable && x.status !== 'COMPLETED') || project.stages.filter(x => x.applicable).at(-1); }
function projectStats(project) {
  const stages = project.stages;
  return { issues: stages.reduce((n, s) => n + openIssues(s).length, 0), defects: stages.reduce((n, s) => n + openDefects(s).length, 0),
    docs: stages.reduce((n, s) => n + s.docs.filter(d => !docCurrent(d, s)).length, 0), complete: stages.filter(s => s.applicable && s.status === 'COMPLETED').length,
    stages: stages.filter(s => s.applicable).length, progress: projectProgress(project), pendingImpacts: stages.reduce((n, s) => n + s.impacts.filter(i => i.status !== 'CLOSED').length, 0) };
}
function rejectGate(rows) { const bad = rows.filter(x => !x.ok); need(!bad.length, bad.map(x => x.label + '：' + x.detail).join('\n'), 'GATE_BLOCKED'); }
function assertData(data) {
  need(data && data.schema === 3 && Number.isInteger(data.revision) && data.revision >= 0 && Array.isArray(data.projects) && Array.isArray(data.worklogs) && Array.isArray(data.audit) && data.processedCommands && typeof data.processedCommands === 'object', '备份数据结构或版本不支持');
  need(!Object.hasOwn(data,'integration'), '旧能力数据必须先完成历史封存迁移');
  const projectIds = new Set(), codes = new Set(), allIds = new Set();
  for (const p of data.projects) {
    required(p.id, '项目 ID'); required(p.code, '项目编号'); required(p.name, '项目名称'); need(!projectIds.has(p.id) && !codes.has(p.code), '项目 ID 或编号重复'); projectIds.add(p.id); codes.add(p.code);
    need(Array.isArray(p.stages) && p.stages.length === 6 && Array.isArray(p.tasks), '六阶段或任务结构不完整');
    const keys = new Set();
    for (const s of p.stages) {
      need(s.projectId === p.id && !allIds.has(s.id) && !!stageDefinition(s.key) && !keys.has(s.key), '阶段归属或标识无效'); allIds.add(s.id); keys.add(s.key);
      for (const list of ['dependencies', 'checks', 'issues', 'docs', 'cases', 'batches', 'defects', 'impacts', 'history']) need(Array.isArray(s[list]), '阶段数据集合缺失：' + list);
      need(s.external && Array.isArray(s.external.items), '第三方协同结构无效');
      for (const field of ['checks', 'issues', 'cases', 'batches', 'defects', 'impacts']) for (const x of s[field]) { required(x.id, '对象 ID'); need(!allIds.has(x.id), '业务对象 ID 重复'); allIds.add(x.id); }
      need(s.docs.length === stageDefinition(s.key).docs.length && new Set(s.docs.map(d => d.type)).size === s.docs.length && s.docs.every(d => stageDefinition(s.key).docs.includes(d.type) && Array.isArray(d.history) && Array.isArray(d.opinions)), '文档义务不完整');
      for (const t of p.tasks) need(!t.stageId || p.stages.some(x => x.id === t.stageId), '任务存在跨项目阶段引用');
      effectiveDependencies(p, s, new Set([s.id]));
    }
    validateDependencies(p);
  }
  for (const p of data.projects) {
    need(Array.isArray(p.documentArtifacts || []), '历史文档结构无效');
    need(!Object.hasOwn(p,'acceptanceObjections'),'旧项目级事项须先迁移');
    need(!Object.hasOwn(p,'changeRequests'), '项目级变更主单须迁入对应阶段影响记录');
    need(Array.isArray(p.legacyImpactBacklog||[]),'历史待归属事项结构无效');
    const pendingIds=new Set();for(const x of p.legacyImpactBacklog||[]){required(x.id,'历史事项 ID');need((!x.projectId||x.projectId===p.id)&&!pendingIds.has(x.id),'历史事项项目归属或标识无效');pendingIds.add(x.id);}
    for (const x of p.documentArtifacts || []) need(x.projectId === p.id && p.stages.some(s => s.id === x.stageId), '历史文档归属无效');
    for (const st of p.stages) { need(['PLANNED','READY','EXECUTING','PAUSED','COMPLETED','CANCELLED'].includes(st.status), '阶段状态无效'); for (const i of st.impacts) need(!i.changeRequestId && !i.objectionId && !i.reconstructionId, '旧项目级事项关联须迁入阶段影响记录'); }
  }
  const worklogIds = new Set();
  for (const log of data.worklogs) {
    required(log.id, '工作记录 ID'); need(!worklogIds.has(log.id) && !allIds.has(log.id), '工作记录 ID 重复'); worklogIds.add(log.id); allIds.add(log.id);
    const p = data.projects.find(x => x.id === log.projectId); need(p && p.classification !== 'CONTROLLED', '工作记录项目无效或受控');
    need(/^\d{4}-\d{2}-\d{2}$/.test(log.date) && Number.isFinite(Date.parse(`${log.date}T12:00:00Z`)) && new Date(`${log.date}T12:00:00Z`).toISOString().slice(0, 10) === log.date, '工作记录日期无效');
    need(/^user-[0-9]+$/.test(log.recorderId) && typeof log.recorderName === 'string' && !!log.recorderName.trim(), '工作记录人无效');
    if (log.stageId) need(p.stages.some(s => s.id === log.stageId), '工作记录阶段不属于当前项目');
    if (log.taskId) {
      const task = p.tasks.find(t => t.id === log.taskId); need(task, '关联任务不属于当前项目');
      need((task.stageId || null) === (log.stageId || null), '工作记录阶段与任务阶段不一致');
    }
    required(log.content, '工作内容'); required(log.result, '成果说明');
    need(log.hours === null || Number.isFinite(log.hours) && log.hours >= 0 && log.hours <= 24, '工时须为 0 至 24 小时，或留空');
    need(typeof log.sourceText === 'string' && ['MANUAL', 'NATURAL_LANGUAGE', 'DEMO'].includes(log.source), '工作记录来源无效');
    need(['ACTIVE', 'VOIDED'].includes(log.status) && Array.isArray(log.history), '工作记录状态或历史无效');
    if (log.status === 'VOIDED') required(log.voidReason, '工作记录作废原因');
  }
  return true;
}
function auditTarget(model, p, s, command) {
  if (command.type === 'PROJECT_STAGE_SCOPE') return { excludedStageIds: p.stages.filter(stage => !stage.applicable).map(stage => stage.id) };
  const id = command.data?.id;
  if (['TASK_ACTION', 'TASK_CREATE'].includes(command.type)) return clone(p.tasks.find(x => x.id === id) || {});
  if (command.type.startsWith('WORKLOG_')) return clone(model.worklogs.find(x => x.id === id) || {});
  if (command.type === 'LEGACY_IMPACT_ASSIGN') { const pending=(p.legacyImpactBacklog||[]).find(x=>x.id===id); if(pending)return clone(pending); }
  if (s) for (const field of ['issues', 'checks', 'cases', 'batches', 'defects', 'impacts']) { const obj = s[field].find(x => x.id === id); if (obj) return clone(obj); }
  if (command.type.startsWith('DOC_') && s) return clone(s.docs.find(d => d.type === command.data.docType) || {});
  return s ? { status: s.status, inputRevision: s.inputRevision, cycle: s.cycle, applicable: s.applicable, configVersion: s.configVersion, dependencies: clone(s.dependencies), scope: s.scope, source: s.source, contract: s.contract, requirement: s.requirement, prototype: s.prototype, owner: s.owner, start: s.start, end: s.end, location: s.location, safeguards: s.safeguards } : p ? Object.fromEntries(Object.entries(p).filter(([key]) => !['stages', 'tasks', 'legacyRecords'].includes(key))) : {};
}
function fingerprint(command) { return JSON.stringify({ type: command.type, projectId: command.projectId, stageId: command.stageId, data: command.data }); }
function dispatch(input, command, actor, now, createdProjectId) {
  need(actor && /^user-[0-9]+$/.test(actor.id) && ['SUPERVISOR', 'TESTER'].includes(actor.role), '登录身份无效');
  required(command.id, '操作 ID');
  const fp = fingerprint(command);
  if (input.processedCommands[command.id]) { need(input.processedCommands[command.id] === fp, '同一操作 ID 不可用于不同内容', 'IDEMPOTENCY'); return clone(input); }
  const m = clone(input), d = command.data || {};
  let p = m.projects.find(x => x.id === command.projectId), s = p?.stages.find(x => x.id === command.stageId);
  if (command.type !== 'PROJECT_CREATE') {
    need(p, '请选择有效项目'); need(p.classification !== 'CONTROLLED', '受控项目仅提供脱敏目录，不能在本地保存业务资料', 'CONTROLLED');
    need(!p.archived, '归档项目只读，请先有据重开', 'READ_ONLY');
    if (command.stageId) need(s, '阶段不属于当前项目', 'CROSS_PROJECT');
  }
  if (command.stageId && ['TASK_CREATE', 'TASK_ACTION', 'PROJECT_ARCHIVE', 'PROJECT_EDIT', 'PROJECT_PAUSE'].includes(command.type) === false) need(s, '操作需要明确的测试阶段');
  if (['IMPACT_RESOLVE', 'IMPACT_VERIFY'].includes(command.type)) need(s?.impacts.find(i => i.id === d.id)?.sourceType !== 'KNOWLEDGE_CHANGE', '知识版本影响须通过知识逐项处置与独立复核办理');
  if (['PROJECT_PAUSE', 'STAGE_START', 'STAGE_PAUSE'].includes(command.type) || d.action === 'reopen') isSupervisor(actor);
  if (command.type === 'DEFECT_ACTION' && ['fail', 'close'].includes(d.action)) {
    isSupervisor(actor);
    independent(actor, [s?.defects.find(x => x.id === d.id)?.fixedBy]);
  }
  const before = auditTarget(m, p, s, command);
  const ensureStage = () => { need(s, '操作需要明确的测试阶段'); need(s.applicable, '该阶段已裁剪'); need(s.status !== 'COMPLETED', '已完成阶段需先有据重开', 'READ_ONLY'); };
  const add = collection => { const item = { ...clone(d), id: d.id || `${command.id}-object`, createdAt: now, createdBy: actor.id }; collection.push(item); return item; };
  let description = '';
  switch (command.type) {
    case 'PROJECT_CREATE': {
      required(d.code, '项目编号'); required(d.name, '项目名称'); need(d.code.length <= 64 && d.name.length <= 200, '项目编号或名称过长');
      need(!m.projects.some(x => x.code === d.code), '项目编号已经存在'); dateOrder(d.start, d.end, '计划结束');
      if (d.knownAt) validDate(d.knownAt, '得知项目时间', now);
      p = createProject({...d, lead:actor.name}, createdProjectId, now); p.leadId = actor.id; assignInitialOwners(p, actor.name, actor.id); m.projects.unshift(p); description = '新建项目与六阶段任务草案'; break;
    }
    case 'PROJECT_EDIT': {
      required(d.name, '项目名称'); dateOrder(d.start, d.end, '计划结束'); if (d.knownAt) validDate(d.knownAt, '得知项目时间', now);
      for (const k of ['name', 'description', 'basis', 'knownAt', 'knownEvidence', 'start', 'end', 'chief', 'product', 'technical', 'tester']) if (Object.hasOwn(d, k)) p[k] = d[k];
      description = '更新项目档案与介入事实'; break;
    }
    case 'PROJECT_PHASE_SETTINGS': {
      configurePhases(p, d);
      description = '更新项目阶段和节点计划'; break;
    }
    case 'PROJECT_PHASE_COMPLETE': {
      isSupervisor(actor);
      configurePhases(p, {});
      need(d.phaseKey === p.currentPhase, '只能确认当前项目阶段的节点');
      const phase = p.phases.find(row => row.key === d.phaseKey);
      need(!phase.completed, '当前阶段节点已确认', 'READ_ONLY');
      phase.completed = true;
      phase.completedAt = now;
      phase.completedBy = actor.id;
      description = '确认' + phase.nodeName; break;
    }
    case 'PROJECT_PAUSE': required(d.reason, '暂停/恢复原因'); p.paused = !p.paused; description = p.paused ? '暂停项目' : '恢复项目'; break;
    case 'PROJECT_STAGE_SCOPE': {
      required(d.reason, '调整 / 裁剪依据');
      const ids = d.excludedStageIds;
      need(Array.isArray(ids) && new Set(ids).size === ids.length && ids.every(id => p.stages.some(stage => stage.id === id)), '裁剪阶段不属于当前项目或重复');
      for (const stage of p.stages) {
        const applicable = !ids.includes(stage.id);
        if (stage.applicable !== applicable) {
          setStageApplicable(stage, applicable);
          stage.configVersion++;
        }
      }
      description = '调整项目测试阶段适用范围'; break;
    }
    case 'STAGE_SETTINGS': {
      need(s, '请选择阶段'); required(d.reason, '配置变更依据');
      if (Object.hasOwn(d, 'owner')) isSupervisor(actor);
      need(!['EXECUTING', 'COMPLETED'].includes(s.status), '进行中或已完成阶段须先暂停/重开后调整配置');
      const start = d.start ?? s.start, end = d.end ?? s.end;
      dateOrder(start?.length === 10 ? start + 'T00:00:00+08:00' : start,
        end?.length === 10 ? end + 'T23:59:59+08:00' : end, '阶段计划结束');
      if (d.dependencies) { need(Array.isArray(d.dependencies) && !d.dependencies.includes(s.id), '前置阶段不能是自身'); s.dependencies = [...new Set(d.dependencies)]; validateDependencies(p); }
      if (d.owner) s.owner = d.owner; if (Object.hasOwn(d, 'start')) s.start = d.start; if (Object.hasOwn(d, 'end')) s.end = d.end;
      if (Object.hasOwn(d, 'applicable')) setStageApplicable(s, d.applicable);
      s.configVersion++; description = '确认阶段配置/适用范围'; break;
    }
    case 'STAGE_INPUT': {
      ensureStage(); required(d.scope, '测试范围'); required(d.source, '输入资料及版本');
      const changed = ['scope', 'source', 'contract', 'requirement', 'prototype', 'location', 'safeguards'].some(k => Object.hasOwn(d, k) && s[k] !== d[k]);
      for (const k of ['scope', 'source', 'contract', 'requirement', 'prototype', 'location', 'safeguards']) if (Object.hasOwn(d, k)) s[k] = d[k];
      if (changed && (s.docs.some(x => x.version) || s.batches.length || s.checks.length)) {
        required(d.reason, '输入变更原因'); s.inputRevision++;
        s.impacts.push({ id: `${command.id}-impact`, sourceType: 'INPUT_CHANGE', title: '输入资料或范围变更', reason: d.reason, revision: s.inputRevision, status: 'PENDING', createdBy: actor.id, createdAt: now });
        if (s.status === 'READY') s.status = 'PLANNED';
      }
      description = '登记/更新阶段输入版本'; break;
    }
    case 'STAGE_START': {
      ensureStage(); need(['PLANNED', 'READY'].includes(s.status), '当前状态不能启动测试'); const g = gates(p, s); rejectGate([...g.global, ...g.preparation, ...g.execution]);
      s.status = 'EXECUTING'; s.actualStart = now; p.lifecycle = 'EXECUTING'; if (activeBatch(s)) activeBatch(s).status = 'RUNNING'; description = '通过准入并启动阶段'; break;
    }
    case 'STAGE_PAUSE': ensureStage(); required(d.reason, '暂停/恢复原因'); need(['EXECUTING', 'PAUSED'].includes(s.status), '只有执行中阶段可暂停/恢复'); if (s.status === 'PAUSED') { const g = gates(p, s); rejectGate([...g.global, ...g.preparation, ...g.execution]); } s.status = s.status === 'EXECUTING' ? 'PAUSED' : 'EXECUTING'; description = '暂停/恢复阶段'; break;
    case 'STAGE_COMPLETE': { ensureStage(); isSupervisor(actor); need(s.status === 'EXECUTING', '阶段必须已启动且处于执行中'); const g = gates(p, s); rejectGate([...g.global, ...g.preparation, ...g.execution, ...g.completion]); s.status = 'COMPLETED'; s.actualEnd = now; if (activeBatch(s)) activeBatch(s).status = 'COMPLETED'; description = '核验准出并完成阶段'; break; }
    case 'STAGE_REOPEN': {
      need(s, '请选择阶段'); isSupervisor(actor); required(d.reason, '重开依据'); need(s.status === 'COMPLETED', '仅已完成阶段可以重开');
      s.history.push({ cycle: s.cycle, status: s.status, start: s.actualStart, end: s.actualEnd, reason: d.reason, reopenedAt: now }); s.cycle++; s.status = 'PLANNED'; s.actualStart = null; s.actualEnd = null;
      p.lifecycle = 'PLANNED'; description = '有据重开阶段并建立新周期'; break;
    }
    case 'CHECK_SAVE': {
      ensureStage(); need(s.key === 'config', '一致性核对只属于配置项测试'); required(d.metric, '合同指标/条款编号'); required(d.contract, '合同编号'); required(d.description, '指标内容');
      need(['PENDING', 'MATCH', 'MISSING', 'PROBLEM'].includes(d.status), '核对状态无效');
      if (d.status === 'MATCH') { required(d.requirement, '对应需求编号及版本'); required(d.prototype, '原型位置及版本'); }
      if (d.status === 'MISSING') required(d.missingReason, '缺失对象与原因');
      need(!s.checks.some(x => x.metric === d.metric && x.id !== d.id), '合同指标编号重复');
      const existing = s.checks.find(x => x.id === d.id);
      if (d.id) need(existing, '核对项不属于当前阶段');
      if (existing) { Object.assign(existing, clone(d), { revision: s.inputRevision }); } else { need(!s.checks.some(x => x.metric === d.metric), '合同指标编号重复'); const item = add(s.checks); item.revision = s.inputRevision; }
      description = '登记合同—需求—原型核对结果'; break;
    }
    case 'ISSUE_CREATE': {
      ensureStage(); required(d.contract, '合同编号'); required(d.metric, '合同指标编号'); required(d.title, '问题说明'); required(d.raisedBy, '提出人'); validDate(d.raisedAt, '提出时间', now); required(d.owner, '整改负责人');
      need(['MISSING', 'PROBLEM'].includes(d.kind), '问题类型必须为缺失或存在问题');
      if (d.kind === 'MISSING') required(d.missingReason, '缺失对象与原因'); else { required(d.requirement, '对应需求编号及版本'); required(d.prototype, '原型位置及版本'); }
      if (d.checkId) need(s.checks.some(x => x.id === d.checkId), '核对项不属于当前阶段');
      const item = add(s.issues); item.status = 'OPEN'; item.contributors = [actor.id]; item.history = []; item.registeredAt = now; description = '提出一致性问题'; break;
    }
    case 'ISSUE_ACTION': {
      ensureStage(); const x = s.issues.find(x => x.id === d.id); need(x, '问题不存在');
      if (d.action === 'resolve') { need(['OPEN', 'IN_PROGRESS'].includes(x.status), '当前问题不能提交整改'); required(d.resolvedBy, '解决人'); validDate(d.resolvedAt, '解决时间', now); dateOrder(x.raisedAt, d.resolvedAt, '解决时间'); required(d.evidence, '整改证据'); x.resolvedBy = d.resolvedBy; x.resolvedAt = d.resolvedAt; x.evidence = d.evidence; x.status = 'PENDING_REVIEW'; x.contributors = [...new Set([...x.contributors, actor.id])]; }
      else if (d.action === 'verify' || d.action === 'reject') { isSupervisor(actor); independent(actor, x.contributors); need(x.status === 'PENDING_REVIEW', '问题尚未提交复核'); required(d.conclusion, '复核结论'); x.status = d.action === 'verify' ? 'CLOSED' : 'IN_PROGRESS'; x.reviewer = actor.name; x.conclusion = d.conclusion; x.closedAt = d.action === 'verify' ? now : null; }
      else if (d.action === 'reopen') { need(x.status === 'CLOSED', '仅已关闭问题可以重开'); required(d.reason, '重开原因'); x.status = 'OPEN'; }
      else need(false, '不支持的问题动作');
      x.history.push({ action: d.action, actor: actor.name, at: now, detail: d.evidence || d.conclusion || d.reason }); description = '问题整改/独立复核/' + d.action; break;
    }
    case 'DOC_LINK_SOURCE': {
      ensureStage();
      const doc = s.docs.find(row => row.type === d.docType);
      need(doc, '该文档类型不适用于当前阶段');
      const final = ['RECORD', 'REPORT'].includes(doc.type);
      const batchId = final ? activeBatch(s)?.id : null;
      if (final) need(batchId, '测试记录/报告需先关联本周期送测批次');
      if (doc.sourceRef === d.sourceRef && doc.sourceRevisionId === d.sourceRevisionId && doc.sourceRevision === s.inputRevision && doc.cycle === s.cycle && doc.batchId === batchId) {
        need(false, '当前阶段已关联该修订，请刷新查看。', 'IDEMPOTENCY');
      }
      const used = [doc, ...doc.history].some(v => v.sourceRef === d.sourceRef && v.sourceRevisionId >= d.sourceRevisionId);
      need(!used, '该文档修订已使用或已过期，请在文档助手中办理新修订。', 'STALE');
      if (doc.version) { const previous=clone(doc); delete previous.history; doc.history.push(previous); }
      Object.assign(doc, {documentId:d.documentId, version:d.sourceRevisionId, sourceRef:d.sourceRef, sourceRevisionId:d.sourceRevisionId, sourceLabel:d.sourceLabel,
        sourceAuthor:d.sourceAuthor, sourceRevision:s.inputRevision, cycle:s.cycle, batchId, status:'DRAFT', template:d.template, templateId:d.templateId, templateVersion:d.templateVersion,
        contributors:d.contributors, opinions:[], reviewer:null, reviewedAt:null, reviewId:null, conclusion:'', generatedAt:null, linkedAt:now, demo:false});
      description='引用文档助手已核验的修订，等待独立评审'; break;
    }
    case 'DOC_SUBMIT': { ensureStage(); const doc = s.docs.find(x => x.type === d.docType); need(doc?.version && ['DRAFT', 'CHANGES_REQUESTED'].includes(doc.status), '文档尚未就绪或已送审'); need(doc.sourceRevision === s.inputRevision && doc.cycle === s.cycle, '文档依据过期，需在助手办理新版本'); doc.status = 'IN_REVIEW'; description = '发起文档版本评审'; break; }
    case 'DOC_REVIEW': { ensureStage(); isSupervisor(actor); const doc = s.docs.find(x => x.type === d.docType); need(doc?.status === 'IN_REVIEW', '文档尚未送审'); independent(actor, doc.contributors); required(d.conclusion, '评审结论'); need(doc.sourceRevision === s.inputRevision && doc.cycle === s.cycle, '文档依据过期'); if (d.action === 'approve') { need(doc.opinions.every(x => x.status === 'CLOSED'), '评审意见尚未全部闭环'); doc.status = 'APPROVED'; doc.reviewer = actor.name; doc.reviewedAt = now; doc.reviewId = `${command.id}-review`; } else { doc.status = 'CHANGES_REQUESTED'; } doc.conclusion = d.conclusion; description = '文档版本独立评审'; break; }
    case 'DOC_OPINION': { ensureStage(); isSupervisor(actor); const doc = s.docs.find(x => x.type === d.docType); need(doc?.version && ['IN_REVIEW', 'CHANGES_REQUESTED'].includes(doc.status), '请先发起当前文档评审'); independent(actor, doc.contributors); required(d.text, '评审意见'); doc.opinions.push({ id: `${command.id}-opinion`, text: d.text, owner: d.owner || '待分配', status: 'OPEN', createdBy: actor.id, createdAt: now }); description = '提出文档评审意见'; break; }
    case 'DOC_OPINION_ACTION': { ensureStage(); const doc = s.docs.find(x => x.type === d.docType), x = doc?.opinions.find(x => x.id === d.id); need(x, '评审意见不存在'); if (d.action === 'resolve') { need(x.status === 'OPEN', '意见已提交整改'); required(d.evidence, '整改答复和证据'); x.evidence = d.evidence; x.resolvedBy = actor.id; x.status = 'PENDING_REVIEW'; } else { isSupervisor(actor); need(x.status === 'PENDING_REVIEW', '意见尚未提交整改'); independent(actor, [x.resolvedBy]); required(d.conclusion, '复核结论'); x.status = d.action === 'verify' ? 'CLOSED' : 'OPEN'; x.conclusion = d.conclusion; x.reviewer = actor.name; } description = '评审意见整改/复核'; break; }
    case 'CASE_CREATE': { ensureStage(); required(d.code, '用例编号'); required(d.title, '用例名称'); required(d.precondition, '前置条件'); required(d.steps, '操作步骤'); required(d.expected, '预期结果'); required(d.source, '来源测试点'); need(!s.cases.some(x => x.code === d.code), '当前阶段用例编号重复'); const x = add(s.cases); x.status = 'DRAFT'; x.version = 1; x.revision = s.inputRevision; x.contributors = [actor.id]; description = '编写人工测试用例'; break; }
    case 'CASE_EDIT': { ensureStage(); const x = s.cases.find(c => c.id === d.id); need(x, '用例不存在'); for (const key of ['title', 'precondition', 'steps', 'expected', 'source']) required(d[key], key === 'expected' ? '预期结果' : '用例必填内容'); required(d.reason, '用例换版原因'); const old = clone(x); delete old.history; x.history ||= []; x.history.push(old); for (const key of ['title', 'precondition', 'steps', 'expected', 'source']) x[key] = d[key]; x.version++; x.revision = s.inputRevision; x.status = 'DRAFT'; x.contributors = [...new Set([...x.contributors, actor.id])]; description = '编制用例新版本并保留旧批次快照'; break; }
    case 'CASE_APPROVE': { ensureStage(); isSupervisor(actor); const x = s.cases.find(x => x.id === d.id); need(x, '用例不存在'); independent(actor, x.contributors); need(x.revision === s.inputRevision, '用例输入依据过期，请登记新版用例'); required(d.evidence, '用例评审依据'); x.status = 'APPROVED'; x.reviewedAt = now; x.reviewer = actor.name; x.evidence = d.evidence; description = '独立审核用例版本'; break; }
    case 'BATCH_CREATE': {
      ensureStage(); need(!p.paused, '项目已暂停'); need(s.key !== 'third', '第三方阶段采用协同流程'); required(d.build, '构建编号'); required(d.baseline, '基线编号'); required(d.environment, '测试环境及版本'); required(d.deliveryEvidence, '交付事实依据');
      need(s.cases.length > 0 && s.cases.every(x => x.status === 'APPROVED' && x.revision === s.inputRevision), '须先有当前有效的已审核用例');
      need(!s.batches.some(x => x.cycle === s.cycle && x.build === d.build), '同周期该构建已登记，请使用原批次或新的修复构建');
      const x = add(s.batches); x.code = `BATCH-${String(s.batches.length).padStart(3, '0')}`; x.cycle = s.cycle; x.inputRevision = s.inputRevision; x.cases = clone(s.cases); x.docs = s.docs.filter(t => docCurrent(t, s)).map(t => ({ type: t.type, documentId: t.documentId, version: t.version })); x.results = {}; x.status = 'PLANNED'; description = '登记新交付并冻结独立测试批次'; break;
    }
    case 'RESULT_SAVE': {
      ensureStage(); need(!p.paused && s.status === 'EXECUTING', '请先通过准入并启动阶段'); const g = gates(p, s); rejectGate([...g.preparation, ...g.execution]);
      const b = activeBatch(s); need(b && b.id === d.batchId, '只能对当前有效批次登记结果'); const c = b.cases.find(x => x.id === d.caseId); need(c, '用例不在当前批次'); required(d.actual, '实际观察结果'); required(d.evidence, '执行证据'); need(['PASS', 'FAIL', 'BLOCKED'].includes(d.result), '执行结果无效');
      if (b.results[c.id]) { b.resultHistory ||= []; b.resultHistory.push({ caseId: c.id, ...clone(b.results[c.id]) }); }
      b.results[c.id] = { result: d.result, actual: d.actual, evidence: d.evidence, attachmentId: d.attachmentId || null, actor: actor.name, actorId: actor.id, at: now, caseVersion: c.version }; b.status = 'RUNNING'; description = '登记当前批次人工确认结果'; break;
    }
    case 'DEFECT_CREATE': { ensureStage(); required(d.title, '缺陷标题'); required(d.owner, '处理责任人'); required(d.steps, '复现步骤'); required(d.evidence, '缺陷证据'); if (d.caseId) need(s.cases.some(x => x.id === d.caseId), '缺陷用例不属于当前阶段'); const b = activeBatch(s); const x = add(s.defects); x.status = 'OPEN'; x.discoveryStageId = s.id; x.batchId = b?.id || null; x.discoveredBuild = b?.build || ''; x.history = []; description = '登记阶段缺陷'; break; }
    case 'DEFECT_ACTION': {
      ensureStage(); const x = s.defects.find(x => x.id === d.id); need(x, '缺陷不存在');
      if (d.action === 'fix') { need(['OPEN', 'IN_PROGRESS'].includes(x.status), '当前状态不能登记修复'); required(d.fixBuild, '修复构建'); required(d.evidence, '修复交付依据'); need(d.fixBuild !== x.discoveredBuild, '修复交付须使用新的构建'); x.fixBuild = d.fixBuild; x.fixEvidence = d.evidence; x.fixedBy = actor.id; x.status = 'REGRESSION_PENDING'; }
      else if (d.action === 'close') { need(x.status === 'REGRESSION_PENDING', '缺陷尚未提交修复'); independent(actor, [x.fixedBy]); if (s.key === 'third') { required(d.evidence, '外部回归及内部复核证据'); need(s.external.verified && s.external.report, '需先核验第三方最终报告'); x.regression = { externalReport: s.external.report, fixBuild: x.fixBuild, evidence: d.evidence }; } else { const b = activeBatch(s); need(b && b.build === x.fixBuild && b.id !== x.batchId, '请登记并执行修复构建的新回归批次'); need(x.caseId && b.results[x.caseId]?.result === 'PASS', '需关联当前修复批次中有效的通过结果'); x.regression = { batchId: b.id, caseId: x.caseId, result: clone(b.results[x.caseId]) }; } x.status = 'CLOSED'; x.closedAt = now; x.verifiedBy = actor.name; }
      else if (d.action === 'fail') { need(x.status === 'REGRESSION_PENDING', '缺陷尚未待回归'); required(d.reason, '回归失败说明'); const b = activeBatch(s); need(b?.build === x.fixBuild && b.results[x.caseId]?.result === 'FAIL', '需先登记修复批次的失败结果'); x.status = 'IN_PROGRESS'; }
      else if (d.action === 'reopen') { need(x.status === 'CLOSED', '仅关闭缺陷可重开'); required(d.reason, '重开原因'); x.status = 'OPEN'; }
      else need(false, '缺陷动作不支持');
      x.history.push({ action: d.action, at: now, actor: actor.name, detail: d.evidence || d.reason || '当前批次通过证据' }); description = '缺陷修复/回归/' + d.action; break;
    }
    case 'TASK_CREATE': { isSupervisor(actor); required(d.title, '任务标题'); required(d.owner, '任务负责人'); need(/^user-[1-9][0-9]*$/.test(d.ownerId), '任务须分配给获准的账号', 'FORBIDDEN'); if (d.stageId) need(p.stages.some(s => s.id === d.stageId && s.applicable && s.status !== 'COMPLETED'), '请选择当前项目未完成的适用阶段'); const x = add(p.tasks); x.status = 'TODO'; x.contributors = []; x.evidence = ''; command = {...command, data:{...d, id:x.id}}; description = '新增交付任务草案'; break; }
    case 'TASK_ACTION': {
      const x = p.tasks.find(x => x.id === d.id);
      need(x, '任务不属于当前项目');
      if (x.stageId) {
        const stage = p.stages.find(t => t.id === x.stageId);
        need(stage?.applicable && stage.status !== 'COMPLETED', '所属阶段已完成或已裁剪', 'READ_ONLY');
      }
      const contributors = x.contributors || [];
      if (['start', 'submit'].includes(d.action)) need(x.ownerId === actor.id, '仅任务负责人可以办理', 'FORBIDDEN');
      switch (d.action) {
        case 'start':
          need(x.status === 'TODO', '任务已经接收');
          x.status = 'IN_PROGRESS'; x.startedAt = now; description = '接收交付任务'; break;
        case 'submit':
          need(['TODO', 'IN_PROGRESS'].includes(x.status), '任务当前不可提交');
          required(d.evidence, '交付成果及证据');
          x.evidence = d.evidence; x.status = 'IN_REVIEW'; x.submittedBy = actor.id;
          x.contributors = [...new Set([...contributors, actor.id])];
          description = '提交交付任务审核'; break;
        case 'withdraw': {
          need(x.status === 'IN_REVIEW', '仅待审任务可撤回');
          const submitter = x.submittedBy || (contributors.length === 1 ? contributors[0] : null);
          need(submitter === actor.id, '仅提交人可撤回本人待审任务', 'FORBIDDEN');
          x.status = 'IN_PROGRESS'; x.submittedBy = submitter;
          description = '撤回本人待审交付任务'; break;
        }
        case 'verify': case 'reject':
          isSupervisor(actor); independent(actor, [x.ownerId, x.submittedBy, ...contributors]);
          need(x.status === 'IN_REVIEW', '任务尚未提交验证'); required(d.conclusion, '验证结论');
          x.status = d.action === 'verify' ? 'DONE' : 'IN_PROGRESS'; x.verifiedBy = actor.name;
          x.completedAt = d.action === 'verify' ? now : null;
          description = d.action === 'verify' ? '验证通过交付任务' : '退回交付任务'; break;
        default: need(false, '不支持的任务动作');
      }
      break;
    }
    case 'EXTERNAL_SAVE': { ensureStage(); need(s.key === 'third', '请选择第三方阶段'); for (const k of ['organization', 'contact', 'scope', 'planned', 'handover', 'report', 'conclusion']) if (Object.hasOwn(d, k)) s.external[k] = d[k]; s.external.verified = false; s.external.contributors = [...new Set([...(s.external.contributors || []), actor.id])]; description = '登记第三方机构/交接/外部报告'; break; }
    case 'EXTERNAL_VERIFY': { ensureStage(); isSupervisor(actor); need(s.key === 'third', '请选择第三方阶段'); independent(actor, s.external.contributors); required(s.external.report, '第三方最终报告索引'); required(s.external.conclusion, '内部确认结论'); s.external.verified = true; s.external.verifiedBy = actor.name; s.external.verifiedAt = now; description = '复核第三方报告及结论'; break; }
    case 'COLLAB_CREATE': { isSupervisor(actor); ensureStage(); need(s.key === 'third', '协同事项仅适用于第三方阶段'); required(d.title, '协同事项'); required(d.owner, '责任人'); const x = add(s.external.items); x.status = 'OPEN'; x.contributors = [actor.id]; description = '登记第三方配合/整改事项'; break; }
    case 'COLLAB_ACTION': { ensureStage(); const x = s.external.items.find(x => x.id === d.id); need(x, '协同事项不存在'); if (d.action === 'resolve') { need(x.status === 'OPEN', '事项当前不可提交'); required(d.evidence, '处理证据'); x.evidence = d.evidence; x.contributors = [...new Set([...x.contributors, actor.id])]; x.status = 'PENDING_REVIEW'; } else { isSupervisor(actor); independent(actor, x.contributors); need(x.status === 'PENDING_REVIEW', '事项尚未提交核验'); required(d.conclusion, '核验结论'); x.status = d.action === 'verify' ? 'CLOSED' : 'OPEN'; x.conclusion = d.conclusion; } description = '第三方事项整改/验证'; break; }
    case 'IMPACT_CREATE': {
      ensureStage(); required(d.sourceType, '事项来源'); need(['CUSTOMER_SUGGESTION', 'OTHER'].includes(d.sourceType), '新增影响事项来源无效');
      required(d.title, '影响事项'); required(d.reason, '影响说明');
      if (d.sourceType === 'CUSTOMER_SUGGESTION') { required(d.requester, '甲方提出人/对接人'); required(d.sourceReference, '沟通渠道及原始记录索引'); }
      const item = add(s.impacts); item.sourceType = d.sourceType; item.revision = s.inputRevision; item.status = 'PENDING'; item.createdBy = actor.id; item.createdAt = now; item.history = [{ at: now, actor: actor.name, action: '登记阶段影响事项' }];
      command={...command,data:{...d,id:item.id}}; description = d.sourceType === 'CUSTOMER_SUGGESTION' ? '登记甲方整改建议并纳入阶段影响评估' : '登记阶段影响事项'; break;
    }
    case 'LEGACY_IMPACT_ASSIGN': {
      ensureStage(); required(d.evidence,'历史阶段归属依据');
      const index=(p.legacyImpactBacklog||[]).findIndex(x=>x.id===d.id);need(index>=0,'未找到待归属历史事项');
      const record=p.legacyImpactBacklog[index];const item={id:`legacy-impact-${record.id}`,sourceType:'CUSTOMER_SUGGESTION',title:record.title||'历史影响事项',reason:record.originalText||record.reason||'原始意见见历史快照',revision:s.inputRevision,status:'PENDING',createdBy:record.createdBy||'legacy-import',createdAt:record.createdAt||now,sourceRecord:clone(record),assignmentEvidence:d.evidence,assignedBy:actor.id};
      s.impacts.push(item);p.legacyImpactBacklog.splice(index,1);command={...command,data:{...d,id:item.id}};description='有据确认历史事项阶段归属，纳入阶段影响评估';break;
    }
    case 'IMPACT_RESOLVE': { ensureStage(); const x = s.impacts.find(x => x.id === d.id); need(x && x.status === 'PENDING', '影响项不可提交'); need(['REWORK','REUSE'].includes(d.decision), '请选择有效的影响处置方式'); required(d.evidence, '影响处置证据'); x.decision = d.decision; x.evidence = d.evidence; x.resolvedBy = actor.id; x.resolvedAt = now; x.status = 'IN_REVIEW'; x.history ||= []; x.history.push({ action: 'resolve', actor: actor.name, at: now, detail: d.evidence }); if (d.decision === 'REUSE') { s.cases.forEach(c => { c.revision = s.inputRevision; c.status = 'DRAFT'; c.contributors = [...new Set([...c.contributors, actor.id])]; }); s.checks.forEach(c => c.revision = s.inputRevision); } description = '提交影响处置（沿用仍须独立审核）'; break; }
    case 'IMPACT_VERIFY': { ensureStage(); isSupervisor(actor); const x = s.impacts.find(x => x.id === d.id); need(x?.status === 'IN_REVIEW', '影响项尚未提交'); independent(actor, [x.createdBy, x.resolvedBy]); need(d.action == null || ['verify', 'reject'].includes(d.action), '影响复核决定无效'); required(d.conclusion, '影响复核结论'); const decision = d.action === 'reject' ? 'reject' : 'verify'; x.status = decision === 'reject' ? 'PENDING' : 'CLOSED'; x.conclusion = d.conclusion; x.reviewer = actor.name; x.reviewedAt = now; x.history ||= []; x.history.push({ action: decision, actor: actor.name, at: now, detail: d.conclusion }); description = '独立复核变更影响'; break; }
    case 'PROJECT_ARCHIVE': {
      isSupervisor(actor); required(d.evidence, '归档依据'); need(!p.paused, '项目暂停中不能归档');
      need(p.stages.some(x => x.applicable) && p.stages.filter(x => x.applicable).every(x => x.status === 'COMPLETED'), '所有适用阶段必须完成');
      need(p.stages.every(x => !openIssues(x).length && !openDefects(x).length && x.impacts.every(i => i.status === 'CLOSED')), '历史问题、缺陷或影响事项尚未收尾');
      need(!(p.legacyImpactBacklog||[]).length,'历史影响事项尚未确认阶段归属，禁止归档');
      need(p.tasks.filter(t => !t.stageId || p.stages.find(s => s.id === t.stageId)?.applicable).every(x => x.status === 'DONE'), '归档任务尚未独立验证');
      p.archived = { id: `archive-${command.id}`, at: now, actor: actor.name, evidence: d.evidence, stageCycles: p.stages.map(s => ({ id: s.id, cycle: s.cycle, status: s.status })) }; p.lifecycle = 'COMPLETED'; description = '完成项目归档并锁定业务快照'; break;
    }
    default: need(false, '未定义的业务命令：' + command.type, 'UNKNOWN_COMMAND');
  }
  m.revision++;
  m.processedCommands[command.id] = fp;
  const task = ['TASK_CREATE', 'TASK_ACTION'].includes(command.type) && p.tasks.find(t => t.id === command.data.id);
  m.audit.unshift({ id: `audit-${command.id}`, commandId: command.id, at: now, actor: actor.name, role: actor.role, projectId: p?.id || command.projectId, stageId: task ? task.stageId || null : command.data?.stageId || (command.type.startsWith('WORKLOG_') ? m.worklogs.find(x => x.id === command.data.id)?.stageId : s?.id) || null, objectId: command.data?.id || d.id || d.documentId || s?.id || p?.id, action: description, type: command.type, before, after: auditTarget(m, p, s, command), details: clone(d) });
  return m;
}

function assignInitialOwners(p, name, ownerId) {
  p.tasks.forEach(t => { t.owner = name; if (ownerId) t.ownerId = ownerId; });
  p.stages.forEach(s => { s.owner = name; });
  return p;
}
module.exports = { assertData, dispatch, createProject, assignInitialOwners, RuleError };
