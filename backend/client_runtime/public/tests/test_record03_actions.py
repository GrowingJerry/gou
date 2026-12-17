"""US-RECORD-03 回放端文件动作测试。

覆盖：upload_files 缺失报错/存在性/单多文件；download_and_assert 文件名断言/
大小参考警告不失败。
"""
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from .. import tools
from ..tools import download_and_assert, upload_files


def teardown_function():
    tools._FILES_DIR = None
    tools._ACTIVE_REPORTER = None


def test_upload_files_missing_raises_with_dir(tmp_path):
    """缺失文件 → 报错含缺失文件名与查找目录（边界 1）"""
    tools._FILES_DIR = tmp_path
    with patch('public.tools.find_element', return_value=MagicMock()):
        with pytest.raises(RuntimeError, match='上传文件缺失.*x.pdf.*查找目录'):
            upload_files(MagicMock(), {'method': 'css selector', 'value': '#f'}, ['x.pdf'])


def test_upload_files_no_dir_raises():
    """目录未推导（--local）→ 清晰错误"""
    with pytest.raises(RuntimeError, match='上传文件目录未推导'):
        upload_files(MagicMock(), {'method': 'css selector', 'value': '#f'}, ['x.pdf'])


def test_upload_files_single_and_multi(tmp_path):
    """单/多文件：存在即 set_input_files（多文件传列表）"""
    (tmp_path / 'a.txt').write_text('a')
    (tmp_path / 'b.txt').write_text('b')
    tools._FILES_DIR = tmp_path
    loc = MagicMock(name='loc')
    with patch('public.tools.find_element', return_value=loc):
        upload_files(MagicMock(), {'method': 'css selector', 'value': '#f'}, ['a.txt'])
        upload_files(MagicMock(), {'method': 'css selector', 'value': '#f'}, ['a.txt', 'b.txt'])
    first = loc.set_input_files.call_args_list[0][0][0]
    second = loc.set_input_files.call_args_list[1][0][0]
    assert isinstance(first, str) and first.endswith('a.txt')
    assert isinstance(second, list) and len(second) == 2


def test_download_assert_filename_match():
    """文件名一致 → 通过并记步骤"""
    page = MagicMock(name='page')
    loc = MagicMock(name='loc')
    download = MagicMock()
    download.suggested_filename = 'report.txt'
    dl_ctx = page.expect_download.return_value
    dl_ctx.__enter__.return_value.value = download
    tools._ACTIVE_REPORTER = MagicMock()
    with patch('public.tools.find_element', return_value=loc):
        assert download_and_assert(page, {'method': 'css selector', 'value': '#dl'}, 'report.txt', 0) is True
    loc.click.assert_called_once()


def test_download_assert_filename_mismatch_raises():
    """文件名不符 → AssertionError（硬断言，BR-3）"""
    page = MagicMock(name='page')
    download = MagicMock()
    download.suggested_filename = 'other.csv'
    page.expect_download.return_value.__enter__.return_value.value = download
    with patch('public.tools.find_element', return_value=MagicMock()):
        with pytest.raises(AssertionError, match='下载文件名不符'):
            download_and_assert(page, {'method': 'css selector', 'value': '#dl'}, 'report.txt', 0)


def test_download_size_mismatch_only_warns(tmp_path):
    """大小与参考值不同 → 仅警告不失败（BR-3）"""
    page = MagicMock(name='page')
    real = tmp_path / 'report.txt'
    real.write_text('12345')  # 5 bytes
    download = MagicMock()
    download.suggested_filename = 'report.txt'
    download.path.return_value = real
    page.expect_download.return_value.__enter__.return_value.value = download
    tools._ACTIVE_REPORTER = None
    with patch('public.tools.find_element', return_value=MagicMock()):
        # size_ref=999 与实际 5 不同：不抛异常（仅 logger.warning）
        assert download_and_assert(page, {'method': 'css selector', 'value': '#dl'}, 'report.txt', 999) is True
