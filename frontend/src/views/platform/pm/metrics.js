const STAGES = [
  { key: 'config', name: '配置项测试', short: '配置项', icon: 'scan-line', description: '合同指标、需求与原型一致性核对', docs: ['PLAN', 'SPEC', 'RECORD', 'REPORT'] },
  { key: 'system', name: '系统测试', short: '系统', icon: 'layers-3', description: '系统级验证与缺陷回归', docs: ['PLAN', 'SPEC', 'RECORD', 'REPORT'] },
  { key: 'third', name: '第三方测试', short: '第三方', icon: 'handshake', description: '送测交接、协同整改与外部结论', docs: [] },
  { key: 'outbound', name: '出所测试', short: '出所', icon: 'package-check', description: '出所大纲、现场执行与结论', docs: ['OUTLINE', 'RECORD', 'REPORT'] },
  { key: 'acceptance', name: '验收测试', short: '验收', icon: 'badge-check', description: '验收验证、确认与交付', docs: ['OUTLINE', 'RECORD', 'REPORT'] },
  { key: 'range', name: '靶场测试', short: '靶场', icon: 'radar', description: '现场保障、靶场执行与证据', docs: ['OUTLINE', 'RECORD', 'REPORT'] }
];
const DOCS = { PLAN: '测试计划', SPEC: '测试说明', OUTLINE: '测试大纲', RECORD: '测试记录', REPORT: '测试报告' };
function activeBatch(stage) { return stage.batches.filter(x => x.cycle === stage.cycle).at(-1); }
function openIssues(stage) { return stage.issues.filter(x => x.status !== 'CLOSED'); }
function openDefects(stage) { return stage.defects.filter(x => x.status !== 'CLOSED'); }
function docCurrent(doc, stage) { return doc.status === 'APPROVED' && doc.version >= (doc.requiredVersion || 1) && doc.sourceRevision === stage.inputRevision && doc.cycle === stage.cycle && doc.opinions.every(x => x.status === 'CLOSED') && (!['RECORD', 'REPORT'].includes(doc.type) || doc.batchId === activeBatch(stage)?.id); }
function effectiveDependencies(project, stage, seen = new Set()) {
  const result = [];
  for (const id of stage.dependencies) {
    if (seen.has(id)) throw new Error('阶段依赖不能成环');
    const p = project.stages.find(x => x.id === id); if (!p) throw new Error('前置阶段不存在');
    if (p.applicable) result.push(p); else { const next = new Set(seen); next.add(id); result.push(...effectiveDependencies(project, p, next)); }
  }
  return [...new Map(result.map(x => [x.id, x])).values()];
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

export { STAGES, DOCS, activeBatch, openIssues, openDefects, docCurrent, effectiveDependencies, gates, stageProgress, projectProgress, currentStage, projectStats }
