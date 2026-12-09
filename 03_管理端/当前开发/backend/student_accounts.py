"""Admin-only proxy for actual student accounts; no credentials forwarded from browser."""
import json
import os
import re
from urllib.parse import quote
import httpx
from fastapi import Depends, HTTPException, Request, Response


def install(app, writer):
    @app.api_route('/api/student-accounts', methods=['GET'])
    @app.api_route('/api/student-accounts/{path:path}', methods=['GET','POST','PUT'])
    async def accounts(request: Request, path: str = '', account=Depends(writer)):
        from portal import base_url
        identity=r'S-[A-F0-9]{32}'
        allowed = ((request.method=='GET' and (path=='' or re.fullmatch(identity+r'(?:/history)?',path)))
                   or (request.method=='PUT' and re.fullmatch(identity,path))
                   or (request.method=='POST' and (path=='invitations' or re.fullmatch(identity+r'/(?:status|renew)',path)
                                                  or re.fullmatch(r'actions/[1-9][0-9]*/undo',path))))
        if not allowed:raise HTTPException(404,'未开放的账号接口')
        token=os.getenv('STUDENT_ACCOUNT_TOKEN','')
        if len(token)<32:raise HTTPException(503,'学生账号管理身份尚未配置')
        body=bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body)>16384:raise HTTPException(413,'账号请求过大')
        headers={'Authorization':'Bearer '+token,'X-Account-Actor':quote(account['actor'],safe=''),'Content-Type':'application/json'}
        if request.method!='GET':
            key=request.headers.get('idempotency-key','')
            if not re.fullmatch(r'[A-Za-z0-9_.:-]{8,128}',key):raise HTTPException(400,'写操作需要幂等键')
            headers['Idempotency-Key']=key
        try:
            async with httpx.AsyncClient(trust_env=False,follow_redirects=False,timeout=15) as c:
                upstream=await c.request(request.method,base_url('student')+'/api/v1/accounts'+('/'+path if path else ''),
                        params=request.query_params,headers=headers,content=bytes(body))
            if upstream.is_redirect or upstream.status_code>=500:raise HTTPException(502,'学生账号服务暂不可用，刷新核对后重试')
            # Student route only exposes a fixed allowlist; never pass cookies or service headers.
            value=upstream.json()
            return Response(json.dumps(value,ensure_ascii=False),status_code=upstream.status_code,media_type='application/json')
        except httpx.TimeoutException:raise HTTPException(504,'操作响应超时，请先刷新核对，不要重复新建')
        except (httpx.HTTPError,ValueError):raise HTTPException(502,'学生账号服务连接或响应异常')
