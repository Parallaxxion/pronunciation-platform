import httpx
import pytest
from test_portal import client, stub, AUTH, VIEW

TOKEN='accounts-service-'+('s'*40)
ID='S-'+('A'*32)

@pytest.fixture(autouse=True)
def service(monkeypatch):monkeypatch.setenv('STUDENT_ACCOUNT_TOKEN',TOKEN)


def test_only_administrators_can_list_actual_accounts(client):
    assert client.get('/api/student-accounts').status_code==401
    assert client.get('/api/student-accounts',headers={'Authorization':'Bearer '+VIEW}).status_code==403
    assert client.get('/gateway/student/api/v1/accounts',headers=AUTH).status_code==404


def test_trusted_actor_and_service_token_not_browser_identity(client,monkeypatch):
    seen=[]
    def handler(req):
        seen.append(req)
        return httpx.Response(200,json={'items':[]},headers={'set-cookie':'bad=1'})
    stub(monkeypatch,handler)
    response=client.get('/api/student-accounts?q=test',headers=AUTH|{'X-Account-Actor':'forged','Cookie':'student_session=student-secret'})
    assert response.status_code==200
    request=seen[0]
    assert request.headers['x-account-actor']=='tester'
    assert request.headers['authorization']=='Bearer '+TOKEN
    assert 'cookie' not in request.headers and 'set-cookie' not in response.headers
    assert TOKEN not in response.text
    assert str(request.url)=='http://student.test/api/v1/accounts?q=test'


def test_writes_require_idempotency_and_small_allowlisted_payload(client,monkeypatch):
    seen=[]
    def handler(req):seen.append(req);return httpx.Response(201,json={'ok':True})
    stub(monkeypatch,handler)
    assert client.post('/api/student-accounts/invitations',headers=AUTH,json={}).status_code==400
    headers=AUTH|{'Idempotency-Key':'account-gateway-test'}
    assert client.post('/api/student-accounts/invitations',headers=headers,json={}).status_code==201
    assert seen[-1].headers['idempotency-key']=='account-gateway-test'
    assert client.post('/api/student-accounts/invitations',headers=headers,content=b'x'*16385).status_code==413
    assert client.get('/api/student-accounts/private',headers=AUTH).status_code==404
    assert client.post('/api/student-accounts/'+ID+'/password',headers=headers,json={}).status_code==404


@pytest.mark.parametrize('case,expected',[('timeout',504),('redirect',502),('bad-json',502),('failure',502),('conflict',409)])
def test_upstream_errors_are_explicit(client,monkeypatch,case,expected):
    def handler(req):
        if case=='timeout':raise httpx.ReadTimeout('private server detail')
        if case=='redirect':return httpx.Response(302,headers={'Location':'https://invalid.test'})
        if case=='bad-json':return httpx.Response(200,text='not json')
        return httpx.Response(500 if case=='failure' else 409,json={'detail':'version conflict'})
    stub(monkeypatch,handler)
    response=client.get('/api/student-accounts',headers=AUTH)
    assert response.status_code==expected and 'private server detail' not in response.text


def test_missing_config_and_cookie_origin(client,monkeypatch):
    monkeypatch.delenv('STUDENT_ACCOUNT_TOKEN')
    assert client.get('/api/student-accounts',headers=AUTH).status_code==503
    client.post('/api/session',headers=AUTH)
    assert client.post('/api/student-accounts/invitations',json={},headers={'Idempotency-Key':'cookie-origin-check'}).status_code==403
