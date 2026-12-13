"""Actual auth and database transactions; no mail, model or real student account."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, parse_qs, quote
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from app.database import Base
from app.models import User, LoginSession, AccountControl, AccountInvitation, AccountAction, IntegrationEvent
from app.routes import auth, accounts
from app.services.account_control import require_active

TOKEN='account-unit-'+('a'*40)
ORIGIN='http://127.0.0.1:19801'
PROFILE={'nationality':'美国','native_language':'英语','chinese_level':4,'reason':'功能测试'}

@pytest.fixture
def fixture(tmp_path, monkeypatch):
    engine=create_engine('sqlite:///'+str(tmp_path/'accounts.db'),connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine);session=sessionmaker(bind=engine)
    for module in (auth,accounts):monkeypatch.setattr(module,'SessionLocal',session)
    monkeypatch.setattr(auth,'APP_ENV','development');monkeypatch.setattr(auth,'PUBLIC_BASE_URL',ORIGIN)
    monkeypatch.setenv('STUDENT_ACCOUNT_TOKEN',TOKEN)
    for key in ['SMTP_HOST','SMTP_PASSWORD','EMAIL_VERIFICATION_REQUIRED']:monkeypatch.delenv(key,raising=False)
    app=FastAPI();app.include_router(auth.router);app.include_router(accounts.router)
    with TestClient(app,client=('127.0.0.1',50000)) as c:yield c,session
    engine.dispose()

def headers(key=None):
    return {'Authorization':'Bearer '+TOKEN,'X-Account-Actor':quote('验收管理员'),
            'Idempotency-Key':key or str(uuid.uuid4()),'Origin':ORIGIN}

def registration(client,email='student@example.org',invitation_token=None):
    body={k:v for k,v in PROFILE.items() if k!='reason'}
    body.update(email=email,password='Test12345678!',consent=True)
    if invitation_token:body['invitation_token']=invitation_token
    r=client.post('/api/auth/register',json=body,headers={'Origin':ORIGIN});assert r.status_code==201,r.text
    token=parse_qs(urlsplit(r.json()['dev_verify_url']).fragment)['verify'][0]
    assert client.post('/api/auth/verify-email',json={'token':token},headers={'Origin':ORIGIN}).status_code==200
    login={'email':email,'password':body['password']}
    assert client.post('/api/auth/login',json=login,headers={'Origin':ORIGIN}).status_code==200
    return client.get('/api/auth/me').json()['anonymous_id'],login

def mutate(c,path,body,method='POST',key=None):return c.request(method,'/api/v1/accounts'+path,json=body,headers=headers(key))
def detail(c,rid):return c.get('/api/v1/accounts/'+rid,headers=headers()).json()

def test_disable_revokes_existing_session_and_preserves_identity(fixture):
    c,session=fixture;rid,login=registration(c);cookie=c.cookies.get('student_session')
    old=detail(c,rid);r=mutate(c,'/'+rid+'/status',{'expected_version':1,'status':'disabled','reason':'暂停'});assert r.status_code==200,r.text
    assert c.get('/api/auth/me').status_code in (401,403)
    assert c.post('/api/auth/login',json=login,headers={'Origin':ORIGIN}).status_code==403
    with session() as db:
        user=db.scalar(select(User).where(User.anonymous_id==rid));assert db.scalar(select(LoginSession)) is None
        assert user.email_verified and user.consent_at
        with pytest.raises(Exception):require_active(db,user.id)
    r=mutate(c,'/actions/'+str(r.json()['action_id'])+'/undo',{'expected_version':2,'reason':'恢复测试'})
    assert r.status_code==200
    c.cookies.set('student_session',cookie)
    assert c.get('/api/auth/me').status_code==401
    c.cookies.clear();assert c.post('/api/auth/login',json=login,headers={'Origin':ORIGIN}).status_code==200
    assert c.get('/api/auth/me').json()['anonymous_id']==rid


def test_profile_immediate_and_anonymous_sync_no_email(fixture):
    c,session=fixture;rid,_=registration(c)
    r=mutate(c,'/'+rid,{**PROFILE,'native_language':'法语','expected_version':1},'PUT');assert r.status_code==200,r.text
    assert c.get('/api/auth/me').json()['native_language']=='法语'
    with session() as db:
        events=db.scalars(select(IntegrationEvent)).all();payload=json.dumps([x.payload for x in events])
        assert 'student@example.org' not in payload and 'password' not in payload
        assert events[-1].payload['data']['language']=='法语'
    history=c.get('/api/v1/accounts/'+rid+'/history',headers=headers()).json()
    assert history['items'][0]['actor']=='验收管理员' and history['items'][0]['can_undo']


def test_versions_idempotency_and_late_undo(fixture):
    c,_=fixture;rid,_=registration(c);body={**PROFILE,'expected_version':1};key='repeat-update-key'
    first=mutate(c,'/'+rid,body,'PUT',key);assert first.status_code==200
    assert mutate(c,'/'+rid,body,'PUT',key).json()==first.json()
    assert mutate(c,'/'+rid,{**body,'nationality':'法国'},'PUT',key).status_code==409
    assert mutate(c,'/'+rid,body,'PUT').status_code==409
    assert mutate(c,'/'+rid,{**body,'expected_version':2},'PUT').status_code==200
    assert mutate(c,'/actions/'+str(first.json()['action_id'])+'/undo',{'expected_version':3,'reason':'过期撤销'}).status_code==409


def test_soft_delete_keeps_account_and_requires_fresh_login(fixture):
    c,session=fixture;rid,login=registration(c)
    assert mutate(c,'/'+rid+'/status',{'expected_version':1,'status':'deleted','reason':'测试软删除'}).status_code==200
    assert c.post('/api/auth/login',json=login,headers={'Origin':ORIGIN}).status_code==403
    assert c.get('/api/v1/accounts?status=deleted',headers=headers()).json()['total']==1
    with session() as db:assert db.scalar(select(User).where(User.anonymous_id==rid)) is not None
    assert mutate(c,'/'+rid+'/status',{'expected_version':2,'status':'active','reason':'恢复'}).status_code==200
    assert c.post('/api/auth/login',json=login,headers={'Origin':ORIGIN}).status_code==200


def test_invite_does_not_create_password_or_consent_and_student_activates(fixture):
    c,session=fixture;r=mutate(c,'/invitations',{**PROFILE,'email':'invited@example.org'});assert r.status_code==201,r.text
    item=r.json()['item'];token=parse_qs(urlsplit(item['invitation_url']).fragment)['invite'][0]
    with session() as db:assert db.scalar(select(User)) is None
    info=c.post('/api/auth/invitation',headers={'Origin':ORIGIN},json={'token':token});assert info.status_code==200
    rid,_=registration(c,'invited@example.org',token);assert rid==item['anonymous_id']
    assert c.post('/api/auth/invitation',headers={'Origin':ORIGIN},json={'token':token}).status_code==400
    assert mutate(c,'/actions/'+str(r.json()['action_id'])+'/undo',{'expected_version':1,'reason':'不能撤销本人注册'}).status_code==409
    assert c.get('/api/v1/accounts',headers=headers()).json()['total']==1


def test_invite_cancel_renew_and_expiry(fixture):
    c,session=fixture;r=mutate(c,'/invitations',{**PROFILE,'email':'future@example.org'}).json();rid=r['item']['anonymous_id']
    old=parse_qs(urlsplit(r['item']['invitation_url']).fragment)['invite'][0]
    assert mutate(c,'/'+rid+'/status',{'expected_version':1,'status':'deleted','reason':'取消邀请'}).status_code==200
    assert c.post('/api/auth/invitation',headers={'Origin':ORIGIN},json={'token':old}).status_code==400
    new=mutate(c,'/'+rid+'/renew',{'expected_version':2,'reason':'重新邀请'});assert new.status_code==200
    token=parse_qs(urlsplit(new.json()['item']['invitation_url']).fragment)['invite'][0];assert token!=old
    assert c.post('/api/auth/invitation',headers={'Origin':ORIGIN},json={'token':token}).status_code==200
    with session() as db:db.get(AccountInvitation,rid).expires_at=datetime.now(timezone.utc)-timedelta(days=1);db.commit()
    assert c.post('/api/auth/invitation',headers={'Origin':ORIGIN},json={'token':token}).status_code==400


def test_permission_and_request_boundaries(fixture,monkeypatch):
    c,_=fixture
    assert c.get('/api/v1/accounts').status_code==401
    assert c.get('/api/v1/accounts',headers={'Authorization':'Bearer sync-read-token'}).status_code==401
    assert c.get('/api/v1/accounts',headers={'Authorization':'Bearer '+TOKEN}).status_code==400
    assert mutate(c,'/invitations',{**PROFILE,'email':'x@example.org','email_verified':True}).status_code==422
    assert mutate(c,'/invitations',{**PROFILE,'email':'x@example.org','reason':' '}).status_code==422
    monkeypatch.delenv('STUDENT_ACCOUNT_TOKEN')
    assert c.get('/api/v1/accounts',headers=headers()).status_code==503


def test_search_pagination_and_credentials_excluded(fixture):
    c,_=fixture;rid,_=registration(c)
    result=c.get('/api/v1/accounts?q=STUDENT@EXAMPLE&limit=1',headers=headers());assert result.json()['total']==1
    assert all(x not in result.text for x in ['password_hash','token_hash','privacy_policy_version'])
    assert c.get('/api/v1/accounts?q=%&offset=1',headers=headers()).json()['total']==0


def test_invitation_rejects_wrong_identity_consent_and_malformed_signature(fixture):
    c,session=fixture
    item=mutate(c,'/invitations',{**PROFILE,'email':'private@example.org'}).json()['item']
    token=parse_qs(urlsplit(item['invitation_url']).fragment)['invite'][0]
    body={k:v for k,v in PROFILE.items() if k!='reason'}
    body.update(email='wrong@example.org',password='Test12345678!',consent=True,invitation_token=token)
    assert c.post('/api/auth/register',json=body,headers={'Origin':ORIGIN}).status_code==400
    body.update(email='private@example.org',consent=False)
    assert c.post('/api/auth/register',json=body,headers={'Origin':ORIGIN}).status_code in (400,422)
    malformed=token.rsplit(':',1)[0]+':中文'
    assert c.post('/api/auth/invitation',json={'token':malformed},headers={'Origin':ORIGIN}).status_code==400
    with session() as db:assert db.scalar(select(User)) is None


def test_two_administrators_cannot_overwrite_same_version(fixture):
    from concurrent.futures import ThreadPoolExecutor
    c,session=fixture;rid,_=registration(c)
    def update(n):
        return mutate(c,'/'+rid,{**PROFILE,'nationality':'国家'+str(n),'expected_version':1},'PUT').status_code
    with ThreadPoolExecutor(max_workers=2) as pool:statuses=list(pool.map(update,range(2)))
    assert sorted(statuses)==[200,409]
    assert detail(c,rid)['version']==2


def test_soft_delete_restoration_preserves_uploaded_audio_and_completed_questions(fixture,tmp_path):
    from app.models import Question,PracticeSession,Recording
    c,session=fixture;rid,_=registration(c)
    audio=tmp_path/'recording.wav';audio.write_bytes(b'unchanged-test-audio')
    with session() as db:
        user=db.scalar(select(User).where(User.anonymous_id==rid))
        db.add(Question(id='Q-keep',level=1,text='你好',pinyin='ni3 hao3',tokens=[],grammar=[]));db.flush()
        db.add(PracticeSession(id='P-keep',user_id=user.id,question_id='Q-keep'));db.flush()
        db.add(Recording(id='R-keep',client_recording_id='C-keep',practice_session_id='P-keep',take_no=1,
          recorded_at=datetime.now(timezone.utc),original_path=str(audio),wav_path=str(audio),upload_status='uploaded'));db.commit()
    for version,status in [(1,'deleted'),(2,'active')]:
        assert mutate(c,'/'+rid+'/status',{'expected_version':version,'status':status,'reason':'数据保留验收'}).status_code==200
        assert detail(c,rid)['recording_count']==1
        with session() as db:
            recording=db.get(Recording,'R-keep');assert recording.upload_status=='uploaded'
            assert db.get(PracticeSession,recording.practice_session_id).question_id=='Q-keep'
        assert audio.read_bytes()==b'unchanged-test-audio'
