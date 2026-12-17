"""Preview and confirm project knowledge imports from Excel and Word."""
import hashlib
import json
import re
import shutil
import subprocess
import sys
from contextlib import closing
from io import BytesIO
from pathlib import Path
from struct import error as StructError
from uuid import uuid4
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

import xlrd
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from docx import Document
from docx.table import Table
from lxml.etree import XMLSyntaxError
from openpyxl import load_workbook
from xlrd.compdoc import CompDocError

from apps.core.models import Project
from apps.core.utils.platform import auth_required, resolve_project
from .models import ActionReceipt, KnowledgeArticle
from .project_policy import project_policy
from .resources import audit, can_manage, reply, validate

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 20000
SALT = 'project-knowledge-import-v1'
OLE = bytes.fromhex('d0cf11e0a1b11ae1')
FIELDS = {
    'title': ('标题', '文章标题', '知识标题', '名称'), 'content': ('正文', '内容', '知识内容', '文章内容'),
    'category': ('分类', '目录', '知识分类'), 'expert_name': ('专家姓名', '专家'),
    'client_name': ('甲方名称', '甲方'), 'tags': ('标签',), 'status': ('状态', '发布状态'),
}
HEADERS = {alias: field for field, names in FIELDS.items() for alias in (field, *names)}
STATUS = {'草稿': 'draft', '已发布': 'published', '已归档': 'archived'}


class ImportProblem(ValueError):
    pass


def text(value):
    return '' if value is None else str(value).strip()


def sheet_rows(name, values):
    columns = None
    seen = False
    for index, row in enumerate(values, 1):
        if index > MAX_ROWS + 100:
            raise ImportProblem(f'工作表超过 {MAX_ROWS} 行，请拆分后导入')
        if not any(value is not None and value != '' for value in row):
            continue
        seen = True
        source = f'{name} · 第 {index} 行'
        if columns is None:
            keys = [HEADERS.get(text(value).casefold()) for value in row]
            if 'title' not in keys:
                continue
            mapped = [key for key in keys if key]
            if len(mapped) != len(set(mapped)):
                yield source, None, '表头包含重复字段，请保留一列后重试'
                return
            columns = {col: key for col, key in enumerate(keys) if key}
            continue
        yield source, {key: text(row[col]) for col, key in columns.items() if col < len(row)}, ''
    if seen and columns is None:
        yield name, None, '没有找到标题列，请使用「标题」或「文章标题」作为表头'


def check_office_zip(raw, part):
    with ZipFile(BytesIO(raw)) as archive:
        items = archive.infolist()
        if len(items) > 5000 or sum(item.file_size for item in items) > 100 * 1024 * 1024:
            raise ImportProblem('文档解压后过大，请拆分后导入')
        if part not in archive.namelist():
            raise ImportProblem('文件内容与扩展名不符，请选用原始 Excel 或 Word 文件')


def excel_rows(suffix, raw):
    if suffix == '.xls':
        book = xlrd.open_workbook(file_contents=raw, on_demand=True)
        try:
            for name in book.sheet_names():
                sheet = book.sheet_by_name(name)
                yield from sheet_rows(name, (sheet.row_values(i) for i in range(sheet.nrows)))
                book.unload_sheet(name)
        finally:
            book.release_resources()
        return
    check_office_zip(raw, 'xl/workbook.xml')
    with closing(load_workbook(BytesIO(raw), read_only=True, data_only=True, keep_links=False)) as book:
        for sheet in book.worksheets:
            sheet.reset_dimensions()
            yield from sheet_rows(sheet.title, sheet.values)


def legacy_word(raw):
    executable = shutil.which('antiword')
    if executable:
        cmd = [executable, '-m', 'UTF-8.txt', '-w', '0', '-']
    elif sys.platform == 'darwin':
        cmd = ['/usr/bin/textutil', '-convert', 'txt', '-format', 'doc', '-encoding', 'UTF-8', '-stdin', '-stdout']
    else:
        raise ImportProblem('服务器缺少旧版 Word 读取组件 antiword，请安装组件或将文件另存为 .docx')
    try:
        result = subprocess.run(cmd, input=raw, capture_output=True, timeout=12, check=True)
    except (subprocess.SubprocessError, OSError) as exc:
        raise ImportProblem('旧版 Word 无法读取，请检查文件是否损坏或受密码保护') from exc
    return result.stdout.decode('utf-8-sig').strip()


def word_row(name, suffix, raw):
    heading = ''
    if suffix == '.doc':
        content = legacy_word(raw)
    else:
        check_office_zip(raw, 'word/document.xml')
        document = Document(BytesIO(raw))
        blocks = []
        for block in document.iter_inner_content():
            if isinstance(block, Table):
                for row in block.rows:
                    blocks.append(' | '.join(cell.text.strip() for cell in row.cells))
            elif block.text.strip():
                blocks.append(block.text.strip())
                if not heading and block.style and block.style.style_id in ('Title', 'Heading1'):
                    heading = block.text.strip()
        content = '\n'.join(blocks).strip()
    if not content:
        raise ImportProblem('Word 文档没有可导入的正文或表格')
    return name, {'title': heading or Path(name).stem, 'content': content}, ''


def prepare_articles(name, raw, category, project, user):
    suffix = Path(name).suffix.lower()
    if suffix not in ('.xls', '.xlsx', '.doc', '.docx'):
        raise ImportProblem('支持的文件格式为 .xls、.xlsx、.doc 和 .docx')
    if not raw:
        raise ImportProblem('文件为空，请重新选择')
    if suffix in ('.xls', '.doc') and not raw.startswith(OLE):
        raise ImportProblem('文件内容与扩展名不符或文件已损坏')
    rows = excel_rows(suffix, raw) if suffix in ('.xls', '.xlsx') else [word_row(name, suffix, raw)]
    valid, invalid = [], []
    for source, data, error in rows:
        if len(valid) + len(invalid) >= MAX_ROWS:
            raise ImportProblem(f'每次最多导入 {MAX_ROWS} 条，请拆分文件')
        try:
            if error:
                raise ImportProblem(error)
            if not data.get('title'):
                raise ImportProblem('缺少标题')
            if any('\x00' in value for value in data.values()):
                raise ImportProblem('字段包含无效字符')
            data['category'] = data.get('category') or category or '测试实践'
            status = data.get('status') or 'draft'
            data['status'] = STATUS.get(status, status)
            raw_tags = data.get('tags', '')
            if raw_tags.startswith('['):
                data['tags'] = json.loads(raw_tags)
            else:
                data['tags'] = [part.strip() for part in re.split(r'[,，、\r\n]', raw_tags) if part.strip()]
            if data['status'] == 'published' and not data.get('content'):
                raise ImportProblem('发布前请填写正文')
            article = KnowledgeArticle(project=project, created_by=user, **data)
            for field in FIELDS:
                article._meta.get_field(field).clean(getattr(article, field), article)
            validate('knowledge', article, project)
            valid.append((source, article))
        except (ValidationError, ValueError, TypeError) as exc:
            message = '、'.join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            invalid.append({'source': source, 'reason': message})
    if not valid and not invalid:
        raise ImportProblem('没有可导入的数据，请在表头下至少填写一行')
    return valid, invalid


def write_access(user, project):
    controlled, archived = project_policy(project)
    if controlled or not can_manage(user, project):
        return reply(status=403, message='当前账号没有此项目的知识导入权限')
    if archived:
        return reply(status=409, message='项目已归档，仅可读取知识')
    return None


def knowledge_import(request, project_id, action):
    if (error := auth_required(request)) is not None:
        return error
    project = resolve_project(request.user, project_id)
    if project is None:
        return reply(status=404, message='项目不存在')
    if request.method != 'POST':
        return reply(status=405, message='请使用文件上传入口')
    if (error := write_access(request.user, project)) is not None:
        return error
    upload = request.FILES.get('file')
    category = request.POST.get('category', '').strip()
    if not upload or len(category) > 80 or '\x00' in category:
        return reply(status=400, message='请选择文件并核对知识分类')
    if upload.size > MAX_BYTES:
        return reply(status=413, message='文件不能超过 10 MB')
    raw = upload.read(MAX_BYTES + 1)
    fingerprint = hashlib.sha256(json.dumps(['knowledge-import', project.pk, request.user.pk, category, upload.name,
                                             hashlib.sha256(raw).hexdigest()], ensure_ascii=False).encode()).hexdigest()
    if action == 'confirm':
        try:
            expected, key = signing.loads(request.POST.get('token', ''), salt=SALT, max_age=3600)
            if expected != fingerprint:
                raise signing.BadSignature()
        except signing.BadSignature:
            return reply(status=400, message='预览已过期或文件已改变，请重新预览')
    try:
        valid, invalid = prepare_articles(upload.name, raw, category, project, request.user)
    except ImportProblem as exc:
        return reply(status=400, message=str(exc))
    except (BadZipFile, xlrd.XLRDError, CompDocError, XMLSyntaxError, ParseError, OSError, KeyError,
            IndexError, EOFError, StructError, ValueError, TypeError, AssertionError, RuntimeError) as exc:
        return reply(status=400, message='文件损坏、受密码保护或格式不匹配，请用 Office 打开并另存后重试')
    if action == 'preview':
        preview = [{'source': source, 'title': row.title, 'category': row.category, 'content': row.content[:360],
                    'expert_name': row.expert_name, 'client_name': row.client_name, 'status': row.status, 'tags': row.tags}
                   for source, row in valid]
        return reply({'rows': preview, 'valid': len(valid), 'failed': len(invalid), 'errors': invalid,
                      'token': signing.dumps([fingerprint, str(uuid4())], salt=SALT)})
    if not valid:
        return reply(status=400, message='没有可确认的有效记录')
    with transaction.atomic():
        project = Project.objects.select_for_update().get(pk=project.pk)
        if (error := write_access(request.user, project)) is not None:
            return error
        receipt, created = ActionReceipt.objects.get_or_create(project=project, owner=request.user, key=key,
                                                               defaults={'fingerprint': fingerprint})
        if not created:
            if receipt.fingerprint != fingerprint or receipt.response is None:
                return reply(status=409, message='导入回执待核对，请刷新后重试')
            return reply(receipt.response)
        KnowledgeArticle.objects.bulk_create([row for _, row in valid], batch_size=250)
        result = {'imported': len(valid), 'failed': len(invalid), 'errors': invalid}
        audit(request.user, project, 'knowledge', 'import', receipt.key, imported=len(valid), failed=len(invalid))
        receipt.response, receipt.http_status = result, 200
        receipt.save(update_fields=['response', 'http_status'])
        return reply(result)
