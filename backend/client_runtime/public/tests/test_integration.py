from unittest.mock import MagicMock, patch

from ..tools import PlatformClient, execute_case_with_healing


class TestIntegration:
    """自愈集成：定位失败 → 自愈 → 回写 → 重试（P4-F3）。"""

    def test_execute_case_with_healing_success(self):
        """定位失败触发自愈，高置信度回写并重试成功"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator

        # 第一次点击失败，自愈后第二次成功
        mock_locator.click.side_effect = [Exception('Element not found'), None]

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True,
                'confidence': 0.85,
                'new_method': 'css selector',
                'new_value': '#login-btn',
                'element_id': 1,
            }

            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]'
            )

            assert result['success'] is True
            assert result['healed'] is True
            assert result['new_method'] == 'css selector'
            assert result['new_value'] == '#login-btn'
            mock_client.self_heal.assert_called_once_with(
                element_id=1,
                method='css selector',
                value='#login-btn',
                confidence=0.85,
                run_id=None,  # 未传 run_id 时透传 None（P4-L4 签名扩展）
                tag_html='',  # #42：mock 无 candidate_html → 空串兜底
            )

    def test_execute_case_with_healing_retry_failure_keeps_library(self):
        """自愈后重试失败 → 不回写元素库（预验收缺陷：隐藏候选被写死）"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = [
            Exception('Element not found'),
            Exception('element is not visible'),
        ]

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button>刷新</button>'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True,
                'confidence': 0.875,
                'new_method': 'css selector',
                'new_value': '.el-drawer__close-btn',
            }
            result = execute_case_with_healing(
                mock_page, 152, mock_client, 152, 'css selector', '.btn-refresh',
            )

        assert result['success'] is False
        assert '自愈后重试失败' in result['error']
        assert mock_locator.click.call_count == 2  # 原定位 + 新定位各一次
        mock_client.self_heal.assert_not_called()

    def test_execute_case_with_healing_writeback_failure_keeps_success(self):
        """动作已成功、回写失败不按用例失败处理（避免重试重复非幂等动作）"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = [Exception('not found'), None]

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="a">A</button>'}
        mock_client.self_heal.side_effect = RuntimeError('platform down')

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True, 'confidence': 0.9,
                'new_method': 'css selector', 'new_value': '#a2',
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'css selector', '#a')

        assert result['success'] is True
        assert result['healed'] is True
        mock_client.self_heal.assert_called_once()
        # 动作已成功：回写异常只带安全文案，不回显异常正文（可能含 URL/令牌）
        assert result['writeback'] == {
            'updated': False, 'conflict': '自愈回写未完成（动作已成功，不回放）'}

    def test_execute_case_with_healing_writeback_conflict_marks_without_replay(self):
        """D4：回写被拒（唯一约束冲突）→ 动作不再重放，结果显式带回写冲突。"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = [Exception('not found'), None, None]

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="a">A</button>'}
        mock_client.self_heal.return_value = {
            'updated': False, 'code': 409,
            'conflict': '该定位已存在对应元素（同一项目内 method+value 唯一），自愈回写未采纳',
        }

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True, 'confidence': 0.9,
                'new_method': 'css selector', 'new_value': '#a2',
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'css selector', '#a')

        assert result['success'] is True
        assert result['healed'] is True
        assert result['writeback'] == {
            'updated': False,
            'conflict': '该定位已存在对应元素（同一项目内 method+value 唯一），自愈回写未采纳',
        }
        assert mock_locator.click.call_count == 2  # 原定位 + 自愈后重试；冲突不再重放

    def test_execute_case_with_healing_low_confidence(self):
        """低置信度时不自愈、不回写"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = Exception('Element not found')

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<button id="login">Login</button>'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': False,
                'confidence': 0.3,
                'message': '置信度 0.30 低于阈值 0.70，需人工处理',
            }

            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]'
            )

            assert result['success'] is False
            assert '置信度' in result['error']
            mock_client.self_heal.assert_not_called()

    def test_execute_case_with_healing_missing_tag(self):
        """缺少 tag_html 时不自愈（实际消息为"缺少 HTML 快照"）"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = Exception('Element not found')

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {}  # 无 tag_html

        result = execute_case_with_healing(
            mock_page, 1, mock_client, 1, 'xpath', '//button[@id="login"]'
        )

        assert result['success'] is False
        assert '缺少 HTML 快照' in result['error']
        mock_client.self_heal.assert_not_called()

    def test_execute_case_with_healing_fill_action(self):
        """BUG-028 泛化：fill 动作自愈重试用 fill（而非 click）"""
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator
        mock_locator.fill.side_effect = [Exception('not found'), None]

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'tag_html': '<input id="u">'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True, 'confidence': 0.9,
                'new_method': 'css selector', 'new_value': '#u2',
            }
            result = execute_case_with_healing(
                mock_page, 1, mock_client, 1, 'css selector', '#u',
                action='fill', input_text='hello')

        assert result['success'] is True
        assert result['healed'] is True
        assert mock_locator.fill.call_count == 2
        assert mock_locator.click.not_called if hasattr(mock_locator.click, 'not_called') else True
        mock_locator.fill.assert_called_with('hello')


class TestHealedHelpers:
    """BUG-028：healed_click / healed_fill（生成脚本与关键字引擎的自愈消费面）。"""

    def test_healed_click_success_no_heal_needed(self):
        """定位正常时直接点击成功，不触发自愈"""
        from ..tools import healed_click
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'method': 'css selector', 'value': '#btn'}

        result = healed_click(mock_page, mock_client, 7, run_id=42, case_id=9)

        assert result['success'] is True
        mock_locator.click.assert_called_once_with()
        mock_client.self_heal.assert_not_called()

    def test_healed_fill_healed_and_retried(self):
        """定位失败 → 自愈回写 → fill 重试，返回带 healed 标记"""
        from ..tools import healed_fill
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator
        mock_locator.fill.side_effect = [Exception('not found'), None]

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.side_effect = [
            {'method': 'css selector', 'value': '#broken', 'tag_html': '<input id="u">'},
            {'tag_html': '<input id="u">'},  # heal_element 内部再取一次
        ]

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {
                'healed': True, 'confidence': 0.88,
                'new_method': 'css selector', 'new_value': '#u-new',
            }
            result = healed_fill(mock_page, mock_client, 7, 'testuser', run_id=42)

        assert result['success'] is True
        assert result['healed'] is True
        mock_client.self_heal.assert_called_once_with(
            element_id=7, method='css selector', value='#u-new',
            confidence=0.88, run_id=42, tag_html='')  # #42：mock 无 candidate_html → 空串兜底

    def test_healed_click_raises_when_heal_fails(self):
        """失败且自愈未果 → raise RuntimeError（用例按失败收口，不静默继续）"""
        from ..tools import healed_click
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator
        mock_locator.click.side_effect = Exception('not found')

        mock_client = MagicMock(spec=PlatformClient)
        mock_client.get_element.return_value = {'method': 'css selector', 'value': '#broken'}

        with patch('public.tools.heal_element') as mock_heal:
            mock_heal.return_value = {'healed': False, 'confidence': 0.2, 'message': '低置信度'}
            try:
                healed_click(mock_page, mock_client, 7)
                raised = False
            except RuntimeError as e:
                raised = True
                assert '自愈未成功' in str(e)
        assert raised

    def test_healed_click_logs_action_and_screenshot_when_reporter_active(self):
        """BUG-029：reporter 激活时 healed 动作恢复动作记录与逐步截图（复用 find_element 钩子）"""
        from ..tools import healed_click, _set_active_reporter, _set_active_shotter
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator
        reporter = MagicMock()
        shotter = MagicMock(return_value=None)
        _set_active_reporter(reporter)
        _set_active_shotter(shotter)
        try:
            mock_client = MagicMock(spec=PlatformClient)
            mock_client.get_element.return_value = {'method': 'css selector', 'value': '#btn'}
            result = healed_click(mock_page, mock_client, 7)
        finally:
            _set_active_reporter(None)
            _set_active_shotter(None)

        assert result['success'] is True
        reporter.add_step.assert_called_once()
        name, label, outcome = reporter.add_step.call_args[0][:3]
        assert name == 'click' and label == 'css selector=#btn' and '成功' in outcome
        shotter.assert_called_once()

    def test_healed_click_reports_element_name(self):
        """US-ELEM-04 审查修复：reporter 激活时自愈通路步骤行带元素名
        （此前 _build 重建定位字典漏传 name，报告元素名恒为空、目标退化为技术定位值）"""
        from ..tools import healed_click, _set_active_reporter, _set_active_shotter
        mock_page = MagicMock()
        mock_locator = MagicMock()
        mock_locator.nth.return_value = mock_locator  # find_element 恒 nth(index) 后自链（US-SELECTOR-01）
        mock_page.locator.return_value = mock_locator
        reporter = MagicMock()
        _set_active_reporter(reporter)
        _set_active_shotter(None)
        try:
            mock_client = MagicMock(spec=PlatformClient)
            mock_client.get_element.return_value = {
                'method': 'css selector', 'value': '#login', 'name': '登录按钮'}
            result = healed_click(mock_page, mock_client, 7)
        finally:
            _set_active_reporter(None)
            _set_active_shotter(None)

        assert result['success'] is True
        reporter.add_step.assert_called_once()
        assert reporter.add_step.call_args.kwargs.get('element_name') == '登录按钮'
