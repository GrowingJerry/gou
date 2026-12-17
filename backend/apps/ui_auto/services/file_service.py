"""Agent 文件通道服务（#96 PR-1）：项目素材区 / 一次性下载签名 / 产物回传与清理。

存储布局（沿用 ``CLIENT_ROOT``，不引入对象存储）：
    client_<pid>/files/               项目素材（用户管理，项目配额）
    client_<pid>/downloads/<sid>/     会话下载产物（7 天保留）

安全红线：文件名白名单（显式 ``re.ASCII``）+ ``Path.resolve``/``is_relative_to``
双保险；签名 URL 只带 path+query，日志不得出现 URL/sig/token。
"""
import codecs
import hashlib
import zipfile
import hmac
import logging
import os
import re
import secrets
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone as datetime_timezone
from pathlib import Path
from urllib.parse import urlencode

from django.conf import settings
from django.utils import timezone

from apps.ui_auto.models import AgentFileArtifact
from apps.ui_auto.services import redis_runtime

logger = logging.getLogger(__name__)

FILENAME_RE = re.compile(r'^\w[\w.-]*$', re.ASCII)
MAX_FILENAME_LENGTH = 255
DOWNLOAD_URL_PATH = '/api/agent/files/dl/'
SIGNATURE_KEY_SUFFIX = ':agent-file'
CONSUMED_KEY_PREFIX = 'dlurl:'
QUOTA_LOCK_PREFIX = 'files:quota:'
QUOTA_LOCK_TTL_SECONDS = 60   # 覆盖 50MB 慢盘写入；等待超时不再降级，直接 503（避免绕过跨进程锁）
QUOTA_LOCK_WAIT_SECONDS = 10
EXPIRY_CLOCK_SKEW_SECONDS = 60
EXTENSION_RE = re.compile(r'^\.[A-Za-z0-9]{1,10}$')
DEFAULT_MAX_SIZE_MB = 50
DEFAULT_QUOTA_GB = 1
DEFAULT_URL_TTL = 300
DEFAULT_RETENTION_DAYS = 7


class InvalidFilename(ValueError):
    """文件名不在白名单内（空/路径分隔符/.. /非 ASCII/超长）——400。"""


class FileTooLarge(Exception):
    """单文件超过 ``AGENT_FILE_MAX_SIZE_MB``——413。"""


class QuotaExceeded(Exception):
    """项目素材区超过 ``PROJECT_FILES_QUOTA_GB``——413 quota_exceeded。"""


class InvalidSignature(Exception):
    """签名缺失/校验失败——403。"""


class ExpiredLink(Exception):
    """签名过期（exp，±60s 容差）——410。"""


class ReplayedLink(Exception):
    """一次性 nonce 已被消费——403。"""


class ServiceUnavailable(Exception):
    """Redis 不可用，无法签发一次性链接——503（fail-closed）。"""


class QuotaBusy(Exception):
    """Redis 可用但配额锁等待超时——503 quota_busy（不降级，避免绕过跨进程锁）。"""


def validate_filename(name) -> str:
    """文件名白名单：ASCII 字母/数字/下划线开头，后续允许点与连字符，≤255。

    ``re.ASCII`` 必须显式：Python ``\\w`` 默认匹配中文，不加标志白名单形同虚设。
    """
    value = '' if name is None else str(name)
    if not value or len(value) > MAX_FILENAME_LENGTH:
        raise InvalidFilename('文件名不能为空且长度不能超过 255 字符')
    if value in ('.', '..') or '..' in value:
        raise InvalidFilename('文件名不能包含 ..')
    if '/' in value or '\\' in value:
        raise InvalidFilename('文件名不能包含路径分隔符')
    if not FILENAME_RE.match(value):
        raise InvalidFilename('文件名仅支持 ASCII 字母、数字、下划线、点和连字符')
    return value


def _project_files_path(project_id) -> Path:
    root = Path(settings.CLIENT_ROOT).resolve()
    base = root / f'client_{int(project_id)}' / 'files'
    if base.resolve() != base or any(base.is_relative_to(Path(p).resolve()) for p in
                                     (settings.STATIC_ROOT, settings.MEDIA_ROOT, settings.FRONTEND_DIST) if p):
        raise InvalidFilename('素材存储目录未隔离')
    return base


def project_files_dir(project_id) -> Path:
    """项目素材目录（不存在则创建）。"""
    path = _project_files_path(project_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _artifact_base(project_id, session_id) -> Path:
    return (Path(settings.CLIENT_ROOT) / f'client_{int(project_id)}'
            / 'downloads' / str(int(session_id)))


def artifact_dir(project_id, session_id) -> Path:
    """会话产物目录（不存在则创建）。"""
    path = _artifact_base(project_id, session_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_join(base, name) -> Path:
    """解析 ``base/name`` 并保证仍位于 base 内；越界抛 ``FileNotFoundError``。"""
    base_path = Path(base).resolve()
    try:
        target = (base_path / str(name)).resolve()
    except (OSError, ValueError) as exc:
        raise FileNotFoundError(f'非法路径: {name}') from exc
    if target == base_path or not target.is_relative_to(base_path):
        raise FileNotFoundError(f'非法路径: {name}')
    return target


def _iso_mtime(timestamp: float) -> str:
    return timezone.localtime(
        datetime.fromtimestamp(timestamp, tz=datetime_timezone.utc)).isoformat()


def max_file_bytes() -> int:
    return int(getattr(settings, 'AGENT_FILE_MAX_SIZE_MB', DEFAULT_MAX_SIZE_MB)) * 1024 * 1024


def quota_bytes() -> int:
    return int(getattr(settings, 'PROJECT_FILES_QUOTA_GB', DEFAULT_QUOTA_GB)) * 1024 ** 3


def url_ttl_seconds() -> int:
    return int(getattr(settings, 'AGENT_FILE_URL_TTL', DEFAULT_URL_TTL))


def list_files(project_id) -> list[dict]:
    """素材区文件列表（name/size/mtime ISO），mtime 读失败的行跳过。"""
    base = _project_files_path(project_id)
    if not base.is_dir():
        return []
    files = []
    for path in base.iterdir():
        try:
            if path.name.startswith('.') or path.is_symlink() or not path.is_file():
                continue
            stat = path.stat()
        except OSError:
            continue
        files.append({
            'name': path.name,
            'size': stat.st_size,
            'mtime': _iso_mtime(stat.st_mtime),
        })
    files.sort(key=lambda item: item['name'].lower())
    return files


def files_usage_bytes(project_id) -> int:
    """素材区当前占用（字节）。"""
    base = _project_files_path(project_id)
    if not base.is_dir():
        return 0
    total = 0
    for path in base.rglob('*'):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


_local_locks = {}
_local_locks_guard = threading.Lock()


def _local_quota_lock(project_id):
    with _local_locks_guard:
        return _local_locks.setdefault(int(project_id), threading.Lock())


def _acquire_redis_quota_lock(project_id):
    """返回 Redis 锁 token；Redis 不可用/等待超时返回 None（由调用方降级）。"""
    if not redis_runtime.is_available():
        return None
    key = f'{QUOTA_LOCK_PREFIX}{int(project_id)}'
    token = secrets.token_urlsafe(8)
    deadline = time.monotonic() + QUOTA_LOCK_WAIT_SECONDS
    while True:
        try:
            if redis_runtime.get_client().set(
                    key, token, nx=True, ex=QUOTA_LOCK_TTL_SECONDS):
                return token
        except Exception as e:  # noqa: BLE001 Redis 故障降级到进程内锁
            logger.warning(f'项目文件配额锁 Redis 不可用，降级进程内锁: '
                           f'project={project_id}, error={e}')
            redis_runtime.mark_unavailable()
            return None
        if time.monotonic() >= deadline:
            # Redis 可用但锁未释放：不降级（进程内锁挡不住其它进程），直接让调用方返回 503
            logger.warning(f'项目文件配额锁等待超时: project={project_id}')
            raise QuotaBusy('项目文件正在处理其它上传，请稍后重试')
        time.sleep(0.05)


def _release_redis_quota_lock(project_id, token):
    key = f'{QUOTA_LOCK_PREFIX}{int(project_id)}'
    try:
        client = redis_runtime.get_client()
        if client.get(key) == token:
            client.delete(key)
    except Exception as e:  # noqa: BLE001 释放失败只记录，锁会随 EX 过期
        logger.warning(f'项目文件配额锁释放失败（按 TTL 过期）: '
                       f'project={project_id}, error={e}')
        redis_runtime.mark_unavailable()


@contextmanager
def quota_lock(project_id):
    """项目级配额锁：优先 Redis NX，不可用时退回进程内按项目分段锁。"""
    token = _acquire_redis_quota_lock(project_id)
    if token:
        try:
            yield
        finally:
            _release_redis_quota_lock(project_id, token)
        return
    with _local_quota_lock(project_id):
        yield


def _check_material(stream, ext):
    """基础类型校验，不解包、不执行内容，也不替代病毒扫描。"""
    stream.seek(0)
    head = stream.read(32)
    stream.seek(0)
    if ext in ('csv', 'txt', 'tsv'):
        decoder = codecs.getincrementaldecoder('utf-8-sig')()
        first = True
        overlap = ''
        try:
            for chunk in iter(lambda: stream.read(65536), b''):
                text = decoder.decode(chunk)
                if first and text.strip():
                    if text.lstrip().startswith(('<', '#!', 'MZ', '%PDF-')):
                        break
                    first = False
                window = overlap + text
                if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]|<(?:html|svg|script|iframe)\b', window, re.I):
                    break
                overlap = text[-16:]
            else:
                decoder.decode(b'', final=True)
                return
        except UnicodeDecodeError:
            pass
    elif ext == 'pdf' and re.match(rb'%PDF-[12]\.\d[\r\n]', head):
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - 1024))
        if stream.read().rstrip().endswith(b'%%EOF'):
            return
    elif ext in ('xlsx', 'docx') and head.startswith(b'PK\x03\x04'):
        main = 'xl/workbook.xml' if ext == 'xlsx' else 'word/document.xml'
        try:
            with zipfile.ZipFile(stream) as archive:
                names = archive.namelist()
                if ({main, '[Content_Types].xml', '_rels/.rels'}.issubset(names)
                        and not any(n.lower().endswith(('.bin', '.js', '.exe', '.html', '.svg'))
                                    for n in names)):
                    return
        except (zipfile.BadZipFile, ValueError, OSError):
            pass
    raise InvalidFilename('素材内容与允许的文件类型不符')


def save_upload(project_id, uploaded_file) -> dict:
    """素材上传：白名单 → 单文件上限 → 配额锁内校验 → 临时文件落盘后原子替换。

    同名覆盖：配额按「当前用量 - 被覆盖文件大小 + 新文件大小」计算。
    """
    name = validate_filename(getattr(uploaded_file, 'name', ''))
    ext = Path(name).suffix.lower().lstrip('.')
    if ext not in settings.AGENT_FILE_EXTENSIONS:
        raise InvalidFilename('不允许上传此类型的素材')
    expected_size = int(getattr(uploaded_file, 'size', 0) or 0)
    limit = max_file_bytes()
    if expected_size > limit:
        raise FileTooLarge(
            f'文件超过单文件上限 {getattr(settings, "AGENT_FILE_MAX_SIZE_MB", DEFAULT_MAX_SIZE_MB)}MB')
    base = project_files_dir(project_id)
    target = safe_join(base, name)
    temp_path = base / f'.upload-{uuid.uuid4().hex}.part'
    written = 0

    with quota_lock(project_id):
        usage = files_usage_bytes(project_id)
        if target.is_file():
            try:
                usage -= target.stat().st_size
            except OSError:
                pass
        if usage + expected_size > quota_bytes():
            raise QuotaExceeded('项目文件配额已用尽')
        try:
            with open(temp_path, 'x+b', opener=lambda p, f: os.open(p, f, 0o600)) as destination:
                for chunk in uploaded_file.chunks():
                    written += len(chunk)
                    if written > limit:
                        raise FileTooLarge(
                            f'文件超过单文件上限 '
                            f'{getattr(settings, "AGENT_FILE_MAX_SIZE_MB", DEFAULT_MAX_SIZE_MB)}MB')
                    if usage + written > quota_bytes():
                        raise QuotaExceeded('项目文件配额已用尽')
                    destination.write(chunk)
                _check_material(destination, ext)
            os.replace(temp_path, target)
        except Exception:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    stat = target.stat()
    logger.info(f'项目文件已保存: project={project_id}, filename={name}, size={stat.st_size}')
    return {'name': name, 'size': stat.st_size, 'mtime': _iso_mtime(stat.st_mtime)}


def delete_file(project_id, name) -> None:
    """删除素材文件；不存在抛 ``FileNotFoundError``（视图映射 404）。"""
    name = validate_filename(name)
    target = safe_join(_project_files_path(project_id), name)
    if not target.is_file():
        raise FileNotFoundError(name)
    target.unlink()
    logger.info(f'项目文件已删除: project={project_id}, filename={name}')


def _entity_id(entity) -> int:
    value = getattr(entity, 'id', entity)
    return int(value)


def _signing_key() -> bytes:
    return f'{settings.SECRET_KEY}{SIGNATURE_KEY_SUFFIX}'.encode('utf-8')


def _canonical(project_id, agent_id, filename, nonce, exp) -> bytes:
    return '\n'.join([
        str(int(project_id)), str(int(agent_id)), str(filename),
        str(nonce), str(int(exp)),
    ]).encode('utf-8')


def _sign(project_id, agent_id, filename, nonce, exp) -> str:
    return hmac.new(
        _signing_key(), _canonical(project_id, agent_id, filename, nonce, exp),
        hashlib.sha256).hexdigest()


def sign_download(project, agent, filename) -> dict:
    """签发一次性下载 URL（只返回 path+query，主机由 Agent 的 server_url 拼接）。

    Redis 不可用时 fail-closed 抛 ``ServiceUnavailable``（签发端 503）；已签发 URL
    在消费端仍有 exp 兜底。
    """
    filename = validate_filename(filename)
    project_id = _entity_id(project)
    agent_id = _entity_id(agent)
    if not redis_runtime.is_available():
        raise ServiceUnavailable('Redis 不可用，暂无法签发下载链接')
    nonce = secrets.token_urlsafe(16)
    ttl = url_ttl_seconds()
    exp = int(time.time()) + ttl
    signature = _sign(project_id, agent_id, filename, nonce, exp)
    query = urlencode({
        'p': project_id, 'a': agent_id, 'f': filename,
        'n': nonce, 'e': exp, 's': signature,
    })
    return {
        'url': f'{DOWNLOAD_URL_PATH}?{query}',
        'expires_in': max(exp - int(time.time()), 0),
    }


def consume_download(params) -> dict:
    """校验签名 → exp（±60s）→ Redis SETNX 一次性消费。

    顺序固定：HMAC 失败 403，过期 410，重放 403；Redis 不可用时仅以 exp 兜底。
    """
    try:
        project_id = int(params.get('p'))
        agent_id = int(params.get('a'))
        exp = int(params.get('e'))
    except (TypeError, ValueError) as exc:
        raise InvalidSignature('签名参数不完整') from exc
    nonce = str(params.get('n') or '')
    signature = str(params.get('s') or '')
    try:
        filename = validate_filename(params.get('f'))
    except InvalidFilename as exc:
        raise InvalidSignature('签名参数不合法') from exc
    if not nonce or not signature or not signature.isascii():
        raise InvalidSignature('签名参数不完整')

    expected = _sign(project_id, agent_id, filename, nonce, exp)
    if not hmac.compare_digest(expected, signature):
        raise InvalidSignature('签名无效')
    now = int(time.time())
    if now > exp + EXPIRY_CLOCK_SKEW_SECONDS:
        raise ExpiredLink('下载链接已过期')

    if redis_runtime.is_available():
        key = f'{CONSUMED_KEY_PREFIX}{nonce}'
        try:
            consumed = redis_runtime.get_client().set(
                key, '1', nx=True, ex=max(url_ttl_seconds(), 1))
        except Exception as e:  # noqa: BLE001 Redis 故障按 exp 兜底
            logger.warning(f'下载链接一次性消费 Redis 不可用，按 exp 兜底: error={e}')
            redis_runtime.mark_unavailable()
        else:
            if not consumed:
                raise ReplayedLink('下载链接已被使用')

    return {
        'project_id': project_id,
        'agent_id': agent_id,
        'filename': filename,
        'nonce': nonce,
        'exp': exp,
    }


def _fallback_artifact_name(filename) -> str:
    suffix = Path(str(filename or '')).suffix
    if not EXTENSION_RE.match(suffix):
        suffix = ''
    return f'dl_{uuid.uuid4().hex[:8]}{suffix.lower()}'


def artifact_ref(project_id, session_id, filename) -> str:
    """规整产物引用为 ``downloads/<sid>/<name>``；非白名单文件名回退 ``dl_<uuid8>.<ext>``。"""
    if int(project_id) <= 0:
        raise ValueError('project_id 不合法')
    session_id = int(session_id)
    if session_id <= 0:
        raise ValueError('session_id 不合法')
    try:
        safe_name = validate_filename(filename)
    except InvalidFilename:
        safe_name = _fallback_artifact_name(filename)
    if '..' in safe_name or '/' in safe_name or '\\' in safe_name:
        raise ValueError('产物文件名不合法')
    return f'downloads/{session_id}/{safe_name}'


def artifact_path(project_id, ref) -> tuple[int, Path]:
    """解析 ``downloads/<sid>/<file>`` 引用；结构/文件名非法抛 ValueError/InvalidFilename。"""
    parts = str(ref or '').split('/')
    if len(parts) != 3 or parts[0] != 'downloads':
        raise ValueError('产物引用不合法')
    try:
        session_id = int(parts[1])
    except (TypeError, ValueError) as exc:
        raise ValueError('产物引用不合法') from exc
    if session_id <= 0:
        raise ValueError('产物引用不合法')
    name = validate_filename(parts[2])
    base = _artifact_base(project_id, session_id)
    return session_id, safe_join(base, name)


def save_artifact(project_id, session_id, filename, stream, expected_size=0,
                  sha256='', skipped=False, reason='') -> dict:
    """产物回传：skipped 只回元数据；否则 CL 预检 + 写盘实际 size 双闸 50MB。

    写入使用同目录临时文件 + 原子替换：任何失败都不留下半截产物；实际 sha256 以
    平台落盘内容为准回填（与客户端声明不一致只告警）。
    """
    original_name = str(filename or '')[:MAX_FILENAME_LENGTH]
    expected_size = max(int(expected_size or 0), 0)
    supplied_sha256 = str(sha256 or '')[:64]
    reason = str(reason or '')[:50]
    if skipped:
        return {
            'artifact_ref': '', 'filename': original_name, 'size': expected_size,
            'sha256': supplied_sha256, 'skipped': True, 'reason': reason,
        }

    limit = max_file_bytes()
    if expected_size > limit:
        raise FileTooLarge(
            f'产物超过单文件上限 {getattr(settings, "AGENT_FILE_MAX_SIZE_MB", DEFAULT_MAX_SIZE_MB)}MB')
    if stream is None or not hasattr(stream, 'chunks'):
        raise ValueError('缺少产物文件')
    ref = artifact_ref(project_id, session_id, filename)
    base = artifact_dir(project_id, session_id)
    target = safe_join(base, Path(ref).name)
    temp_path = base / f'.artifact-{uuid.uuid4().hex}.part'
    digest = hashlib.sha256()
    written = 0
    try:
        with open(temp_path, 'wb') as destination:
            for chunk in stream.chunks():
                written += len(chunk)
                if written > limit:
                    raise FileTooLarge(
                        f'产物超过单文件上限 '
                        f'{getattr(settings, "AGENT_FILE_MAX_SIZE_MB", DEFAULT_MAX_SIZE_MB)}MB')
                digest.update(chunk)
                destination.write(chunk)
        os.replace(temp_path, target)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass

    actual_sha256 = digest.hexdigest()
    if supplied_sha256 and supplied_sha256.lower() != actual_sha256:
        logger.warning(f'产物 sha256 与客户端声明不一致: project={project_id}, '
                       f'session={session_id}, filename={original_name}')
    return {
        'artifact_ref': ref,
        'filename': original_name or Path(ref).name,
        'size': written,
        'sha256': actual_sha256,
        'skipped': False,
        'reason': '',
    }


def cleanup_artifacts(now=None) -> int:
    """删除超过保留期的下载产物，并回收空 session 目录；返回删除文件数。"""
    root = Path(settings.CLIENT_ROOT)
    if not root.is_dir():
        return 0
    retention_days = int(
        getattr(settings, 'AGENT_ARTIFACT_RETENTION_DAYS', DEFAULT_RETENTION_DAYS))
    cutoff = (time.time() if now is None else float(now)) - retention_days * 86400
    deleted = 0
    for project_dir in root.glob('client_*'):
        downloads = project_dir / 'downloads'
        if not downloads.is_dir():
            continue
        for session_dir in downloads.iterdir():
            if not session_dir.is_dir():
                continue
            for path in session_dir.rglob('*'):
                try:
                    if path.is_file() and path.stat().st_mtime < cutoff:
                        path.unlink()
                        deleted += 1
                except OSError as e:
                    logger.warning(f'下载产物删除失败: path={path}, error={e}')
            # 由深到浅回收空目录；session 目录本身最后尝试
            for path in sorted(session_dir.rglob('*'), key=lambda p: len(p.parts),
                               reverse=True):
                if path.is_dir():
                    try:
                        path.rmdir()
                    except OSError:
                        pass
            try:
                session_dir.rmdir()
            except OSError:
                pass
    logger.info(f'下载产物清理完成: 删除文件={deleted}, 保留天数={retention_days}')
    return deleted


def record_action_artifacts(session, payload) -> list:
    """把 action_result 的 ``uploaded``/``artifact`` 落 ``AgentFileArtifact``。

    由 consumers 在会话归属校验通过后调用；异常由调用方兜底，不阻断广播。
    """
    created = []
    step_id = payload.get('step_id')
    try:
        step_id = int(step_id) if step_id not in (None, '') else None
    except (TypeError, ValueError):
        step_id = None

    uploaded = payload.get('uploaded') or []
    if isinstance(uploaded, str):
        uploaded = [uploaded]
    for name in uploaded:
        if not isinstance(name, str) or not name.strip():
            continue
        created.append(AgentFileArtifact.objects.create(
            session=session, step_id=step_id, action='upload',
            filename=name.strip()[:MAX_FILENAME_LENGTH], size=0))

    artifact = payload.get('artifact')
    if isinstance(artifact, dict) and artifact.get('filename'):
        try:
            size = int(artifact.get('size') or 0)
        except (TypeError, ValueError):
            size = 0
        filename = str(artifact.get('filename'))[:MAX_FILENAME_LENGTH]
        skipped = bool(artifact.get('skipped'))
        reason = str(artifact.get('reason') or '')[:50]
        ref = str(artifact.get('artifact_ref') or '')[:500]
        common = {
            'step_id': step_id,
            'size': size,
            'sha256': str(artifact.get('sha256') or '')[:64],
        }
        if ref:
            # artifacts 端点回传时已落过一行；按 artifact_ref 幂等更新，避免重复建行
            row, _ = AgentFileArtifact.objects.update_or_create(
                session=session, artifact_ref=ref,
                defaults={**common, 'action': 'download', 'filename': filename,
                          'skipped': skipped, 'reason': reason})
        else:
            row, _ = AgentFileArtifact.objects.get_or_create(
                session=session, action='download', filename=filename,
                skipped=skipped, reason=reason,
                defaults={**common, 'artifact_ref': ''})
        created.append(row)
    return created
