import copy
from test_integration_api import setup, upload
from app.routes import recordings, questions


def test_own_result_frozen_snapshot_and_cross_account(setup, monkeypatch):
    client,session,user,_ = setup
    q=client.get('/api/questions/next?level=1').json()
    rid=upload(client,q['practice_session_id']).json()['recording_id']
    recordings.update_diagnosis(rid, {'status':'done','recognized_text':'我','model_version':'stub-only',
        'errors':[{'type':'tone','char_index':0,'actual':'wo4'}], 'secret':'must-not-leak',
        'error_message':'private server path', 'limitations':['contract test only']})
    response=client.get('/api/recordings/'+rid+'/diagnosis')
    assert response.status_code==200
    result=response.json()
    assert result['question_snapshot']['display_text']=='我。'
    assert result['diagnosis']['errors'][0]['type']=='tone'
    assert 'secret' not in response.text and 'private server path' not in response.text
    user.id=2
    assert client.get('/api/recordings/'+rid+'/diagnosis').status_code==404


def test_failure_is_not_zero_errors_success(setup):
    client,session,user,_=setup
    q=client.get('/api/questions/next?level=1').json()
    rid=upload(client,q['practice_session_id']).json()['recording_id']
    recordings.update_diagnosis(rid, {'status':'failed','error_message':'password=private-value'})
    response=client.get('/api/recordings/'+rid+'/diagnosis')
    assert response.json()['diagnosis']['status']=='failed'
    assert 'private-value' not in response.text
    recordings.update_diagnosis(rid, {'status':'done','errors':[{'type':'tone','char_index':2,'actual':'wo4'}]})
    assert client.get('/api/recordings/'+rid+'/diagnosis').json()['diagnosis']['status']=='failed'


def test_low_coverage_then_success_exclusion(setup, monkeypatch):
    client,session,user,_=setup
    def question(qid, count):
        return {'question_id':qid,'level':1,'display_text':'我。','tokens':[{'c':'我','py':'wo3'}],
                'question_version':'v1','grammar':[],'source':'proposition','status':'published','_coverage_count':count}
    bank=[question('Q-high',9),question('Q-low',0),question('Q-mid',2)]
    monkeypatch.setattr(questions,'upstream_published_questions',lambda *a,**k:copy.deepcopy(bank))
    listed=client.get('/api/questions/published?level=1').json()
    assert [q['id'] for q in listed['items']]==['Q-low','Q-mid','Q-high']
    selected=client.get('/api/questions/next?level=1').json()
    assert selected['id']=='Q-low'
    assert upload(client,selected['practice_session_id']).status_code==201
    assert client.get('/api/questions/next?level=1').json()['id']=='Q-mid'
    assert client.get('/api/questions/published?level=1').json()['total']==2
