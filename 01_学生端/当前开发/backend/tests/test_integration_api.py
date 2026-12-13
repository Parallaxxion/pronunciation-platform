"""Integration regressions use synthetic WAV and a stub recognizer, never accuracy evidence."""
import io
import os
import sys
import wave
import json
from pathlib import Path
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.database import Base
from app.main import app
from app.models import (User, Question, PracticeSession, PracticeSnapshot, Recording,
                        DiagnosisPayload, IntegrationEvent)
from app.routes import questions, recordings, integration
from app.routes.auth import get_current_user


@pytest.fixture
def setup(tmp_path, monkeypatch):
    engine = create_engine('sqlite:///'+str(tmp_path/'test.db'), connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)
    for module in (questions, recordings, integration):
        monkeypatch.setattr(module, 'SessionLocal', session)
    for name in ('wav','original'):
        (tmp_path/name).mkdir()
    monkeypatch.setattr(recordings,'AUDIO_DIR',tmp_path)
    monkeypatch.setattr(recordings,'ORIGINAL_DIR',tmp_path/'original')
    monkeypatch.setattr(recordings,'WAV_DIR',tmp_path/'wav')
    monkeypatch.setenv('STUDENT_AUDIO_DIR',str(tmp_path))
    monkeypatch.setenv('STUDENT_SERVICE_TOKEN','unit-test-service-token-'+'x'*32)
    monkeypatch.setenv('STUDENT_SOURCE_ID','student-fixture')
    monkeypatch.setenv('STUDENT_DIAGNOSIS_ENABLED','0')
    monkeypatch.delenv('PROPOSITION_BASE_URL',raising=False)
    monkeypatch.delenv('APP_ENV',raising=False)
    monkeypatch.setattr(recordings,'to_wav',lambda src,dst:dst.write_bytes(src.read_bytes()))
    with session() as db:
        for index in (1,2):
            db.add(User(id=index,anonymous_id='S-'+str(index), email=f'{index}@example.org', password_hash='fixture',
                nationality='fixture',native_language='fixture',chinese_level=1,email_verified=True,
                privacy_policy_version='authorized-fixture',consent_at=datetime.now(timezone.utc)))
        db.add(Question(id='Q1',level=1,text='我。',pinyin='wo3',tokens=[{'c':'我','py':'wo3'}],grammar=[]))
        db.commit()
        user=db.get(User,1); db.expunge(user)
    app.dependency_overrides[get_current_user] = lambda:user
    client=TestClient(app)
    token={'Authorization':'Bearer '+os.environ['STUDENT_SERVICE_TOKEN']}
    yield client,session,user,token
    client.close();app.dependency_overrides.clear();engine.dispose()


def wav_bytes():
    stream=io.BytesIO()
    with wave.open(stream,'wb') as wav:
        wav.setparams((1,2,16000,0,'NONE','not compressed'));wav.writeframes(b'\0\0'*1600)
    return stream.getvalue()


def upload(client,practice,client_id='client-1'):
    return client.post('/api/recordings',data={'practice_session_id':practice,'client_recording_id':client_id,
        'recorded_at':'2026-11-30T12:00:00+08:00','device_info':'{}'},files={'audio':('fixture.wav',wav_bytes(),'audio/wav')})


def test_snapshot_history_and_service_auth(setup):
    client,session,user,token=setup
    question=client.get('/api/questions/next?level=1').json()
    with session() as db:
        db.get(Question,'Q1').text='你。';db.get(Question,'Q1').tokens=[{'c':'你','py':'ni3'}];db.commit()
    response=upload(client,question['practice_session_id'])
    assert response.status_code==201,response.text
    rid=response.json()['recording_id']
    with session() as db:
        snapshot=db.get(PracticeSnapshot,question['practice_session_id'])
        assert snapshot.question['display_text']=='我。'
        assert db.get(DiagnosisPayload,rid).result['status']=='failed'
    assert client.get('/api/recordings').json()['items'][0]['question_text']=='我。'
    assert 'diagnosis' not in client.get('/api/recordings').text
    assert client.get('/api/recordings/'+rid+'/diagnosis').json()['diagnosis']['status']=='failed'
    assert client.get('/api/recordings/'+rid+'/audio').content==wav_bytes()
    assert client.get('/api/v1/integration/changes').status_code==401
    page=client.get('/api/v1/integration/changes',headers=token).json()
    assert any(e['kind']=='recordings' for e in page['batch']['events'])
    assert 'email' not in json.dumps(page) and 'password_hash' not in json.dumps(page)
    assert client.get('/api/v1/integration/changes',headers=token).json()==page
    empty=client.get('/api/v1/integration/changes',headers=token,params={'cursor':page['batch']['next_cursor']}).json()
    assert empty['batch'] is None
    for item in page['audio']:
        assert client.get(item['path'],headers=token).status_code==200
        assert client.get(item['path']).status_code==401


def test_cross_user_idempotency_and_history(setup):
    client,session,user,token=setup
    first=client.get('/api/questions/next?level=1').json()
    one=upload(client,first['practice_session_id']); assert one.status_code==201
    assert upload(client,first['practice_session_id']).json()['duplicate'] is True
    user.id=2;user.anonymous_id='S-2'
    assert client.get('/api/recordings').json()['total']==0
    assert client.get('/api/recordings/'+one.json()['recording_id']+'/audio').status_code==404
    other=client.get('/api/questions/next?level=1').json()
    assert upload(client,other['practice_session_id']).status_code==409
    assert client.get('/api/recordings').json()['total']==0


def test_actual_diagnosis_uses_frozen_question_and_keeps_evidence(setup,monkeypatch):
    client,session,user,token=setup
    question=client.get('/api/questions/next?level=1').json()
    observed=[]
    def recognizer(wav,text,tokens):
        observed.append(text)
        return {'status':'done','tokens':tokens,'gap_errors':{},'errors':[],
                'recognized_text':'我','model_version':'test-stub','limitations':['fixture'],
                'tone_evidence':[{'char_index':0,'reason':'fixture only'}]}
    monkeypatch.setenv('STUDENT_DIAGNOSIS_ENABLED','1')
    monkeypatch.setattr(recordings,'diagnose',recognizer)
    with session() as db:
        db.get(Question,'Q1').text='你。';db.commit()
    result=upload(client,question['practice_session_id'])
    assert result.status_code==201,result.text
    assert observed==['我。']
    with session() as db:
        payload=db.get(DiagnosisPayload,result.json()['recording_id']).result
        assert payload['tone_evidence'] and payload['limitations']==['fixture']
    page=client.get('/api/v1/integration/changes',headers=token).json()
    states=[e['data']['diagnosis']['status'] for e in page['batch']['events'] if e['kind']=='recordings']
    assert states==['pending','processing','done']


def test_feed_pagination_unknown_cursor_and_source_change(setup,monkeypatch):
    client,session,user,token=setup
    for _ in range(2):client.get('/api/questions/next?level=1')
    assert client.get('/api/v1/integration/changes?cursor=999',headers=token).status_code==409
    assert client.get('/api/v1/integration/changes?cursor=invalid',headers=token).status_code==422
    page=client.get('/api/v1/integration/changes?limit=1',headers=token).json()
    assert page['batch'] is not None
    monkeypatch.setenv('STUDENT_SOURCE_ID','other')
    assert client.get('/api/v1/integration/changes',headers=token).status_code==409


def test_production_cannot_silently_use_old_local_bank(setup,monkeypatch):
    client,*_=setup
    monkeypatch.setenv('APP_ENV','production')
    assert client.get('/api/questions/next?level=1').status_code==503


def test_real_management_receiver_accepts_feed_and_replay(setup,tmp_path):
    import importlib.util
    import hashlib
    root=Path(__file__).resolve().parents[4]
    backend=root/'03_管理端/当前开发/backend'
    sys.path.insert(0,str(backend))
    spec=importlib.util.spec_from_file_location('integration_test_management_app',backend/'app.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    from sync_worker import pull_student
    client,session,user,token=setup
    practice=client.get('/api/questions/next?level=1').json()
    response=upload(client,practice['practice_session_id']);assert response.status_code==201
    raw='management-fixture-'+'z'*40
    manager=TestClient(module.create_app(data_dir=tmp_path/'management', accounts=[{
        'actor':'test','role':'admin','token_sha256':hashlib.sha256(raw.encode()).hexdigest()}]))
    class Transport:
        def __init__(self,client,headers):self.client,self.headers=client,headers
        def request(self,method,path,**kw):
            kw.pop('max_bytes',None)
            response=self.client.request(method,path,headers=self.headers|kw.pop('headers',{}),**kw)
            assert response.status_code<400,(response.status_code,response.text)
            return response
    admin=Transport(manager,{'Authorization':'Bearer '+raw})
    student=Transport(client,token)
    first=pull_student(admin,student,'student-fixture','/api/v1/integration/changes')
    assert first['events']>=4
    assert pull_student(admin,student,'student-fixture','/api/v1/integration/changes')['events']==0
    records=admin.request('GET','/api/v1/admin/recordings').json()
    assert records['total']==1
    record=records['items'][0]
    assert record['question_snapshot']['display_text']=='我。'
    assert record['diagnosis']['status']=='failed'
    manager.close()


def test_restart_recovery_and_explicit_retry(setup,monkeypatch):
    client,session,user,token=setup
    practice=client.get('/api/questions/next?level=1').json()
    response=upload(client,practice['practice_session_id'])
    rid=response.json()['recording_id']
    recordings.update_diagnosis(rid,{'status':'processing'})
    recordings.recover_interrupted_diagnoses()
    with session() as db:
        stored=db.get(DiagnosisPayload,rid).result
        assert stored['status']=='failed' and '重启' in stored['error_message']
    assert client.post('/api/v1/integration/recordings/'+rid+'/retry-diagnosis').status_code==401
    retry=client.post('/api/v1/integration/recordings/'+rid+'/retry-diagnosis',headers=token)
    assert retry.status_code==200,retry.text
    recordings.update_diagnosis(rid,{'status':'processing'})
    assert client.post('/api/v1/integration/recordings/'+rid+'/retry-diagnosis',headers=token).status_code==409


def test_upstream_snapshot_and_published_guard(setup,monkeypatch):
    client,session,user,token=setup
    monkeypatch.setenv('PROPOSITION_BASE_URL','http://127.0.0.1:18081')
    payload={'items':[{'id':'REAL-Q','level':1,'text':'你好。','tokens':[{'c':'你','py':'ni3'},{'c':'好','py':'hao3'}],
                      'status':'published','question_version':'real-revision-v1','source':'bank','content_revision':'a'*64}]}
    class Response:
        status_code=200
        def raise_for_status(self):pass
        def json(self):return payload
    class Upstream:
        def __init__(self,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,path,params,headers):
            assert path=='http://127.0.0.1:18081/api/questions'
            assert params=={'level':1,'status':'published'}
            return Response()
    monkeypatch.setattr(questions.httpx,'Client',Upstream)
    response=client.get('/api/questions/next?level=1')
    assert response.status_code==200,response.text
    assert response.json()['question_version']=='real-revision-v1'
    with session() as db:
        frozen=db.get(PracticeSnapshot,response.json()['practice_session_id']).question
        assert frozen['display_text']=='你好。'
        assert frozen['source']=='proposition' and frozen['source_content_revision']=='a'*64
    payload['items'][0]['status']='draft'
    assert client.get('/api/questions/next?level=1').status_code==404


def test_existing_server_snapshot_is_used_without_reconstructing_text(setup):
    from app.models import RecordingSnapshot
    client,session,user,token=setup
    question=client.get('/api/questions/next?level=1').json()
    response=upload(client,question['practice_session_id'])
    rid=response.json()['recording_id']
    with session() as db:
        db.delete(db.get(PracticeSnapshot,question['practice_session_id']))
        db.add(RecordingSnapshot(recording_id=rid,question_id='Q1',question_version='server-frozen-v1',
            text='我。',pinyin='wo3',tokens=[{'c':'我','py':'wo3'}],grammar=[]))
        db.get(Question,'Q1').text='你。';db.get(Question,'Q1').tokens=[{'c':'你','py':'ni3'}]
        db.commit()
    assert client.get('/api/recordings').json()['items'][0]['question_text']=='我。'
    assert client.get('/api/v1/integration/audio/'+rid+'/wav',headers=token).status_code==200
    retry=client.post('/api/v1/integration/recordings/'+rid+'/retry-diagnosis',headers=token)
    assert retry.status_code==200,retry.text
    page=client.get('/api/v1/integration/changes',headers=token).json()
    recordings=[e['data'] for e in page['batch']['events'] if e['kind']=='recordings']
    assert recordings[-1]['question_snapshot']['question_version']=='server-frozen-v1'
    with session() as db:
        db.delete(db.get(RecordingSnapshot,rid));db.commit()
    assert client.get('/api/v1/integration/audio/'+rid+'/wav',headers=token).status_code==404
    assert client.get('/api/recordings').json()['items'][0]['question_text']=='历史题目快照未留存'


def test_explicit_authorized_test_provenance(setup,monkeypatch):
    client,session,user,token=setup
    monkeypatch.setenv('STUDENT_DATA_SOURCE','authorized_test')
    question=client.get('/api/questions/next?level=1').json()
    assert upload(client,question['practice_session_id']).status_code==201
    page=client.get('/api/v1/integration/changes',headers=token).json()
    records=[e['data'] for e in page['batch']['events'] if e['kind']=='recordings']
    assert records and all(r['data_source']=='authorized_test' for r in records)


def test_statistics_uses_separate_aggregate_only_identity(setup,monkeypatch):
    client,session,user,sync_token=setup
    path='/api/v1/integration/statistics'
    monkeypatch.delenv('STUDENT_STATS_TOKEN',raising=False)
    assert client.get(path).status_code==503
    secret='stats-only-fixture-'+('s'*40)
    monkeypatch.setenv('STUDENT_STATS_TOKEN',secret)
    monkeypatch.setenv('STUDENT_DATA_SOURCE','authorized_test')
    assert client.get(path).status_code==401
    assert client.get(path,headers=sync_token).status_code==401
    headers={'Authorization':'Bearer '+secret}
    response=client.get(path,headers=headers)
    assert response.status_code==200,response.text
    assert response.json()=={'registered_user_total':2,'verified_user_total':2,
        'scope':'current_student_database','data_source':'authorized_test'}
    assert all(word not in response.text for word in ('email','anonymous_id','password',secret))
    assert client.get('/api/v1/integration/changes',headers=headers).status_code==401
    with session() as db:
        db.get(User,2).email_verified=False;db.commit()
    assert client.get(path,headers=headers).json()['verified_user_total']==1
