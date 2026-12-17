"""存量录制脚本一次性清理（US-ENTRY-02 BR-7；#36 扩展覆盖 _dryrun/）。

用途：
- **孤儿归档**：`clients/client_*/cases/recorded_*.py` 与 `cases/_dryrun/dryrun_*.py`
  中无任何用例（含 is_temp 临时用例）指向的文件 → 移动到 `cases/_archive/`
  （归档可回滚，不直接删除）
- **明文脱敏**：含明文密码的存量脚本，明文字符串替换为 `***` 并补 TODO 注释
  （对齐现状敏感脚本形态；**不写 {{SECRET:...}} 占位符**——占位符是 US-SECRET-01
  新契约，存量脚本先于机制存在，提前写占位符会导致执行器不认识而跑挂）

_dryrun 指向判定（#36）：临时用例 script_name 落的是相对 cases/ 的路径
（`_dryrun/dryrun_<sid>.py`），故指向比对统一按 cases 相对路径口径。

明文密码判定（BR-7 拍板）：fill/healed_fill 行的填值字符串参数
- 不是 `***`、不是 f-string 变量（`f'...'` 或含 `{`）、不是 `{{SECRET:`
- 且带密码上下文：同行含 `password`/`密码`；或 healed_fill 的元素 ID 对应元素名含 password/密码

用法：
    python manage.py cleanup_recorded_scripts            # 正式执行（归档+脱敏）
    python manage.py cleanup_recorded_scripts --dry-run  # 预演：只输出清单不动作
"""
import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.ui_auto.models import Element, TestCase

# fill/healed_fill 调用中第一个字符串参数的值（单/双引号通用）
_FILL_RE = re.compile(r"(?:healed_)?fill\([^)]*?(['\"])(?P<val>[^'\"]*)\1")
# healed_fill(page, client, <元素ID>, ... 的元素 ID
_HEALED_ID_RE = re.compile(r"healed_fill\(\s*page\s*,\s*client\s*,\s*(\d+)\s*,")
# 密码上下文：定位值/元素名含 password 或 密码
_PWD_CTX_RE = re.compile(r'password|密码', re.IGNORECASE)
# 已是脱敏/安全形态：*** / f-string 或含花括号变量 / {{SECRET: 占位符
_SAFE_RE = re.compile(r"^\s*(\*\*\*|.*[{{].*|.*\{\{SECRET:)")


def _fill_value(line: str):
    """提取 fill/healed_fill 行的填值字符串；无则 None。"""
    m = _FILL_RE.search(line)
    return m.group('val') if m else None


def _has_password_context(line: str, element_ids: set) -> bool:
    if _PWD_CTX_RE.search(line):
        return True
    m = _HEALED_ID_RE.search(line)
    return bool(m and int(m.group(1)) in element_ids)


def _line_is_plaintext_password(line: str, pwd_element_ids: set) -> bool:
    """明文密码行（BR-7 判定）：有 fill 调用 + 明文字符串填值 + 密码上下文。"""
    if 'fill(' not in line:
        return False
    val = _fill_value(line)
    if not val or _SAFE_RE.match(val):
        return False
    return _has_password_context(line, pwd_element_ids)


def _desensitize_line(line: str) -> str:
    """明文字符串替换为 *** 并补 TODO 注释（对齐现状敏感脚本形态）。"""
    m = _FILL_RE.search(line)
    if not m:
        return line
    out = line[:m.start('val')] + '***' + line[m.end('val'):]
    if '请手工填入真实密码' not in out:
        out = out.rstrip('\n') + '  # TODO: 录制时已脱敏（掩码为 ***），请手工填入真实密码\n'
    return out


class Command(BaseCommand):
    help = '存量录制脚本一次性清理：孤儿归档（含 _dryrun/ 试跑脚本）+ 明文密码脱敏（US-ENTRY-02 BR-7 / #36）'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='预演：只输出将归档/脱敏的清单，不做任何动作')

    def handle(self, *args, **options):
        dry = options['dry_run']
        client_root = Path(settings.CLIENT_ROOT)
        archived = 0
        desensitized = 0

        # 密码上下文元素集（healed_fill 的 ID 无行内文本可判）：元素名含 password/密码
        pwd_element_ids = set(
            Element.objects.filter(name__iregex=r'password|密码').values_list('id', flat=True))

        # recorded_*.py 正式回填脚本 + _dryrun/dryrun_*.py 试跑临时脚本（#36：原扫描遗漏后者）
        script_paths = sorted(client_root.glob('client_*/cases/recorded_*.py'))
        script_paths += sorted(client_root.glob('client_*/cases/_dryrun/dryrun_*.py'))
        for script_path in script_paths:
            cases_dir = (script_path.parent if script_path.parent.name == 'cases'
                         else script_path.parent.parent)
            project_id = int(cases_dir.parent.name.split('_')[1])
            # 指向比对按 cases 相对路径：正式脚本=文件名，试跑脚本=_dryrun/dryrun_<sid>.py
            script_ref = script_path.relative_to(cases_dir).as_posix()
            pointed = TestCase.objects.filter(
                project_id=project_id, script_name=script_ref).exists()

            if not pointed:
                # 孤儿：归档（可回滚，不删除）
                target_dir = cases_dir / '_archive'
                if dry:
                    self.stdout.write(f'[归档] {script_path} → {target_dir}/')
                else:
                    target_dir.mkdir(exist_ok=True)
                    script_path.rename(target_dir / script_path.name)
                archived += 1
                continue

            # 在册脚本：查明文密码行
            lines = script_path.read_text(encoding='utf-8').splitlines(keepends=True)
            pwd_lines = [i for i, ln in enumerate(lines)
                         if _line_is_plaintext_password(ln, pwd_element_ids)]
            if pwd_lines:
                if dry:
                    for i in pwd_lines:
                        self.stdout.write(f'[脱敏] {script_path}:{i + 1}')
                else:
                    for i in pwd_lines:
                        lines[i] = _desensitize_line(lines[i])
                    script_path.write_text(''.join(lines), encoding='utf-8')
                desensitized += 1

        mode = '预演（未做任何动作）' if dry else '已执行'
        self.stdout.write(self.style.SUCCESS(
            f'{mode}：归档 {archived} 个，脱敏 {desensitized} 个'))
