"""Run the management service or one handoff job without systemd or shell sourcing.

Configuration is a private UTF-8 JSON object outside the source checkout. No
values, credentials or subprocess command lines are printed by this launcher.
"""
import argparse
import json
import os
import posixpath
import re
import sys
from pathlib import Path, PurePosixPath

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from deploy.preflight import REPO, check
from contracts import ID
from pydantic import TypeAdapter

KEYS = {
    'ADMIN_AUTH_FILE', 'ADMIN_TOKEN', 'ADMIN_ACTOR', 'ADMIN_DATA_DIR',
    'ADMIN_PUBLIC_ORIGIN', 'ADMIN_COOKIE_SECURE', 'ADMIN_BIND_PORT',
    'STUDENT_BASE_URL', 'PROPOSITION_BASE_URL', 'STUDENT_SERVICE_TOKEN', 'STUDENT_STATS_TOKEN',
    'PROPOSITION_SERVICE_TOKEN', 'STUDENT_SOURCE_ID', 'STUDENT_FEED_PATH',
    'COVERAGE_STATE_FILE',
}


def filesystem_at(path, mountinfo):
    """Return the longest matching Linux mount type, including bind mounts."""
    # mountinfo always contains Linux paths, even when a Windows CI runner is
    # validating a captured fixture. Resolve real symlinks in the Linux caller.
    target = PurePosixPath(posixpath.normpath(os.fspath(path)))
    if not target.is_absolute():
        return ''
    matches = []
    for line in mountinfo.splitlines():
        before, separator, after = line.partition(' - ')
        fields = before.split()
        if not separator or len(fields) < 5 or not after.split():
            continue
        mount = PurePosixPath(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), fields[4]))
        if target == mount or mount in target.parents:
            matches.append((len(mount.parts), after.split()[0]))
    return max(matches, default=(0, ''), key=lambda row: row[0])[1]


def read_config(path):
    path = Path(path)
    if not path.is_absolute() or path.resolve().is_relative_to(REPO):
        raise ValueError('配置须使用仓库外的绝对路径')
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError('配置不存在或超过 64 KiB')
    if os.name == 'posix' and path.stat().st_mode & 0o077:
        raise ValueError('配置仅允许文件所有者读写，请设置权限为 600')
    try:
        config = json.loads(path.read_text(encoding='utf-8'))
    except (UnicodeError, ValueError):
        raise ValueError('配置必须是有效 UTF-8 JSON') from None
    if not isinstance(config, dict) or not config or set(config) - KEYS:
        raise ValueError('配置为空或含未支持的键；请使用提供的模板')
    if any(not isinstance(v, str) or '\x00' in v for v in config.values()):
        raise ValueError('配置值必须是无空字符的字符串')
    return config


def prepare(config, mode, inherited=None, live=False):
    # App configuration comes from this file, not stale values in an interactive
    # shell. An inherited demo flag still causes preflight to refuse startup.
    env = dict(os.environ if inherited is None else inherited)
    for key in KEYS:
        env.pop(key, None)
    env.update(config)
    env['PYTHONUTF8'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    report = check(env, live=live)

    def record(name, passed, detail):
        report['checks'].append({'check': name, 'result': 'pass' if passed else 'fail', 'detail': detail})

    if sys.platform.startswith('linux'):
        try:
            mountinfo = Path('/proc/self/mountinfo').read_text(encoding='utf-8')
        except OSError:
            mountinfo = ''
        paths = [env.get('ADMIN_DATA_DIR', '')]
        if mode == 'coverage':
            paths.append(env.get('COVERAGE_STATE_FILE', ''))
        unsafe = {'nfs', 'nfs4', 'gpfs', 'cifs', 'smb3', 'ceph', '9p', 'tmpfs', 'ramfs', 'afs', 'lustre', 'glusterfs'}
        types = [filesystem_at(Path(path).resolve().as_posix(), mountinfo) for path in paths]
        record('sqlite_filesystem', all(t and t not in unsafe and not t.startswith('fuse') for t in types),
               'SQLite 不放已知网络/内存文件系统；此检查不证明容器重建后数据仍保留')
    report['not_covered'].append('实际挂载的持久性、容器重建后的数据恢复及平台端口映射')

    port = env.get('ADMIN_BIND_PORT', '8766')
    valid_port = port.isascii() and port.isdecimal() and 1024 <= int(port) <= 65535
    record('bind_port', valid_port, '管理服务只能使用非特权端口，始终监听 127.0.0.1')
    command = [str(BACKEND / 'run.py'), '--port', port]
    if mode in ('student-sync', 'coverage'):
        record('sync_identity', len(env.get('ADMIN_TOKEN', '')) >= 32,
               '交接任务需要有效管理令牌；是否与账号匹配由服务校验')
        command = [str(BACKEND / 'sync_worker.py'), '--admin', 'http://127.0.0.1:' + port]
    if mode == 'student-sync':
        source = env.get('STUDENT_SOURCE_ID', '')
        try:
            TypeAdapter(ID).validate_python(source)
            valid_source = True
        except ValueError:
            valid_source = False
        feed = env.get('STUDENT_FEED_PATH', '')
        valid_feed = (feed.startswith('/') and not feed.startswith('//')
                      and not any(c in feed for c in ('?', '#', '\\', '\r', '\n')))
        record('student_feed', bool(valid_source and valid_feed and env.get('STUDENT_SERVICE_TOKEN')),
               '须填写学生组确认的来源、受授权的变更接口路径及服务令牌')
        command += ['student', '--student', env.get('STUDENT_BASE_URL', ''),
                    '--source-id', source, '--feed-path', feed]
    elif mode == 'coverage':
        path = Path(env.get('COVERAGE_STATE_FILE', ''))
        valid_state = (path.is_absolute() and not path.resolve().is_relative_to(REPO)
                       and path.parent.is_dir() and (not path.exists() or path.is_file()))
        record('coverage_state', valid_state, '覆盖日志须位于仓库外，父目录须已存在')
        command += ['coverage', '--proposition', env.get('PROPOSITION_BASE_URL', ''),
                    '--state-file', str(path)]
    elif mode != 'serve':
        raise ValueError('不支持的启动模式')
    # The gateway needs the proposition service token for authorized question
    # edits. Student synchronization credentials remain outside the HTTP process.
    # Tokens stay in the environment, never argv or browser configuration.
    if mode == 'serve':
        env.pop('STUDENT_SERVICE_TOKEN', None)
        if env.get('ADMIN_AUTH_FILE'):
            env.pop('ADMIN_TOKEN', None)
    report['ok'] = all(row['result'] == 'pass' for row in report['checks'])
    report['scope'] = 'container_' + mode
    return report, [sys.executable, *command], env


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--mode', choices=['serve', 'student-sync', 'coverage'], default='serve')
    parser.add_argument('--check', action='store_true', help='仅检查，不启动或写入数据库')
    parser.add_argument('--live', action='store_true', help='同时检查已运行服务及 HTTPS，须搭配 --check')
    args = parser.parse_args()
    if args.live and not args.check:
        parser.error('--live 须搭配 --check')
    try:
        config = read_config(args.config)
        report, command, env = prepare(config, args.mode, live=args.live)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        parser.exit(1, '配置读取失败；核对路径、600 权限、JSON 格式及模板，不输出配置原值。\n')
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    if not report['ok']:
        return 1
    if args.check:
        return 0
    os.umask(0o077)
    os.chdir(BACKEND)
    # Replace this process: Ctrl+C/SIGTERM reaches uvicorn/the one-shot sync job.
    os.execve(sys.executable, command, env)


if __name__ == '__main__':
    raise SystemExit(main())
