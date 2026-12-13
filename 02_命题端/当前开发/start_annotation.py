"""Deployment entry point: initialize a NEW instance, publish seven levels, then serve."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8001)
    parser.add_argument('--data-dir', type=Path, default=ROOT / 'runtime-data')
    parser.add_argument('--prepare-only', action='store_true', help='初始化并检查后退出，不启动服务')
    args = parser.parse_args()
    os.chdir(ROOT)
    manifest = json.loads((ROOT / 'banks/BANK_MANIFEST_20261129.json').read_text(encoding='utf-8-sig'))
    for level, info in manifest['levels'].items():
        path = ROOT / f'banks/level{level}/final.json'
        from scripts.manual_review import bank_hash_matches
        if not bank_hash_matches(ROOT, int(level), info['sha256']):
            raise SystemExit(f'{level} 级题库摘要不符，停止启动；请核对发布版本')
    data = args.data_dir.resolve()
    data.mkdir(parents=True, exist_ok=True)
    token_file = data / 'service-token.txt'
    token = os.environ.get('PROPOSITION_SERVICE_TOKEN', '').strip()
    if not token:
        if token_file.exists():
            token = token_file.read_text(encoding='utf-8').strip()
        else:
            token = secrets.token_urlsafe(40)
            with open(token_file, 'x', encoding='utf-8') as stream:
                stream.write(token)
            try:
                token_file.chmod(0o600)
            except OSError:
                pass
        print('服务令牌保存在私有文件：', token_file, flush=True)
    if len(token) < 32:
        raise SystemExit('服务令牌至少需要 32 字符')
    os.environ['PROPOSITION_SERVICE_TOKEN'] = token
    os.environ['BANK_DB'] = str(data / 'bank.db')
    os.environ['ANNOTATION_DATA_DIR'] = str(data / 'annotations')
    os.environ.setdefault('CORS_ORIGINS', f'http://127.0.0.1:{args.port},http://localhost:{args.port}')
    bank = data / 'bank.db'
    if not bank.exists():
        # Mark ownership before initialization so an interrupted first import can
        # be retried without treating an unrelated database as ours.
        (data / 'initializing.json').write_text(json.dumps({'schema': 'annotation-release-bootstrap-v1'}), encoding='utf-8')
    if (data / 'initializing.json').exists():
        subprocess.run([sys.executable, 'scripts/bootstrap_db.py', '--db', str(bank)], check=True)
        from backend.main import PublishBody, publish_level
        for level in range(1, 8):
            publish_level(PublishBody(level=level), authorization='Bearer ' + token)
            print(f'第 {level} 级发布门禁通过', flush=True)
        (data / 'initializing.json').unlink()
    with sqlite3.connect(bank) as conn:
        counts = conn.execute('SELECT level,status,count(*) FROM questions WHERE deleted=0 GROUP BY level,status ORDER BY level').fetchall()
        total = conn.execute('SELECT count(*) FROM questions WHERE deleted=0').fetchone()[0]
    print(json.dumps({'questions_total': total, 'by_level_status': counts}, ensure_ascii=False), flush=True)
    if args.prepare_only:
        return
    print(f'人工标注工作台：http://{args.host}:{args.port}/annotation/', flush=True)
    print('保持此终端运行；Ctrl+C 关闭。后续启动沿用同一数据目录，不清空已有数据。', flush=True)
    import uvicorn
    uvicorn.run('backend.main:app', host=args.host, port=args.port)


if __name__ == '__main__':
    main()
