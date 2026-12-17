import json
import os
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from time import monotonic
from urllib.parse import quote, urlsplit

import requests
from requests.utils import check_header_validity


SHA = re.compile(r'[0-9a-f]{40}(?:[0-9a-f]{24})?')
KEY = re.compile(r'[A-Za-z0-9_-]{1,80}')
ENV_VAR = re.compile(r'[A-Z_][A-Z0-9_]{0,127}')


class DeliveryError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def integer(value):
    if type(value) is not int or not 1 <= value < 2**63:
        raise DeliveryError('记录编号无效')
    return value


def text(value, label, limit=255, *, optional=False):
    if not isinstance(value, str) or len(value) > limit or value != value.strip() or '\0' in value:
        raise DeliveryError(f'{label}格式无效')
    if not value and not optional:
        raise DeliveryError(f'请输入{label}')
    return value


def git_ref(value):
    value = text(value, 'Git 引用')
    if (re.search(r'[\x00-\x20\x7f~^:?*\[\\]', value) or '@{' in value or '..' in value or value == '@'
            or value.endswith('.') or value.startswith('-') or any(not part or part.startswith('.')
                   or part.endswith('.lock') for part in value.split('/'))):
        raise DeliveryError('Git 引用格式无效')
    return value


def rules(values):
    if not isinstance(values, list) or len(values) > 30:
        raise DeliveryError('引用匹配规则最多 30 条')
    for value in values:
        if not isinstance(value, str) or not re.fullmatch(r'[\w./*?-]{1,120}', value):
            raise DeliveryError('引用规则仅允许字母、数字、路径分隔符和通配符 *、?')
    return list(dict.fromkeys(values))


def matches(ref, patterns):
    return any(fnmatchcase(ref, pattern) for pattern in patterns)


def file_path(value):
    value = text(value, '契约文件路径', 400, optional=True)
    if value and (not re.fullmatch(r'[\w./-]+', value) or any(part in ('', '.', '..') for part in value.split('/'))):
        raise DeliveryError('契约文件必须是仓库或制品内的相对路径')
    return value


def url(value):
    value = text(value, '接入地址', 500)
    try:
        parts = urlsplit(value)
        local = parts.hostname in ('localhost', '127.0.0.1', '::1')
        if ((parts.scheme != 'https' and not (local and parts.scheme == 'http')) or not parts.hostname
                or parts.username or parts.password or parts.query or parts.fragment
                or re.search(r'[\x00-\x20\x7f\\]', value) or parts.port == 0):
            raise ValueError
    except ValueError:
        raise DeliveryError('接入地址须为不含凭据、参数及片段的 HTTPS 地址') from None
    return value.rstrip('/')


def origin(value):
    parts = urlsplit(value)
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)


def secret(reference):
    if not isinstance(reference, str) or not ENV_VAR.fullmatch(reference):
        raise DeliveryError('接入凭据配置有误', 503)
    value = os.environ.get(reference, '')
    if not value or len(value) > 4096 or '\n' in value or '\r' in value:
        raise DeliveryError('接入凭据尚未配置', 503)
    return value


def approvals(project):
    try:
        approved = json.loads(os.getenv('QUALITY_DELIVERY_APPROVALS', '{}')).get(str(project.pk), {})
        sources, targets = approved.get('repositories', {}), approved.get('targets', {})
        if not all(isinstance(mapping, dict) for mapping in (sources, targets)):
            raise ValueError
        if any(not KEY.fullmatch(k) or not isinstance(v, dict) for mapping in (sources, targets) for k, v in mapping.items()):
            raise ValueError
        return sources, targets
    except (AttributeError, ValueError):
        raise DeliveryError('应用测试环境的运维接入配置无效', 503) from None


def target(project, key):
    _, allowed = approvals(project)
    if not isinstance(key, str) or key not in allowed:
        raise DeliveryError('请选择运维批准的测试环境')
    config = allowed[key]
    access = url(config.get('access_url'))
    health = url(config.get('health_url'))
    if origin(access) != origin(health):
        raise DeliveryError('就绪检查必须与测试环境同源', 503)
    return config | {'access_url': access, 'health_url': health}


def target_headers(config):
    if not config.get('headers_env'):
        return {}
    try:
        headers = json.loads(secret(config['headers_env']))
        if not isinstance(headers, dict) or len(headers) > 8:
            raise ValueError
        for name, value in headers.items():
            if (not re.fullmatch(r'[A-Za-z][A-Za-z0-9-]{0,63}', name) or name.lower() in {
                    'host', 'content-length', 'transfer-encoding', 'connection', 'upgrade', 'proxy-authorization',
            } or not isinstance(value, str)):
                raise ValueError
            check_header_validity((name, value))
            value.encode('latin-1')
        return headers
    except (ValueError, requests.RequestException):
        raise DeliveryError('测试环境认证配置有误', 503) from None


def fetch(method, address, *, headers=None, params=None, body=None, raw=False, limit=1024 * 1024,
          redirect_hosts=()):
    started = monotonic()
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.request(method, address, headers=headers, params=params, json=body, timeout=(2, 5),
                                 allow_redirects=False, stream=True) as response:
                if method == 'GET' and raw and response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get('Location', '')
                    parts = urlsplit(location)
                    if (parts.scheme == 'https' and parts.hostname and parts.hostname in redirect_hosts
                            and parts.port in (None, 443) and parts.username is None and parts.password is None
                            and not parts.fragment and not re.search(r'[\x00-\x20\x7f\\]', location)):
                        return fetch('GET', location, raw=True, limit=limit)
                    raise DeliveryError('GitLab 制品下载地址未获批准', 502)
                if response.status_code in (401, 403):
                    raise DeliveryError('接入服务拒绝认证或权限不足', 403)
                if response.status_code == 404:
                    raise DeliveryError('接入服务未找到对应资源', 404)
                if 400 <= response.status_code < 500 and response.status_code not in (408, 429):
                    raise DeliveryError('接入服务拒绝了当前操作，请核对引用和流水线配置', 422)
                if not 200 <= response.status_code < 300:
                    raise DeliveryError('接入服务响应异常，请核对后重试', 502)
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > limit or monotonic() - started > 8:
                        raise DeliveryError('接入服务返回内容超出限制', 422)
                return bytes(data) if raw else json.loads(data)
    except DeliveryError:
        raise
    except (requests.RequestException, ValueError, RecursionError):
        raise DeliveryError('无法读取接入服务的响应，请核对后重试', 502) from None


@dataclass(frozen=True)
class GitLab:
    config: dict
    base_url: str
    project_id: int

    @classmethod
    def approved(cls, project, key, *, repository=None):
        repositories, _ = approvals(project)
        if not isinstance(key, str) or key not in repositories:
            raise DeliveryError('请选择运维批准的 GitLab 仓库')
        config = repositories[key]
        gitlab = cls(config, url(config.get('base_url')), integer(config.get('project_id')))
        if repository and (repository.base_url != gitlab.base_url or repository.gitlab_project_id != gitlab.project_id):
            raise DeliveryError('仓库接入已变化，请由运维核对配置', 409)
        return gitlab

    def api(self, path='', *, params=None, body=None, raw=False, artifact=False):
        credential = secret(self.config.get('api_token_env'))
        hosts = self.config.get('artifact_redirect_hosts', []) if artifact else []
        if not isinstance(hosts, list):
            raise DeliveryError('GitLab 制品下载主机配置无效', 503)
        return fetch('GET' if body is None else 'POST', f'{self.base_url}/api/v4/projects/{self.project_id}{path}',
                     headers={'PRIVATE-TOKEN': credential}, params=params, body=body, raw=raw, redirect_hosts=hosts)

    def validate_access(self, ref, *, write=False):
        project = self.api()
        if not isinstance(project, dict) or project.get('id') != self.project_id:
            raise DeliveryError('GitLab 返回的仓库与批准项目不符', 409)
        permissions = project.get('permissions')
        if not isinstance(permissions, dict):
            raise DeliveryError('GitLab 项目凭据权限不足', 403)
        levels = [group.get('access_level') for name in ('project_access', 'group_access')
                  if isinstance(group := permissions.get(name), dict)]
        if not any(type(level) is int and level >= (30 if write else 20) for level in levels):
            raise DeliveryError('GitLab 项目凭据权限不足', 403)
        if ref:
            refs = self.config.get('pipeline_refs')
            if not isinstance(refs, list) or ref not in refs:
                raise DeliveryError('该流水线分支未获运维批准')
            branch = self.api('/repository/branches/' + quote(ref, safe=''))
            if not isinstance(branch, dict) or branch.get('name') != ref or branch.get('protected') is not True:
                raise DeliveryError('流水线须使用获准的受保护分支', 409)
        web_url = project.get('web_url')
        return url(web_url) if web_url and origin(url(web_url)) == origin(self.base_url) else ''

    def resolve(self, repo, kind, ref):
        if kind == 'merge_request':
            if not re.fullmatch(r'[1-9][0-9]{0,17}', ref):
                raise DeliveryError('请填写合并请求 IID')
            mr = self.api('/merge_requests/' + ref)
            if (not isinstance(mr, dict) or mr.get('source_project_id') != self.project_id
                    or mr.get('target_project_id') != self.project_id
                    or not isinstance(mr.get('source_branch'), str) or not matches(mr['source_branch'], repo.branch_rules)):
                raise DeliveryError('合并请求来源未获批准', 403)
            sha = mr.get('sha')
        else:
            pattern = repo.branch_rules if kind == 'branch' else repo.tag_rules
            if not matches(git_ref(ref), pattern):
                raise DeliveryError('分支或标签不匹配仓库规则')
            route = 'branches' if kind == 'branch' else 'tags'
            version = self.api(f'/repository/{route}/' + quote(ref, safe=''))
            if not isinstance(version, dict) or version.get('name') != ref:
                raise DeliveryError('GitLab 返回的引用与申请不符', 409)
            commit = version.get('commit')
            sha = commit.get('id') if isinstance(commit, dict) else None
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise DeliveryError('GitLab 未返回有效的提交 SHA', 502)
        return sha

    def changes(self, sha, previous=None):
        if previous and previous != sha:
            response = self.api('/repository/compare', params={'from': previous, 'to': sha, 'straight': 'true'})
            commits = response.get('commits', []) if isinstance(response, dict) else []
        else:
            commits = [self.api(f'/repository/commits/{sha}')]
        return [{'sha': row['id'], 'title': str(row.get('title', ''))[:200]}
                for row in commits[:25] if isinstance(row, dict) and SHA.fullmatch(str(row.get('id', '')))]

    def job_link(self, repository, kind, identifier):
        return f'{repository.web_url}/-/{kind}/{identifier}' if repository.web_url else ''

    def validate_environment(self, name, target_key):
        approved = self.config.get('environments', {})
        if not isinstance(approved, dict) or approved.get(name) != target_key:
            raise DeliveryError('GitLab 环境未获批准或与测试目标不一致')
