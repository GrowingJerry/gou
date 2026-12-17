// US-NAV-01 BR-6：项目切换器的「最近访问」本地记忆（按用户隔离，最多 5 条）。
// 所有 storage 访问一律 try/catch 静默降级：隐私模式/配额满/被禁用都只是没有最近记录。

const PREFIX = 'nav_recent:'
const LIMIT = 5

const keyOf = (userId) => `${PREFIX}${userId}`

const storage = () => {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null
  } catch {
    return null
  }
}

const currentUserId = (userId) => {
  const id = Number(userId)
  return Number.isFinite(id) && id > 0 ? id : null
}

const normalizeEntry = (raw) => {
  if (!raw || typeof raw !== 'object') return null
  const id = Number(raw.id)
  const name = typeof raw.name === 'string' ? raw.name.trim() : ''
  if (!Number.isFinite(id) || id <= 0 || !name) return null
  const at = Number(raw.at)
  return { id, name, at: Number.isFinite(at) ? at : 0 }
}

// 读取：剔除结构损坏/重名的失效条目，按写入顺序（最近在前）截断到 5 条
export function readRecent(userId) {
  const uid = currentUserId(userId)
  const store = storage()
  if (!uid || !store) return []
  try {
    const parsed = JSON.parse(store.getItem(keyOf(uid)) || '[]')
    if (!Array.isArray(parsed)) return []
    const seen = new Set()
    const list = []
    parsed.forEach((item) => {
      const entry = normalizeEntry(item)
      if (!entry || seen.has(entry.id)) return
      seen.add(entry.id)
      list.push(entry)
    })
    return list.slice(0, LIMIT)
  } catch {
    return []
  }
}

export function pushRecent(userId, project) {
  const uid = currentUserId(userId)
  const store = storage()
  const entry = normalizeEntry({ ...project, at: project?.at ?? Date.now() })
  if (!uid || !store || !entry) return []
  const list = [entry, ...readRecent(uid).filter((item) => item.id !== entry.id)].slice(0, LIMIT)
  try {
    store.setItem(keyOf(uid), JSON.stringify(list))
  } catch {
    // 写失败（配额满/隐私模式）静默降级
  }
  return list
}

export function removeRecent(userId, projectId) {
  const uid = currentUserId(userId)
  const store = storage()
  const id = Number(projectId)
  if (!uid || !store || !Number.isFinite(id)) return []
  const list = readRecent(uid).filter((item) => item.id !== id)
  try {
    store.setItem(keyOf(uid), JSON.stringify(list))
  } catch {
    // 同上，静默降级
  }
  return list
}

export function clearRecent(userId) {
  const uid = currentUserId(userId)
  const store = storage()
  if (!uid || !store) return
  try {
    store.removeItem(keyOf(uid))
  } catch {
    // 静默降级
  }
}

// 登出清理：用户 id 不可知（store 已清）或需彻底清台时按前缀清理
export function clearAllRecent() {
  const store = storage()
  if (!store) return
  try {
    const keys = []
    for (let i = 0; i < store.length; i += 1) {
      const key = store.key(i)
      if (key && key.startsWith(PREFIX)) keys.push(key)
    }
    keys.forEach((key) => store.removeItem(key))
  } catch {
    // 静默降级
  }
}
