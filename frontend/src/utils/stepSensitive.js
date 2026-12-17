const PASS_TOKEN_RE = /(^|[^a-z])(pass|pwd)(?=[^a-z]|$)/i

export function isSensitiveInputStep(step) {
  if (step?.action !== 'input') return false
  const locator = `${step.method || ''} ${step.value || ''}`
  return Boolean(step.extra?.sensitive)
    || step.input_value === '***'
    || locator.toLowerCase().includes('password')
    || locator.includes('密码')
    || PASS_TOKEN_RE.test(locator)
}

export function displayStepInputValue(step) {
  if (isSensitiveInputStep(step) && step?.input_value) return '••••••••'
  return step?.input_value ?? ''
}

export function countLoginPasswordLines(script) {
  return String(script || '').split('\n').filter(line => {
    if (line.trimStart().startsWith('#')) return false
    return line.includes('{{SECRET:登录密码}}')
      || (line.includes('fill(') && line.includes('请手工填入真实密码'))
  }).length
}
