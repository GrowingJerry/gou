const nonempty = value => typeof value === 'string' && !!value.trim()
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value)
const httpUrl = value => {
  try { return ['http:', 'https:'].includes(new URL(value).protocol) } catch { return false }
}
export function parseKnowledgeTags(input) {
  const text = input.trim()
  if (!text) return []
  try {
    return JSON.parse(text)
  } catch {
    if (['[', '{', '"'].includes(text[0])) return null
    return text.split(/[,，、\r\n]/).map(tag => tag.trim()).filter(Boolean)
  }
}
export function knowledgeTagsText(tags = []) {
  const json = JSON.stringify(tags)
  if (Array.isArray(tags) && tags.every(nonempty)) {
    const text = tags.join('，')
    // 只有能无损还原时才显示为普通文本，例如旧标签本身可能含逗号。
    if (JSON.stringify(parseKnowledgeTags(text)) === json) return text
  }
  return json
}
export function validateRecord(kind, data) {
  const errors = {}
  const title = ['knowledge', 'todos'].includes(kind) ? 'title' : 'name'
  if (!nonempty(data[title])) errors[title] = '请填写名称或标题'
  else if (data[title].trim().length > (['datasets', 'collections', 'environments', 'requests', 'scenarios'].includes(kind) ? 150 : 200)) errors[title] = '名称或标题超出长度限制'
  for (const key of ['variables', 'query', 'headers', 'body']) {
    if (key in data && !object(data[key])) errors[key] = '请输入 JSON 对象，不能使用数组或空值'
  }
  if (kind === 'cases') {
    if (!Array.isArray(data.steps) || !data.steps.length || data.steps.some(step =>
      typeof step === 'string' ? !nonempty(step) || !nonempty(data.expected) : !object(step) || !nonempty(step.action) || !nonempty(step.expected))) {
      errors.steps = '每一步都需要动作和可观察的预期；文本步骤须填写统一预期结果'
    }
  }
  if (kind === 'plans') {
    if (!Array.isArray(data.case_ids) || data.case_ids.some(id => !Number.isSafeInteger(id) || id < 1) || new Set(data.case_ids).size !== data.case_ids.length) errors.case_ids = '请选择有效且不重复的项目用例'
    if (data.start_at && data.due_at && new Date(data.start_at) > new Date(data.due_at)) errors.due_at = '截止日期不能早于开始日期'
  }
  if (kind === 'datasets') {
    if (!Array.isArray(data.schema) || !data.schema.length || data.schema.some(key => !nonempty(key) || key !== key.trim()) || new Set(data.schema).size !== data.schema.length) errors.schema = '列名不能为空、不能重复或带首尾空格'
    if (!Array.isArray(data.rows) || data.rows.length > 1000 || data.rows.some(row => !object(row) || !Array.isArray(data.schema) || Object.keys(row).length !== data.schema.length || data.schema.some(key => !Object.hasOwn(row, key)))) errors.rows = '最多保存 1000 行，每行字段须与列名完全一致'
  }
  if (kind === 'requests') {
    if (!Number.isSafeInteger(data.collection_id) || data.collection_id < 1) errors.collection_id = '请选择当前项目的请求集合'
    if (!nonempty(data.path)) errors.path = '请填写请求路径'
  }
  const limits = { users: [1, 4], duration_seconds: [1, 10], ramp_up_seconds: [0, 5], expected_status: [100, 599] }
  for (const [key, [min, max]] of Object.entries(limits)) {
    if (key in data && (!Number.isInteger(data[key]) || data[key] < min || data[key] > max)) errors[key] = `请输入 ${min}–${max} 的整数`
  }
  if (kind === 'scenarios') {
    if (!httpUrl(data.endpoint)) errors.endpoint = '请输入完整的 HTTP 或 HTTPS 目标地址'
    if (data.ramp_up_seconds > data.duration_seconds) errors.ramp_up_seconds = '升压时间不能超过总时长'
  }
  if (kind === 'environments' && !httpUrl(data.base_url)) errors.base_url = '请输入完整的 HTTP 或 HTTPS 基础地址'
  if (kind === 'knowledge') {
    if (!Array.isArray(data.tags) || data.tags.some(tag => !nonempty(tag))) errors.tags = '请输入用逗号或换行分隔的标签，或由非空文本组成的 JSON 数组'
    if (data.status === 'published' && !nonempty(data.content)) errors.content = '发布前请填写正文'
  }
  for (const key of ['start_at', 'due_at']) {
    if (data[key] && !Number.isFinite(new Date(data[key]).getTime())) errors[key] = '日期格式无效'
  }
  return errors
}
