/**
 * 环境地址格式校验（BUG-023/024，与后端 apps.core.utils.validators.is_valid_host 同口径）
 * http(s):// 完整 URL 且主机名合法；允许 localhost/IP/端口。
 */
export function isValidHost(h) {
  const s = String(h || '').trim()
  if (!s) return false
  try {
    const u = new URL(s)
    if (!['http:', 'https:'].includes(u.protocol)) return false
    const host = u.hostname
    return !!host && !host.startsWith('.') && /[a-z0-9]/i.test(host)
  } catch {
    return false
  }
}
