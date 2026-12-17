from pathlib import Path

import pytest

from ..convert_xls_to_xlsx import (
    ALLOWED_KEYWORDS,
    REQUIRED_HEADERS,
    KeywordTableValidator,
    convert_xls_to_xlsx,
)


def create_test_xls(tmp_path: Path, headers: list, rows: list) -> Path:
    """用 xlwt 造测试用 .xls"""
    try:
        import xlwt
    except ImportError:
        pytest.skip('xlwt 未安装，跳过测试')

    file_path = tmp_path / 'test.xls'
    wb = xlwt.Workbook()
    ws = wb.add_sheet('Sheet1')
    for col, header in enumerate(headers):
        ws.write(0, col, header)
    for row_idx, row in enumerate(rows, 1):
        for col, val in enumerate(row):
            ws.write(row_idx, col, val)
    wb.save(str(file_path))
    return file_path


class TestValidator:
    def test_valid_headers(self):
        valid, missing = KeywordTableValidator.validate_headers(['keyword', 'target', 'value', 'extra'])
        assert valid is True
        assert missing == []

    def test_missing_headers(self):
        valid, missing = KeywordTableValidator.validate_headers(['keyword', 'target'])
        assert valid is False
        assert 'value' in missing

    def test_valid_keywords(self):
        valid, invalid = KeywordTableValidator.validate_keywords(['click', 'input', 'open'])
        assert valid is True

    def test_invalid_keywords(self):
        valid, invalid = KeywordTableValidator.validate_keywords(['click', 'invalid_kw'])
        assert valid is False
        assert 'invalid_kw' in invalid

    def test_validate_row_missing_target_for_click(self):
        valid, msg = KeywordTableValidator.validate_row({'keyword': 'click', 'target': ''})
        assert valid is False
        assert '缺少 target' in msg

    def test_validate_row_invalid_keyword(self):
        """关键字校验已并入行校验（修正蓝图 validate_keywords 未接入的问题）"""
        valid, msg = KeywordTableValidator.validate_row({'keyword': 'bad_kw', 'target': 'x', 'value': ''})
        assert valid is False
        assert '无效关键字' in msg


class TestConverter:
    def test_convert_success(self, tmp_path):
        """正常转换：3 行有效数据"""
        xls_file = create_test_xls(
            tmp_path,
            ['keyword', 'target', 'value'],
            [
                ['open', 'https://example.com', ''],
                ['click', 'btn-login', ''],
                ['input', 'username', 'testuser'],
            ],
        )
        result = convert_xls_to_xlsx(xls_file, tmp_path / 'output.xlsx')
        assert result['success'] is True
        assert result['rows'] == 3
        assert (tmp_path / 'output.xlsx').exists()

    def test_convert_missing_headers(self, tmp_path):
        """缺少必需列"""
        xls_file = create_test_xls(tmp_path, ['keyword', 'target'], [['click', 'btn']])
        result = convert_xls_to_xlsx(xls_file)
        assert result['success'] is False
        assert any('缺少必需列' in e for e in result['errors'])

    def test_convert_invalid_keyword(self, tmp_path):
        """无效关键字：整体成功，错误行被记录并跳过"""
        xls_file = create_test_xls(
            tmp_path,
            ['keyword', 'target', 'value'],
            [['invalid_keyword', '', ''], ['open', 'https://example.com', '']],
        )
        result = convert_xls_to_xlsx(xls_file)
        assert result['success'] is True
        assert result['rows'] == 1  # 无效行被跳过
        assert any('无效关键字' in e for e in result['errors'])

    def test_convert_missing_target_for_click(self, tmp_path):
        """click 缺少 target：错误行记录但不中断"""
        xls_file = create_test_xls(
            tmp_path,
            ['keyword', 'target', 'value'],
            [['click', '', ''], ['open', 'https://example.com', '']],
        )
        result = convert_xls_to_xlsx(xls_file)
        assert result['success'] is True
        assert result['rows'] == 1
        assert any('缺少 target' in e for e in result['errors'])

    def test_convert_file_not_found(self):
        """文件不存在"""
        result = convert_xls_to_xlsx(Path('/nonexistent/file.xls'))
        assert result['success'] is False
        assert result['errors']


class TestOptionalDependency:
    def test_xlrd_missing_friendly_error(self, tmp_path):
        """xlrd 未安装时返回友好错误而非 ImportError（可选依赖语义）"""
        from .. import convert_xls_to_xlsx as conv

        original = conv.XLRD_AVAILABLE
        conv.XLRD_AVAILABLE = False
        try:
            result = conv.convert_xls_to_xlsx(tmp_path / 'any.xls', tmp_path / 'out.xlsx')
            assert result['success'] is False
            assert any('缺少依赖 xlrd' in e for e in result['errors'])
        finally:
            conv.XLRD_AVAILABLE = original
