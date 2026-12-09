"""Resume an existing isolated preview on POSIX; never initialize or seed data.

This is a small process supervisor, not a production deployment/health checker.
Private service environments and existing token files remain outside the release.
"""
import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time

if os.name == 'posix':
    import fcntl

REPO = Path(__file__).resolve().parents[4]
ROLES = ('student', 'proposition', 'management', 'sync')
DATABASES = ('student-data/student.db', 'question-bank.db',
             'management/management.sqlite3', 'coverage-proposition-v2.sqlite3')


def check_ports_available(ports):
    for port in ports:
        with socket.socket() as probe:
            if os.name == 'posix':
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(('127.0.0.1', port))


@dataclass
class Service:
    name: str
    cwd: Path
    env: dict
    command: list


def private_file(path):
    """Do not follow a secret-file symlink or accept group/other permissions."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise ValueError('private_file_permissions')
    return path


def absolute_path(value):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError('absolute_paths_required')
    return path.resolve()


def specifications(args):
    if os.name != 'posix':
        raise ValueError('posix_only')
    root = absolute_path(args.preview_root)
    release = absolute_path(args.release)
    private = absolute_path(args.private_dir)
    # Check symlinks before resolve so secret files cannot point into another tree.
    environment_file = Path(args.environment_file)
    if not environment_file.is_absolute():
        raise ValueError('absolute_paths_required')
    private_file(environment_file)
    environment_file = environment_file.resolve()
    for path in (root, private, environment_file):
        if path.is_relative_to(release) or path.is_relative_to(REPO):
            raise ValueError('private_data_must_be_outside_source')
    if not root.is_dir() or not release.is_dir() or not (root / 'DEMO_ONLY').is_file():
        raise ValueError('existing_preview_marker_required')
    if private.exists():
        info = private.stat()
        if not private.is_dir() or info.st_mode & 0o077 or info.st_uid != os.getuid():
            raise ValueError('private_directory_permissions')
    for relative in DATABASES:
        path = root / relative
        if not path.is_file() or not path.resolve().is_relative_to(root):
            raise ValueError('existing_database_required')
        with path.open('rb') as stream:
            if stream.read(16) != b'SQLite format 3\x00':
                raise ValueError('invalid_database_header')
    if environment_file.stat().st_size > 1024 * 1024:
        raise ValueError('environment_file_too_large')
    envs = json.loads(environment_file.read_text(encoding='utf-8'))
    # Accept both an explicitly named object and the four captured environments
    # produced by the existing private backup workflow.
    if isinstance(envs, list):
        if len(envs) != 4 or any(not isinstance(env, dict) for env in envs):
            raise ValueError('four_environments_required')
        def only(predicate):
            matches = [env for env in envs if predicate(env)]
            if len(matches) != 1:
                raise ValueError('ambiguous_environment_roles')
            return matches[0]
        named = {
            'student': only(lambda env: 'STUDENT_DATA_DIR' in env),
            'proposition': only(lambda env: 'BANK_DB' in env),
            'management': only(lambda env: 'ADMIN_DATA_DIR' in env and 'STUDENT_SERVICE_TOKEN' not in env),
            'sync': only(lambda env: 'ADMIN_DATA_DIR' in env and 'STUDENT_SERVICE_TOKEN' in env),
        }
    else:
        named = envs
    if not isinstance(named, dict) or set(named) != set(ROLES):
        raise ValueError('four_environments_required')
    for env in named.values():
        if not isinstance(env, dict) or any(
            not isinstance(k, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', k)
            or not isinstance(v, str) or '\x00' in v for k, v in env.items()
        ):
            raise ValueError('invalid_environment')
        if env.get('ADMIN_AUTH_FILE'):
            raise ValueError('preview_token_identity_required')
    expected_paths = {
        ('student', 'STUDENT_DATA_DIR'): root / 'student-data',
        ('student', 'STUDENT_AUDIO_DIR'): root / 'student-audio',
        ('proposition', 'BANK_DB'): root / 'question-bank.db',
        ('management', 'ADMIN_DATA_DIR'): root / 'management',
        ('sync', 'ADMIN_DATA_DIR'): root / 'management',
    }
    for (role, key), expected in expected_paths.items():
        if absolute_path(named[role].get(key, '')) != expected or not expected.exists():
            raise ValueError('data_path_mismatch')
    token_roles = {
        'ADMIN_TOKEN': ('access-token.txt', ('management', 'sync')),
        'STUDENT_SERVICE_TOKEN': ('student-sync-token.txt', ('student', 'sync')),
        'PROPOSITION_SERVICE_TOKEN': ('proposition-token.txt', ('proposition', 'management', 'sync')),
        'STUDENT_STATS_TOKEN': ('student-stats-token.txt', ('student', 'management')),
    }
    if any('STUDENT_ACCOUNT_TOKEN' in env for env in named.values()):
        token_roles['STUDENT_ACCOUNT_TOKEN']=('student-account-token.txt',('student','management'))
        if any('STUDENT_ACCOUNT_TOKEN' in named[role] for role in ('proposition','sync')):
            raise ValueError('account_token_must_not_reach_sync_or_proposition')
    for key, (filename, roles) in token_roles.items():
        token = private_file(root / filename).read_text(encoding='utf-8').strip()
        if len(token) < 32 or any(char.isspace() for char in token):
            raise ValueError('invalid_existing_token')
        if any(named[role].get(key) != token for role in roles):
            raise ValueError('token_identity_mismatch')
        if any(key in env and env[key] != token for env in named.values()):
            raise ValueError('conflicting_token_identity')
    if 'ADMIN_TOKEN' in named['student'] or 'STUDENT_SERVICE_TOKEN' in named['management']:
        raise ValueError('unexpected_service_credential')
    ports = (args.admin_port, args.student_port, args.proposition_port)
    if len(set(ports)) != 3 or any(not 1024 <= port <= 65535 for port in ports):
        raise ValueError('three_distinct_nonprivileged_ports_required')
    # Preserve a virtualenv executable symlink: resolving it to the base Python
    # would silently discard that environment's installed dependencies.
    python = Path(args.python)
    if not python.is_absolute():
        raise ValueError('absolute_paths_required')
    if not python.is_file() or not os.access(python, os.X_OK):
        raise ValueError('executable_python_required')
    backend = release / '03_管理端/当前开发/backend'
    web = backend.parent / 'web'
    working = {'student': root / 'student/backend', 'proposition': root / 'proposition',
               'management': backend, 'sync': web}
    entries = {'student': 'app/main.py', 'proposition': 'backend/main.py',
               'management': 'app.py', 'sync': 'demo_sync.py'}
    for role, cwd in working.items():
        if not (cwd / entries[role]).is_file():
            raise ValueError('existing_service_source_required')
    base = lambda port: 'http://127.0.0.1:' + str(port)
    endpoints = {'ADMIN_PUBLIC_ORIGIN': base(args.admin_port), 'PUBLIC_BASE_URL': base(args.admin_port),
                 'STUDENT_BASE_URL': base(args.student_port), 'PROPOSITION_BASE_URL': base(args.proposition_port)}
    specs = []
    for role, module, port in [('student', 'app.main:app', args.student_port),
                               ('proposition', 'backend.main:app', args.proposition_port),
                               ('management', 'app:create_app', args.admin_port), ('sync', '', 0)]:
        # No arbitrary inherited shell environment: stale tokens/proxies must not
        # replace the explicitly restored service environment.
        env = {'PATH': os.defpath, 'LANG': 'C.UTF-8', **named[role], **endpoints,
               'PORTAL_DEMO': '1', 'PYTHONUNBUFFERED': '1', 'PYTHONDONTWRITEBYTECODE': '1'}
        command = [str(python), '-m', 'uvicorn', module, '--host', '127.0.0.1', '--port', str(port)]
        if role == 'management':
            command.append('--factory')
        if role == 'sync':
            command = [str(python), str(web / 'demo_sync.py'), '--admin', base(args.admin_port),
                       '--student', base(args.student_port), '--proposition', base(args.proposition_port),
                       '--data-dir', str(root)]
        specs.append(Service(role, working[role], env, command))
    return root, private, specs


def secure_open(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise ValueError('private_log_permissions')
    return os.fdopen(fd, 'ab', buffering=0)


def acquire_lock(root):
    # Place the lock in the DATA root, not the configurable logs directory.
    # Different log directories must not permit two supervisors for one database.
    lock = secure_open(root / '.preview-supervisor.lock')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        raise ValueError('preview_already_supervised') from None
    return lock


def write_json(path, payload):
    temporary = path.with_suffix(path.suffix + '.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    temporary.replace(path)


def event(kind, **fields):
    print(json.dumps({'event': kind, **fields}), flush=True)


def signal_group(child, signum):
    try:
        os.killpg(child.pid, signum)
    except ProcessLookupError:
        pass


def supervise(specs, private, lock, ready_fd=None):
    running = True
    children, records, due, started, failures = {}, {}, {}, {}, {}
    pidfile = private / 'preview-supervisor.pid'
    statefile = private / 'preview-supervisor-status.json'

    def stop(_signum, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    logs = {}
    try:
        for spec in specs:
            logs[spec.name] = secure_open(private / ('preview-' + spec.name + '.log'))
            records[spec.name] = {'pid': None, 'running': False, 'restarts': 0, 'last_exit_code': None}
        write_json(pidfile, os.getpid())
        event('supervisor_started', pid=os.getpid(), initialization=False)
        if ready_fd is not None:
            os.write(ready_fd, (str(os.getpid()) + '\n').encode('ascii'))
            os.close(ready_fd)
            ready_fd = None
        while running:
            now = time.monotonic()
            for spec in specs:
                name = spec.name
                child = children.get(name)
                failed = False
                if child is not None and child.poll() is not None:
                    code = child.returncode
                    signal_group(child, signal.SIGKILL)  # no surviving old grandchildren
                    children.pop(name)
                    records[name].update(running=False, last_exit_code=code)
                    if now - started[name] >= 300:
                        failures[name] = 0
                    failed = True
                    event('child_exited', service=name, exit_code=code)
                if not failed and name not in children and now >= due.get(name, 0):
                    try:
                        child = subprocess.Popen(spec.command, cwd=spec.cwd, env=spec.env,
                                                 stdin=subprocess.DEVNULL, stdout=logs[name],
                                                 stderr=subprocess.STDOUT, close_fds=True,
                                                 start_new_session=True)
                    except OSError as error:
                        # Do not print command lines, paths or environment values.
                        event('child_spawn_failed', service=name, error_type=type(error).__name__)
                        failed = True
                    else:
                        children[name] = child
                        started[name] = now
                        records[name].update(pid=child.pid, running=True)
                        event('child_started', service=name, pid=child.pid)
                if failed:
                    failures[name] = failures.get(name, 0) + 1
                    delay = min(60, 2 ** min(failures[name], 6))
                    due[name] = now + delay
                    records[name]['restarts'] += 1
                    records[name]['retry_after_seconds'] = delay
                    event('restart_scheduled', service=name, delay_seconds=delay)
            write_json(statefile, {'supervisor_pid': os.getpid(), 'updated_unix': time.time(),
                                  'scope': 'isolated_preview', 'state': 'running', 'services': records})
            time.sleep(0.25)
    finally:
        if ready_fd is not None:
            os.close(ready_fd)
        for child in children.values():
            signal_group(child, signal.SIGTERM)
        deadline = time.monotonic() + 10
        for name, child in children.items():
            try:
                code = child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                signal_group(child, signal.SIGKILL)
                code = child.wait()
            # A service can exit before one of its subprocesses. Clean its group.
            signal_group(child, signal.SIGKILL)
            records[name].update(running=False, last_exit_code=code)
            event('child_stopped', service=name, exit_code=code)
        for stream in logs.values():
            stream.close()
        write_json(statefile, {'supervisor_pid': os.getpid(), 'updated_unix': time.time(),
                              'scope': 'isolated_preview', 'state': 'stopped', 'services': records})
        pidfile.unlink(missing_ok=True)
        lock.close()
        event('supervisor_stopped')


def detach(specs, private, lock):
    """Double fork with a readiness pipe; a successful request is not HTTP health."""
    log = secure_open(private / 'preview-supervisor.log')
    reader, writer = os.pipe()
    sys.stdout.flush()
    sys.stderr.flush()
    child = os.fork()
    if child:
        os.close(writer)
        log.close()
        lock.close()  # daemon retains the same flock open-file description
        os.waitpid(child, 0)
        try:
            if not select.select([reader], [], [], 15)[0]:
                raise RuntimeError('daemon_start_timeout')
            message = os.read(reader, 64).strip()
            if not message.isdigit():
                raise RuntimeError('daemon_start_failed')
            event('detached_supervisor_started', pid=int(message), http_health_verified=False)
        finally:
            os.close(reader)
        return 0
    os.close(reader)
    try:
        os.setsid()
        if os.fork():
            os._exit(0)
        os.chdir(private)
        stdin = os.open(os.devnull, os.O_RDONLY)
        os.dup2(stdin, 0)
        os.dup2(log.fileno(), 1)
        os.dup2(log.fileno(), 2)
        if stdin > 2:
            os.close(stdin)
        log.close()
        supervise(specs, private, lock, writer)
    except BaseException as error:
        event('supervisor_failed', error_type=type(error).__name__)
        os._exit(1)
    os._exit(0)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('preview-root', 'release', 'python', 'private-dir', 'environment-file'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--admin-port', type=int, default=18766)
    parser.add_argument('--student-port', type=int, default=18767)
    parser.add_argument('--proposition-port', type=int, default=18768)
    parser.add_argument('--check', action='store_true', help='只读校验已有数据、配置和身份，不启动服务')
    parser.add_argument('--foreground', action='store_true', help='前台运行，用于已有进程管理器；默认脱离终端')
    args = parser.parse_args(argv)
    os.umask(0o077)
    lock = None
    try:
        root, private, specs = specifications(args)
        if args.check:
            event('configuration_valid', services=list(ROLES), existing_databases=4,
                  identities_match=True, initialization=False)
            return 0
        private.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = acquire_lock(root)
        for port in (args.admin_port, args.student_port, args.proposition_port):
            check_ports_available([port])
        if args.foreground:
            supervise(specs, private, lock)
            return 0
        return detach(specs, private, lock)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        # Even malformed private JSON may contain credentials in its error text.
        event('startup_rejected', error_type=type(error).__name__,
              message='Check private paths, permissions, marker, existing data, tokens, lock and ports; values are not printed.')
        return 1
    finally:
        if lock is not None:
            lock.close()


if __name__ == '__main__':
    raise SystemExit(main())
