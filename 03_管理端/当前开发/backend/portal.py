"""Same-origin frontend gateway. Upstreams are operator configuration, never user URLs."""
import os
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

WEB = Path(__file__).resolve().parent.parent / 'web'
STUDENT = {
    ('GET', 'api/health'), ('GET', 'api/auth/me'), ('GET', 'api/questions/next'),
    ('GET', 'api/questions/published'), ('POST', 'api/questions/select'),
    ('POST', 'api/auth/login'), ('POST', 'api/auth/logout'), ('POST', 'api/auth/register'),
    ('POST', 'api/auth/invitation'), ('POST', 'api/auth/verify-email'), ('POST', 'api/auth/resend-verification'),
    ('POST', 'api/recordings'), ('GET', 'api/recordings'),
}


def allowed(service, method, path):
    if any(part in ('.', '..') for part in path.split('/')):
        return False
    identifier = r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}'
    if service == 'student':
        return ((method, path) in STUDENT or
                method == 'GET' and bool(re.fullmatch(r'api/recordings/' + identifier + r'/(audio|diagnosis)', path)))
    if service != 'proposition':
        return False
    if method == 'GET':
        return bool(re.fullmatch(r'api/(levels|statistics|actions|export/questions|questions(?:/' +
                                 identifier + r'(?:/(?:history|snapshot))?)?)', path))
    if method == 'POST':
        return bool(re.fullmatch(r'api/(questions(?:/import|/' + identifier +
                    r'/(?:status|publish|restore))?|pipeline/(?:validate|stats|publish)|actions/' +
                    identifier + r'/undo)', path))
    return method in ('PUT', 'DELETE') and bool(re.fullmatch(r'api/questions/' + identifier, path))


def base_url(service):
    value = os.environ.get(service.upper() + '_BASE_URL', '').rstrip('/')
    if not value:
        raise HTTPException(503, '该业务服务尚未配置，请联系部署维护者')
    p = urlsplit(value)
    if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise HTTPException(503, '业务服务地址配置无效')
    return value


def install(app, current, writer):
    app.mount('/web', StaticFiles(directory=WEB), name='unified-web')
    app.mount('/components', StaticFiles(directory=WEB.parent / 'web-components'), name='shared-components')

    @app.get('/workspace')
    @app.get('/static/auth.html', include_in_schema=False)
    @app.get('/teal/', include_in_schema=False)
    @app.get('/blue/', include_in_schema=False)
    def workspace():
        return FileResponse(WEB / 'index.html')

    @app.get('/teal', include_in_schema=False)
    @app.get('/blue', include_in_schema=False)
    def canonical_workspace(request: Request):
        target = request.url.path + '/'
        if request.url.query:
            target += '?' + request.url.query
        return RedirectResponse(target, status_code=307)

    @app.get('/api/portal/config')
    def config():
        return {'student_configured': bool(os.environ.get('STUDENT_BASE_URL')),
                'proposition_configured': bool(os.environ.get('PROPOSITION_BASE_URL')),
                'fixtures_enabled': os.environ.get('PORTAL_FIXTURES', '1') != '0',
                'mode': 'isolated_demo' if os.environ.get('PORTAL_DEMO') == '1' else 'integration'}

    @app.get('/api/portal/student-statistics')
    async def student_statistics(account=Depends(current)):
        token=os.environ.get('STUDENT_STATS_TOKEN','')
        if len(token)<32:
            raise HTTPException(503,'学生注册统计身份尚未配置')
        try:
            async with httpx.AsyncClient(timeout=5,follow_redirects=False,trust_env=False) as client:
                response=await client.get(base_url('student')+'/api/v1/integration/statistics',
                                          headers={'Authorization':'Bearer '+token})
            if not response.is_success:
                raise HTTPException(502,'学生注册统计暂时不可用，请核对汇总接口授权')
            data=response.json()
            total,verified=data.get('registered_user_total'),data.get('verified_user_total')
            if (type(total) is not int or type(verified) is not int or not 0<=verified<=total or
                    data.get('scope')!='current_student_database' or
                    data.get('data_source') not in {'authorized_test','authorized_collection'}):
                raise ValueError('invalid aggregate')
        except httpx.TimeoutException:
            raise HTTPException(504,'学生注册统计响应超时，请稍后刷新')
        except (httpx.HTTPError,ValueError,AttributeError):
            raise HTTPException(502,'学生注册统计响应无效，请联系学生组核对')
        # Only counts and explicit scope cross this boundary; never forward user rows.
        return {'registered_user_total':total,'verified_user_total':verified,
                'scope':data['scope'],'data_source':data['data_source']}

    @app.api_route('/gateway/student/{path:path}', methods=['GET', 'POST'])
    async def student(path: str, request: Request):
        return await relay('student', path, request)

    @app.api_route('/gateway/proposition/{path:path}', methods=['GET', 'POST', 'PUT', 'DELETE'])
    async def proposition(path: str, request: Request, account=Depends(current)):
        if (request.method != 'GET' or path == 'api/export/questions') and account['role'] != 'admin':
            raise HTTPException(403, '只读身份不能修改或批量导出命题数据')
        return await relay('proposition', path, request)


async def relay(service, path, request):
    if not allowed(service, request.method, path):
        raise HTTPException(404, '未开放的业务接口')
    # Apply a streaming cap before buffering multipart uploads.
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 22 * 1024 * 1024:
            raise HTTPException(413, '上传文件超过 20 MiB，请缩短录音')
    headers = {}
    for key in ('content-type', 'origin'):
        if request.headers.get(key):
            headers[key] = request.headers[key]
    if service == 'student':
        cookie = request.cookies.get('student_session')
        if cookie and re.fullmatch(r'[A-Za-z0-9_-]+', cookie):
            headers['cookie'] = 'student_session=' + cookie
    elif os.environ.get('PROPOSITION_SERVICE_TOKEN'):
        headers['authorization'] = 'Bearer ' + os.environ['PROPOSITION_SERVICE_TOKEN']
    if service == 'proposition' and request.method != 'GET':
        key = request.headers.get('idempotency-key') or str(uuid.uuid4())
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{8,128}', key):
            raise HTTPException(422, 'Idempotency-Key 必须是 8—128 个字母、数字或 ._:-')
        headers['idempotency-key'] = key
    if service == 'student' and path.endswith('/audio') and request.headers.get('range'):
        value = request.headers['range']
        if not re.fullmatch(r'bytes=\d*-\d*', value) or value == 'bytes=-':
            raise HTTPException(416, '无效音频范围')
        headers['range'] = value
    try:
        async with httpx.AsyncClient(timeout=45, follow_redirects=False, trust_env=False) as client:
            upstream = await client.request(request.method, base_url(service) + '/' + path,
                                            params=request.query_params, headers=headers, content=bytes(body))
    except httpx.TimeoutException:
        raise HTTPException(504, '业务服务响应超时，操作结果需刷新核对后再重试')
    except httpx.HTTPError:
        raise HTTPException(502, '业务服务暂时不可用，请稍后重试')
    if upstream.is_redirect:
        raise HTTPException(502, '业务服务发生未配置的跳转')
    if upstream.status_code >= 500:
        raise HTTPException(upstream.status_code, '上游服务处理失败，请联系对应小组核查')
    response = Response(upstream.content, status_code=upstream.status_code,
                        media_type=upstream.headers.get('content-type', 'application/json'))
    for key in ('content-disposition', 'content-range', 'accept-ranges', 'x-question-count', 'x-export-schema'):
        if key in upstream.headers:
            response.headers[key] = upstream.headers[key]
    if 'idempotency-key' in headers:
        response.headers['Idempotency-Key'] = headers['idempotency-key']
    if service == 'student':
        for cookie in upstream.headers.get_list('set-cookie'):
            if cookie.startswith('student_session='):
                response.headers.append('set-cookie', cookie)
    return response
