export const decisions = { adopted: '采纳', partial: '部分采纳', clarify: '待澄清', rejected: '未采纳' }
export const sources = { meeting: '会议', article: '项目知识文章', pm_document: '项目管理文档' }
export const materialStatuses = { unstarted: '尚未发起', pending: '待独立评审', clarify: '待澄清', decided: '已决定' }
export const sourceVersion = version => /^[a-f0-9]{64}$/i.test(version || '') ? version.slice(0, 12) : version
export const candidateNames = eligibility => (eligibility?.candidates || []).map(candidate => candidate.name).join('、')
export const eligibilityMessage = eligibility => eligibility?.reason || '无法核验独立评审资格，请刷新重试。'
export const dateLabel = value => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : ''
export const targetKinds = { case: '测试用例', risk: '风险项', recipe: '数据配方', checklist: '检查清单' }
export const categories = {
  defect: '典型缺陷与回归样例', recipe: '测试数据配方', contract: '接口变更经验',
  environment: '环境排障经验', risk: '项目风险项', checklist: '检查清单',
}
export const categoryFields = {
  defect: { trigger: '触发条件', reproduction: '最小复现数据', fix_version: '修复版本', assertion: '回归断言' },
  recipe: { precondition: '前置状态', environment: '适用环境', inputs: '输入', outputs: '输出', cleanup: '清理方法' },
  contract: { compatibility: '兼容性', permissions: '权限边界', idempotency: '幂等规则', errors: '异常处理' },
  environment: { symptom: '现象', diagnosis: '判断方法', steps: '处理步骤' },
  risk: { trigger: '风险触发条件', mitigation: '缓解或验证措施' },
  checklist: { checks: '检查项与通过标准' },
}

export const requestMessage = (error, message) => error.response?.data?.message || error.message || message
export function knowledgeAssetPath(project, asset) {
  const query = new URLSearchParams({ project: String(project), expert: 'assets', asset: String(asset.id), version: String(asset.version) })
  return `/knowledge?${query}`
}
