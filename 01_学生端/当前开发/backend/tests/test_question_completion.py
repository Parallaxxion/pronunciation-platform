"""Completion persists per account after upload; no production data or real ASR."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import (DiagnosisPayload, IntegrationEvent, PracticeSession,
                        PracticeSnapshot, Recording)
from app.routes import questions, recordings
from test_integration_api import setup, upload, wav_bytes
from test_question_selection import item, upstream


@contextmanager
def another_device():
    # Avoid app lifespan: its production engine must not be initialized by tests.
    client = TestClient(app)
    try:
        yield client
    finally:
        client.close()


def choose(client, qid='Q2'):
    response = client.post('/api/questions/select', json={'question_id': qid})
    assert response.status_code == 200, response.text
    return response.json()['practice_session_id']


def legacy_record(session, practice, status='uploaded', client_id='old-client'):
    with session() as db:
        record = Recording(id='legacy-record', client_recording_id=client_id,
            practice_session_id=practice, take_no=1, upload_status=status,
            recorded_at=datetime.now(timezone.utc), duration_ms=100)
        db.add(record)
        db.commit()


def test_success_excludes_across_versions_devices_and_failed_diagnosis(setup, monkeypatch):
    client, session, user, _ = setup
    rows = [item('Q2'), item('Q3', '好。'), item('Q4')]
    upstream(monkeypatch, rows)
    practice = choose(client)
    response = upload(client, practice)
    assert response.status_code == 201, response.text
    rid = response.json()['recording_id']
    with session() as db:
        assert db.get(DiagnosisPayload, rid).result['status'] == 'failed'
        frozen = db.get(PracticeSnapshot, practice).question
        recording = db.get(Recording, rid)
        audio_paths = (recording.original_path, recording.wav_path)
    rows[0] = item('Q2', '好。', version='v2')
    # A new browser/session sees the same persisted account completion state.
    with another_device() as device_two:
        page = device_two.get('/api/questions/published?level=1&limit=1').json()
        assert page['total'] == 2 and page['has_more'] is True and page['items'][0]['id'] == 'Q3'
        page_two = device_two.get('/api/questions/published?level=1&limit=1&offset=1').json()
        assert page_two['total'] == 2 and page_two['has_more'] is False and page_two['items'][0]['id'] == 'Q4'
        assert device_two.get('/api/questions/published?level=1&q=Q2').json()['total'] == 0
        assert device_two.post('/api/questions/select', json={'question_id': 'Q2'}).status_code == 409
        for _ in range(5):
            assert device_two.get('/api/questions/next?level=1').json()['id'] in {'Q3', 'Q4'}
    # A separate account can read the same question, without reopening it for user 1.
    user.id = 2
    assert client.get('/api/questions/published?level=1').json()['total'] == 3
    assert choose(client)
    user.id = 1
    assert client.get('/api/questions/published?level=1').json()['total'] == 2
    assert client.get('/api/recordings/' + rid + '/audio').content == wav_bytes()
    with session() as db:
        assert db.get(PracticeSnapshot, practice).question == frozen
        record = db.get(Recording, rid)
        assert (record.original_path, record.wav_path) == audio_paths


@pytest.mark.parametrize('remote', [False, True])
def test_all_completed_returns_empty_and_never_repeats_local_or_published(setup, monkeypatch, remote):
    client, session, *_ = setup
    if remote:
        upstream(monkeypatch, [item()])
        practice = choose(client)
    else:
        practice = client.get('/api/questions/next?level=1').json()['practice_session_id']
    assert upload(client, practice).status_code == 201
    with session() as db:
        counts = (len(db.scalars(select(PracticeSession)).all()), len(db.scalars(select(IntegrationEvent)).all()))
    for _ in range(2):
        response = client.get('/api/questions/next?level=1')
        assert response.status_code == 404 and '未读' in response.text
    if remote:
        assert client.get('/api/questions/published?level=1').json()['items'] == []
        assert client.get('/api/questions/published?level=1').json()['total'] == 0
    with session() as db:
        assert (len(db.scalars(select(PracticeSession)).all()), len(db.scalars(select(IntegrationEvent)).all())) == counts


def test_old_upload_without_snapshot_is_completed_and_receipt_retry_stays_idempotent(setup, monkeypatch):
    client, session, *_ = setup
    upstream(monkeypatch, [item()])
    practice = choose(client)
    legacy_record(session, practice)
    with session() as db:
        db.delete(db.get(PracticeSnapshot, practice)); db.commit()
    assert client.get('/api/questions/published?level=1').json()['total'] == 0
    assert client.get('/api/questions/next?level=1').status_code == 404
    assert client.post('/api/questions/select', json={'question_id': 'Q2'}).status_code == 409
    retry = upload(client, practice, 'old-client')
    assert retry.status_code == 201 and retry.json()['duplicate'] is True
    assert retry.json()['recording_id'] == 'legacy-record'
    assert not list(recordings.ORIGINAL_DIR.iterdir()) and not list(recordings.WAV_DIR.iterdir())


@pytest.mark.parametrize('old_status', ['pending', 'failed'])
def test_incomplete_legacy_upload_is_not_completed_and_can_retry_same_client(setup, monkeypatch, old_status):
    client, session, *_ = setup
    upstream(monkeypatch, [item()])
    practice = choose(client)
    legacy_record(session, practice, old_status)
    assert client.get('/api/questions/published?level=1').json()['total'] == 1
    assert client.get('/api/questions/next?level=1').status_code == 200
    response = upload(client, practice, 'old-client')
    assert response.status_code == 201 and response.json()['duplicate'] is False
    assert response.json()['recording_id'] == 'legacy-record'
    assert client.get('/api/questions/published?level=1').json()['total'] == 0
    assert upload(client, practice, 'old-client').json()['duplicate'] is True
    with session() as db:
        assert len(db.scalars(select(Recording)).all()) == 1
        assert db.get(Recording, 'legacy-record').upload_status == 'uploaded'


def test_failed_conversion_leaves_question_retryable_and_preserves_snapshot(setup, monkeypatch):
    client, session, *_ = setup
    upstream(monkeypatch, [item()])
    practice = choose(client)
    with session() as db:
        frozen = db.get(PracticeSnapshot, practice).question
    def bad_conversion(*_):raise RuntimeError('synthetic conversion failure')
    monkeypatch.setattr(recordings, 'to_wav', bad_conversion)
    assert upload(client, practice).status_code == 422
    assert client.get('/api/questions/published?level=1').json()['total'] == 1
    assert not list(recordings.ORIGINAL_DIR.iterdir()) and not list(recordings.WAV_DIR.iterdir())
    with session() as db:
        assert not db.scalars(select(Recording)).all()
        assert db.get(PracticeSnapshot, practice).question == frozen
    monkeypatch.setattr(recordings, 'to_wav', lambda src, dst: dst.write_bytes(src.read_bytes()))
    assert upload(client, practice).status_code == 201


@pytest.mark.parametrize('same_practice,same_client', [(True, False), (False, False), (True, True)])
def test_concurrent_tabs_allow_one_success_and_original_request_receipt_retry(setup, monkeypatch, same_practice, same_client):
    client, session, *_ = setup
    upstream(monkeypatch, [item()])
    first = choose(client)
    second = first if same_practice else choose(client)
    barrier = threading.Barrier(2)
    def convert(src, dst):
        dst.write_bytes(src.read_bytes())
        # Both have passed the initial completion check before either can commit.
        barrier.wait(timeout=10)
    monkeypatch.setattr(recordings, 'to_wav', convert)
    def submit(practice, client_id):
        with another_device() as device:
            return upload(device, practice, client_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, first, 'concurrent-a'),
                   pool.submit(submit, second, 'concurrent-a' if same_client else 'concurrent-b')]
        responses = [future.result(timeout=20) for future in futures]
    if same_client:
        assert [r.status_code for r in responses] == [201, 201]
        assert sorted(r.json()['duplicate'] for r in responses) == [False, True]
        assert len({r.json()['recording_id'] for r in responses}) == 1
    else:
        assert sorted(r.status_code for r in responses) == [201, 409]
        assert '已成功上传' in next(r.text for r in responses if r.status_code == 409)
    assert len(list(recordings.ORIGINAL_DIR.iterdir())) == len(list(recordings.WAV_DIR.iterdir())) == 1
    with session() as db:
        assert len(db.scalars(select(Recording)).all()) == 1
        events = db.scalars(select(IntegrationEvent)).all()
        assert len([e for e in events if e.payload['kind'] == 'recordings'
                    and e.payload['data']['diagnosis']['status'] == 'pending']) == 1
    assert client.get('/api/questions/published?level=1').json()['total'] == 0


def test_selection_rechecks_completion_after_upstream_request_race(setup, monkeypatch):
    client, session, *_ = setup
    upstream(monkeypatch, [item()])
    practice = choose(client)
    original_request = questions.upstream_request
    def complete_during_fetch(*args, **kwargs):
        response = original_request(*args, **kwargs)
        assert upload(client, practice).status_code == 201
        return response
    monkeypatch.setattr(questions, 'upstream_request', complete_during_fetch)
    response = client.post('/api/questions/select', json={'question_id': 'Q2'})
    assert response.status_code == 409
    with session() as db:
        assert len(db.scalars(select(PracticeSession)).all()) == 1
