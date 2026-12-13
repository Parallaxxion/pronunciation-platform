import pytest
from test_management import client, seed, write, AUTH, VIEWER, PREFIX


def config(version=0, **values):
    return {'expected_version':version, 'default_target':3, 'levels':{}, 'rationale':'本地测试目标', **values}


def test_target_configuration_gap_conflict_history_and_upstream_priority(client):
    seed(client)
    assert client.get(PREFIX+'/statistics', headers=AUTH).json()['total_gap'] is None
    assert write(client, '/collection-targets', config(), 'PUT').status_code == 200
    stats = client.get(PREFIX+'/statistics', headers=AUTH).json()
    assert stats['total_gap'] == 2
    assert stats['target_unknown_question_count'] == 0
    assert client.get(PREFIX+'/coverage', headers=AUTH).json()['items'][0]['gap'] == 2
    assert write(client, '/collection-targets', config(), 'PUT').status_code == 409
    assert write(client, '/collection-targets', config(1, levels={'1':5}), 'PUT').status_code == 200
    assert client.get(PREFIX+'/statistics', headers=AUTH).json()['total_gap'] == 4
    assert len(client.get(PREFIX+'/collection-target-history', headers=AUTH).json()['items']) == 2
    store = client.app.state.store
    with store.db(write=True) as db:
        store.update(db, 'questions', 'L1-001', 1, {'target_recordings':2}, 'test')
    assert client.get(PREFIX+'/statistics', headers=AUTH).json()['total_gap'] == 1
    from store import Store
    Store(store.root)
    assert client.get(PREFIX+'/collection-targets', headers=AUTH).json()['version'] == 2


@pytest.mark.parametrize('values', [{'default_target':-1}, {'default_target':True}, {'levels':{'10':1}}, {'rationale':' '}])
def test_invalid_targets_rejected(client, values):
    assert write(client, '/collection-targets', config(**values), 'PUT').status_code == 422


def test_target_permissions_replay_and_reset(client):
    seed(client)
    assert client.get(PREFIX+'/collection-targets').status_code == 401
    assert write(client, '/collection-targets', config(), 'PUT', auth=VIEWER).status_code == 403
    assert write(client, '/collection-targets', config(), 'PUT', key='targets-001').status_code == 200
    assert write(client, '/collection-targets', config(), 'PUT', key='targets-001').json()['replayed']
    assert write(client, '/collection-targets', config(1,default_target=None), 'PUT').status_code == 200
    assert client.get(PREFIX+'/statistics', headers=AUTH).json()['total_gap'] is None
