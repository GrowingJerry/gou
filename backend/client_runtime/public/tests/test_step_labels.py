"""US-METRICS-03 步骤中文口径（客户端/服务端共用模块）测试。"""
import json
from pathlib import Path

import pytest

from .. import step_labels
from ..step_labels import (
    ACTION_LABELS, sentence, value_from_result, payload, resolve_labels,
    display_value, label_for_step,
)

FROZEN_ACTIONS = {
    'open', 'goto', 'click', 'dblclick', 'contextmenu', 'hover', 'input', 'fill',
    'select', 'select_option', 'check', 'uncheck', 'scroll', 'drag', 'upload',
    'download', 'dialog', 'key_press', 'press', 'switch_tab', 'wait', 'sleep',
    'screenshot', 'assert', 'assert_text', 'assert_visible', 'assert_count',
    'assert_attribute', 'assert_url', 'assert_title', 'assert_hidden', 'skip',
    'group', 'auth_inject', 'param_check', 'execute_script',
}


def test_frozen_action_list_covered():
    assert set(ACTION_LABELS) == FROZEN_ACTIONS


def test_sentence_with_element_name():
    assert sentence('click', element_name='登录按钮') == '点击「登录按钮」'
    assert sentence('input', element_name='密码框', value='***') == '在「密码框」输入「***」'
    assert sentence('assert_visible', element_name='提交按钮') == '断言「提交按钮」可见'
    assert sentence('assert_count', element_name='列表项', value='3') == '断言「列表项」数量为 3'
    assert sentence('key_press', value='Enter') == '按键「Enter」'
    assert sentence('dialog', target='确认弹窗') == '处理对话框 确认弹窗'
    assert sentence('open', target='https://e.com/login') == '打开页面 https://e.com/login'


def test_assert_attribute_sentence_carries_attribute_name():
    """#112：属性断言句式带属性名，避免报告只写「属性为 true」"""
    assert sentence('assert_attribute', element_name='提交按钮', attribute='disabled',
                    value='true') == '断言「提交按钮」的 disabled 属性为「true」'
    step = {'action': 'assert_attribute', 'element_name': '提交按钮',
            'extra': {'attribute': 'disabled'}, 'value': 'true'}
    assert label_for_step(step) == '断言「提交按钮」的 disabled 属性为「true」'


def test_playwright_method_aliases():
    """_LoggingLocator 记录的是 Playwright 方法名（fill/press/select_option）。"""
    assert sentence('fill', element_name='密码框', value='***') == '在「密码框」输入「***」'
    assert sentence('press', value='Enter') == '按键「Enter」'
    assert sentence('select_option', element_name='城市', value='北京') == '在「城市」选择「北京」'


def test_sentence_falls_back_to_locator_summary():
    assert sentence('click', target='css selector=#submit') == '点击「#submit」'
    assert sentence('click', target='xpath=//button') == '点击「//button」'
    assert sentence('assert_text', element_name='标题', value='欢迎') == '断言「标题」文本包含「欢迎」'


def test_sentence_empty_context_falls_back_to_action():
    assert sentence('click') == 'click'
    assert sentence('input') == 'input'


def test_unknown_action_returns_original():
    assert sentence('brand_new', element_name='x') == 'brand_new'


def test_value_from_result_extracts_masked_value():
    assert value_from_result('成功「***」') == '***'
    assert value_from_result('成功: 期望包含「欢迎」') == '欢迎'
    assert value_from_result('无值') == ''


def test_payload_has_version_and_labels():
    data = payload()
    assert data['version'] == step_labels.VERSION
    assert data['labels']['click'] == '点击'


def test_resolve_labels_cache_hit_skips_fetcher(tmp_path):
    cache = tmp_path / 'labels.json'
    cache.write_text(json.dumps({'version': step_labels.VERSION, 'labels': {'click': '点'}}),
                     encoding='utf-8')
    called = []

    def fetcher():
        called.append(True)
        return {'version': 'v2', 'labels': {'click': '点击'}}

    labels = resolve_labels(cache_path=cache, fetcher=fetcher)
    assert labels['click'] == '点'  # 缓存优先（服务端口径）
    assert called == []


def test_resolve_labels_stale_cache_is_refreshed(tmp_path):
    """旧版本缓存不得永久遮蔽新版内置表（客户端升级后必须重新拉取）。"""
    cache = tmp_path / 'labels.json'
    cache.write_text(json.dumps({'version': '2020-01-01', 'labels': {'click': '点'}}),
                     encoding='utf-8')

    labels = resolve_labels(
        cache_path=cache,
        fetcher=lambda: {'version': step_labels.VERSION, 'labels': {'click': '点击'}})
    assert labels['click'] == '点击'
    assert json.loads(cache.read_text(encoding='utf-8'))['labels']['click'] == '点击'


def test_resolve_labels_stale_cache_without_network_uses_builtin(tmp_path):
    """缓存过期且拉不到端点 → 用随版本分发的内置表（比旧缓存新），不回退旧缓存。"""
    cache = tmp_path / 'labels.json'
    cache.write_text(json.dumps({'version': '2020-01-01', 'labels': {'click': '点'}}),
                     encoding='utf-8')
    assert resolve_labels(cache_path=cache, fetcher=None) == ACTION_LABELS


def test_display_value_prefers_explicit_value():
    assert display_value({'action': 'key_press', 'value': 'Tab',
                          'result': '成功（第 1 次尝试）'}) == 'Tab'
    assert display_value({'action': 'key_press', 'result': '成功「Tab」'}) == 'Tab'
    assert display_value({'action': 'assert_text', 'result': '成功: 期望包含「欢迎」'}) == '欢迎'
    assert display_value({'action': 'click', 'result': '成功「x」'}) == ''


def test_label_for_step_keeps_key_and_assert_expectation():
    """P2 回归：容错包装行结果只有「成功（第 N 次尝试）」，键名/期望值靠 value 带出。"""
    assert label_for_step({'action': 'key_press', 'target': '焦点 css selector=#p',
                           'value': 'Tab'}) == '按键「Tab」'
    assert label_for_step({'action': 'assert_text', 'target': 'css selector=.title',
                           'value': '欢迎'}) == '断言「.title」文本包含「欢迎」'


def test_resolve_labels_fetches_and_writes_cache(tmp_path):
    cache = tmp_path / 'labels.json'

    def fetcher():
        return {'version': 'v2', 'labels': {'click': '点击一下'}}

    labels = resolve_labels(cache_path=cache, fetcher=fetcher)
    assert labels['click'] == '点击一下'
    saved = json.loads(cache.read_text(encoding='utf-8'))
    assert saved['version'] == 'v2'
    assert saved['labels']['click'] == '点击一下'


def test_resolve_labels_degrades_on_fetch_error(tmp_path):
    def broken():
        raise RuntimeError('offline')

    labels = resolve_labels(cache_path=tmp_path / 'none.json', fetcher=broken)
    assert labels == ACTION_LABELS


def test_resolve_labels_ignores_broken_cache(tmp_path):
    cache = tmp_path / 'bad.json'
    cache.write_text('{not json', encoding='utf-8')
    labels = resolve_labels(cache_path=cache, fetcher=None)
    assert labels == ACTION_LABELS
