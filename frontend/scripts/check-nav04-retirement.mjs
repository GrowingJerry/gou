import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

const repoRoot = fileURLToPath(new URL('../..', import.meta.url))
const selfPath = fileURLToPath(import.meta.url)
const forbidden = /buildUiMenuItems|SubSystemLayout|ProjectListView|\bUiAutoWorkbench\b/
const sourceExtensions = /\.(?:js|vue|py|sh|json|ya?ml|html|css)$/
const excludedDirectories = new Set([
  '.git', 'node_modules', 'dist', 'docs', 'archive', 'clients', 'reports', 'work', 'outputs', 'releases',
  '.venv', '.pytest_cache', '.vitest-cache', '__pycache__',
])
const matches = []
let scannedFiles = 0

function walk(directory) {
  for (const name of readdirSync(directory)) {
    const path = join(directory, name)
    if (excludedDirectories.has(name)) continue
    if (statSync(path).isDirectory()) {
      walk(path)
      continue
    }
    if (path === selfPath || !sourceExtensions.test(name)) continue
    scannedFiles += 1
    const lines = readFileSync(path, 'utf8').split(/\r?\n/)
    lines.forEach((line, index) => {
      if (forbidden.test(line)) {
        matches.push(`${relative(repoRoot, path)}:${index + 1}: ${line.trim()}`)
      }
    })
  }
}

walk(repoRoot)
if (matches.length) {
  console.error('发现 US-NAV-04 退役引用：')
  matches.forEach((match) => console.error(match))
  process.exit(1)
}
console.log(`US-NAV-04 退役引用检查通过：${scannedFiles} 个运行时代码/测试文件`)
console.log('检查范围为全仓运行时代码与测试；历史 docs、生成物和验收数据目录豁免')
