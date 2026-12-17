export const rowLimit = 1000
export const ruleTypes = { sequence: '递增编号', integer: '随机整数', enum: '枚举值', constant: '固定文本', preserved: '保留原值' }

function fieldErrors(fields) {
  const errors = []
  const names = fields.map(f => f.name)
  if (!fields.length || names.some(n => typeof n !== 'string' || !n.trim() || n !== n.trim()) || new Set(names).size !== names.length) errors.push('字段名称不能为空、重复或包含首尾空格')
  for (const f of fields) {
    if (!Object.hasOwn(ruleTypes, f.type)) errors.push(`${f.name}：生成规则无效`)
    if (f.type === 'integer' && (!Number.isSafeInteger(Number(f.min)) || !Number.isSafeInteger(Number(f.max)) || f.min === '' || f.max === '' || Number(f.min) > Number(f.max) || Number(f.max) - Number(f.min) > 1000000000)) errors.push(`${f.name}：整数范围无效（跨度最多十亿）`)
    if (f.type === 'enum' && !String(f.value || '').split(',').some(v => v.trim())) errors.push(`${f.name}：请填写枚举值`)
  }
  return errors
}

export function validateDataset(name, fields, rows) {
  const errors = fieldErrors(fields)
  if (!name.trim()) errors.push('请填写数据集名称')
  if (!rows.length || rows.length > rowLimit) errors.push(`数据行数量必须为 1–${rowLimit}`)
  const names = fields.map(f => f.name)
  for (const [i, row] of rows.entries()) {
    if (!row || typeof row !== 'object' || Array.isArray(row) || Object.keys(row).length !== names.length || names.some(n => !Object.hasOwn(row, n))) {
      errors.push(`第 ${i + 1} 行字段必须与列名一致`)
      continue
    }
    for (const f of fields) {
      const value = row[f.name]
      if (f.required && (value == null || value === '')) errors.push(`第 ${i + 1} 行 ${f.name} 不能为空`)
      if (f.type === 'integer' && (!Number.isSafeInteger(value) || value < Number(f.min) || value > Number(f.max))) errors.push(`第 ${i + 1} 行 ${f.name} 必须是范围内整数`)
      if (f.type === 'enum' && !String(f.value).split(',').map(v => v.trim()).filter(Boolean).includes(value)) errors.push(`第 ${i + 1} 行 ${f.name} 不属于枚举值`)
    }
  }
  for (const f of fields.filter(f => f.unique)) if (new Set(rows.map(r => JSON.stringify(r[f.name]))).size !== rows.length) errors.push(`${f.name} 必须唯一`)
  return errors
}

export function generateRows(fields, count, seed) {
  const errors = fieldErrors(fields)
  if (errors.length) throw new Error(errors.join('；'))
  if (!Number.isInteger(count) || count < 1 || count > rowLimit) throw new Error(`生成数量必须为 1–${rowLimit} 的整数`)
  if (!Number.isSafeInteger(seed) || seed < 0 || seed > 4294967295) throw new Error('种子必须为 0–4294967295 的整数')
  if (fields.some(f => f.type === 'preserved')) throw new Error('请先为保留原值的字段选择生成规则')
  let state = seed >>> 0
  const random = () => { state = (Math.imul(state, 1664525) + 1013904223) >>> 0; return state / 4294967296 }
  const rows = Array.from({ length: count }, (_, i) => Object.fromEntries(fields.map(f => {
    let value = f.value || ''
    if (f.type === 'sequence') value += String(i + 1).padStart(4, '0')
    if (f.type === 'integer') value = Number(f.min) + Math.floor(random() * (Number(f.max) - Number(f.min) + 1))
    if (f.type === 'enum') { const options = f.value.split(',').map(v => v.trim()).filter(Boolean); value = options[Math.floor(random() * options.length)] }
    return [f.name, value]
  })))
  const invalid = validateDataset('generated', fields, rows)
  if (invalid.length) throw new Error(invalid.join('；'))
  return rows
}

export function encodeCsv(schema, rows) {
  const cell = value => {
    let text = value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value)
    if (/^[\s]*[=+@-]|^[\t\r\n]/.test(text)) text = `'${text}`
    return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text
  }
  return [schema.map(cell).join(','), ...rows.map(r => schema.map(k => cell(r[k])).join(','))].join('\r\n')
}

export function checkCases(cases) {
  const issues = [], names = new Set()
  for (const [caseIndex, row] of cases.entries()) {
    const add = (rule, message) => issues.push({ caseIndex, rule, message })
    const name = String(row.name || '').trim()
    if (!name) add('name', '补充可识别的用例标题')
    else if (names.has(name)) add('duplicate', '标题重复，请核对是否覆盖了不同场景')
    names.add(name)
    if (!Array.isArray(row.steps) || !row.steps.length || row.steps.some(s => typeof s === 'string' ? !s.trim() : !s || typeof s !== 'object' || !Object.keys(s).length)) add('steps', '补充清晰、非空的操作步骤')
    const expected = String(row.expected || '').trim()
    if (!expected || /^(成功|失败|正常|通过|操作成功|操作失败|success|pass)$/i.test(expected)) add('expected', '补充具体可观察的响应、状态或界面反馈')
  }
  return issues
}

export function downloadData(name, content, mime) {
  const url = URL.createObjectURL(new Blob([content], { type: mime }))
  const link = document.createElement('a')
  link.href = url
  link.download = name.replace(/[\\/:*?"<>|]/g, '_')
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const sampleRuleTypes = { ...ruleTypes, decimal: '金额精度', date: '日期区间', reference: '引用前列' }
export const sampleDefaults = () => [
  { name: 'order_no', kind: 'sequence', prefix: 'T-', required: true, unique: true },
  { name: 'amount', kind: 'decimal', min: '0.01', max: '999.99', scale: 2, required: true },
  { name: 'payment_state', kind: 'enum', options: ['pending', 'paid'], required: true },
  { name: 'order_date', kind: 'date', min: '2026-11-01', max: '2026-11-30', required: true },
]

export function setSampleFieldState(row, name, state) {
  const missing = row.missing_fields.includes(name)
  row.missing_fields = row.missing_fields.filter(field => field !== name)
  row.invalid_fields = row.invalid_fields.filter(field => field !== name)
  if (state === 'missing') {
    row.missing_fields.push(name)
    delete row.values[name]
  } else {
    if (missing) row.values[name] = ''
    if (state === 'invalid') row.invalid_fields.push(name)
  }
}

export function parseSampleValue(value, kind, previous) {
  if (value === '') return ''
  if (kind === 'integer' || (kind === 'preserved' && typeof previous !== 'string')) {
    try { return JSON.parse(value) } catch { return value }
  }
  return value
}

export const factoryMessage = error => error.response?.data?.message || error.message || '操作失败，请重试'
export const factoryPayload = value => JSON.parse(JSON.stringify(value))
export const factoryRunStatus = {
  pending: '等待准备', preparing: '正在准备', busy: '正在处理', ready: '已准备', failed: '准备失败',
  unconfirmed: '准备写入待核对', cleaning: '正在清理', cleanup_failed: '清理失败',
  cleanup_unconfirmed: '清理结果待核对', cleaned: '已清理',
}
