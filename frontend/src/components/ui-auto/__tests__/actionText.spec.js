import { describe, expect, it } from 'vitest'

import { ACTION_TEXT, actionText, STEP_ACTION_OPTIONS } from '@/components/ui-auto/actionText'

// US-ELEM-04 F1（R-1 核对自动化）：ACTION_TEXT 与后端 step_labels.ACTION_LABELS 全键对齐——
// 下表逐词镜像 backend/client_runtime/public/step_labels.py ACTION_LABELS（含别名），
// 词表调整时两端必须同步，本用例即漂移护栏。
const STEP_LABELS_ACTION_LABELS = {
  open: '打开', goto: '打开',
  click: '点击', dblclick: '双击', contextmenu: '右键', hover: '悬停',
  input: '输入', fill: '输入',
  select: '选择', select_option: '选择', check: '勾选', uncheck: '取消勾选',
  scroll: '滚动', drag: '拖拽',
  upload: '上传', download: '下载断言',
  dialog: '对话框', key_press: '按键', press: '按键',
  switch_tab: '切换标签页', wait: '等待', sleep: '休眠',
  screenshot: '截图', assert: '断言',
  assert_text: '文本断言', assert_visible: '可见断言', assert_count: '计数断言',
  assert_attribute: '属性断言', assert_url: 'URL 断言',
  assert_title: '标题断言', assert_hidden: '不可见断言',
  skip: '跳过',
  group: '数据组', auth_inject: '登录态注入', param_check: '参数检查', execute_script: '执行脚本',
}

// 编辑器动作下拉不收录：系统动作（非用户可编辑语义）与 Playwright 方法名别名
const NON_EDITABLE_ACTIONS = [
  'dialog', 'screenshot', 'skip', 'group', 'auth_inject', 'param_check', 'execute_script', 'assert',
  'goto', 'fill', 'select', 'press',
]

describe('actionText 词表完整性（US-ELEM-04 F1/R-1）', () => {
  it('ACTION_TEXT 与 step_labels.ACTION_LABELS 全键逐词一致', () => {
    expect(Object.keys(ACTION_TEXT).sort()).toEqual(Object.keys(STEP_LABELS_ACTION_LABELS).sort())
    for (const [key, label] of Object.entries(STEP_LABELS_ACTION_LABELS)) {
      expect(ACTION_TEXT[key]).toBe(label)
    }
  })

  it('actionText 未知动作回退英文原文（BR-10）', () => {
    expect(actionText('unknown_action')).toBe('unknown_action')
    expect(actionText('click')).toBe('点击')
  })

  it('STEP_ACTION_OPTIONS：label 中文展示 / value 英文存储，与 ACTION_TEXT 同源', () => {
    expect(STEP_ACTION_OPTIONS.length).toBeGreaterThan(0)
    for (const opt of STEP_ACTION_OPTIONS) {
      expect(opt.label).toBe(ACTION_TEXT[opt.value])
      expect(opt.label).not.toBe(opt.value)  // 中文标签（非英文原文）
    }
  })

  it('STEP_ACTION_OPTIONS 不收录系统动作与 Playwright 别名', () => {
    const values = STEP_ACTION_OPTIONS.map((o) => o.value)
    for (const a of NON_EDITABLE_ACTIONS) {
      expect(values).not.toContain(a)
    }
    // 常用可编辑动作抽查（下拉完整性锚）
    for (const a of ['open', 'click', 'dblclick', 'input', 'select_option', 'scroll', 'drag',
      'upload', 'download', 'key_press', 'switch_tab', 'wait', 'sleep',
      'assert_text', 'assert_visible', 'assert_hidden', 'assert_count',
      'assert_attribute', 'assert_url', 'assert_title']) {
      expect(values).toContain(a)
    }
  })
})
