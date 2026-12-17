"""LLM 输出清洗器单测（围栏剥离 10 场景 + 完整清洗 3 场景）。"""
from django.test import TestCase

from apps.core.ai_service.output_cleaner import clean_output, strip_code_fence


class StripCodeFenceTest(TestCase):
    def test_python_fence(self):
        """```python 围栏剥离"""
        text = '```python\ndef run(page):\n    return True\n```'
        result = strip_code_fence(text)
        self.assertEqual(result, 'def run(page):\n    return True')

    def test_plain_fence(self):
        """``` 围栏剥离"""
        text = '```\ndef run(page):\n    return True\n```'
        result = strip_code_fence(text)
        self.assertEqual(result, 'def run(page):\n    return True')

    def test_py_fence(self):
        """```py 围栏剥离"""
        text = '```py\ncode\n```'
        result = strip_code_fence(text)
        self.assertEqual(result, 'code')

    def test_crlf_fence(self):
        """\\r\\n 换行围栏剥离"""
        text = '```python\r\ndef run():\r\n    pass\r\n```'
        result = strip_code_fence(text)
        self.assertIn('def run', result)
        self.assertNotIn('```', result)

    def test_no_fence(self):
        """无围栏原样返回"""
        text = 'def run(page):\n    return True'
        result = strip_code_fence(text)
        self.assertEqual(result, text)

    def test_empty_input(self):
        """空输入返回空"""
        self.assertEqual(strip_code_fence(''), '')
        self.assertEqual(strip_code_fence(None), '')

    def test_bom_removed(self):
        """BOM 移除"""
        text = '\ufeffdef run(): pass'
        result = strip_code_fence(text)
        self.assertFalse(result.startswith('\ufeff'))

    def test_multiple_fences(self):
        """多围栏合并"""
        text = '```python\ncode1\n```\n\n```python\ncode2\n```'
        result = strip_code_fence(text)
        self.assertIn('code1', result)
        self.assertIn('code2', result)

    def test_extra_text_outside_fence(self):
        """围栏外有文字只保留代码"""
        text = '这是解释\n```python\ncode\n```\n以上是代码'
        result = strip_code_fence(text)
        self.assertIn('code', result)
        self.assertNotIn('解释', result)

    def test_malformed_fence(self):
        """异常围栏降级清理（只有开头没有结尾）"""
        text = '```python\ncode\n'
        result = strip_code_fence(text)
        self.assertNotIn('```', result)
        self.assertIn('code', result)

    def test_fence_with_inner_backticks(self):
        """嵌套场景：代码字符串内含 ``` 时只剥外层，不误吃内容"""
        text = '```python\nx = "```"\n```'
        result = strip_code_fence(text)
        self.assertEqual(result, 'x = "```"')


class CleanOutputTest(TestCase):
    def test_clean_normal(self):
        """正常清洗：剥离 + 保证末尾换行"""
        text = '```python\ndef run(): pass\n```'
        result = clean_output(text)
        self.assertTrue(result.endswith('\n'))
        self.assertNotIn('```', result)

    def test_clean_empty(self):
        """清洗空内容返回空"""
        self.assertEqual(clean_output(''), '')
        self.assertEqual(clean_output('```python\n\n```'), '')

    def test_clean_strips_trailing_blank_lines(self):
        """去除尾部多余空行"""
        text = '```python\ncode\n\n\n\n```'
        result = clean_output(text)
        self.assertTrue(result.endswith('code\n'))
