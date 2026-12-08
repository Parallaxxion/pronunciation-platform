import os
import pytest
import hashlib
import importlib.util
import json
from pathlib import Path
import sqlite3


@pytest.mark.skipif(os.name == 'nt', reason='Preview backup validates POSIX private file permissions; server deployment uses Linux')
def test_annotation_database_and_audio_survive_backup_restore(tmp_path):
    file = Path(__file__).parents[1] / 'deploy/preview_backup.py'
    spec = importlib.util.spec_from_file_location('annotation_backup', file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    root = tmp_path / 'preview'; root.mkdir()
    (root / 'DEMO_ONLY').write_text('isolated test')
    for name in mod.DATABASES + [mod.ANNOTATION_DB]:
        path = root / name; path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE marker(id INTEGER)')
    with sqlite3.connect(root / 'management/management.sqlite3') as db:
        db.execute('CREATE TABLE blobs(sha256 TEXT,size INTEGER)')
    with sqlite3.connect(root / 'student-data/student.db') as db:
        db.execute('CREATE TABLE recordings(id TEXT,original_path TEXT,wav_path TEXT,file_sha256 TEXT)')
    audio = b'synthetic-backup-byte-fixture'; digest = hashlib.sha256(audio).hexdigest()
    folder = root / 'annotation-data/audio'; folder.mkdir()
    (folder / digest).write_bytes(audio)
    with sqlite3.connect(root / mod.ANNOTATION_DB) as db:
        db.execute('CREATE TABLE annotation_tasks(payload TEXT,status TEXT,gold TEXT)')
        db.execute('INSERT INTO annotation_tasks VALUES(?,?,?)',
                   (json.dumps({'audio_sha256': digest}), 'confirmed', '{"note":"preserved"}'))
    destination = tmp_path / 'backup'
    result = mod.backup(root, destination)
    assert result['database_count'] == 5
    restored = tmp_path / 'restored'
    assert mod.restore(destination, restored)['database_count'] == 5
    assert (restored / 'annotation-data/audio' / digest).read_bytes() == audio
    with sqlite3.connect(restored / mod.ANNOTATION_DB) as db:
        assert json.loads(db.execute('SELECT gold FROM annotation_tasks').fetchone()[0])['note'] == 'preserved'
