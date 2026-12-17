"""issue #16 回放端拖拽坐标落点测试。

覆盖：drag_element 带 drop_position（bounding_box → down/move/up 坐标断言）、
缺省走 drag_to、容器无 box 报错；find_element xpath SVG 命名空间预处理。
"""
from unittest.mock import MagicMock, patch

import pytest

from .. import tools
from ..tools import drag_element, find_element


def teardown_function():
    tools._ACTIVE_REPORTER = None
    tools._ACTIVE_SHOTTER = None


def test_drag_with_drop_position_coordinates():
    """百分比落点 → target_position 像素偏移 = 宽高 × 百分比（走 drag_to 协议，HTML5 DnD 可触发）"""
    page = MagicMock(name='page')
    page.evaluate.side_effect = [0, 1]  # dragstart 计数：拖拽前 0 → 拖拽后 1（已发起）
    src = MagicMock(name='src')
    tgt = MagicMock(name='tgt')
    tgt.bounding_box.return_value = {'x': 100, 'y': 50, 'width': 400, 'height': 200}
    with patch('public.tools.find_element', side_effect=[src, tgt]):
        drag_element(page, {'method': 'css selector', 'value': '#chip'},
                     {'method': 'css selector', 'value': 'svg.moc-canvas-svg'},
                     {'x_percent': '50.00', 'y_percent': '25.00'})
    src.drag_to.assert_called_once_with(
        tgt, target_position={'x': 200.0, 'y': 50.0})  # 400×50%, 200×25%
    page.mouse.down.assert_not_called()
    # 报告202根因修复：拖拽前源/目标各自滚入视口（防 drag_to 途中滚动掐断拖拽发起）
    src.scroll_into_view_if_needed.assert_called_once()
    tgt.scroll_into_view_if_needed.assert_called_once()


def test_drag_without_drop_position_uses_drag_to():
    page = MagicMock(name='page')
    page.evaluate.side_effect = [0, 1]
    src, tgt = MagicMock(name='src'), MagicMock(name='tgt')
    with patch('public.tools.find_element', side_effect=[src, tgt]):
        drag_element(page, {'method': 'css selector', 'value': '#a'},
                     {'method': 'css selector', 'value': '#b'})
    src.drag_to.assert_called_once_with(tgt)
    page.mouse.down.assert_not_called()


def test_drag_position_no_box_raises():
    page = MagicMock(name='page')
    page.evaluate.return_value = 0  # 仅基线一次调用（无 box 先报错，走不到拖拽后校验）
    src = MagicMock(name='src')
    tgt = MagicMock(name='tgt')
    tgt.bounding_box.return_value = None
    with patch('public.tools.find_element', side_effect=[src, tgt]):
        with pytest.raises(RuntimeError, match='拖拽目标容器不可见'):
            drag_element(page, {'method': 'css selector', 'value': '#chip'},
                         {'method': 'css selector', 'value': 'svg.x'},
                         {'x_percent': '50', 'y_percent': '50'})


class TestDragStartVerification:
    """报告202根因兜底：HTML5 拖拽 dragstart 未触发（静默假成功）→ 大声报错。"""

    def test_no_dragstart_raises(self):
        page = MagicMock(name='page')
        page.evaluate.side_effect = [0, 0]  # 计数未增 = dragstart 从未触发
        src = MagicMock(name='src')
        src.evaluate.return_value = True  # draggable=true（HTML5 拖拽）
        tgt = MagicMock(name='tgt')
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            with pytest.raises(RuntimeError, match='拖拽未触发 dragstart'):
                drag_element(page, {'method': 'css selector', 'value': '#chip'},
                             {'method': 'css selector', 'value': 'svg.x'})

    def test_non_html5_drag_skips_check(self):
        """源元素无 draggable（mousedown 系拖拽，如 Canvas）→ 无 dragstart 概念，跳过校验"""
        page = MagicMock(name='page')
        src = MagicMock(name='src')
        src.evaluate.return_value = False
        tgt = MagicMock(name='tgt')
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            assert drag_element(page, {'method': 'css selector', 'value': '#cv'},
                                {'method': 'css selector', 'value': '#zone'}) is True
        page.evaluate.assert_not_called()  # 不读计数、不校验

    def test_counter_absent_skips_check(self):
        """页面无 __pwDragCount 注入（非 create_page 创建）→ 跳过校验（保持旧行为）"""
        page = MagicMock(name='page')
        page.evaluate.return_value = -1  # typeof 不为 number 的哨兵
        src = MagicMock(name='src')
        src.evaluate.return_value = True
        tgt = MagicMock(name='tgt')
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            assert drag_element(page, {'method': 'css selector', 'value': '#chip'},
                                {'method': 'css selector', 'value': 'svg.x'}) is True


class TestDragSequence103:
    """issue #103：非 HTML5 源按 raw mouse 分步拖拽（mousemove 增量绘制才认得出连线）。"""

    def _boxes(self, src, tgt):
        src.bounding_box.return_value = {'x': 10, 'y': 20, 'width': 100, 'height': 40}
        tgt.bounding_box.return_value = {'x': 300, 'y': 200, 'width': 200, 'height': 100}

    def test_non_html5_uses_stepwise_mouse_sequence(self):
        page = MagicMock(name='page')
        src = MagicMock(name='src')
        src.evaluate.return_value = False  # 自绘源（无 draggable）→ 分步序列
        tgt = MagicMock(name='tgt')
        self._boxes(src, tgt)
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            assert drag_element(page, {'method': 'xpath', 'value': '//circle'},
                                {'method': 'css selector', 'value': 'svg.canvas'},
                                {'x_percent': '50', 'y_percent': '50'}) is True

        src.drag_to.assert_not_called()
        page.mouse.down.assert_called_once()
        page.mouse.up.assert_called_once()
        moves = [c.args for c in page.mouse.move.call_args_list]
        assert moves[0] == (60.0, 40.0)  # 源中心 hover
        assert moves[-1] == (400.0, 250.0)  # 落点双发（tgt 300+200×50%, 200+100×50%）
        assert moves[-2] == (400.0, 250.0)
        assert len(moves) == 1 + tools._DRAG_STEPS + 2
        # 分步 move 线性插值（首步在源与落点之间，非一步跳变）
        assert 60.0 < moves[1][0] < 400.0
        delays = [c.args[0] for c in page.wait_for_timeout.call_args_list]
        assert delays.count(tools._DRAG_STEP_DELAY_MS) == tools._DRAG_STEPS
        assert tools._DRAG_SETTLE_MS in delays

    def test_non_html5_annotation_hints_content_assertion(self):
        page = MagicMock(name='page')
        src = MagicMock(name='src')
        src.evaluate.return_value = False
        tgt = MagicMock(name='tgt')
        self._boxes(src, tgt)
        reporter = MagicMock(name='reporter')
        tools._ACTIVE_REPORTER = reporter
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            drag_element(page, {'method': 'xpath', 'value': '//circle'},
                         {'method': 'css selector', 'value': 'svg.canvas'},
                         {'x_percent': '50', 'y_percent': '50'})
        detail = reporter.add_step.call_args.args[2]
        assert '分步拖拽' in detail
        assert 'assert_count' in detail

    def test_html5_source_still_drag_to(self):
        page = MagicMock(name='page')
        page.evaluate.side_effect = [0, 1]
        src = MagicMock(name='src')
        src.evaluate.return_value = True
        tgt = MagicMock(name='tgt')
        self._boxes(src, tgt)
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            drag_element(page, {'method': 'css selector', 'value': '#chip'},
                         {'method': 'css selector', 'value': '#zone'},
                         {'x_percent': '25', 'y_percent': '50'})
        src.drag_to.assert_called_once_with(tgt, target_position={'x': 50.0, 'y': 50.0})
        page.mouse.down.assert_not_called()

    def test_html5_drag_to_failure_falls_back_to_sequence_without_count_check(self):
        page = MagicMock(name='page')
        page.evaluate.return_value = 0  # 基线计数；回退序列后不再校验（raw 不产生 dragstart）
        src = MagicMock(name='src')
        src.evaluate.return_value = True
        src.drag_to.side_effect = RuntimeError('drag protocol failed')
        tgt = MagicMock(name='tgt')
        self._boxes(src, tgt)
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            assert drag_element(page, {'method': 'css selector', 'value': '#chip'},
                                {'method': 'css selector', 'value': '#zone'},
                                {'x_percent': '50', 'y_percent': '50'}) is True
        page.mouse.down.assert_called_once()
        assert page.mouse.up.call_count >= 1
        # 拖拽后计数校验不执行（仅基线一次 evaluate）
        assert page.evaluate.call_count == 1


    def test_source_out_of_viewport_raises(self):
        """#103 复测：长页先滚目标导致源出视口 → 显式失败（raw mouse 在负坐标不产生事件）"""
        page = MagicMock(name='page')
        page.viewport_size = {'width': 1280, 'height': 800}
        src = MagicMock(name='src')
        src.evaluate.return_value = False
        src.bounding_box.return_value = {'x': 40, 'y': -2060, 'width': 16, 'height': 16}
        tgt = MagicMock(name='tgt')
        tgt.bounding_box.return_value = {'x': 0, 'y': 300, 'width': 500, 'height': 220}
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            with pytest.raises(RuntimeError, match='拖拽源不在视口内'):
                drag_element(page, {'method': 'css selector', 'value': '#node'},
                             {'method': 'css selector', 'value': 'svg'},
                             {'x_percent': '80', 'y_percent': '80'})
        page.mouse.down.assert_not_called()

    def test_drop_point_out_of_viewport_raises(self):
        page = MagicMock(name='page')
        page.viewport_size = {'width': 800, 'height': 600}
        src = MagicMock(name='src')
        src.evaluate.return_value = False
        src.bounding_box.return_value = {'x': 40, 'y': 40, 'width': 16, 'height': 16}
        tgt = MagicMock(name='tgt')
        tgt.bounding_box.return_value = {'x': 700, 'y': 500, 'width': 400, 'height': 400}
        with patch('public.tools.find_element', side_effect=[src, tgt]):
            with pytest.raises(RuntimeError, match='拖拽落点超出视口'):
                drag_element(page, {'method': 'css selector', 'value': '#node'},
                             {'method': 'css selector', 'value': 'svg'},
                             {'x_percent': '100', 'y_percent': '100'})


class TestXpathSvgNamespace:
    """find_element xpath 预处理：裸标签 → local-name() 等价；复杂式不动。"""

    def _page(self):
        page = MagicMock(name='page')
        page.locator.return_value.nth.return_value = MagicMock(name='loc')
        return page

    def test_bare_tag_converted(self):
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': '//rect[1]'})
        page.locator.assert_called_once_with('xpath=//*[local-name()="rect"][1]')

    def test_bare_tag_no_index_converted(self):
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': '//circle'})
        page.locator.assert_called_once_with('xpath=//*[local-name()="circle"]')

    def test_complex_xpath_untouched(self):
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': "//div[@class='a']"})
        page.locator.assert_called_once_with("xpath=//div[@class='a']")

    def test_star_xpath_untouched(self):
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': '//*[local-name()="rect"][1]'})
        page.locator.assert_called_once_with('xpath=//*[local-name()="rect"][1]')

    def test_paren_doc_index_converted(self):
        """文档级序号括号形式（issue #21 getXPath 序号兜底产出）：(//tag)[N] → (//*[local-name()="tag"])[N]"""
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': '(//svg)[3]'})
        page.locator.assert_called_once_with('xpath=(//*[local-name()="svg"])[3]')

    def test_paren_doc_index_no_index_untouched(self):
        """括号内带谓语的复杂路径不转换"""
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': '(//div[@id="app"]//span)[2]'})
        page.locator.assert_called_once_with('xpath=(//div[@id="app"]//span)[2]')

    def test_svg_predicate_form_converted(self):
        """issue #31：SVG 族带谓语形式同步转换（此前漏转，回放恒 0 命中）"""
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': "//svg[contains(.,'数据库')]"})
        page.locator.assert_called_once_with(
            "xpath=//*[local-name()=\"svg\"][contains(.,'数据库')]")

    def test_svg_predicate_paren_index_converted(self):
        """issue #31：括号+谓语+文档级序号形式（用户实测可用定位）同步转换"""
        page = self._page()
        find_element(page, {'method': 'xpath',
                            'value': "(//svg[contains(.,'数据库')])[1]"})
        page.locator.assert_called_once_with(
            "xpath=(//*[local-name()=\"svg\"][contains(.,'数据库')])[1]")

    def test_svg_fulltext_predicate_converted(self):
        """issue #31：normalize-space 全文谓语形式转换（内容谓语，非位置谓语）"""
        page = self._page()
        find_element(page, {'method': 'xpath',
                            'value': "//svg[normalize-space(.)='输出']"})
        page.locator.assert_called_once_with(
            "xpath=//*[local-name()=\"svg\"][normalize-space(.)='输出']")

    def test_html_tag_predicate_untouched(self):
        """HTML 标签谓语形式保持「复杂式不动」（零回归：既有 pin 语义不变）"""
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': "//div[@class='a']"})
        page.locator.assert_called_once_with("xpath=//div[@class='a']")

    def test_svg_position_predicate_still_bare_branch(self):
        """纯数字位置谓语仍走 bare 支（既有语义不变）"""
        page = self._page()
        find_element(page, {'method': 'xpath', 'value': '//svg[1]'})
        page.locator.assert_called_once_with('xpath=//*[local-name()="svg"][1]')
