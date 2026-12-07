import copy
import io
import json
import zipfile

import pytest
from test_management import client, seed, write, AUTH, VIEWER, PREFIX


def get_task(client):
    return client.get(PREFIX+'/annotation-tasks/R-001', headers=AUTH).json()


def submission(client, annotations=None):
    task = get_task(client)
    return {'expected_version': task['gold_version'], 'task_revision': task['task_revision'],
            'annotations': annotations or [], 'note': '合成接口样例，不代表真实人工标注成果'}


def test_task_created_on_import_and_is_idempotent(client):
    recording, _ = seed(client)
    assert get_task(client)['status'] == 'pending'
    assert get_task(client)['prelabel_ready'] is False
    assert write(client, '/recordings', recording).status_code == 200
    assert client.get(PREFIX+'/annotation-tasks', headers=AUTH).json()['total'] == 1
    assert client.get(PREFIX+'/annotation-tasks').status_code == 401
    assert write(client, '/annotations/R-001', submission(client), 'PUT', auth=VIEWER).status_code == 403


def test_all_eight_types_history_replay_and_export(client):
    seed(client)
    entries = [
        {'type': 'substitution', 'char_index': 0, 'actual': 'wo2'},
        {'type': 'tone', 'char_index': 0, 'actual': 'wo4'},
        {'type': 'intonation', 'char_index': 1, 'detail': '句尾不当上扬'},
        {'type': 'omission', 'char_index': 1},
        {'type': 'repetition', 'char_index': 0, 'repeat_count': 2},
        {'type': 'insertion', 'boundary_index': 0, 'actual': 'a1'},
        {'type': 'filler', 'boundary_index': 1, 'actual': '嗯'},
        {'type': 'pause', 'boundary_index': 2, 'duration_ms': 1200},
    ]
    body = submission(client, entries)
    first = write(client, '/annotations/R-001', body, 'PUT', key='gold-save-001')
    assert first.status_code == 200, first.text
    assert write(client, '/annotations/R-001', body, 'PUT', key='gold-save-001').json()['replayed']
    assert write(client, '/annotations/R-001', body, 'PUT').status_code == 409
    assert get_task(client)['gold']['annotations'] == entries
    assert client.get(PREFIX+'/annotation-tasks?status=pending', headers=AUTH).json()['total'] == 0
    assert client.get(PREFIX+'/annotation-tasks?status=confirmed', headers=AUTH).json()['total'] == 1
    assert write(client, '/annotations/R-001', submission(client), 'PUT').json()['item']['version'] == 2
    history = client.get(PREFIX+'/annotations/R-001/history', headers=AUTH).json()['items']
    assert [x['version'] for x in history] == [2, 1]
    assert len(history[0]['annotations']) == 0  # Human explicitly confirmed no errors.
    download = client.get(PREFIX+'/annotations-export', headers=AUTH)
    assert download.json()['total'] == 1 and 'attachment' in download.headers['content-disposition']
    assert client.get(PREFIX+'/annotations-export', headers=VIEWER).status_code == 403
    with zipfile.ZipFile(io.BytesIO(client.get(PREFIX+'/export', headers=AUTH).content)) as bundle:
        assert json.loads(bundle.read('human-gold.jsonl'))['version'] == 2
        assert json.loads(bundle.read('export.json'))['human_gold_count'] == 1
        assert 'human-gold.jsonl' in json.loads(bundle.read('checksums.json'))


@pytest.mark.parametrize('entry', [
    {'type':'tone', 'char_index':2, 'actual':'a1'},
    {'type':'insertion', 'boundary_index':3, 'actual':'a1'},
    {'type':'tone', 'boundary_index':0, 'actual':'a1'},
    {'type':'tone', 'char_index':True, 'actual':'a1'},
    {'type':'tone', 'char_index':0},
    {'type':'intonation', 'char_index':0},
    {'type':'pause', 'boundary_index':0, 'duration_ms':0},
    {'type':'repetition', 'char_index':0},
    {'type':'omission', 'char_index':0, 'repeat_count':1},
])
def test_reject_invalid_gold_without_mutation(client, entry):
    seed(client)
    result = write(client, '/annotations/R-001', submission(client, [entry]), 'PUT')
    assert result.status_code == 422
    assert get_task(client)['gold_version'] == 0


def test_revision_mismatch_deletion_restore_and_machine_update(client):
    seed(client)
    body = submission(client)
    body['task_revision'] = '0'*64
    assert write(client, '/annotations/R-001', body, 'PUT').status_code == 409
    assert write(client, '/annotations/R-001', submission(client), 'PUT').status_code == 200
    saved = copy.deepcopy(get_task(client)['gold'])
    diagnosis = {'status':'completed', 'recording_id':'R-001', 'model_version':'test-model', 'errors':[]}
    assert write(client, '/recordings/R-001/diagnosis', {'expected_version':1, 'diagnosis':diagnosis}, 'PUT').status_code == 200
    assert get_task(client)['gold'] == saved
    assert get_task(client)['machine_changed_since_confirmation']
    assert write(client, '/recordings/R-001', {'expected_version':2}, 'DELETE').status_code == 200
    assert client.get(PREFIX+'/annotation-tasks', headers=AUTH).json()['total'] == 0
    assert client.get(PREFIX+'/annotations-export', headers=AUTH).json()['total'] == 0
    assert write(client, '/annotations/R-001', body, 'PUT').status_code == 404
    assert write(client, '/recordings/R-001/restore', {'expected_version':3}).status_code == 200
    assert get_task(client)['gold'] == saved


def test_existing_database_migration_creates_tasks(client):
    seed(client)
    store = client.app.state.store
    with store.db(write=True) as db:
        db.execute('DELETE FROM annotation_tasks')
    from store import Store
    Store(store.root)
    assert client.get(PREFIX+'/annotation-tasks', headers=AUTH).json()['total'] == 1


def test_two_simultaneous_gold_edits_do_not_overwrite(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    seed(client)
    body = submission(client)
    barrier = Barrier(2)
    def save(i):
        barrier.wait(timeout=5)
        return write(client, '/annotations/R-001', {**body, 'note':str(i)}, 'PUT').status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(save, range(2))) == [200, 409]
    assert get_task(client)['gold_version'] == 1
