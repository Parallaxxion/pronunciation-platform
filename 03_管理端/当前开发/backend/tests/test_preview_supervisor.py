import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import preview_supervisor as supervisor

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Preview supervisor targets POSIX/Linux only')


def fixture(tmp_path):
    root, release, private = (tmp_path / name for name in ('data', 'release', 'private'))
    for path in (root, release, private, root / 'student-audio'):
        path.mkdir(mode=0o700)
    (root / 'DEMO_ONLY').write_text('isolated preview\n')
    for relative in supervisor.DATABASES:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as connection:
            connection.execute('CREATE TABLE preserved(value TEXT)')
            connection.execute('INSERT INTO preserved VALUES (?)', ('existing-data',))
    tokens = {}
    for key, name in [('ADMIN_TOKEN', 'access-token.txt'),
                      ('STUDENT_SERVICE_TOKEN', 'student-sync-token.txt'),
                      ('PROPOSITION_SERVICE_TOKEN', 'proposition-token.txt'),
                      ('STUDENT_STATS_TOKEN', 'student-stats-token.txt')]:
        tokens[key] = key.lower() + '-' + 'x' * 40
        (root / name).write_text(tokens[key])
        (root / name).chmod(0o600)
    envs = {
        'student': {k: tokens[k] for k in ('STUDENT_SERVICE_TOKEN', 'STUDENT_STATS_TOKEN')},
        'proposition': {'PROPOSITION_SERVICE_TOKEN': tokens['PROPOSITION_SERVICE_TOKEN']},
        'management': {k: tokens[k] for k in ('ADMIN_TOKEN', 'PROPOSITION_SERVICE_TOKEN', 'STUDENT_STATS_TOKEN')},
        'sync': dict(tokens),
    }
    envs['student'].update(STUDENT_DATA_DIR=str(root / 'student-data'), STUDENT_AUDIO_DIR=str(root / 'student-audio'))
    envs['proposition']['BANK_DB'] = str(root / 'question-bank.db')
    for role in ('management', 'sync'):
        envs[role]['ADMIN_DATA_DIR'] = str(root / 'management')
    folders = [root / 'student/backend', root / 'proposition',
               release / '03_管理端/当前开发/backend', release / '03_管理端/当前开发/web']
    for folder, entry in zip(folders, ['app/main.py', 'backend/main.py', 'app.py', 'demo_sync.py']):
        (folder / entry).parent.mkdir(parents=True, exist_ok=True)
        (folder / entry).touch()
    # Deliberately tiny real subprocesses: no app/model/DB startup, no fake
    # algorithm result. Check stdin EOF and inherited-environment isolation.
    stub = ("import os,sys,time\n"
            "assert sys.stdin.read() == ''\n"
            "assert 'STALE_SUPERVISOR_SECRET' not in os.environ\n"
            "while True: time.sleep(0.1)\n")
    for folder in folders[:3]:
        (folder / 'uvicorn.py').write_text(stub)
    (folders[3] / 'demo_sync.py').write_text(stub)
    config = tmp_path / 'environments.json'
    config.write_text(json.dumps(envs))
    config.chmod(0o600)
    probes = []
    try:
        for _ in range(3):
            probe = socket.socket()
            probe.bind(('127.0.0.1', 0))
            probes.append(probe)
        ports = [probe.getsockname()[1] for probe in probes]
    finally:
        for probe in probes:
            probe.close()
    args = argparse.Namespace(preview_root=str(root), release=str(release), private_dir=str(private),
                              environment_file=str(config), python=sys.executable,
                              admin_port=ports[0], student_port=ports[1], proposition_port=ports[2])
    return args, envs, tokens


def argv(args):
    result = [sys.executable, str(Path(supervisor.__file__))]
    for key, value in vars(args).items():
        result += ['--' + key.replace('_', '-'), str(value)]
    return result


def wait_for(predicate, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(0.05)
    pytest.fail('supervisor did not reach the expected lifecycle state')


def test_check_does_not_create_or_change_data_and_preserves_venv_path(tmp_path):
    args, _, tokens = fixture(tmp_path)
    root = Path(args.preview_root)
    link = tmp_path / 'venv-python'
    link.symlink_to(sys.executable)
    args.python = str(link)
    before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}
    _, _, specs = supervisor.specifications(args)
    assert all(spec.command[0] == str(link) for spec in specs)
    result = subprocess.run(argv(args) + ['--check'], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stdout
    assert json.loads(result.stdout)['initialization'] is False
    assert not (root / '.preview-supervisor.lock').exists()
    assert {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()} == before
    assert not any(value in result.stdout + result.stderr for value in tokens.values())


@pytest.mark.parametrize('tamper', ['marker', 'database', 'identity', 'permissions', 'port', 'worker_path'])
def test_invalid_resume_is_rejected_even_with_python_optimization(tmp_path, tamper):
    args, envs, tokens = fixture(tmp_path)
    root = Path(args.preview_root)
    if tamper == 'marker':
        (root / 'DEMO_ONLY').unlink()
    elif tamper == 'database':
        (root / supervisor.DATABASES[0]).unlink()
    elif tamper == 'identity':
        envs['sync']['ADMIN_TOKEN'] = 'wrong-' + 'z' * 40
    elif tamper == 'worker_path':
        envs['sync']['ADMIN_DATA_DIR'] = str(tmp_path)
    elif tamper == 'port':
        args.student_port = args.admin_port
    Path(args.environment_file).write_text(json.dumps(envs))
    if tamper == 'permissions':
        Path(args.environment_file).chmod(0o644)
    command = argv(args)
    command.insert(1, '-O')
    result = subprocess.run(command + ['--check'], capture_output=True, text=True, timeout=5)
    assert result.returncode == 1
    assert 'startup_rejected' in result.stdout
    assert not any(value in result.stdout + result.stderr for value in tokens.values())
    assert not (root / '.preview-supervisor.lock').exists()


def test_captured_four_environment_format_and_port_override(tmp_path):
    args, envs, _ = fixture(tmp_path)
    Path(args.environment_file).write_text(json.dumps(list(envs.values())))
    _, _, specs = supervisor.specifications(args)
    assert [spec.name for spec in specs] == list(supervisor.ROLES)
    for spec in specs:
        assert spec.env['STUDENT_BASE_URL'] == f'http://127.0.0.1:{args.student_port}'
        assert spec.env['PROPOSITION_BASE_URL'] == f'http://127.0.0.1:{args.proposition_port}'
    assert '--host' in specs[0].command and '127.0.0.1' in specs[0].command


def test_detach_single_instance_independent_restart_and_shutdown(tmp_path):
    args, _, tokens = fixture(tmp_path)
    private = Path(args.private_dir)
    pidfile = private / 'preview-supervisor.pid'
    statefile = private / 'preview-supervisor-status.json'
    result = subprocess.run(argv(args), capture_output=True, text=True, timeout=10,
                            env={**os.environ, 'STALE_SUPERVISOR_SECRET': 'must-not-inherit'})
    assert result.returncode == 0, result.stdout + result.stderr
    reply = json.loads(result.stdout)
    assert reply['event'] == 'detached_supervisor_started'
    pid = reply['pid']
    try:
        def active():
            state = json.loads(statefile.read_text())
            return state if len(state['services']) == 4 and all(v['running'] for v in state['services'].values()) else None
        initial = wait_for(active)
        # A different log directory still cannot launch another copy for this data.
        duplicate_args = argparse.Namespace(**vars(args))
        duplicate_args.private_dir = str(tmp_path / 'other-private')
        duplicate = subprocess.run(argv(duplicate_args), capture_output=True, text=True, timeout=5)
        assert duplicate.returncode == 1
        old_sync = initial['services']['sync']['pid']
        os.kill(old_sync, signal.SIGTERM)
        def restarted():
            state = active()
            return state if state and state['services']['sync']['pid'] != old_sync else None
        final = wait_for(restarted)
        assert final['services']['sync']['last_exit_code'] == -signal.SIGTERM
        assert final['services']['sync']['restarts'] == 1
        assert all(final['services'][name]['pid'] == initial['services'][name]['pid'] for name in supervisor.ROLES if name != 'sync')
    finally:
        os.kill(pid, signal.SIGTERM)
        wait_for(lambda: not pidfile.exists())
    stopped = json.loads(statefile.read_text())
    assert stopped['state'] == 'stopped'
    assert all(not record['running'] for record in stopped['services'].values())
    logs = '\n'.join(path.read_text() for path in private.glob('*.log'))
    assert 'child_exited' in logs and 'restart_scheduled' in logs and 'supervisor_stopped' in logs
    assert not any(value in logs + result.stdout + result.stderr for value in tokens.values())
    assert all((path.stat().st_mode & 0o077) == 0 for path in private.iterdir())
    # The lock stays as a stable inode, but the operating-system lock is released.
    lock = supervisor.acquire_lock(Path(args.preview_root))
    lock.close()
