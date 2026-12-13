"""Install inside the current management backend; uses its real Store and session dependencies.

In create_app(), before `from portal import install`:
    from admin_annotation_extension import install as install_annotations
    install_annotations(app, store, current, writer)

No machine diagnosis is overwritten by human gold. Human records are read live
from the proposition gold store through management-authorized routes.
"""
import hashlib
import json
import logging
import os
import re
import threading
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse

LOG = logging.getLogger(__name__)
ASSETS = {'index.html', 'style.css', 'app.mjs', 'core.mjs'}
READ_PATH = re.compile(r'(api/annotations/(tasks(?:/[a-f0-9]{32}(?:/(?:audio|history))?)?|next|export)'
                       r'|api/v1/integration/annotations)')
WRITE_PATH = re.compile(r'api/annotations/tasks/[a-f0-9]{32}/gold')


def install(app, store, current, writer):
    base = os.environ.get('PROPOSITION_BASE_URL', '').rstrip('/')
    token = os.environ.get('PROPOSITION_SERVICE_TOKEN', '')
    parsed = urlsplit(base)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or not token):
        raise RuntimeError('标注接入需要有效的 PROPOSITION_BASE_URL 和 PROPOSITION_SERVICE_TOKEN')
    headers = {'Authorization': 'Bearer ' + token}
    stop = threading.Event()
    lock = threading.Lock()
    synced = {}
    app.state.annotation_sync = {'ok': False, 'synced': 0, 'error': '尚未同步'}

    def sync_once():
        if not lock.acquire(blocking=False):
            return app.state.annotation_sync
        try:
            with store.db() as conn:
                source = 'admin-' + conn.execute("SELECT value FROM settings WHERE key='instance'").fetchone()[0]
                recordings = store.list(conn, 'recordings') + store.list(conn, 'recordings', True)
            count = 0
            with httpx.Client(base_url=base, headers=headers, timeout=30, trust_env=False,
                              follow_redirects=False) as client:
                for recording in recordings:
                    rid = recording['recording_id']
                    if synced.get(rid) == recording['version']:
                        continue
                    snapshot = recording['question_snapshot']
                    if not snapshot.get('question_version'):
                        raise ValueError('录音冻结题面缺少 question_version，需核查历史来源')
                    revision = snapshot.get('source_content_revision') or snapshot.get('content_revision')
                    if not revision:
                        # Content-derived, never substituted with the current question.
                        revision = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False,
                            sort_keys=True, separators=(',', ':')).encode()).hexdigest()
                    task = {
                        'source_id': source, 'recording_id': rid,
                        'source_version': recording['version'], 'speaker_id': recording['speaker_id'],
                        'question_snapshot': {**snapshot, 'content_revision': revision},
                        'machine': recording['diagnosis'], 'audio_sha256': recording['wav_sha256'],
                        'data_source': recording['data_source'],
                        'consent_reference': recording.get('consent_reference'),
                        'recorded_at': recording.get('recorded_at'),
                        'device': json.dumps(recording.get('device', {}), ensure_ascii=False),
                        'deleted': recording['deleted'],
                    }
                    response = client.post('/api/v1/integration/annotation-tasks', json={'items': [task]})
                    response.raise_for_status()
                    task_id = response.json()['items'][0]['id']
                    if not recording['deleted']:
                        digest = recording['wav_sha256']
                        if not re.fullmatch(r'[a-f0-9]{64}', digest):
                            raise ValueError('录音摘要格式无效')
                        path = store.audio / digest
                        if path.stat().st_size > 32 * 1024 * 1024:
                            raise ValueError('录音超过标注单条 32 MiB 限制')
                        audio = path.read_bytes()
                        if hashlib.sha256(audio).hexdigest() != digest:
                            raise ValueError('管理端音频摘要不一致')
                        response = client.put(f'/api/annotations/tasks/{task_id}/audio', content=audio,
                                              headers={'Content-Type': 'audio/wav'})
                        response.raise_for_status()
                    synced[rid] = recording['version']
                    count += 1
            from annotation_bridge import pull_gold
            gold_cursor = pull_gold(store, base, headers, source)
            app.state.annotation_sync = {'gold_cursor': gold_cursor, 'ok': True, 'synced': len(synced), 'updated': count, 'error': None}
        except (httpx.HTTPError, ValueError, KeyError, OSError) as error:
            # No private payloads, URLs, or token-bearing request objects in status/logs.
            if isinstance(error, httpx.HTTPStatusError):
                detail = f'标注服务返回 HTTP {error.response.status_code}，请核对版本和接入契约'
            elif isinstance(error, ValueError):
                detail = str(error)
            else:
                detail = '标注同步失败，请核对业务服务、录音文件及字段'
            app.state.annotation_sync = {'ok': False, 'synced': len(synced), 'error': detail}
            LOG.warning('annotation sync failed: %s', detail)
        finally:
            lock.release()
        return app.state.annotation_sync

    def worker():
        while not stop.is_set():
            sync_once()
            stop.wait(3)

    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(instance):
        async with original_lifespan(instance):
            thread = threading.Thread(target=worker, name='annotation-sync', daemon=True)
            thread.start()
            try:
                yield
            finally:
                stop.set()
                # Worker has bounded upstream timeouts and writes only after full validation.
                await __import__('asyncio').to_thread(thread.join, 35)
    app.router.lifespan_context = lifespan

    async def relay(path, request, write=False, content=None):
        outgoing = {}
        for key in ('content-type', 'idempotency-key', 'range'):
            if key in request.headers:
                outgoing[key] = request.headers[key]
        if write:
            chunks = bytearray()
            async for chunk in request.stream():
                if len(chunks) + len(chunk) > 2 * 1024 * 1024:
                    raise HTTPException(413, '标注请求超过 2 MiB')
                chunks.extend(chunk)
            content = bytes(chunks)
        try:
            async with httpx.AsyncClient(base_url=base, headers=headers, timeout=45,
                                         trust_env=False, follow_redirects=False) as client:
                upstream = await client.request(request.method, '/' + path, params=request.query_params,
                                                headers=outgoing, content=content)
        except httpx.HTTPError:
            raise HTTPException(502, '标注服务暂时不可用，未保存的编辑请保留')
        if upstream.is_redirect:
            raise HTTPException(502, '标注服务发生非预期跳转')
        response_headers = {'Cache-Control': 'no-store'}
        for key in ('content-type', 'content-disposition', 'accept-ranges', 'content-range'):
            if key in upstream.headers:
                response_headers[key] = upstream.headers[key]
        return Response(upstream.content, upstream.status_code, headers=response_headers)

    @app.get('/api/annotation-sync/status')
    def sync_status(account=Depends(current)):
        return app.state.annotation_sync

    @app.post('/api/annotation-sync/run')
    def sync_now(account=Depends(writer)):
        return sync_once()

    @app.get('/api/annotation-records')
    async def records(request: Request, account=Depends(current)):
        # The backend list can filter by recording_id / speaker_id / source_id.
        return await relay('api/annotations/tasks', request)

    @app.api_route('/api/annotation-proxy/{path:path}', methods=['GET', 'PUT'])
    async def proxy(path: str, request: Request, account=Depends(current)):
        if request.method == 'GET':
            if not READ_PATH.fullmatch(path):
                raise HTTPException(404, '未开放的标注读取路径')
            if path == 'api/annotations/export' and account['role'] != 'admin':
                raise HTTPException(403, '只读身份不能批量导出金标')
        else:
            if account['role'] != 'admin':
                raise HTTPException(403, '只读身份不能保存金标')
            if not WRITE_PATH.fullmatch(path):
                raise HTTPException(404, '未开放的标注写入路径')
        return await relay(path, request, write=request.method == 'PUT')

    @app.get('/annotation')
    def canonical(account=Depends(current)):
        return RedirectResponse('/annotation/', status_code=307)

    @app.get('/annotation/')
    async def workbench(request: Request, account=Depends(current)):
        response = await relay('annotation/index.html', request)
        if response.status_code != 200:
            return response
        html = response.body.decode('utf-8').replace('<script type="module"',
            '<script>window.ANNOTATION_API_BASE="/api/annotation-proxy";</script><script type="module"')
        html = html.replace('href="../manage.html"', 'href="/blue/"').replace('>题目管理</a>', '>返回统一工作区</a>')
        return Response(html, media_type='text/html', headers={'Cache-Control': 'no-store'})

    @app.get('/annotation/{asset}')
    async def asset(asset: str, request: Request, account=Depends(current)):
        if asset not in ASSETS:
            raise HTTPException(404, '文件不存在')
        return await relay('annotation/' + asset, request)

    # Exposed for deterministic integration tests and controlled maintenance.
    app.state.annotation_sync_once = sync_once
