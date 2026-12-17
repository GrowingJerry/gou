"""US-REPAIR-03 切片B 执行端留痕：自愈失败候选回传 + 上报平台（报告页人工改库依据）。

留痕时机契约：仅 heal_element 返回 healed=False 且 candidates 非空时上报；
自愈成功/无候选分支返回结构不变（向后兼容），上报异常静默不阻断主流程。
"""
from pathlib import Path
from unittest.mock import MagicMock, patch

from ..self_healing import heal_element
from ..tools import PlatformClient, execute_case_with_healing


class TestHealElementCandidates:
    """heal_element 失败且候选非空分支：返回值带 top5 candidates（相似度降序）。"""

    def test_failure_branch_returns_candidates(self):
        """低置信度失败 → candidates 带 method/value/similarity，top5 截断 + 降序"""
        with patch('public.self_healing.find_candidates') as mock_find:
            mock_find.return_value = [
                {'element': MagicMock(), 'outer_html': h, 'tag': t, 'attributes': a}
                for h, t, a in [
                    ('<button id="a1">Login</button>', 'button', {'id': 'a1'}),
                    ('<button id="a2">Log</button>', 'button', {'id': 'a2'}),
                    ('<button id="a3">L</button>', 'button', {'id': 'a3'}),
                    ('<div id="a4">X</div>', 'div', {'id': 'a4'}),
                    ('<span>zzz</span>', 'span', {}),
                    ('<input type="text">', 'input', {'type': 'text'}),
                ]
            ]
            result = heal_element(
                MagicMock(), 1, MagicMock(), 'xpath', '//button',
                '<button id="login">Login</button>', threshold=0.95,
            )

        assert result['healed'] is False
        candidates = result['candidates']
        assert len(candidates) == 5  # 6 个候选截断为 top5
        for cand in candidates:
            assert cand['method'] in ('css selector', 'xpath')
            assert cand['value']
            assert 0.0 <= cand['similarity'] <= 1.0
        similarities = [c['similarity'] for c in candidates]
        assert similarities == sorted(similarities, reverse=True)
        # 最高相似候选（id=a1）按 _build_locator 规则生成 id 定位
        assert candidates[0]['method'] == 'css selector'
        assert candidates[0]['value'] == '#a1'

    def test_success_branch_has_no_candidates_key(self):
        """自愈成功分支返回结构不变（无 candidates 键，向后兼容）"""
        with patch('public.self_healing.find_candidates') as mock_find:
            mock_find.return_value = [{
                'element': MagicMock(),
                'outer_html': '<button id="login-btn">Login</button>',
                'tag': 'button',
                'attributes': {'id': 'login-btn'},
            }]
            result = heal_element(
                MagicMock(), 1, MagicMock(), 'xpath', '//button',
                '<button id="login">Login</button>', threshold=0.6,
            )

        assert result['healed'] is True
        assert 'candidates' not in result

    def test_no_candidates_branch_has_no_candidates_key(self):
        """未找到候选分支返回结构不变（无 candidates 键，向后兼容）"""
        with patch('public.self_healing.find_candidates', return_value=[]):
            result = heal_element(
                MagicMock(), 1, MagicMock(), 'xpath', '//button',
                '<button id="login">Login</button>',
            )
        assert result['healed'] is False
        assert 'candidates' not in result


class TestReportHealCandidates:
    """PlatformClient.report_heal_candidates：POST 封装照 self_heal 先例。"""

    def test_posts_payload(self):
        """走 /client/heal-candidates/ 接口，携带完整留痕字段与 Token 头"""
        client = PlatformClient('http://test.com', 'fake-token')
        candidates = [{'method': 'css selector', 'value': '#a1', 'similarity': 0.83}]
        with patch('requests.post') as mock_post:
            mock_post.return_value.status_code = 201
            client.report_heal_candidates(
                run_id=9, element_id=3,
                old_method='xpath', old_value='//button',
                candidates=candidates,
                screenshot_path='reports/run_9/screenshots/element_3_x.png',
            )
            assert mock_post.call_args.args[0] == 'http://test.com/api/v1/ui/client/heal-candidates/'
            assert mock_post.call_args.kwargs['json'] == {
                'run_id': 9, 'element_id': 3,
                'old_method': 'xpath', 'old_value': '//button',
                'candidates': candidates,
                'screenshot_path': 'reports/run_9/screenshots/element_3_x.png',
            }
            assert mock_post.call_args.kwargs['headers'] == {'X-Client-Token': 'fake-token'}

    def test_skip_without_run_id(self):
        """无 run_id 时跳过（留痕无法关联运行记录），不发请求"""
        client = PlatformClient('http://test.com', 'fake-token')
        with patch('requests.post') as mock_post:
            result = client.report_heal_candidates(
                run_id=None, element_id=3,
                old_method='xpath', old_value='//button', candidates=[],
            )
            assert result is None
            mock_post.assert_not_called()


class TestExecuteCaseHealReport:
    """execute_case_with_healing 自愈失败分支：候选 + 失败现场截图路径上报留痕。"""

    @staticmethod
    def _failing_page():
        """定位恒失败的页面 mock（nth 自链对齐 find_element 行为）"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = Exception('Element not found')
        return mock_page

    def test_reports_candidates_with_screenshot_path(self):
        """自愈失败且有候选 → 上报留痕，截图路径取该分支 capture_failure_screenshot 产出"""
        mock_page = self._failing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}
        candidates = [{'method': 'css selector', 'value': '#a1', 'similarity': 0.83}]
        shot = Path('reports/run_9/screenshots/element_1_x.png')

        with patch('public.tools.heal_element') as mock_heal, \
                patch('public.tools.capture_failure_screenshot', return_value=shot):
            mock_heal.return_value = {
                'healed': False, 'confidence': 0.3,
                'message': '置信度 0.30 低于阈值 0.70，需人工处理',
                'candidates': candidates,
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]',
                run_id=9, html_generator=MagicMock(), report_dir='reports',
            )

        assert result['success'] is False
        mock_client.report_heal_candidates.assert_called_once_with(
            run_id=9, element_id=1,
            old_method='xpath', old_value='//button[@id="login"]',
            candidates=candidates, screenshot_path=str(shot),
        )

    def test_report_exception_not_blocking(self):
        """上报异常静默（仅告警），主流程结果仍为 success=False 不抛出"""
        mock_page = self._failing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}
        mock_client.report_heal_candidates.side_effect = Exception('network down')

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': False, 'confidence': 0.3, 'message': '低置信度',
                'candidates': [{'method': 'css selector', 'value': '#a1', 'similarity': 0.83}],
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]', run_id=9,
            )

        assert result['success'] is False
        assert '低置信度' in result['error']

    def test_no_candidates_not_reported(self):
        """自愈失败但无候选（如缺快照/未找到候选）→ 不上报（零扰动存量）"""
        mock_page = self._failing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': False, 'confidence': 0.0, 'message': '未找到候选元素',
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]', run_id=9,
            )

        assert result['success'] is False
        mock_client.report_heal_candidates.assert_not_called()

    def test_no_run_id_not_reported(self):
        """无 run_id → 跳过上报（留痕无法关联运行记录）"""
        mock_page = self._failing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': False, 'confidence': 0.3, 'message': '低置信度',
                'candidates': [{'method': 'css selector', 'value': '#a1', 'similarity': 0.83}],
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]',
            )

        assert result['success'] is False
        mock_client.report_heal_candidates.assert_not_called()

    def test_healed_success_not_reported(self):
        """自愈成功（自动回写 + 重试）→ 不留痕不上报"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = [Exception('Element not found'), None]
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True, 'confidence': 0.85,
                'new_method': 'css selector', 'new_value': '#login-btn',
                'element_id': 1,
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]', run_id=9,
            )

        assert result['success'] is True
        assert result['healed'] is True
        mock_client.report_heal_candidates.assert_not_called()

    def test_fallback_capture_without_html_generator(self):
        """生成脚本 healed_* 通路（无 html_generator/report_dir）→ 按 run_id 推导默认目录兜底截图，
        截图路径随留痕上报（BR-2 失败现场必在案）。"""
        mock_page = self._failing_page()
        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}
        candidates = [{'method': 'css selector', 'value': '#a1', 'similarity': 0.83}]
        shot = Path('reports/run_9/screenshots/element_1_fallback.png')

        with patch('public.tools.heal_element') as mock_heal, \
                patch('public.tools.capture_failure_screenshot', return_value=shot) as mock_cap:
            mock_heal.return_value = {
                'healed': False, 'confidence': 0.3,
                'message': '置信度低于阈值', 'candidates': candidates,
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]',
                run_id=9,  # 无 html_generator/report_dir（生成脚本 healed_* 通路形态）
            )

        assert result['success'] is False
        # 兜底截图被调用且 run_id 透传
        _, kw = mock_cap.call_args
        assert kw.get('run_id') == 9
        mock_client.report_heal_candidates.assert_called_once_with(
            run_id=9, element_id=1,
            old_method='xpath', old_value='//button[@id="login"]',
            candidates=candidates, screenshot_path=str(shot),
        )
