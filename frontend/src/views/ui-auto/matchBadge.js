// 步骤匹配角标派生（US-RECORDUX-01 BR-4/BR-9）：纯函数便于单测。
// 四态：linked=绿（element FK 已关联）/ pending=待定（录制中，匹配结果仅作参考）
//       suggested=黄（有相似建议未确认）/ none=灰（无命中无建议）
// 返回 null = 无元素定位语义的动作，不挂角标。

// 与后端 element_matcher.MATCHABLE_ACTIONS 对齐（BR-9 拍板 + #109/#110/#112）
export const MATCHABLE_ACTIONS = [
  'click', 'input', 'select_option', 'assert_text', 'assert_visible', 'assert_count',
  'assert_attribute', 'assert_hidden', 'key_press', 'dblclick', 'contextmenu', 'drag', 'upload', 'hover',
]

// 「提取为变量」白名单（US-REUSE-02 验收修订）：仅纯读取断言步可标记——
// 提取行会替代原动作，click/input 等副作用动作被替代会破坏流程
// （会话 208 实证：click 被吞后其触发的对话框期望悬空）。
// 与后端 script_generator.EXTRACTABLE_ACTIONS 对齐
export const EXTRACTABLE_ACTIONS = ['assert_text', 'assert_visible']

/**
 * @param row 步骤行（需 action/element 字段）
 * @param sessionStatus 会话状态（'recording' 录制中 → 待定态）
 * @param suggestionsMap step_id → 建议数组（增量轮询/手动匹配结果）
 */
export function resolveMatchBadge(row, sessionStatus, suggestionsMap) {
  if (!MATCHABLE_ACTIONS.includes(row.action)) return null
  if (row.element) return 'linked'                       // 绿：已确认不覆盖（BR-6）
  if (sessionStatus === 'recording') return 'pending'    // 待定：录制中（BR-4）
  if (suggestionsMap && suggestionsMap[row.id]?.length) return 'suggested'  // 黄
  return 'none'                                          // 灰
}
