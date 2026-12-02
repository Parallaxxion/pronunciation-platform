"""Manual published-question selection; synthetic uploads are not accuracy evidence."""
import copy
import json

import httpx
from sqlalchemy import select

from test_integration_api import setup, upload
from app.main import app
from app.models import PracticeSession, PracticeSnapshot, IntegrationEvent
from app.routes import questions, recordings
from app.routes.auth import get_current_user


def item(qid='Q2', text='你。', level=1, version='v1', **changes):
    character = text[0]
    return {'id': qid, 'level': level, 'text': text, 'tokens': [{'c': character, 'py': 'ni3' if character == '你' else 'hao3'}],
            'status': 'published', 'question_version': version, 'content_revision': 'a' * 64,
            'source': 'bank', **changes}


def upstream(monkeypatch, items):
    monkeypatch.setenv('PROPOSITION_BASE_URL', 'http://127.0.0.1:18081')
    monkeypatch.setenv('PROPOSITION_READER_TOKEN', 'private-reader-fixture')
    calls = []
    class Client:
        def __init__(self, **kwargs):
            assert kwargs == {'timeout': 10, 'trust_env': False, 'follow_redirects': False}
        def __enter__(self):return self
        def __exit__(self, *args):pass
        def get(self, url, params, headers):
            assert headers == {'Authorization': 'Bearer private-reader-fixture'}
            calls.append((url, params))
            payload = {'items': copy.deepcopy(items), 'total': len(items)}
            code = 200
            if not url.endswith('/api/questions'):
                payload = next((copy.deepcopy(row) for row in items if url.endswith('/' + row['id'])), None)
                code = 404 if payload is None else 200
            return httpx.Response(code, json=payload, request=httpx.Request('GET', url))
    monkeypatch.setattr(questions.httpx, 'Client', Client)
    return calls


def test_published_browse_search_pagination_and_no_side_effects(setup, monkeypatch):
    client, session, *_ = setup
    rows = [item('Q3', '好。'), item('Q2'), item('DRAFT', status='draft'), item('DELETED', deleted=True)]
    rows[0]['internal_review'] = 'private-review'
    calls = upstream(monkeypatch, rows)
    response = client.get('/api/questions/published?level=1&limit=1')
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 2 and response.json()['has_more'] is True
    assert response.json()['items'][0]['id'] == 'Q2'
    assert client.get('/api/questions/published?level=1&limit=1&offset=1').json()['items'][0]['id'] == 'Q3'
    assert client.get('/api/questions/published?level=1&q=好').json()['total'] == 1
    assert client.get('/api/questions/published?level=1&q=NI3').json()['items'][0]['id'] == 'Q2'
    assert client.get('/api/questions/published?level=1&q=Q3').json()['items'][0]['id'] == 'Q3'
    assert client.get('/api/questions/published?level=1&q=private-review').json()['total'] == 0
    assert client.get('/api/questions/published?level=1&offset=100').json()['items'] == []
    assert calls[0][1] == {'level': 1, 'status': 'published'}
    assert 'private-reader' not in response.text and 'internal_review' not in response.text
    with session() as db:
        assert not db.scalars(select(PracticeSession)).all()
        assert not db.scalars(select(IntegrationEvent)).all()


def test_explicit_selection_freezes_version_and_keeps_upload_authorization(setup, monkeypatch):
    client, session, user, _ = setup
    rows = [item()]
    upstream(monkeypatch, rows)
    first = client.post('/api/questions/select', json={'question_id': 'Q2', 'question_version': 'v1'})
    assert first.status_code == 200, first.text
    practice_id = first.json()['practice_session_id']
    assert first.json()['text'] == '你。' and first.json()['id'] == 'Q2'
    rows[0] = item(text='好。', version='v2', content_revision='b' * 64)
    second = client.post('/api/questions/select', json={'question_id': 'Q2', 'question_version': 'v2'})
    assert second.status_code == 200 and second.json()['practice_session_id'] != practice_id
    with session() as db:
        frozen = db.get(PracticeSnapshot, practice_id).question
        assert frozen['display_text'] == '你。' and frozen['question_version'] == 'v1'
        assert frozen['source_content_revision'] == 'a' * 64 and frozen['source'] == 'proposition'
        assert db.get(PracticeSession, practice_id).user_id == user.id
    user.id = 2
    assert upload(client, practice_id).status_code == 404
    user.id = 1
    observed = []
    def recognizer(wav, text, tokens):
        observed.append(text)
        return {'status': 'done', 'tokens': tokens, 'errors': [], 'model_version': 'unit-test-stub'}
    monkeypatch.setenv('STUDENT_DIAGNOSIS_ENABLED', '1')
    monkeypatch.setattr(recordings, 'diagnose', recognizer)
    assert upload(client, practice_id).status_code == 201
    assert observed == ['你。']  # diagnosis uses the selected frozen version
    assert 'diagnosis' not in client.get('/api/recordings').text


def test_selection_rechecks_publish_deletion_and_version_without_local_fallback(setup, monkeypatch):
    client, session, *_ = setup
    rows = [item()]
    upstream(monkeypatch, rows)
    assert client.post('/api/questions/select', json={'question_id': 'Q2', 'question_version': 'stale'}).status_code == 409
    rows[0]['status'] = 'draft'
    assert client.post('/api/questions/select', json={'question_id': 'Q2'}).status_code == 404
    rows[0]['status'] = 'published'; rows[0]['deleted'] = True
    assert client.post('/api/questions/select', json={'question_id': 'Q2'}).status_code == 404
    assert client.post('/api/questions/select', json={'question_id': 'Q1'}).status_code == 404  # exists locally only
    with session() as db:
        assert not db.scalars(select(PracticeSession)).all()
        assert not db.scalars(select(PracticeSnapshot)).all()


def test_selection_requires_login_and_same_origin(setup, monkeypatch):
    client, *_ = setup
    calls = upstream(monkeypatch, [item()])
    assert client.post('/api/questions/select', json={'question_id': 'Q2'}, headers={'Origin': 'https://untrusted.example'}).status_code == 403
    app.dependency_overrides.pop(get_current_user)
    assert client.get('/api/questions/published?level=1').status_code == 401
    assert client.post('/api/questions/select', json={'question_id': 'Q2'}).status_code == 401
    assert calls == []


def test_catalog_requires_upstream_and_normalizes_merged_level(setup, monkeypatch):
    client, *_ = setup
    assert client.get('/api/questions/published?level=1').status_code == 503
    assert client.post('/api/questions/select', json={'question_id': 'Q1'}).status_code == 503
    rows = [item(level=7)]
    calls = upstream(monkeypatch, rows)
    body = client.get('/api/questions/published?level=8').json()
    assert body['level'] == 7 and body['requested_level'] == 8
    assert calls[-1][1]['level'] == 7
    assert client.get('/api/questions/published?level=8&limit=101').status_code == 422
    assert client.get('/api/questions/published?level=8&offset=-1').status_code == 422
    assert client.post('/api/questions/select', json={'question_id': '../Q2'}).status_code == 422


def test_invalid_upstream_payload_does_not_create_practice(setup, monkeypatch):
    client, session, *_ = setup
    rows = [item(tokens=[{'c': '坏', 'py': 'huai4'}])]
    upstream(monkeypatch, rows)
    assert client.get('/api/questions/published?level=1').status_code == 502
    assert client.post('/api/questions/select', json={'question_id': 'Q2'}).status_code == 502
    rows[0] = item('WRONG-ID')
    assert client.post('/api/questions/select', json={'question_id': 'Q2'}).status_code == 404
    with session() as db:
        assert not db.scalars(select(PracticeSession)).all()
