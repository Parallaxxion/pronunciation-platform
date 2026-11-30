"""Isolate local/demo display counts from proposition delivery; all audio here is test data."""
import copy

from test_management import AUTH, PREFIX, Q, S, client, wav_bytes, write
from test_synchronization import batch, event, receive
from store import encoded


def question(qid='REAL-Q1', **changes):
    return {**copy.deepcopy(Q), 'question_id': qid, 'source': 'proposition',
            'question_version': 'bank-version-1', 'source_content_revision': 'a' * 64, **changes}


def add_question(client, value):
    result = write(client, '/questions', value)
    assert result.status_code == 200, result.text
    return result.json()['item']


def add_recording(client, frozen, rid='R-REAL-1', source='authorized_test', **changes):
    if client.get(PREFIX + '/speakers', headers=AUTH).json()['total'] == 0:
        assert write(client, '/speakers', {**S, 'source': 'student'}).status_code == 200
    sha = client.post(PREFIX + '/audio', headers=AUTH, content=wav_bytes()).json()['sha256']
    value = {'recording_id': rid, 'speaker_id': S['speaker_id'], 'question_id': frozen['question_id'],
             'practice_session_id': 'session-' + rid, 'take_no': 1, 'recorded_at': '2026-11-30T12:00:00Z',
             'question_snapshot': frozen, 'wav_sha256': sha, 'original_sha256': sha,
             'data_source': source, 'consent_reference': 'isolated-automated-test',
             'diagnosis': {'status': 'failed'}, **changes}
    response = write(client, '/recordings', value)
    assert response.status_code == 200, response.text
    return response.json()


def snapshot(client):
    response = write(client, '/coverage/snapshots', {})
    assert response.status_code == 200, response.text
    return response.json()['snapshot']


def test_mixed_demo_local_and_real_delivery_keeps_ui_counts(client):
    real = question()
    local = question('UNKNOWN-LOCAL', source='student')
    demo = question('DEMO-Q001', source='synthetic_fixture')
    no_version = question('UNVERSIONED', question_version=None)
    for value in (real, local, demo, no_version):
        add_question(client, value)
    add_recording(client, real)
    add_recording(client, real, 'R-FIXTURE', 'synthetic_fixture')
    add_recording(client, local, 'R-LOCAL')
    add_recording(client, demo, 'R-DEMO', 'synthetic_fixture')
    add_recording(client, no_version, 'R-UNVERSIONED')
    delivered = snapshot(client)
    assert delivered['items'] == [{'question_id': 'REAL-Q1', 'recording_count': 1, 'unique_speaker_count': 1}]
    assert snapshot(client) == delivered
    visible = client.get(PREFIX + '/coverage', headers=AUTH).json()
    assert visible['counting_policy'] == 'uploaded_not_deleted_distinct_recording_id'
    assert sum(row['recording_count'] for row in visible['items']) == 5


def test_frozen_version_text_source_and_hash_must_match(client):
    real = question()
    add_question(client, real)
    invalid = [dict(question_version='unknown-version'), dict(question_version=None),
               dict(source='synthetic_fixture'), dict(source_content_revision='b' * 64),
               dict(display_text='你，我。', tokens=[{'c': '你', 'py': 'ni3'}, {'c': '我', 'py': 'wo3'}]),
               dict(tokens=[{'c': '我', 'py': 'wo2'}, {'c': '你', 'py': 'ni3'}])]
    for index, changes in enumerate(invalid):
        add_recording(client, {**real, **changes}, 'R-MISMATCH-' + str(index))
    assert snapshot(client)['items'][0]['recording_count'] == 0
    add_recording(client, real, 'R-MATCH', source='authorized_collection')
    assert snapshot(client)['items'][0]['recording_count'] == 1


def test_old_registered_version_stays_countable_after_question_update(client):
    original = question()
    add_question(client, original)
    add_recording(client, original)
    new = question(question_version='bank-version-2', source_content_revision='b' * 64,
                   display_text='你，我。', tokens=[{'c': '你', 'py': 'ni3'}, {'c': '我', 'py': 'wo3'}])
    response = write(client, '/questions/REAL-Q1', {'expected_version': 1, 'question': new}, 'PUT')
    assert response.status_code == 200, response.text
    add_recording(client, new, 'R-NEW-VERSION')
    assert snapshot(client)['items'][0] == {'question_id': 'REAL-Q1', 'recording_count': 2, 'unique_speaker_count': 1}


def test_delete_restore_and_replay_follow_uploaded_not_deleted_policy(client):
    real = question()
    add_question(client, real)
    record = add_recording(client, real)
    before = snapshot(client)
    assert before['items'][0]['recording_count'] == 1  # Failed diagnosis is still an uploaded recording.
    deletion = write(client, '/recordings/R-REAL-1', {'expected_version': record['item']['version']}, 'DELETE')
    assert deletion.status_code == 200
    deleted = snapshot(client)
    assert deleted['items'][0]['recording_count'] == 0
    assert deleted['snapshot_version'] != before['snapshot_version']
    assert write(client, f'/actions/{deletion.json()["action_id"]}/undo').status_code == 200
    restored = snapshot(client)
    assert restored['items'][0]['recording_count'] == 1
    assert snapshot(client) == restored


def test_old_unfiltered_cached_snapshot_is_preserved_but_not_reused(client):
    real = question()
    add_question(client, real)
    store = client.app.state.store
    with store.db(write=True) as db:
        instance = db.execute("SELECT value FROM settings WHERE key='instance'").fetchone()[0]
        sequence = db.execute('SELECT max(id) FROM actions').fetchone()[0]
        legacy = {'snapshot_version': f'{instance}:{sequence:012d}', 'generated_at': '2026-11-29T00:00:00Z',
                  'items': [{'question_id': 'DEMO-Q001', 'recording_count': 99, 'unique_speaker_count': 1}]}
        db.execute('INSERT INTO coverage_snapshots VALUES(?,?,?)', (legacy['snapshot_version'], encoded(legacy), sequence))
    current = snapshot(client)
    assert ':proposition-v2:' in current['snapshot_version']
    assert current['items'] == [{'question_id': 'REAL-Q1', 'recording_count': 0, 'unique_speaker_count': 0}]
    with store.db() as db:
        saved = db.execute('SELECT payload FROM coverage_snapshots WHERE version=?', (legacy['snapshot_version'],)).fetchone()[0]
        assert saved == encoded(legacy)


def test_student_change_feed_counts_versioned_authorized_recording(client):
    real = question()
    audio = client.post(PREFIX + '/audio', headers=AUTH, content=wav_bytes()).json()['sha256']
    record = {'recording_id': 'R-FEED', 'speaker_id': S['speaker_id'], 'question_id': real['question_id'],
              'practice_session_id': 'session-feed', 'take_no': 1, 'recorded_at': '2026-11-30T12:00:00Z',
              'question_snapshot': real, 'wav_sha256': audio, 'original_sha256': audio,
              'data_source': 'authorized_collection', 'consent_reference': 'isolated-feed-test',
              'diagnosis': {'status': 'pending'}}
    payload = batch([event('speakers', S['speaker_id'], {**S, 'source': 'student'}),
                     event('questions', real['question_id'], real), event('recordings', 'R-FEED', record)])
    result = receive(client, payload)
    assert result.status_code == 200, result.text
    assert snapshot(client)['items'][0]['recording_count'] == 1
    assert receive(client, payload).status_code == 200
    assert snapshot(client)['items'][0]['recording_count'] == 1
