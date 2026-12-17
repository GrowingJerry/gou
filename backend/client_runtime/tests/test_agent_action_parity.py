"""#92 一期：Agent 通道动作覆盖与本地执行器同源（tools 工具库）的单元验收。

不启浏览器：tools_mod 各动作函数经 monkeypatch 替换、page 用 MagicMock，
只验证动作 → 工具库调用的参数映射与失败收口；真实浏览器链路见
tests/test_agent_browser_real.py（默认 skip）。
"""
import hashlib
import queue
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_runtime import browser as browser_module  # noqa: E402
from agent_runtime.browser import BrowserSession  # noqa: E402
from agent_runtime.file_channel import FileChannelError  # noqa: E402


def _session(file_channel=None):
    return BrowserSession(
        lambda *args: None, lambda *args: None, lambda *args: None,
        file_channel=file_channel)


def _page():
    page = MagicMock(name='page')
    page.is_closed.return_value = False
    return page


def _command(action):
    return {'action': action, 'event': MagicMock(), 'result': None, 'cancelled': False}


def _browser():
    browser = MagicMock(name='browser')
    browser.is_connected.return_value = True
    return browser


class _StubFileChannel:
    def __init__(self, files=None, max_file_bytes=0):
        self.files = dict(files or {})
        self.max_file_bytes = max_file_bytes
        self.url_requests = []
        self.fetched = []
        self.uploads = []
        self.upload_error = None
        self.fetch_error = None

    def request_download_urls(self, filenames):
        self.url_requests.append(list(filenames))
        results = []
        missing = []
        for filename in filenames:
            ok = filename in self.files
            if not ok:
                missing.append(filename)
            results.append({
                'filename': filename,
                'ok': ok,
                'url': f'/download/{filename}' if ok else '',
                'expires_in': 60,
            })
        return {'results': results, 'missing': missing}

    def fetch_file(self, filename, url, dest_dir):
        if self.fetch_error is not None:
            raise self.fetch_error
        data = self.files[filename]
        path = Path(dest_dir) / filename
        path.write_bytes(data)
        self.fetched.append({'filename': filename, 'url': url, 'path': path})
        return {
            'path': str(path),
            'size': len(data),
            'sha256': hashlib.sha256(data).hexdigest(),
        }

    def upload_artifact(self, path, filename=None, session_id=None, size=None,
                        sha256=None, skipped=False, reason=''):
        if self.upload_error is not None:
            raise self.upload_error
        data = Path(path).read_bytes() if path is not None else b''
        metadata = {
            'filename': filename,
            'session_id': session_id,
            'size': size if size is not None else len(data),
            'sha256': sha256 or hashlib.sha256(data).hexdigest(),
            'skipped': skipped,
            'reason': reason,
        }
        self.uploads.append(metadata)
        return dict(metadata, artifact_ref=f'downloads/{session_id or 0}/{filename}')


class _FakeDownload:
    def __init__(self, filename, content):
        self.suggested_filename = filename
        self._content = content
        self.saved_path = None

    def save_as(self, path):
        self.saved_path = Path(path)
        self.saved_path.write_bytes(self._content)


class _DownloadInfo:
    def __init__(self, download):
        self.value = download


class _ExpectDownload:
    def __init__(self, download, **kwargs):
        self._download = download
        self.timeout = kwargs.get('timeout')

    def __enter__(self):
        return _DownloadInfo(self._download)

    def __exit__(self, *args):
        return False


def _page_with_download(filename, content):
    page = _page()
    download = _FakeDownload(filename, content)
    page.expect_download.return_value = _ExpectDownload(download)
    return page, download


def test_assert_text_passes_normalized_elem_and_expected(monkeypatch):
    calls = []
    monkeypatch.setattr(
        browser_module.tools_mod, 'assert_text',
        lambda page, elem, expected: calls.append((page, elem, expected)))
    page = _page()

    result = _session()._perform_action(page, {
        'action': 'assert_text', 'method': 'css selector', 'value': '#result',
        'elem_index': 2, 'input_value': 'clicked',
    })

    assert result == {'ok': True}
    # b26ce15（#111）起 elem 字典随 extra 透传断言等待配置，测试按当前契约断言
    assert calls == [(
        page,
        {'method': 'css selector', 'value': '#result', 'elem_index': 2,
         'frame_chain': [], 'locators': [], 'extra': {}},
        'clicked',
    )]
    page.locator.assert_not_called()


def test_assert_expected_falls_back_to_expected_and_text_keys(monkeypatch):
    texts = []
    monkeypatch.setattr(browser_module.tools_mod, 'assert_text',
                        lambda page, elem, expected: texts.append(expected))
    session = _session()

    session._perform_action(_page(), {
        'action': 'assert_text', 'selector': '#a', 'expected': 'Ready',
    })
    session._perform_action(_page(), {
        'action': 'assert_text', 'selector': '#b', 'text': '完成',
    })

    assert texts == ['Ready', '完成']


def test_assert_visible_and_count_call_tools(monkeypatch):
    visible_calls = []
    count_calls = []
    monkeypatch.setattr(browser_module.tools_mod, 'assert_visible',
                        lambda page, elem: visible_calls.append(elem))
    monkeypatch.setattr(browser_module.tools_mod, 'assert_count',
                        lambda page, elem, expected: count_calls.append((elem, expected)))
    session = _session()
    page = _page()

    assert session._perform_action(page, {
        'action': 'assert_visible', 'selector': '#box',
    }) == {'ok': True}
    assert session._perform_action(page, {
        'action': 'assert_count', 'selector': '.item', 'expected': '3',
    }) == {'ok': True}
    # 期望数量缺失/非法退 1（同本地执行器口径）
    assert session._perform_action(page, {
        'action': 'assert_count', 'selector': '.item',
    }) == {'ok': True}
    assert session._perform_action(page, {
        'action': 'assert_count', 'selector': '.item', 'input_value': 'many',
    }) == {'ok': True}

    visible_elem = {'method': 'css selector', 'value': '#box', 'elem_index': 0,
                    'frame_chain': [], 'locators': [], 'extra': {}}
    assert visible_calls == [visible_elem]
    count_elem = {'method': 'css selector', 'value': '.item', 'elem_index': 0,
                  'frame_chain': [], 'locators': [], 'extra': {}}
    assert count_calls == [
        (count_elem, 3),
        (count_elem, 1),
        (count_elem, 1),
    ]


@pytest.mark.parametrize('action_name', ['assert_text', 'assert_visible', 'assert_count'])
def test_assert_failures_are_reported_as_assert_failed(monkeypatch, action_name):
    def fail(*args, **kwargs):
        raise AssertionError('期望包含「clicked」，实际「idle」')

    monkeypatch.setattr(browser_module.tools_mod, action_name, fail)

    result = _session()._perform_action(_page(), {
        'action': action_name, 'selector': '#result', 'input_value': '1',
    })

    assert result == {
        'ok': False, 'code': 'assert_failed',
        'error': '期望包含「clicked」，实际「idle」',
        'message': '期望包含「clicked」，实际「idle」',
    }


def test_assert_text_without_expected_raises(monkeypatch):
    monkeypatch.setattr(browser_module.tools_mod, 'assert_text',
                        lambda *args: pytest.fail('缺少期望值时不应调用工具库'))

    with pytest.raises(ValueError):
        _session()._perform_action(_page(), {'action': 'assert_text', 'selector': '#result'})


def test_drag_maps_extra_target_and_drop_position(monkeypatch):
    calls = []
    monkeypatch.setattr(
        browser_module.tools_mod, 'drag_element',
        lambda page, elem, target, drop_position=None: calls.append(
            (page, elem, target, drop_position)))
    page = _page()

    result = _session()._perform_action(page, {
        'action': 'drag', 'method': 'css selector', 'value': '#src', 'elem_index': 1,
        'extra': {
            'target_method': 'id', 'target_value': 'drop-zone', 'target_elem_index': 2,
            'drop_position': {'x_percent': 50, 'y_percent': 50},
        },
    })

    assert result == {'ok': True}
    assert calls == [(
        page,
        {'method': 'css selector', 'value': '#src', 'elem_index': 1,
         'frame_chain': [], 'locators': [],
         'extra': {
             'target_method': 'id', 'target_value': 'drop-zone',
             'target_elem_index': 2,
             'drop_position': {'x_percent': 50, 'y_percent': 50}}},
        {'method': 'id', 'value': 'drop-zone', 'elem_index': 2},
        {'x_percent': 50, 'y_percent': 50},
    )]


def test_drag_reads_top_level_target_and_requires_target(monkeypatch):
    calls = []
    monkeypatch.setattr(
        browser_module.tools_mod, 'drag_element',
        lambda page, elem, target, drop_position=None: calls.append((target, drop_position)))
    session = _session()

    assert session._perform_action(_page(), {
        'action': 'drag', 'selector': '#src',
        'target_method': 'text', 'target_value': '放置区',
    }) == {'ok': True}
    assert calls == [({'method': 'text', 'value': '放置区', 'elem_index': 0}, None)]

    with pytest.raises(ValueError):
        session._perform_action(_page(), {'action': 'drag', 'selector': '#src'})


def test_drag_target_frame_chain_reaches_tool_target(monkeypatch):
    calls = []
    monkeypatch.setattr(
        browser_module.tools_mod, 'drag_element',
        lambda page, elem, target, drop_position=None: calls.append(target))
    session = _session()
    page = _page()

    assert session._perform_action(page, {
        'action': 'drag', 'selector': '#src',
        'extra': {'target_value': '#inner-drop', 'target_frame_chain': ['iframe#editor']},
    }) == {'ok': True}
    assert calls == [{
        'method': 'css selector', 'value': '#inner-drop', 'elem_index': 0,
        'frame_chain': ['iframe#editor'],
    }]

    # 顶层 target_frame_chain 同口径（无 extra 包裹的 Agent 动作）
    assert session._perform_action(page, {
        'action': 'drag', 'selector': '#src',
        'target_value': '#inner-drop', 'target_frame_chain': ['iframe#editor'],
    }) == {'ok': True}
    assert calls[-1] == {
        'method': 'css selector', 'value': '#inner-drop', 'elem_index': 0,
        'frame_chain': ['iframe#editor'],
    }

    # 无 target_frame_chain 时目标 dict 不带 frame_chain（既有形态不变）
    assert session._perform_action(page, {
        'action': 'drag', 'selector': '#src', 'extra': {'target_value': '#drop-zone'},
    }) == {'ok': True}
    assert calls[-1] == {'method': 'css selector', 'value': '#drop-zone', 'elem_index': 0}


def test_switch_tab_returns_next_page_and_command_strips_it(monkeypatch):
    target_page = MagicMock(name='target_page')
    switch_calls = []
    monkeypatch.setattr(
        browser_module.tools_mod, 'switch_tab',
        lambda page, tab_id: switch_calls.append(tab_id) or target_page)
    session = _session()
    page = _page()

    assert session._perform_action(page, {
        'action': 'switch_tab', 'extra': {'tab_id': 'tab_2'},
    }) == {'ok': True, '_next_page': target_page}
    assert switch_calls == ['tab_2']

    commands = queue.Queue()
    command = _command({'action': 'switch_tab'})
    commands.put(command)

    returned_page = session._run_next_command(
        _browser(), page, commands, mark_crashed=lambda *args: None)

    assert returned_page is target_page
    # _next_page 不可序列化，必须在唤醒调用方前摘除，不得流入 action_result
    assert command['result'] == {'ok': True}
    command['event'].set.assert_called_once_with()
    assert switch_calls == ['tab_2', 'tab_1']


def test_run_next_command_without_switch_tab_returns_none():
    session = _session()
    page = _page()
    commands = queue.Queue()
    command = _command({'action': 'wait', 'ms': 0})
    commands.put(command)

    returned_page = session._run_next_command(
        _browser(), page, commands, mark_crashed=lambda *args: None)

    assert returned_page is None
    assert command['result'] == {'ok': True}
    command['event'].set.assert_called_once_with()


@pytest.mark.parametrize(('action', 'name', 'args', 'kwargs'), [
    ({'action': 'click'}, 'click', (), {}),
    ({'action': 'dblclick'}, 'dblclick', (), {}),
    ({'action': 'contextmenu'}, 'click', (), {'button': 'right'}),
    ({'action': 'fill', 'input_value': 'agent'}, 'fill', ('agent',), {}),
    ({'action': 'hover'}, 'hover', (), {}),
])
def test_frame_chain_actions_use_tool_find_element(monkeypatch, action, name, args, kwargs):
    locator = MagicMock(name='frame_locator')
    find_calls = []

    def find_element(page, elem):
        find_calls.append(elem)
        return locator

    monkeypatch.setattr(browser_module.tools_mod, 'find_element', find_element)
    page = _page()
    action = dict(action, method='css selector', value='#inner', elem_index=1,
                  extra={'frame_chain': ['iframe#frame']})

    assert _session()._perform_action(page, action) == {'ok': True}

    getattr(locator, name).assert_called_once_with(*args, **kwargs)
    page.locator.assert_not_called()
    assert find_calls == [{
        'method': 'css selector', 'value': '#inner', 'elem_index': 1,
        'frame_chain': ['iframe#frame'], 'locators': [],
        'extra': {'frame_chain': ['iframe#frame']},
    }]


def test_click_without_frame_chain_keeps_local_locator(monkeypatch):
    find_calls = []
    monkeypatch.setattr(browser_module.tools_mod, 'find_element',
                        lambda page, elem: find_calls.append(elem))
    page = _page()
    locator = page.locator.return_value.nth.return_value

    assert _session()._perform_action(page, {
        'action': 'click', 'selector': '#save',
    }) == {'ok': True}

    page.locator.assert_called_once_with('#save')
    locator.click.assert_called_once_with()
    assert find_calls == []


def test_form_semantic_locator_mappings():
    page = _page()
    BrowserSession._locator(page, {'method': 'placeholder', 'value': '请输入用户名'})
    page.get_by_placeholder.assert_called_once_with('请输入用户名', exact=True)
    BrowserSession._locator(page, {'method': 'label', 'value': '用户名'})
    page.get_by_label.assert_called_once_with('用户名', exact=True)


def test_select_option_maps_to_select_option_smart(monkeypatch):
    """#109 起 select_option 已是受支持动作（label 优先、extra.option_value 兜底）。"""
    calls = []

    def select_option_smart(locator, label, option_value=None):
        calls.append((locator, label, option_value))

    monkeypatch.setattr(browser_module.tools_mod, 'select_option_smart',
                        select_option_smart)
    page = _page()
    locator = page.locator.return_value.nth.return_value

    result = _session()._perform_action(page, {
        'action': 'select_option', 'selector': '#target',
        'input_value': '北京', 'extra': {'option_value': 'bj'},
    })

    assert result == {'ok': True}
    assert calls == [(locator, '北京', 'bj')]


@pytest.mark.parametrize(('action_name', 'marker', 'issue'), [
    ('dialog', 'dialog 期望队列', '#93'),
])
def test_unsupported_actions_report_action_not_supported(action_name, marker, issue):
    result = _session()._perform_action(_page(), {
        'action': action_name, 'selector': '#target',
    })

    assert result['ok'] is False
    assert result['code'] == 'action_not_supported'
    assert marker in result['message']
    assert issue in result['message']
    assert result['error'] == result['message']


def test_unknown_action_reports_action_not_supported():
    """未知动作也走专用错误码，不再落通用 action_failed"""
    result = _session()._perform_action(_page(), {
        'action': 'no_such_action', 'selector': '#target',
    })

    assert result['ok'] is False
    assert result['code'] == 'action_not_supported'
    assert 'no_such_action' in result['message']


def test_upload_fetches_files_and_cleans_temp_dir():
    channel = _StubFileChannel({'a.txt': b'alpha', 'b.txt': b'beta'})
    page = _page()
    locator = page.locator.return_value.nth.return_value

    result = _session(channel)._perform_action(page, {
        'action': 'upload', 'selector': '#files',
        'extra': {'filenames': ['a.txt', 'b.txt']},
    })

    assert result == {'ok': True, 'uploaded': ['a.txt', 'b.txt']}
    paths = locator.set_input_files.call_args.args[0]
    assert [Path(path).name for path in paths] == ['a.txt', 'b.txt']
    assert all(not Path(path).exists() for path in paths)
    assert [entry['filename'] for entry in channel.fetched] == ['a.txt', 'b.txt']


def test_upload_accepts_comma_separated_input_value():
    channel = _StubFileChannel({'a.txt': b'a', 'b.txt': b'b'})
    page = _page()
    locator = page.locator.return_value.nth.return_value

    result = _session(channel)._perform_action(page, {
        'action': 'upload', 'selector': '#files',
        'input_value': 'a.txt, b.txt',
    })

    assert result == {'ok': True, 'uploaded': ['a.txt', 'b.txt']}
    paths = locator.set_input_files.call_args.args[0]
    assert [Path(path).name for path in paths] == ['a.txt', 'b.txt']


def test_upload_missing_file_reports_file_not_found_without_touching_input():
    channel = _StubFileChannel({'a.txt': b'a'})
    page = _page()

    result = _session(channel)._perform_action(page, {
        'action': 'upload', 'selector': '#files',
        'extra': {'filenames': ['a.txt', 'missing.txt']},
    })

    assert result['ok'] is False
    assert result['code'] == 'file_not_found'
    assert 'missing.txt' in result['message']
    assert result['missing'] == ['missing.txt']
    page.locator.return_value.nth.return_value.set_input_files.assert_not_called()


def test_download_uploads_artifact_and_returns_safe_metadata():
    content = b'id,name\n1,agent\n'
    channel = _StubFileChannel()
    page, download = _page_with_download('report.csv', content)
    session = _session(channel)
    session._session_id = 7

    result = session._perform_action(page, {
        'action': 'download', 'selector': '#export',
        'extra': {'filename': 'report.csv'},
    })

    digest = hashlib.sha256(content).hexdigest()
    assert result == {
        'ok': True, 'filename': 'report.csv', 'size': len(content),
        'sha256': digest, 'artifact_ref': 'downloads/7/report.csv',
        'artifact': {
            'filename': 'report.csv', 'size': len(content), 'sha256': digest,
            'artifact_ref': 'downloads/7/report.csv',
            'skipped': False, 'reason': '',
        },
        'warnings': [],
    }
    assert channel.uploads == [{
        'filename': 'report.csv', 'session_id': 7, 'size': len(content),
        'sha256': digest, 'skipped': False, 'reason': '',
    }]
    assert 'url' not in result
    assert 'token' not in result
    page.locator.return_value.nth.return_value.click.assert_called_once_with()
    assert not download.saved_path.exists()


def test_download_size_exceeded_reports_skipped_metadata_without_content():
    content = b'0123456789'
    digest = hashlib.sha256(content).hexdigest()
    channel = _StubFileChannel(max_file_bytes=5)
    page, download = _page_with_download('big.bin', content)
    session = _session(channel)
    session._session_id = 7

    result = session._perform_action(page, {
        'action': 'download', 'selector': '#export',
        'extra': {'filename': 'big.bin'},
    })

    assert result['ok'] is True
    assert result['code'] == 'size_exceeded'
    assert result['skipped'] is True
    assert result['size'] == len(content)
    assert result['sha256'] == digest
    assert result['artifact_ref'] == 'downloads/7/big.bin'
    assert result['artifact'] == {
        'filename': 'big.bin', 'size': len(content), 'sha256': digest,
        'artifact_ref': 'downloads/7/big.bin',
        'skipped': True, 'reason': 'size_exceeded',
    }
    assert channel.uploads == [{
        'filename': 'big.bin', 'session_id': 7, 'size': len(content),
        'sha256': digest, 'skipped': True, 'reason': 'size_exceeded',
    }]
    assert not download.saved_path.exists()


def test_download_filename_mismatch_reports_assert_failed_with_actual():
    channel = _StubFileChannel()
    page, download = _page_with_download('actual.csv', b'data')

    result = _session(channel)._perform_action(page, {
        'action': 'download', 'selector': '#export',
        'extra': {'filename': 'expected.csv'},
    })

    assert result['ok'] is False
    assert result['code'] == 'assert_failed'
    assert result['filename_actual'] == 'actual.csv'
    assert '实际 actual.csv' in result['message']
    # 文件名不符仍回传元数据（skipped=assert_mismatch），便于报告追溯
    assert channel.uploads == [{
        'filename': 'actual.csv', 'session_id': None, 'size': 4,
        'sha256': hashlib.sha256(b'data').hexdigest(),
        'skipped': True, 'reason': 'assert_mismatch',
    }]
    assert result['artifact']['reason'] == 'assert_mismatch'
    assert not download.saved_path.exists()


def test_download_upload_failure_reports_upload_failed():
    channel = _StubFileChannel()
    channel.upload_error = FileChannelError('upload_failed', '产物上传失败')
    page, download = _page_with_download('report.csv', b'data')

    result = _session(channel)._perform_action(page, {
        'action': 'download', 'selector': '#export',
        'extra': {'filename': 'report.csv'},
    })

    assert result['ok'] is False
    assert result['code'] == 'upload_failed'
    assert result['message'] == '产物上传失败'
    assert not download.saved_path.exists()


def test_download_size_reference_mismatch_returns_warning():
    content = b'abc'
    channel = _StubFileChannel()
    page, _ = _page_with_download('report.csv', content)

    result = _session(channel)._perform_action(page, {
        'action': 'download', 'selector': '#export',
        'extra': {'filename': 'report.csv', 'size': len(content) + 5},
    })

    assert result['ok'] is True
    assert len(result['warnings']) == 1
    assert '录制参考值' in result['warnings'][0]


def test_download_timeout_reports_download_failed():
    page = _page()
    page.expect_download.side_effect = browser_module.PlaywrightTimeoutError(
        'Timeout 300000ms exceeded')
    channel = _StubFileChannel()

    result = _session(channel)._perform_action(page, {
        'action': 'download', 'selector': '#export',
        'extra': {'filename': 'report.csv'},
    })

    assert result['ok'] is False
    assert result['code'] == 'download_failed'
    assert '下载超时' in result['message']


def test_upload_link_expired_maps_to_frozen_code_with_reason():
    channel = _StubFileChannel({'a.txt': b'a'})
    channel.fetch_error = FileChannelError('link_expired', '下载链接已过期')

    result = _session(channel)._perform_action(_page(), {
        'action': 'upload', 'selector': '#files',
        'extra': {'filenames': ['a.txt']},
    })

    assert result['ok'] is False
    assert result['code'] == 'download_failed'
    assert result['reason'] == 'link_expired'


def test_download_artifact_auth_error_maps_to_upload_failed():
    channel = _StubFileChannel()
    channel.upload_error = FileChannelError('auth_failed', '令牌无效')
    page, _ = _page_with_download('report.csv', b'data')

    result = _session(channel)._perform_action(page, {
        'action': 'download', 'selector': '#export',
        'extra': {'filename': 'report.csv'},
    })

    assert result['ok'] is False
    assert result['code'] == 'upload_failed'
    assert result['reason'] == 'auth_failed'


@pytest.mark.parametrize('action_name', ['upload', 'download'])
def test_file_actions_without_channel_report_action_not_supported(action_name):
    result = _session()._perform_action(_page(), {
        'action': action_name, 'selector': '#target',
        'extra': {'filenames': ['a.txt']},
    })

    assert result['ok'] is False
    assert result['code'] == 'action_not_supported'
    assert '当前会话未配置文件通道' in result['message']
