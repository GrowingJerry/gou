// 步骤动作中文文案映射（US-VIEW-01 抽取共享）：RecordSessionView 表格与 StepCardFlow 卡片同源，
// 勿分叉——文案调整只改这里。行为与抽取前 RecordSessionView 内联映射完全一致（含 || a 兜底）。
// US-METRICS-03：与报告口径（client_runtime/public/step_labels.py）逐词对齐；
// US-ELEM-04：补齐至 step_labels.ACTION_LABELS 全键（含 Playwright 方法名别名），
// 报告面一律消费服务端 action_label，本表不参与报告渲染。
export const ACTION_TEXT = {
  open: '打开', goto: '打开',  // goto=Playwright 方法名别名
  click: '点击', dblclick: '双击', contextmenu: '右键', hover: '悬停',  // US-RECORD-04 / #110
  input: '输入', fill: '输入',  // fill=Playwright 方法名别名
  select: '选择', select_option: '选择', check: '勾选', uncheck: '取消勾选',  // #109 原生 select
  scroll: '滚动', drag: '拖拽',  // US-RECORD-02
  upload: '上传', download: '下载断言',  // US-RECORD-03
  dialog: '对话框', key_press: '按键', press: '按键',  // press=Playwright 方法名别名
  switch_tab: '切换标签页',  // US-RECORD-01
  wait: '等待', sleep: '休眠',
  screenshot: '截图', assert: '断言',
  assert_text: '文本断言', assert_visible: '可见断言', assert_count: '计数断言',
  assert_attribute: '属性断言', assert_url: 'URL 断言',  // #112
  assert_title: '标题断言', assert_hidden: '不可见断言',
  skip: '跳过',  // #114
  group: '数据组', auth_inject: '登录态注入', param_check: '参数检查', execute_script: '执行脚本',
}

export const actionText = (a) => ACTION_TEXT[a] || a

// US-ELEM-04 V1：步骤编辑器动作下拉选项（label 中文展示 / value 英文存储红线）。
// 仅收录用户可编辑动作：排除系统动作（dialog/screenshot/skip/group/auth_inject/
// param_check/execute_script/assert）与 Playwright 别名（goto/fill/select/press）；
// 取值集合与后端 RecordStep.ACTION_CHOICES 对齐（超集 PATCH 会 400）。
export const STEP_ACTION_OPTIONS = [
  'open', 'click', 'dblclick', 'contextmenu', 'hover', 'input', 'select_option',
  'scroll', 'drag', 'upload', 'download', 'key_press', 'switch_tab', 'wait', 'sleep',
  'assert_text', 'assert_visible', 'assert_hidden', 'assert_count',
  'assert_attribute', 'assert_url', 'assert_title',
].map((value) => ({ value, label: ACTION_TEXT[value] }))
