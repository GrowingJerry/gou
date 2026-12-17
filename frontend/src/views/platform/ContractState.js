export const importSources = { repository: 'GitLab 仓库文件', artifact: 'GitLab CI 作业产物', manual: '手工导入' }
export const runStates = { passed: '通过', running: '运行中 / 待核对', failed: '失败', data_failed: '数据准备失败',
  unconfirmed: '写入待核对', dependency_skipped: '依赖未通过', unconfirmed_skipped: '写入待核对，已停止' }
export const runReasons = { status: '状态码不符', response_schema: '响应结构不符', business_assertion: '业务断言未通过',
  missing_extract: '响应缺少绑定字段', invalid_inputs: '输入或绑定无效', transport_error: '测试接口连接异常',
  unconfirmed: '写入结果未知', redirect: '已阻止重定向', response_encoding: '响应编码不受支持',
  response_limit: '响应超过读取限制', response_json: '响应不是有效 JSON', deadline: '已达到执行时限',
  recipe_unconfirmed: '配方写入待核对', data_preparation: '配方数据准备失败', data_budget: '数据超过执行预算' }
export const contractError = (error, fallback) => error.response?.data?.message || error.message || fallback
export const pretty = value => JSON.stringify(value, null, 2)
export const toId = value => {
  const id = Number(typeof value === 'string' && /^[1-9]\d{0,15}$/.test(value) || typeof value === 'number' ? value : 0)
  return Number.isSafeInteger(id) && id > 0 ? id : null
}

export function editStep(step, index) {
  return { key: step.key ?? `step${index + 1}`, operation_id: step.operation_id ?? '',
    expected_status: step.expected_status ?? '', path: pretty(step.path ?? {}), query: pretty(step.query ?? {}),
    body: Object.hasOwn(step, 'body') ? pretty(step.body) : '', depends_on: [...(step.depends_on || [])],
    extract: Object.entries(step.extract || {}).map(([alias, pointer]) => ({ alias, pointer })),
    assertions: (step.assertions || []).map(check => ({ pointer: check.pointer, op: check.op, value: pretty(check.value) ?? '' })) }
}

function jsonField(text, location, object = false) {
  try {
    const result = JSON.parse(text)
    if (!object || result && typeof result === 'object' && !Array.isArray(result)) return result
  } catch {}
  throw new Error(`${location} 需要有效 JSON${object ? ' 对象' : ''}`)
}

export function stepPayload(step, index, previous) {
  if (!toId(step.operation_id)) throw new Error(`第 ${index + 1} 步请选择契约接口`)
  const entry = { key: step.key, operation_id: toId(step.operation_id),
    path: jsonField(step.path, `第 ${index + 1} 步路径参数`, true), query: jsonField(step.query, `第 ${index + 1} 步查询参数`, true),
    extract: Object.fromEntries(step.extract.map(row => [row.alias, row.pointer])),
    assertions: step.assertions.map((row, i) => ({ pointer: row.pointer, op: row.op,
      ...(row.op === 'exists' ? {} : { value: jsonField(row.value, `第 ${index + 1} 步断言 ${i + 1}`) }) })),
    depends_on: step.depends_on.filter(key => previous.includes(key)) }
  if (step.extract.length !== Object.keys(entry.extract).length) throw new Error(`第 ${index + 1} 步响应别名重复`)
  if (step.expected_status !== '') entry.expected_status = Number(step.expected_status)
  if (step.body.trim()) entry.body = jsonField(step.body, `第 ${index + 1} 步请求体`)
  return entry
}
