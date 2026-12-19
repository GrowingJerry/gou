import { projects } from './projects'

export const phases=['配置项测试','系统测试','第三方测试','出所测试','验收测试']
export const dates=Array.from({length:18},(_,i)=>'2026-12-'+String(i+1).padStart(2,'0'))
export const today=dates.at(-1)
export const tasks=projects.map((p,i)=>({
  id:p.code+'-T1', project:p.code, stage:p.stage, title:p.next.split(/[，。]/)[0],
  state:['进行中','待接收','待复核','进行中','待接收','进行中'][i],
  owner:i===2?'周予安':'我',
}))

export function seed() {
  return [0,1,4,0,5,3,1,0,5,0,4,3].map((i,j)=>({
    id:j+1, date:dates[[0,2,3,4,6,9,10,12,14,15,16,17][j]], task:tasks[i].id,
    content:['整理首轮测试证据','核对评审清单','补充对照结果'][j%3], hours:[1,2,1.5][j%3],
  }))
}

export function parseDraft(raw) {
  const hits=projects.filter(p=>raw.includes(p.name)||raw.includes(p.code))
  const h=raw.match(/(\d+(?:\.\d+)?)\s*(小时|h)/i)
  const entry={content:raw.trim(),date:raw.includes('昨天')?dates.at(-2):today}
  if (hits.length===1) entry.task=tasks.find(t=>t.project===hits[0].code && t.owner==='我')?.id || ''
  if (h) entry.hours=Number(h[1])
  return entry
}
