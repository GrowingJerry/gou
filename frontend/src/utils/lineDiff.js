/**
 * 行级 diff（LCS 对齐）：用于「AI 原稿 vs 用户编辑稿」的双栏对比。
 * 返回 [{ type: 'same'|'del'|'add', left, right, leftNo, rightNo }]
 * - del：原稿有而编辑稿删除（左红右空）
 * - add：编辑稿新增（左空右绿）
 * 无第三方依赖（内部工具，体量小无需引 jsdiff）。
 */
export function diffLines(oldText, newText) {
  const a = String(oldText || '').split('\n')
  const b = String(newText || '').split('\n')
  const m = a.length
  const n = b.length

  // LCS 长度表（自底向上）
  const dp = Array.from({ length: m + 1 }, () => new Array(n + 1).fill(0))
  for (let i = m - 1; i >= 0; i--) {
    for (let j = n - 1; j >= 0; j--) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
    }
  }

  const rows = []
  let i = 0
  let j = 0
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      rows.push({ type: 'same', left: a[i], right: b[j], leftNo: i + 1, rightNo: j + 1 })
      i++
      j++
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      rows.push({ type: 'del', left: a[i], right: '', leftNo: i + 1, rightNo: null })
      i++
    } else {
      rows.push({ type: 'add', left: '', right: b[j], leftNo: null, rightNo: j + 1 })
      j++
    }
  }
  while (i < m) {
    rows.push({ type: 'del', left: a[i], right: '', leftNo: i + 1, rightNo: null })
    i++
  }
  while (j < n) {
    rows.push({ type: 'add', left: '', right: b[j], leftNo: null, rightNo: j + 1 })
    j++
  }
  return rows
}

/** 统计改动：{ added, deleted }（add/del 行数，供 +X -Y 摘要） */
export function diffStats(rows) {
  let added = 0
  let deleted = 0
  for (const r of rows) {
    if (r.type === 'add') added++
    else if (r.type === 'del') deleted++
  }
  return { added, deleted }
}
