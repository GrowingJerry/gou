// US-SESSION-01 PBI-05-FE：保存面板前置用例数据流（F14）——远程搜索候选 + 回填模式取目标用例
// 详情初始化前置现值（pre_cases 可增减，选项由面板排除目标自身）。
import { ref } from 'vue'

import { getCase, getCases } from '@/api/uiAuto'

export function useSaveCases({ projectId }) {
  const caseOptions = ref([])
  const caseLoading = ref(false)
  const targetLoading = ref(false)

  // el-select remote 搜索：keyword 走后端过滤（空关键字拉首页 50 条）；失败保持旧选项（拦截器已提示）
  const searchCases = async (keyword) => {
    if (!projectId.value) return
    caseLoading.value = true
    try {
      const res = await getCases(projectId.value, {
        keyword: keyword || undefined,
        page: 1,
        page_size: 50,
      })
      caseOptions.value = res.data?.results || []
    } catch {
      // 静默：搜索失败不清空已选
    } finally {
      caseLoading.value = false
    }
  }

  // 回填模式选中目标：取详情拿 pre_cases（现值初始化）+ pre_case_items（名称回显并入选项）
  const loadTargetCase = async (targetId) => {
    if (!targetId) return null
    targetLoading.value = true
    try {
      const res = await getCase(targetId)
      return res.data || null
    } catch {
      return null
    } finally {
      targetLoading.value = false
    }
  }

  return { caseOptions, caseLoading, targetLoading, searchCases, loadTargetCase }
}
