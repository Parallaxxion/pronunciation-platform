import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy.container_entry import BACKEND, prepare, read_config, filesystem_at


def settings(tmp_path):
    return {'ADMIN_TOKEN': 'fixture-' + 'x' * 40,
            'ADMIN_PUBLIC_ORIGIN': 'https://shengcai.school.edu.cn',
            'ADMIN_COOKIE_SECURE': '1', 'ADMIN_DATA_DIR': str(tmp_path),
            'STUDENT_BASE_URL': 'http://127.0.0.1:8000',
            'PROPOSITION_BASE_URL': 'http://127.0.0.1:8001'}


def save_config(tmp_path, config):
    path = tmp_path / 'private.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    path.chmod(0o600)
    return path


def test_private_config_and_no_secret_in_report_or_argv(tmp_path):
    config = settings(tmp_path)
    config['STUDENT_SERVICE_TOKEN'] = 'private-student-value'
    config['STUDENT_STATS_TOKEN'] = 'private-stats-value-'+'s'*40
    config['PROPOSITION_SERVICE_TOKEN'] = 'private-proposition-value'
    path = save_config(tmp_path, config)
    report, command, env = prepare(read_config(path), 'serve', inherited={})
    assert report['ok']
    assert config['ADMIN_TOKEN'] not in json.dumps(report) + str(command)
    assert config['STUDENT_SERVICE_TOKEN'] not in json.dumps(report) + str(command)
    assert 'STUDENT_SERVICE_TOKEN' not in env
    assert env['STUDENT_STATS_TOKEN'] == config['STUDENT_STATS_TOKEN']
    assert config['STUDENT_STATS_TOKEN'] not in json.dumps(report) + str(command)
    assert env['PROPOSITION_SERVICE_TOKEN'] == config['PROPOSITION_SERVICE_TOKEN']
    assert config['PROPOSITION_SERVICE_TOKEN'] not in json.dumps(report) + str(command)
    assert not (tmp_path / 'management.sqlite3').exists()
    with pytest.raises(ValueError):
        read_config(Path('relative.json'))
    path.write_text('{"PATH":"/untrusted"}', encoding='utf-8')
    with pytest.raises(ValueError):
        read_config(path)
    if os.name == 'posix':
        path.chmod(0o644)
        with pytest.raises(ValueError):
            read_config(path)


@pytest.mark.parametrize('patch', [{'ADMIN_BIND_PORT': '80'}, {'ADMIN_BIND_PORT': '0'},
                                  {'ADMIN_PUBLIC_ORIGIN': 'http://host'},
                                  {'ADMIN_COOKIE_SECURE': '0'}])
def test_no_insecure_production_fallback(tmp_path, patch):
    assert not prepare(settings(tmp_path) | patch, 'serve', inherited={})[0]['ok']


def test_inherited_demo_and_stale_configuration(tmp_path):
    assert not prepare(settings(tmp_path), 'serve', inherited={'PORTAL_DEMO': '1'})[0]['ok']
    config = settings(tmp_path)
    config.pop('ADMIN_TOKEN')
    assert not prepare(config, 'serve', inherited={'ADMIN_TOKEN': 'stale-' + 'x'*40})[0]['ok']


def test_handoff_jobs_require_explicit_contract(tmp_path):
    config = settings(tmp_path)
    assert not prepare(config, 'student-sync', inherited={})[0]['ok']
    config |= {'STUDENT_SERVICE_TOKEN': 'private-upstream-token', 'STUDENT_SOURCE_ID': 'student',
               'STUDENT_FEED_PATH': '/api/v1/admin/changes',
               'COVERAGE_STATE_FILE': str(tmp_path / 'coverage.sqlite3')}
    for mode in ('student-sync', 'coverage'):
        report, argv, _ = prepare(config, mode, inherited={})
        assert report['ok']
        assert config['STUDENT_SERVICE_TOKEN'] not in str(argv)
        assert not (tmp_path / 'coverage.sqlite3').exists()
    config['STUDENT_FEED_PATH'] = '//untrusted/changes'
    assert not prepare(config, 'student-sync', inherited={})[0]['ok']


def test_filesystem_detection_respects_nested_mounts_and_spaces():
    mounts = ('1 0 0:1 / / rw - overlay overlay rw\n'
              '2 1 0:2 / /ipfs rw - nfs4 storage:/ rw\n'
              '3 2 0:3 / /ipfs/local\\040data rw - ext4 /dev/disk rw\n')
    assert filesystem_at('/ipfs/user/data', mounts) == 'nfs4'
    assert filesystem_at('/ipfs/local data/management', mounts) == 'ext4'
    assert filesystem_at('/ipfs-other/data', mounts) == 'overlay'
    assert filesystem_at('/ipfs/local data/../user/data', mounts) == 'nfs4'
    assert filesystem_at('relative/path', mounts) == ''
    assert filesystem_at('/somewhere', '') == ''


def test_mountinfo_parser_never_resolves_fixture_paths_on_host(monkeypatch):
    def unexpected_host_resolution(*args, **kwargs):
        raise AssertionError('Linux mountinfo fixtures must not use host filesystem semantics')
    monkeypatch.setattr(Path, 'resolve', unexpected_host_resolution)
    assert filesystem_at('/ipfs/user/data', '1 0 0:1 / /ipfs rw - nfs4 remote:/ rw') == 'nfs4'


@pytest.mark.parametrize('filesystem', ['nfs4', 'gpfs'])
def test_known_network_mount_is_rejected(tmp_path, monkeypatch, filesystem):
    import deploy.container_entry as entry
    original = Path.read_text
    monkeypatch.setattr(entry.sys, 'platform', 'linux')

    def read(path, *args, **kwargs):
        if str(path) == '/proc/self/mountinfo':
            return f'1 0 0:1 / / rw - {filesystem} remote:/ rw\n'
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', read)
    report = prepare(settings(tmp_path), 'serve', inherited={})[0]
    assert not report['ok']
    assert any(r['check'] == 'sqlite_filesystem' and r['result'] == 'fail' for r in report['checks'])
@pytest.mark.skipif(os.name != 'posix', reason='AiStation process lifecycle targets Linux/POSIX')
def test_real_subprocess_starts_and_terminates(tmp_path):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    config = settings(tmp_path) | {'ADMIN_BIND_PORT': str(port)}
    path = save_config(tmp_path, config)
    log = tmp_path / 'process.log'
    with log.open('w', encoding='utf-8') as output:
        process = subprocess.Popen([sys.executable, str(BACKEND/'deploy/container_entry.py'),
                                    '--config', str(path)], stdout=output, stderr=output,
                                   env={k: v for k, v in os.environ.items() if k != 'PORTAL_DEMO'})
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False) as client:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    assert process.poll() is None, log.read_text(encoding='utf-8')
                    try:
                        response = client.get('/api/health', timeout=0.5)
                        break
                    except httpx.ConnectError:
                        time.sleep(0.05)
                else:
                    pytest.fail('management did not become healthy')
                assert response.json()['service'] == 'management'
                assert client.get('/api/v1/admin/statistics').status_code == 401
                assert client.get('/api/v1/admin/statistics', headers={
                    'Authorization': 'Bearer ' + config['ADMIN_TOKEN']}).status_code == 200
                assert client.get('/').status_code == 200
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    assert config['ADMIN_TOKEN'] not in log.read_text(encoding='utf-8')
