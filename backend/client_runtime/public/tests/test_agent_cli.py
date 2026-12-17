import logging
from functools import partial

from agent_runtime import cli
from agent_runtime.config import AgentConfig
from agent_runtime.registration import BindingRequired, RegistrationRejected
from agent_runtime.storage import TokenStore


def cli_config(tmp_path):
    return partial(AgentConfig, token_path=tmp_path / 'agent_token')


def test_main_passes_bind_code_to_config(monkeypatch):
    captured = {}

    class FakeConfig:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    async def fake_run(config):
        assert isinstance(config, FakeConfig)

    monkeypatch.setattr(cli, 'AgentConfig', FakeConfig)
    monkeypatch.setattr(cli, 'run_agent', fake_run)

    assert cli.main([
        '--mode', 'agent', '--server', 'http://platform.test',
        '--name', 'local-agent', '--bind', 'bind-code',
    ]) == 0
    assert captured == {
        'server': 'http://platform.test',
        'name': 'local-agent',
        'bind_code': 'bind-code',
    }


def test_main_returns_1_when_no_local_token_and_no_bind_code(
        tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(cli, 'AgentConfig', cli_config(tmp_path))

    with caplog.at_level(logging.ERROR, logger='agent_runtime.cli'):
        exit_code = cli.main([
            '--mode', 'agent', '--server', 'http://platform.test',
            '--name', 'local-agent',
        ])

    assert exit_code == 1
    assert '请到平台重新生成绑定命令' in caplog.text
    assert not (tmp_path / 'agent_token').exists()


def test_main_returns_1_on_binding_required_without_leaking_token(
        tmp_path, monkeypatch, caplog):
    token_path = tmp_path / 'agent_token'
    TokenStore(token_path).save({
        'agent_id': 7,
        'client_token': 'super-secret-token',
        'server_url': 'http://platform.test',
    })

    async def fake_run(config, **dependencies):
        raise BindingRequired('本地 Agent 凭证已失效，请到平台重新生成绑定命令')

    monkeypatch.setattr(cli, 'AgentConfig', cli_config(tmp_path))
    monkeypatch.setattr(cli, 'run_agent', fake_run)

    with caplog.at_level(logging.DEBUG):
        exit_code = cli.main([
            '--mode', 'agent', '--server', 'http://platform.test',
            '--name', 'local-agent',
        ])

    assert exit_code == 1
    assert '请到平台重新生成绑定命令' in caplog.text
    assert 'super-secret-token' not in caplog.text


def test_main_returns_1_on_registration_rejected_without_leaking_token(
        tmp_path, monkeypatch, caplog):
    token_path = tmp_path / 'agent_token'
    TokenStore(token_path).save({
        'agent_id': 7,
        'client_token': 'super-secret-token',
        'server_url': 'http://platform.test',
    })

    async def fake_run(config, **dependencies):
        raise RegistrationRejected('同项目下 Agent 名称已存在，请改名后重试')

    monkeypatch.setattr(cli, 'AgentConfig', cli_config(tmp_path))
    monkeypatch.setattr(cli, 'run_agent', fake_run)

    with caplog.at_level(logging.DEBUG):
        exit_code = cli.main([
            '--mode', 'agent', '--server', 'http://platform.test',
            '--name', 'local-agent',
        ])

    assert exit_code == 1
    assert '名称已存在' in caplog.text
    assert 'super-secret-token' not in caplog.text
