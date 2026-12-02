import hashlib
import sys
from pathlib import Path
import httpx
import pytest
from fastapi.testclient import TestClient
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app import create_app
import portal
TOKEN='portal-test-token-'+'x'*40
VIEW='portal-view-token-'+'y'*40
AUTH={'Authorization':'Bearer '+TOKEN}

@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setenv('STUDENT_BASE_URL','http://student.test')
    monkeypatch.setenv('PROPOSITION_BASE_URL','http://proposition.test')
    accounts=[{'actor':'tester','role':'admin','token_sha256':hashlib.sha256(TOKEN.encode()).hexdigest()},
              {'actor':'reader','role':'viewer','token_sha256':hashlib.sha256(VIEW.encode()).hexdigest()}]
    with TestClient(create_app(tmp_path,accounts)) as c: yield c

@pytest.mark.parametrize('path',['/','/static/auth.html','/web/senior.css','/workspace','/teal/','/blue/','/web/theme.mjs','/web/app.mjs','/web/queue.mjs','/web/style.css','/components/management.mjs'])
def test_web_assets(client,path):
    r=client.get(path)
    assert r.status_code==200
    assert r.headers['x-content-type-options']=='nosniff'


@pytest.mark.parametrize('entry',['teal','blue'])
def test_fixed_entry_keeps_query_and_has_absolute_assets(client,entry):
    import re
    response=client.get('/'+entry+'?source=mail&theme=senior',follow_redirects=False)
    assert response.status_code==307
    assert response.headers['location']=='/'+entry+'/?source=mail&theme=senior'
    page=client.get(response.headers['location'])
    assert page.status_code==200 and 'theme-choice' not in page.text
    assets=re.findall(r'(?:src|href)="([^"#]+)"',page.text)
    assert assets and all(path.startswith('/') for path in assets)
    for path in assets:
        assert client.get(path).status_code==200


def test_fixed_entries_do_not_expose_nested_service_or_private_paths(client):
    for path in ['/blue/backend/app.py','/teal/.env','/blue/api/health']:
        assert client.get(path).status_code==404


def test_config_marks_disabled_fixtures_without_changing_demo_scope(client,monkeypatch):
    monkeypatch.setenv('PORTAL_DEMO','1')
    monkeypatch.setenv('PORTAL_FIXTURES','0')
    config=client.get('/api/portal/config').json()
    assert config['fixtures_enabled'] is False
    assert config['mode']=='isolated_demo'
    monkeypatch.delenv('PORTAL_FIXTURES')
    assert client.get('/api/portal/config').json()['fixtures_enabled'] is True

@pytest.mark.parametrize('path',['/web/../backend/app.py','/web/.env','/gateway/student/api/admin/users','/gateway/student/api/recordings/R1/diagnosis','/gateway/student/http://evil.test'])
def test_private_and_unlisted_paths_not_exposed(client,path):
    assert client.get(path).status_code==404


def test_proposition_requires_authority(client):
    assert client.get('/gateway/proposition/api/levels').status_code==401
    r=client.post('/gateway/proposition/api/pipeline/publish',headers={'Authorization':'Bearer '+VIEW},json={'level':1})
    assert r.status_code==403


def test_cookie_session_enforces_origin(client):
    client.post('/api/session',headers=AUTH)
    assert client.post('/gateway/proposition/api/pipeline/publish',json={'level':1}).status_code==403


def stub(monkeypatch,handler):
    cls=httpx.AsyncClient
    monkeypatch.setattr(portal.httpx,'AsyncClient',lambda **kw:cls(transport=httpx.MockTransport(handler),**kw))


def test_student_proxy_forwards_only_student_cookie(client,monkeypatch):
    seen=[]
    def handler(req):
        seen.append(req)
        return httpx.Response(200,json={'anonymous_id':'S-fixture'},headers={'set-cookie':'student_session=new-session; HttpOnly; Path=/; SameSite=strict'})
    stub(monkeypatch,handler)
    client.cookies.set('student_session','student-test-session')
    client.cookies.set('admin_session','private-admin-session')
    r=client.get('/gateway/student/api/auth/me',headers=AUTH)
    assert r.status_code==200
    assert seen[0].headers['cookie']=='student_session=student-test-session'
    assert 'authorization' not in seen[0].headers
    assert 'HttpOnly' in r.headers['set-cookie']


def test_proposition_never_receives_browser_credentials(client,monkeypatch):
    seen=[]
    def handler(req):
        seen.append(req);return httpx.Response(200,json={'items':[],'total':0})
    stub(monkeypatch,handler)
    assert client.get('/gateway/proposition/api/questions?level=2',headers=AUTH).status_code==200
    assert 'authorization' not in seen[0].headers and 'cookie' not in seen[0].headers
    assert str(seen[0].url)=='http://proposition.test/api/questions?level=2'


def test_missing_upstream_is_explicit(client,monkeypatch):
    monkeypatch.delenv('STUDENT_BASE_URL')
    assert client.get('/gateway/student/api/auth/me').status_code==503


def test_unavailable_upstream(client,monkeypatch):
    def handler(req):raise httpx.ConnectError('private internal details')
    stub(monkeypatch,handler)
    r=client.get('/gateway/student/api/auth/me')
    assert r.status_code==502 and 'private internal' not in r.text


def test_upstream_does_not_turn_failure_into_success(client,monkeypatch):
    stub(monkeypatch,lambda req:httpx.Response(400,json={'detail':'题库未达标'}))
    r=client.post('/gateway/proposition/api/pipeline/publish',headers=AUTH,json={'level':1})
    assert r.status_code==400 and r.json()['detail']=='题库未达标'


def test_redirect_is_not_followed(client,monkeypatch):
    stub(monkeypatch,lambda req:httpx.Response(302,headers={'Location':'https://unexpected.test'}))
    assert client.get('/gateway/student/api/auth/me').status_code==502


def test_large_upload_rejected(client):
    assert client.post('/gateway/student/api/recordings',content=b'x'*(22*1024*1024+1)).status_code==413


@pytest.mark.parametrize('method,path',[('GET','api/recordings?limit=20&offset=2'),
    ('GET','api/recordings/R1/audio?variant=original')])
def test_student_history_only_forwards_student_session(client,monkeypatch,method,path):
    seen=[]
    def handler(req):
        seen.append(req)
        return httpx.Response(200,json={'items':[],'total':0}) if req.headers.get('cookie') else httpx.Response(401)
    stub(monkeypatch,handler)
    assert client.request(method,'/gateway/student/'+path,headers=AUTH).status_code==401
    client.cookies.set('student_session','student-only-session')
    assert client.request(method,'/gateway/student/'+path,headers=AUTH).status_code==200
    assert seen[-1].headers['cookie']=='student_session=student-only-session'
    assert 'authorization' not in seen[-1].headers


@pytest.mark.parametrize('method,path',[
    ('GET','api/questions/published?level=2&limit=20&offset=0'),
    ('POST','api/questions/select')])
def test_student_question_selection_uses_only_student_identity(client,monkeypatch,method,path):
    seen=[]
    def handler(req):
        seen.append(req)
        return httpx.Response(200,json={'items':[]}) if req.headers.get('cookie')=='student_session=student-only-session' else httpx.Response(401)
    stub(monkeypatch,handler)
    kwargs={'json':{'question_id':'L2-001'}} if method=='POST' else {}
    # A management token must not grant student access or reach the student service.
    assert client.request(method,'/gateway/student/'+path,headers=AUTH,**kwargs).status_code==401
    client.cookies.set('student_session','student-only-session')
    response=client.request(method,'/gateway/student/'+path,headers=AUTH,**kwargs)
    assert response.status_code==200
    assert 'authorization' not in seen[-1].headers
    assert seen[-1].headers['cookie']=='student_session=student-only-session'
    assert str(seen[-1].url)=='http://student.test/'+path
    if method=='POST':
        import json
        assert json.loads(seen[-1].content)=={'question_id':'L2-001'}


def test_student_selection_keeps_upstream_publication_rejection(client,monkeypatch):
    stub(monkeypatch,lambda req:httpx.Response(403,json={'detail':'题目尚未发布'}))
    response=client.post('/gateway/student/api/questions/select',json={'question_id':'UNPUBLISHED'})
    assert response.status_code==403 and response.json()['detail']=='题目尚未发布'


@pytest.mark.parametrize('method,path',[
    ('POST','api/questions'),('PUT','api/questions/Q-1'),('DELETE','api/questions/Q-1'),
    ('POST','api/questions/Q-1/restore'),('POST','api/questions/import'),
    ('POST','api/actions/123/undo'),('GET','api/questions/Q-1/history'),
    ('GET','api/questions/Q-1/snapshot'),('GET','api/export/questions'),
    ('GET','api/statistics'),('GET','api/actions')])
def test_proposition_editor_routes_and_service_credentials(client,monkeypatch,method,path):
    secret='proposition-server-only-token'
    monkeypatch.setenv('PROPOSITION_SERVICE_TOKEN',secret)
    seen=[]
    def handler(req):seen.append(req);return httpx.Response(200,json={'ok':True})
    stub(monkeypatch,handler)
    headers=AUTH|{'Idempotency-Key':'edit-key-123456'}
    response=client.request(method,'/gateway/proposition/'+path,headers=headers,json={})
    assert response.status_code==200,response.text
    assert seen[0].headers['authorization']=='Bearer '+secret
    assert 'cookie' not in seen[0].headers
    assert secret not in response.text and secret not in str(response.headers)
    if method!='GET':
        assert seen[0].headers['idempotency-key']=='edit-key-123456'
        assert response.headers['idempotency-key']=='edit-key-123456'
        assert client.request(method,'/gateway/proposition/'+path,headers={'Authorization':'Bearer '+VIEW},json={}).status_code==403


def test_gateway_generates_key_and_rejects_invalid_key(client,monkeypatch):
    seen=[]
    def handler(req):seen.append(req);return httpx.Response(201,json={'id':'Q1'})
    stub(monkeypatch,handler)
    response=client.post('/gateway/proposition/api/questions',headers=AUTH,json={})
    assert len(response.headers['idempotency-key'])==36
    assert seen[-1].headers['idempotency-key']==response.headers['idempotency-key']
    response=client.post('/gateway/proposition/api/questions',headers=AUTH|{'Idempotency-Key':'short'},json={})
    assert response.status_code==422 and len(seen)==1


def test_audio_range_and_export_metadata(client,monkeypatch):
    seen=[]
    def handler(req):
        seen.append(req)
        if req.url.path.endswith('/audio'):
            return httpx.Response(206,content=b'RIFF',headers={'content-type':'audio/wav',
                'content-range':'bytes 0-3/10','accept-ranges':'bytes'})
        return httpx.Response(200,content=b'PK',headers={'content-type':'application/zip',
            'content-disposition':'attachment; filename="questions.zip"','x-question-count':'7701'})
    stub(monkeypatch,handler)
    response=client.get('/gateway/student/api/recordings/R1/audio',headers={'Range':'bytes=0-3'})
    assert response.status_code==206 and response.headers['content-range']=='bytes 0-3/10'
    assert seen[-1].headers['range']=='bytes=0-3'
    response=client.get('/gateway/proposition/api/export/questions',headers=AUTH)
    assert response.headers['content-disposition']=='attachment; filename="questions.zip"'
    assert response.headers['x-question-count']=='7701'


@pytest.mark.parametrize('method,path',[('POST','api/v1/integration/coverage'),
    ('PUT','api/v1/integration/coverage'),('POST','api/questions/Q1/recorded'),
    ('GET','api/questions/../../admin'),('GET','api/v1/integration/changes')])
def test_internal_sync_routes_remain_closed(client,method,path):
    assert not portal.allowed('proposition',method,path)
    assert not portal.allowed('student',method,path)


def test_viewer_cannot_export_full_question_bank(client):
    response=client.get('/gateway/proposition/api/export/questions',headers={'Authorization':'Bearer '+VIEW})
    assert response.status_code==403


def test_student_aggregate_requires_management_and_dedicated_token(client,monkeypatch):
    path='/api/portal/student-statistics'
    assert client.get(path).status_code==401
    assert client.get(path,headers=AUTH).status_code==503
    secret='stats-server-only-'+'s'*40
    monkeypatch.setenv('STUDENT_STATS_TOKEN',secret)
    seen=[]
    def handler(req):
        seen.append(req)
        return httpx.Response(200,json={'registered_user_total':12,'verified_user_total':9,
            'scope':'current_student_database','data_source':'authorized_test',
            'users':[{'email':'must-not-expose@example.invalid'}]})
    stub(monkeypatch,handler)
    client.cookies.set('student_session','unrelated-student-cookie')
    for token in [TOKEN,VIEW]:
        result=client.get(path,headers={'Authorization':'Bearer '+token})
        assert result.status_code==200
        assert result.json()=={'registered_user_total':12,'verified_user_total':9,
            'scope':'current_student_database','data_source':'authorized_test'}
    assert seen[0].headers['authorization']=='Bearer '+secret
    assert 'cookie' not in seen[0].headers
    assert 'must-not-expose' not in result.text and secret not in result.text
    assert str(seen[0].url)=='http://student.test/api/v1/integration/statistics'


@pytest.mark.parametrize('total,verified',[(True,0),(-1,0),(1,2),('3',1)])
def test_student_aggregate_rejects_invalid_counts(client,monkeypatch,total,verified):
    monkeypatch.setenv('STUDENT_STATS_TOKEN','s'*40)
    stub(monkeypatch,lambda req:httpx.Response(200,json={'registered_user_total':total,
        'verified_user_total':verified,'scope':'current_student_database','data_source':'authorized_test'}))
    response=client.get('/api/portal/student-statistics',headers=AUTH)
    assert response.status_code==502
    assert 'registered_user_total' not in response.json()


def test_student_aggregate_upstream_failure_does_not_report_zero(client,monkeypatch):
    monkeypatch.setenv('STUDENT_STATS_TOKEN','s'*40)
    stub(monkeypatch,lambda req:httpx.Response(401,json={'detail':'private upstream detail'}))
    response=client.get('/api/portal/student-statistics',headers=AUTH)
    assert response.status_code==502 and 'private upstream detail' not in response.text
