"""生成脚本 AST 校验器单测（语法 7 + import 11 + 调用 5 + 裸 assert 4 = 27 用例）。"""
import json

from django.test import TestCase

from apps.core.ai_service.validator import (
    ScriptValidationError, validate_script, validate_steps_json,
)


class ValidatorSyntaxTest(TestCase):
    def test_valid_simple_script(self):
        """合法简单脚本"""
        script = 'def run(page):\n    return True\n'
        validate_script(script)  # 不抛异常

    def test_valid_full_signature(self):
        """完整签名合法"""
        script = (
            'from public.tools import find_element, tool_get_object\n'
            '\n'
            'def run(page, client=None, run_id=None, case_id=None):\n'
            '    page.goto("https://x.com")\n'
            '    return True\n'
        )
        validate_script(script)

    def test_empty_script(self):
        """空脚本抛异常"""
        with self.assertRaises(ScriptValidationError):
            validate_script('')
        with self.assertRaises(ScriptValidationError):
            validate_script('  \n  ')

    def test_syntax_error(self):
        """语法错误抛异常"""
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script('def run(page):\nreturn True\n')  # 无缩进 → IndentationError
        self.assertIn('语法错误', str(ctx.exception))

    def test_missing_run_function(self):
        """缺少 run 函数抛异常"""
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script('def other(page):\n    pass\n')
        self.assertIn('def run', str(ctx.exception))

    def test_too_many_required_args(self):
        """run 函数必填参数过多"""
        script = 'def run(page, x):\n    return True\n'
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script(script)
        self.assertIn('必填参数过多', str(ctx.exception))

    def test_vararg_rejected(self):
        """*args 拒绝"""
        script = 'def run(page, *args):\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)


class ValidatorImportTest(TestCase):
    def test_allowed_import(self):
        """白名单 import 通过"""
        script = (
            'from public.tools import find_element\n'
            'import time\n'
            'import json\n'
            'def run(page):\n'
            '    return True\n'
        )
        validate_script(script)

    def test_forbidden_import_selenium(self):
        """禁止 selenium"""
        script = (
            'from selenium import webdriver\n'
            'def run(page):\n'
            '    return True\n'
        )
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script(script)
        self.assertIn('selenium', str(ctx.exception))

    def test_forbidden_import_os(self):
        """禁止 os"""
        script = 'import os\ndef run(page):\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_forbidden_import_subprocess(self):
        """禁止 subprocess"""
        script = 'import subprocess\ndef run(page):\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_forbidden_import_sys(self):
        """禁止 sys"""
        script = 'import sys\ndef run(page):\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_unknown_import_rejected(self):
        """未知模块拒绝"""
        script = 'import unknown_module\ndef run(page):\n    return True\n'
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script(script)
        self.assertIn('白名单', str(ctx.exception))

    def test_submodule_allowed(self):
        """public.tools 前缀匹配通过"""
        script = (
            'from public.tools import x\n'
            'def run(page):\n'
            '    return True\n'
        )
        validate_script(script)

    def test_os_submodule_forbidden(self):
        """os.path 前缀匹配禁止"""
        script = 'import os.path\ndef run(page):\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_tools_import_allowed(self):
        """from tools import ...（client_runtime 直跑模式的真实契约）放行"""
        script = (
            'from tools import find_element, tool_get_object\n'
            'def run(page, client=None):\n'
            '    find_element(page, tool_get_object(client, 1)).click()\n'
            '    return True\n'
        )
        validate_script(script)

    def test_disguised_forbidden_path(self):
        """selenium.tools 伪装路径必须被拒（黑名单前缀优先于白名单）"""
        script = 'import selenium.tools\ndef run(page):\n    return True\n'
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script(script)
        self.assertIn('selenium', str(ctx.exception))

    def test_nested_run_not_recognized(self):
        """嵌套 def run 不算顶层定义（防误判）"""
        script = 'def wrapper():\n    def run(page):\n        return True\n'
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script(script)
        self.assertIn('def run', str(ctx.exception))


class ValidatorCallTest(TestCase):
    def test_forbidden_eval(self):
        """禁止 eval()"""
        script = 'def run(page):\n    eval("1+1")\n    return True\n'
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script(script)
        self.assertIn('eval', str(ctx.exception))

    def test_forbidden_exec(self):
        """禁止 exec()"""
        script = 'def run(page):\n    exec("print(1)")\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_forbidden_open(self):
        """禁止 open()"""
        script = 'def run(page):\n    f = open("/tmp/x")\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_forbidden_dunder_import(self):
        """禁止 __import__()"""
        script = 'def run(page):\n    __import__("os")\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_allowed_calls(self):
        """允许的调用通过"""
        script = (
            'from public.tools import find_element, tool_get_object, assert_text\n'
            'def run(page, client=None):\n'
            '    page.goto("https://x.com")\n'
            '    page.locator("#x").click()\n'
            '    find_element(page, tool_get_object(client, 1)).fill("v")\n'
            '    assert_text(page, tool_get_object(client, 1), "ok")\n'
            '    return True\n'
        )
        validate_script(script)


class ValidatorAssertTest(TestCase):
    """US-ASSERT-01：裸 assert 页面断言黑名单（断言一律走 assert_* 函数族）。"""

    def test_bare_assert_rejected(self):
        """行首裸 assert 拦截"""
        script = 'def run(page):\n    assert "欢迎" in page.content()\n    return True\n'
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_script(script)
        self.assertIn('裸 assert', str(ctx.exception))

    def test_bare_assert_locator_rejected(self):
        """assert page.locator(...).is_visible() 同样拦截"""
        script = 'def run(page):\n    assert page.locator("#x").is_visible()\n    return True\n'
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_nested_bare_assert_rejected(self):
        """嵌套在 if 内的裸 assert 也拦截"""
        script = (
            'def run(page):\n'
            '    if True:\n'
            '        assert page.locator("#x").count() > 0\n'
            '    return True\n'
        )
        with self.assertRaises(ScriptValidationError):
            validate_script(script)

    def test_assert_functions_allowed(self):
        """assert_text/assert_visible/assert_count 函数族放行（ast.Call 非 ast.Assert）"""
        script = (
            'from tools import find_element, tool_get_object, \\\n'
            '    assert_text, assert_visible, assert_count\n'
            'def run(page, client=None):\n'
            "    loc = {'method': 'css selector', 'value': '#x', 'elem_index': 0}\n"
            '    assert_text(page, tool_get_object(client, 1), "欢迎")\n'
            '    assert_visible(page, loc)\n'
            '    assert_count(page, loc, 2)\n'
            '    return True\n'
        )
        validate_script(script)


class ValidateStepsJsonTest(TestCase):
    """US-AI-01：意图→步骤 JSON 校验。"""

    VALID_OUTPUT = json.dumps({
        'steps': [
            {'action': 'open', 'value': 'https://example.com/login',
             'target_desc': '登录页'},
            {'action': 'input', 'value': '用户名', 'input_value': 'demo',
             'target_desc': '用户名输入框'},
            {'action': 'click', 'value': '登录', 'target_desc': '登录按钮'},
            {'action': 'assert_text', 'value': '欢迎回来', 'input_value': '欢迎回来'},
        ],
        'confidence': 0.85,
        'notes': 'ok',
    }, ensure_ascii=False)

    def test_valid_output(self):
        """合法输出通过并返回规整结果"""
        result = validate_steps_json(self.VALID_OUTPUT)
        self.assertEqual(len(result['steps']), 4)
        self.assertEqual(result['steps'][0]['action'], 'open')
        self.assertEqual(result['steps'][0]['seq'], 1)
        self.assertEqual(result['confidence'], 0.85)
        self.assertEqual(result['notes'], 'ok')
        self.assertEqual(result['warnings'], [])

    def test_fence_stripped(self):
        """带围栏输出剥离后解析"""
        result = validate_steps_json(f'```\n{self.VALID_OUTPUT}\n```')
        self.assertEqual(len(result['steps']), 4)

    def test_non_json_raises(self):
        """非 JSON 输出报错"""
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_steps_json('def run(page): return True')
        self.assertIn('JSON', str(ctx.exception))

    def test_root_not_object_raises(self):
        """根不是对象报错"""
        with self.assertRaises(ScriptValidationError):
            validate_steps_json('[{"action": "open", "value": "https://x.com"}]')

    def test_missing_steps_raises(self):
        """缺 steps 数组报错"""
        with self.assertRaises(ScriptValidationError):
            validate_steps_json('{"confidence": 0.5}')

    def test_unknown_action_dropped_with_warning(self):
        """白名单外动作丢弃 + 警告"""
        output = json.dumps({
            'steps': [
                {'action': 'open', 'value': 'https://x.com'},
                {'action': 'drag', 'value': '滑块'},
            ],
        }, ensure_ascii=False)
        result = validate_steps_json(output)
        self.assertEqual(len(result['steps']), 1)
        self.assertEqual(result['steps'][0]['action'], 'open')
        self.assertTrue(any('暂不支持' in w and 'drag' in w for w in result['warnings']))

    def test_missing_value_dropped(self):
        """open/click/assert_* 缺 value 丢弃 + 警告"""
        output = json.dumps({
            'steps': [
                {'action': 'open'},
                {'action': 'click'},
                {'action': 'assert_visible'},
                {'action': 'click', 'value': '确定'},
            ],
        }, ensure_ascii=False)
        result = validate_steps_json(output)
        self.assertEqual(len(result['steps']), 1)
        self.assertEqual(len(result['warnings']), 3)

    def test_input_missing_input_value_dropped(self):
        """input 缺 input_value 丢弃"""
        output = json.dumps({
            'steps': [
                {'action': 'input', 'value': '用户名'},
                {'action': 'input', 'value': '密码', 'input_value': '***'},
            ],
        }, ensure_ascii=False)
        result = validate_steps_json(output)
        self.assertEqual(len(result['steps']), 1)
        self.assertEqual(result['steps'][0]['input_value'], '***')

    def test_all_dropped_raises(self):
        """全部丢弃后无有效步骤报错"""
        output = json.dumps({'steps': [{'action': 'drag', 'value': 'x'}]})
        with self.assertRaises(ScriptValidationError) as ctx:
            validate_steps_json(output)
        self.assertIn('无有效步骤', str(ctx.exception))

    def test_confidence_clamped(self):
        """confidence 截到 [0,1]，非法值回落 0.5"""
        base = {'steps': [{'action': 'click', 'value': '确定'}]}
        result = validate_steps_json(json.dumps({**base, 'confidence': 1.7}))
        self.assertEqual(result['confidence'], 1.0)
        result = validate_steps_json(json.dumps({**base, 'confidence': -0.3}))
        self.assertEqual(result['confidence'], 0.0)
        result = validate_steps_json(json.dumps(base))
        self.assertEqual(result['confidence'], 0.5)
        result = validate_steps_json(json.dumps({**base, 'confidence': 'high'}))
        self.assertEqual(result['confidence'], 0.5)

    def test_long_fields_truncated(self):
        """value/input_value 截到 500，target_desc 截到 100"""
        output = json.dumps({'steps': [{
            'action': 'input',
            'value': 'v' * 600,
            'input_value': 'i' * 600,
            'target_desc': 'd' * 200,
        }]})
        result = validate_steps_json(output)
        step = result['steps'][0]
        self.assertEqual(len(step['value']), 500)
        self.assertEqual(len(step['input_value']), 500)
        self.assertEqual(len(step['target_desc']), 100)

    def test_notes_default(self):
        """notes 缺省为空串"""
        output = json.dumps({'steps': [{'action': 'click', 'value': '确定'}]})
        result = validate_steps_json(output)
        self.assertEqual(result['notes'], '')

    def test_json_language_fence_stripped(self):
        """审核加固：```json 语言标识围栏同样剥离"""
        result = validate_steps_json(f'```json\n{self.VALID_OUTPUT}\n```')
        self.assertEqual(len(result['steps']), 4)

    def test_preamble_trailing_text_brace_fallback(self):
        """审核加固：JSON 前后带废话时按首 { 末 } 兜底提取"""
        wrapped = f'好的，以下是步骤：\n{self.VALID_OUTPUT}\n希望对你有帮助！'
        result = validate_steps_json(wrapped)
        self.assertEqual(len(result['steps']), 4)
        self.assertEqual(result['confidence'], 0.85)

    def test_truncated_json_still_raises(self):
        """截断 JSON（括号不闭合）兜底不成仍报「不是合法 JSON」"""
        with self.assertRaises(ScriptValidationError):
            validate_steps_json('{"steps": [{"action": "open", "value": "ht')

    def test_wait_sleep_seconds_validated(self):
        """wait/sleep 秒数须为正数（契约对齐管线固定等待）；非数值丢弃+警告"""
        output = json.dumps({'steps': [
            {'action': 'sleep', 'input_value': '2'},
            {'action': 'wait', 'value': '1.5'},
            {'action': 'wait', 'value': '文本出现'},  # 非数值丢弃
            {'action': 'sleep', 'input_value': '-3'},  # 负数丢弃
        ]}, ensure_ascii=False)
        result = validate_steps_json(output)
        self.assertEqual(len(result['steps']), 2)
        self.assertEqual([s['action'] for s in result['steps']], ['sleep', 'wait'])
        self.assertEqual(len(result['warnings']), 2)
