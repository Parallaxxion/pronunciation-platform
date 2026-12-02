import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import preview_backup as backup

pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Private filesystem backup targets POSIX')


def setup_preview(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    root.mkdir(mode=0o700)
    (root / 'DEMO_ONLY').write_text('test-only')
    payload = b'explicitly synthetic audio bytes for checksum and path tests'
    digest = hashlib.sha256(payload).hexdigest()
    for name in ['student-audio/original/test.wav', 'student-audio/wav/test.wav', 'management/audio/' + digest]:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(payload)
    for name in backup.DATABASES:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(p) as db:
            db.execute('CREATE TABLE preserved(value TEXT)')
            db.execute("INSERT INTO preserved VALUES ('keep')")
            if name.startswith('management/'):
                db.execute('CREATE TABLE blobs(sha256 TEXT,size INTEGER)')
                db.execute('INSERT INTO blobs VALUES (?,?)', (digest, len(payload)))
            if name.startswith('student-data/'):
                db.execute('CREATE TABLE recordings(id TEXT,original_path TEXT,wav_path TEXT,file_sha256 TEXT)')
                db.execute('INSERT INTO recordings VALUES (?,?,?,?)', ('r1', str(root/'student-audio/original/test.wav'), str(root/'student-audio/wav/test.wav'), digest))
    for name in ['access-token.txt', 'proposition-token.txt', 'student-sync-token.txt', 'student-stats-token.txt']:
        (root / name).write_text('synthetic-test-token-' + 'x' * 40)
        (root / name).chmod(0o600)
    envs = [{'STUDENT_DATA_DIR': str(root/'student-data'), 'SMTP_PASSWORD': 'synthetic-config-only', 'EMAIL_VERIFICATION_REQUIRED': '1'}]
    monkeypatch.setattr(backup, 'selected_environments', lambda _: envs)
    return root


def test_four_database_backup_and_rebased_restore(tmp_path, monkeypatch):
    root = setup_preview(tmp_path, monkeypatch)
    saved, restored = tmp_path/'saved', tmp_path/'restored'
    result = backup.backup(root, saved)
    assert result['ok'] and result['database_count'] == 4
    assert backup.verify(saved)['files']
    assert backup.restore(saved, restored)['recording_paths_rebased']
    for location in [root, restored]:
        with sqlite3.connect(location/'student-data/student.db') as db:
            original, wav = db.execute('SELECT original_path,wav_path FROM recordings').fetchone()
            assert Path(original).is_relative_to(location)
            assert Path(wav).read_bytes() == Path(original).read_bytes()
            assert db.execute('SELECT value FROM preserved').fetchone()[0] == 'keep'
    config = json.loads((restored/'private-service-environments.json').read_text())[0]
    assert config['STUDENT_DATA_DIR'] == str(restored/'student-data')
    assert config['EMAIL_VERIFICATION_REQUIRED'] == '1'
    assert not (restored/'access-token.txt').stat().st_mode & 0o077
    with pytest.raises(ValueError, match='new'):
        backup.restore(saved, restored)


def test_modified_backup_rejected_before_restore(tmp_path, monkeypatch):
    root = setup_preview(tmp_path, monkeypatch)
    saved = tmp_path/'saved'
    backup.backup(root, saved)
    (saved/'access-token.txt').write_text('tampered')
    with pytest.raises(ValueError, match='verification'):
        backup.restore(saved, tmp_path/'restored')
    assert not (tmp_path/'restored').exists()


def test_missing_referenced_audio_does_not_publish_partial_backup(tmp_path, monkeypatch):
    root = setup_preview(tmp_path, monkeypatch)
    (root/'student-audio/wav/test.wav').unlink()
    with pytest.raises(ValueError, match='source'):
        backup.backup(root, tmp_path/'saved')
    assert not (tmp_path/'saved').exists()
    assert not list(tmp_path.glob('.partial-*'))
