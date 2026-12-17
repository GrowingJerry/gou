#!/usr/bin/env python
"""关键字驱动表转换脚本：旧版 .xls → .xlsx，并验证表头与数据完整性。

用法：
  python scripts/convert_xls_to_xlsx.py <input.xls> [output.xlsx]
  python scripts/convert_xls_to_xlsx.py --batch <目录> --output <目录>
"""
import argparse
from pathlib import Path

try:
    import xlrd
    XLRD_AVAILABLE = True
except ImportError:
    XLRD_AVAILABLE = False  # 可选依赖：读旧 .xls 才需要，缺了给友好提示而非 ImportError

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

# 关键字驱动表必须包含的列头
REQUIRED_HEADERS = ['keyword', 'target', 'value']
ALLOWED_KEYWORDS = ['click', 'input', 'wait', 'assert_text', 'assert_element', 'open', 'sleep']


class KeywordTableValidator:
    """关键字表验证器"""

    @staticmethod
    def validate_headers(headers: list) -> tuple:
        """验证表头是否包含所有必需列"""
        missing = [h for h in REQUIRED_HEADERS if h not in headers]
        return len(missing) == 0, missing

    @staticmethod
    def validate_keywords(keywords: list) -> tuple:
        """验证关键字是否在允许列表中"""
        invalid = [kw for kw in keywords if kw not in ALLOWED_KEYWORDS]
        return len(invalid) == 0, invalid

    @staticmethod
    def validate_row(row: dict) -> tuple:
        """验证单行数据完整性（含关键字合法性校验）"""
        kw = row.get('keyword')
        if not kw:
            return False, '缺少 keyword'
        if kw not in ALLOWED_KEYWORDS:
            return False, f'无效关键字: {kw}'
        if kw in ('click', 'input') and not row.get('target'):
            return False, f'keyword={kw} 缺少 target'
        return True, 'ok'


def convert_xls_to_xlsx(input_path: Path, output_path: Path = None) -> dict:
    """将 .xls 转换为 .xlsx，返回 {'success', 'rows', 'errors', 'output'}。"""
    result = {'success': False, 'rows': 0, 'errors': [], 'output': str(output_path) if output_path else ''}

    if not XLRD_AVAILABLE:
        result['errors'].append('缺少依赖 xlrd，请执行 pip install xlrd')
        return result

    if output_path is None:
        output_path = input_path.with_suffix('.xlsx')
    result['output'] = str(output_path)

    try:
        book = xlrd.open_workbook(str(input_path))
        sheet = book.sheet_by_index(0)

        headers = [str(sheet.cell_value(0, col)).strip().lower() for col in range(sheet.ncols)]
        valid, missing = KeywordTableValidator.validate_headers(headers)
        if not valid:
            result['errors'].append(f'缺少必需列: {missing}')
            return result

        wb = Workbook()
        ws = wb.active

        # 表头（加粗 + 灰底 + 居中）
        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.font = Font(bold=True)
            cell.fill = PatternFill(start_color='CCCCCC', end_color='CCCCCC', fill_type='solid')
            cell.alignment = Alignment(horizontal='center')

        error_rows = []
        written = 0
        for row_idx in range(1, sheet.nrows):
            row_data = {}
            for col, header in enumerate(headers):
                val = sheet.cell_value(row_idx, col)
                if isinstance(val, float) and val.is_integer():
                    val = int(val)
                row_data[header] = str(val) if val != '' else ''

            valid, msg = KeywordTableValidator.validate_row(row_data)
            if not valid:
                error_rows.append((row_idx + 1, msg))
                continue

            written += 1
            for col, header in enumerate(headers, 1):
                ws.cell(row=written + 1, column=col, value=row_data.get(header, ''))

        wb.save(str(output_path))
        result['success'] = True
        result['rows'] = written
        if error_rows:
            result['errors'] = [f'第{row}行: {msg}' for row, msg in error_rows]

    except Exception as e:
        result['errors'].append(str(e))

    return result


def batch_convert(input_dir: Path, output_dir: Path) -> dict:
    """批量转换目录下所有 .xls 文件"""
    results = {'total': 0, 'success': 0, 'failed': [], 'details': []}
    for xls_file in input_dir.glob('*.xls'):
        results['total'] += 1
        output_path = output_dir / (xls_file.stem + '.xlsx')
        result = convert_xls_to_xlsx(xls_file, output_path)
        if result['success']:
            results['success'] += 1
        else:
            results['failed'].append(str(xls_file))
        results['details'].append({str(xls_file): result})
    return results


def main():
    parser = argparse.ArgumentParser(description='转换关键字驱动表 .xls → .xlsx')
    parser.add_argument('input', help='输入 .xls 文件路径或目录（配合 --batch）')
    parser.add_argument('-o', '--output', help='输出 .xlsx 文件路径或目录（配合 --batch）')
    parser.add_argument('--batch', action='store_true', help='批量转换模式')
    args = parser.parse_args()

    if args.batch:
        input_dir = Path(args.input)
        output_dir = Path(args.output) if args.output else input_dir
        output_dir.mkdir(parents=True, exist_ok=True)
        result = batch_convert(input_dir, output_dir)
        print(f'批量转换完成: {result["success"]}/{result["total"]} 成功')
        if result['failed']:
            print(f'失败: {result["failed"]}')
    else:
        input_path = Path(args.input)
        output_path = Path(args.output) if args.output else None
        result = convert_xls_to_xlsx(input_path, output_path)
        if result['success']:
            print(f'转换成功: {result["output"]}（写入 {result["rows"]} 行）')
            if result['errors']:
                print(f'跳过错误行: {result["errors"]}')
        else:
            print(f'转换失败: {result["errors"]}')


if __name__ == '__main__':
    main()
