// US-GUIDE-01 BR-8：引导区手动收起标记（代码库首例 localStorage 偏好，
// 命名对齐 VIEW 族先例）。仅存本机、不上服务端；清除浏览器数据后引导重现属可接受行为。
const KEY = 'uitest_guide_dismissed'

// 读取失败（隐私模式/存储被禁用）按「未收起」处理：每次会话重现可接受
export const isGuideDismissed = () => {
  try {
    return localStorage.getItem(KEY) === '1'
  } catch {
    return false
  }
}

// 写入幂等（重复收起同值覆盖）；写入失败静默降级，不阻塞收起动作
export const dismissGuide = () => {
  try {
    localStorage.setItem(KEY, '1')
    return true
  } catch {
    return false
  }
}
