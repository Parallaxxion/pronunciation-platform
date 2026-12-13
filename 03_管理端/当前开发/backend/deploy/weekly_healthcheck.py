"""Read-only maintenance check. Never uploads audio, changes data or prints secrets."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse, quote
from urllib.request import Request, build_opener, HTTPRedirectHandler


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # Do not forward a service credential to another origin.


def checked_base(value):
    parsed = urlparse(value)
    if (parsed.username or parsed.password or parsed.query or parsed.fragment or
            parsed.path not in ('', '/') or not parsed.hostname):
        raise ValueError('请输入不含账号、路径或查询参数的网页来源地址')
    if parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', 'localhost', '::1')):
        raise ValueError('远程检查需要 HTTPS；HTTP 仅允许本机回环地址')
    return value.rstrip('/')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--base', required=True)
    ap.add_argument('--token-file', type=Path, required=True)
    ap.add_argument('--source-id', help='实际同步来源编号；不填写则不检查游标')
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    try:
        base = checked_base(args.base)
        if os.name != 'nt' and args.token_file.stat().st_mode & 0o077:
            raise ValueError('令牌文件权限过宽，请先 chmod 600')
        token = args.token_file.read_text().strip()
        if not token or '\n' in token or '\r' in token:
            raise ValueError('令牌文件为空或格式错误')
    except (ValueError, OSError) as exc:
        ap.error(str(exc))
    checks, warnings = [], []
    opener = build_opener(NoRedirect())

    def get(name, route, auth=False):
        headers = {'Authorization': 'Bearer '+token} if auth else {}
        try:
            with opener.open(Request(base+route, headers=headers), timeout=15) as response:
                value = json.load(response)
            checks.append({'name': name, 'passed': True})
            return value
        except (HTTPError, URLError, OSError, ValueError) as exc:
            checks.append({'name': name, 'passed': False,
                           'error': 'HTTP '+str(exc.code) if isinstance(exc, HTTPError) else type(exc).__name__})
            return None

    health = get('management_health', '/api/health')
    if health is not None and health.get('status') != 'ok':
        checks[-1]['passed'] = False
    config = get('portal_config', '/api/portal/config')
    stats = get('statistics', '/api/v1/admin/statistics', True)
    tasks = get('annotation_tasks', '/api/v1/admin/annotation-tasks?limit=1', True)
    targets = get('collection_targets', '/api/v1/admin/collection-targets', True)
    sync = get('sync_cursor', '/api/v1/admin/integration/sources/'+quote(args.source_id, safe=''), True) if args.source_id else None
    if targets and targets.get('default_target') is None and not targets.get('levels'):
        warnings.append('未配置默认/分级采集目标；还需核对逐题目标，不应把未知缺口记为零')
    if sync is not None and not sync.get('updated_at'):
        warnings.append('此来源尚无同步记录；请核对来源编号并用授权测试录音走通链路')
    result = {'checked_at': datetime.now(timezone.utc).isoformat(),
              'scope': 'read_only_management_and_integration_metadata',
              'ok': all(c['passed'] for c in checks), 'checks': checks, 'warnings': warnings,
              'summary': {'service_version': (health or {}).get('version'),
                          'mode': (config or {}).get('mode'),
                          'active_recordings': (stats or {}).get('recording_count'),
                          'annotation_task_count': (tasks or {}).get('total'),
                          'target_config_version': (targets or {}).get('version'),
                          'sync_updated_at': (sync or {}).get('updated_at')},
              'not_checked': ['actual microphone', 'SMTP delivery', 'ASR accuracy',
                              'backup restore', 'upstream availability', 'public HTTPS reachability']}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    print(json.dumps({'ok': result['ok'], 'checks':len(checks), 'warnings':len(warnings), 'report':str(args.output)}, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
