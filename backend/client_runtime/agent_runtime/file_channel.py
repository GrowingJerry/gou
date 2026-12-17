import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import requests


DOWNLOAD_URLS_PATH = '/api/agent/files/download-urls/'
ARTIFACTS_PATH = '/api/agent/files/artifacts/'
DEFAULT_TIMEOUT = 30
MAX_FILE_BYTES = 50 * 1024 * 1024
STREAM_CHUNK_SIZE = 64 * 1024

AUTH_FAILED = 'auth_failed'
FORBIDDEN = 'forbidden'
LINK_EXPIRED = 'link_expired'
DOWNLOAD_FAILED = 'download_failed'
UPLOAD_FAILED = 'upload_failed'
SIZE_EXCEEDED = 'size_exceeded'

_URL_PATTERN = re.compile(r'https?://[^\s\'"<>]+')


class FileChannelError(Exception):
    """文件通道失败：code 为平台动作结果错误码，message 已脱敏。"""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class FileChannel:
    """Agent 与平台之间的文件通道（下载地址换取、流式取件、产物回传）。"""

    def __init__(self, server_url, client_token, *, timeout=DEFAULT_TIMEOUT,
                 max_file_bytes=MAX_FILE_BYTES):
        self.server_url = str(server_url).rstrip('/')
        self._client_token = str(client_token or '')
        self.timeout = timeout
        self.max_file_bytes = int(max_file_bytes or 0)

    def request_download_urls(self, filenames):
        filenames = self._normalize_filenames(filenames)
        if not filenames:
            return {'results': [], 'missing': []}
        try:
            response = requests.post(
                self._url(DOWNLOAD_URLS_PATH),
                json={'filenames': filenames},
                headers=self._headers(),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise FileChannelError(
                DOWNLOAD_FAILED, self._sanitize(f'下载地址请求失败: {exc}')) from exc
        self._raise_for_status(response, DOWNLOAD_FAILED)
        data = self._response_data(response, DOWNLOAD_FAILED)
        results = data.get('results')
        if not isinstance(results, list):
            raise FileChannelError(DOWNLOAD_FAILED, '下载地址响应缺少 results')
        normalized = []
        for item in results:
            if not isinstance(item, dict):
                continue
            filename = str(item.get('filename') or '')
            url = str(item.get('url') or '')
            normalized.append({
                'filename': filename,
                'ok': bool(item.get('ok', url)),
                'url': url,
                'expires_in': item.get('expires_in'),
                'code': item.get('code'),
                'message': self._sanitize(item.get('message') or ''),
            })
        missing = data.get('missing')
        if not isinstance(missing, list):
            missing = []
        return {
            'results': normalized,
            'missing': [str(name) for name in missing],
        }

    def fetch_file(self, filename, url, dest_dir):
        filename = Path(str(filename or '')).name or 'download.bin'
        target = Path(dest_dir) / filename
        full_url = self._absolute_url(url)
        response = None
        total = 0
        digest = hashlib.sha256()
        try:
            response = requests.get(
                full_url,
                headers=self._headers(full_url),
                stream=True,
                timeout=self.timeout,
            )
            self._raise_for_status(response, DOWNLOAD_FAILED)
            declared = self._content_length(response)
            if self.max_file_bytes and declared > self.max_file_bytes:
                raise FileChannelError(
                    SIZE_EXCEEDED,
                    f'文件超过大小限制: {declared} > {self.max_file_bytes}',
                )
            with open(target, 'wb') as handle:
                for chunk in response.iter_content(chunk_size=STREAM_CHUNK_SIZE):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if self.max_file_bytes and total > self.max_file_bytes:
                        raise FileChannelError(
                            SIZE_EXCEEDED,
                            f'文件超过大小限制: {total} > {self.max_file_bytes}',
                        )
                    handle.write(chunk)
                    digest.update(chunk)
        except FileChannelError:
            target.unlink(missing_ok=True)
            raise
        except (requests.RequestException, OSError) as exc:
            target.unlink(missing_ok=True)
            raise FileChannelError(
                DOWNLOAD_FAILED, self._sanitize(f'文件下载失败: {exc}')) from exc
        finally:
            if response is not None:
                response.close()
        return {'path': str(target), 'size': total, 'sha256': digest.hexdigest()}

    def upload_artifact(self, path, filename=None, *, session_id=None, size=None,
                        sha256=None, skipped=False, reason=''):
        if path is not None:
            path = Path(path)
        filename = str(filename or (path.name if path is not None else ''))
        if not filename:
            raise FileChannelError(UPLOAD_FAILED, '产物文件名不能为空')
        if path is None and not skipped:
            raise FileChannelError(UPLOAD_FAILED, '缺少产物文件')
        fields = {'filename': filename}
        if session_id is not None:
            fields['session_id'] = session_id
        if size is not None:
            fields['size'] = int(size)
        if sha256:
            fields['sha256'] = str(sha256)
        if skipped:
            fields['skipped'] = 'true'
            if reason:
                fields['reason'] = str(reason)
        try:
            if path is None:
                response = requests.post(
                    self._url(ARTIFACTS_PATH),
                    data=fields,
                    headers=self._headers(),
                    timeout=self.timeout,
                )
            else:
                with open(path, 'rb') as handle:
                    response = requests.post(
                        self._url(ARTIFACTS_PATH),
                        data=fields,
                        files={'file': (filename, handle, 'application/octet-stream')},
                        headers=self._headers(),
                        timeout=self.timeout,
                    )
        except (OSError, requests.RequestException) as exc:
            raise FileChannelError(
                UPLOAD_FAILED, self._sanitize(f'产物上传失败: {exc}')) from exc
        self._raise_for_status(response, UPLOAD_FAILED)
        data = self._response_data(response, UPLOAD_FAILED)
        artifact = data.get('artifact')
        if not isinstance(artifact, dict):
            artifact = data
        return {
            'artifact_ref': artifact.get('artifact_ref'),
            'filename': str(artifact.get('filename') or filename),
            'size': artifact.get('size', size),
            'sha256': artifact.get('sha256') or sha256,
            'skipped': bool(artifact.get('skipped', skipped)),
        }

    def _url(self, path):
        return f'{self.server_url}{path}'

    def _absolute_url(self, url):
        url = str(url or '')
        if not url:
            raise FileChannelError(DOWNLOAD_FAILED, '下载地址为空')
        if url.startswith(('http://', 'https://')):
            return url
        return f'{self.server_url}/{url.lstrip("/")}'

    def _headers(self, url=None):
        if not self._client_token:
            return {}
        if url is not None and not self._same_origin(url):
            return {}
        return {'Authorization': f'Bearer {self._client_token}'}

    def _same_origin(self, url):
        target = urlsplit(url)
        server = urlsplit(self.server_url)
        return (target.scheme, target.netloc) == (server.scheme, server.netloc)

    @staticmethod
    def _normalize_filenames(filenames):
        if isinstance(filenames, str):
            filenames = [filenames]
        if not isinstance(filenames, (list, tuple)):
            return []
        names = []
        for name in filenames:
            if name is None:
                continue
            value = str(name).strip()
            if value:
                names.append(value)
        return names

    @staticmethod
    def _content_length(response):
        value = response.headers.get('Content-Length')
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _response_data(response, default_code):
        try:
            payload = response.json()
        except ValueError as exc:
            raise FileChannelError(
                default_code, '文件通道响应不是有效 JSON') from exc
        if not isinstance(payload, dict):
            raise FileChannelError(default_code, '文件通道响应格式无效')
        data = payload.get('data', payload)
        if not isinstance(data, dict):
            raise FileChannelError(default_code, '文件通道响应缺少 data')
        return data

    def _raise_for_status(self, response, default_code):
        status = response.status_code
        if 200 <= status < 300:
            return
        code = {
            401: AUTH_FAILED,
            403: FORBIDDEN,
            410: LINK_EXPIRED,
        }.get(status, default_code)
        raise FileChannelError(code, f'文件通道请求失败（HTTP {status}）')

    def _sanitize(self, value):
        text = '' if value is None else str(value)
        if self._client_token:
            text = text.replace(self._client_token, '***')
        return _URL_PATTERN.sub(lambda match: self._strip_url(match.group(0)), text)

    @staticmethod
    def _strip_url(url):
        parsed = urlsplit(url)
        netloc = parsed.hostname or ''
        if parsed.port:
            netloc = f'{netloc}:{parsed.port}'
        return urlunsplit((parsed.scheme, netloc, parsed.path, '', ''))
