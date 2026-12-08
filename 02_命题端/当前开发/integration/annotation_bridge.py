"""Mirror confirmed proposition gold into management, retaining the unmodified source.

The workbench owns edits. Management uses a durable incremental cursor and one
transaction for history, the active projection and that cursor. No network call
is performed while holding a management write transaction.
"""
import json
import httpx

from annotations import Annotation, digest
from store import encoded


def apply_event(store, db, event, source):
    item = event['item']
    if item['source_id'] != source:
        return
    rid = item['recording_id']
    row = db.execute('SELECT body FROM recordings WHERE id=?', (rid,)).fetchone()
    if row is None:
        raise ValueError('金标对应的管理录音不存在')
    record = json.loads(row['body'])
    snapshot = record['question_snapshot']
    upstream = item['question_snapshot']
    if (item['audio_sha256'] != record['wav_sha256'] or item['speaker_id'] != record['speaker_id']
            or any(upstream.get(k) != snapshot.get(k) for k in ('question_id', 'question_version', 'display_text', 'tokens'))):
        raise ValueError('金标与管理端冻结题面或音频不一致')
    raw = item.get('gold')
    if not raw or item['status'] != 'confirmed':
        db.execute('DELETE FROM gold_annotations WHERE recording_id=? AND json_extract(body,\'$.origin\')=?',
                   (rid, 'proposition-workbench'))
        return
    old = db.execute('SELECT body FROM gold_annotations WHERE recording_id=?', (rid,)).fetchone()
    if old:
        old = json.loads(old['body'])
        if old.get('origin') != 'proposition-workbench':
            raise ValueError('存在历史管理金标，请先人工确认迁移，不能覆盖')
        if old.get('source_gold') == raw:
            return
    entries = []
    for value in raw['annotations']:
        entry = {k: value[k] for k in ('type', 'char_index', 'boundary_index', 'actual', 'duration_ms')
                 if value.get(k) is not None}
        if value.get('note'):
            entry['detail'] = value['note']
        if value['type'] == 'repetition':
            entry['repeat_count'] = value['count'] - 1
        parsed = Annotation.model_validate(entry)
        position = parsed.char_index if parsed.char_index is not None else parsed.boundary_index
        if position >= len(snapshot['tokens']) + int(parsed.boundary_index is not None):
            raise ValueError('金标位置超出冻结题面')
        entries.append(parsed.model_dump(exclude_none=True))
    version = db.execute('SELECT COALESCE(MAX(version),0)+1 FROM gold_history WHERE recording_id=?', (rid,)).fetchone()[0]
    def machine_fields(value):
        return {k: value[k] for k in ('status', 'model_version', 'errors', 'error_message') if value.get(k) is not None}
    reviewed_machine = record['diagnosis'] if machine_fields(raw['machine_at_review']) == machine_fields(record['diagnosis']) else raw['machine_at_review']
    result = {'schema_version': 'human-gold-v1', 'recording_id': rid, 'question_id': record['question_id'],
              'question_version': snapshot.get('question_version'), 'question_snapshot': snapshot,
              'wav_sha256': record['wav_sha256'], 'data_source': record['data_source'],
              'task_revision': digest({'question_snapshot': snapshot, 'wav_sha256': record['wav_sha256']}),
              'machine_revision': digest(reviewed_machine), 'annotations': entries,
              'note': raw.get('note', ''), 'version': version, 'confirmed_at': raw['confirmed_at'],
              'confirmed_by': raw['annotator'], 'status': 'confirmed', 'origin': 'proposition-workbench',
              'source_task_id': item['id'], 'source_task_version': item['version'],
              'source_gold': raw}
    db.execute('INSERT INTO gold_annotations VALUES(?,?,?) ON CONFLICT(recording_id) DO UPDATE SET version=excluded.version,body=excluded.body',
               (rid, version, encoded(result)))
    db.execute('INSERT INTO gold_history VALUES(?,?,?)', (rid, version, encoded(result)))


def pull_gold(store, base, headers, source):
    key = 'proposition_gold_cursor'
    with store.db() as db:
        row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        cursor = int(row[0]) if row else 0
    with httpx.Client(base_url=base, headers=headers, timeout=30, trust_env=False, follow_redirects=False) as client:
        # Bound each polling turn; following turns continue through the backlog.
        for _ in range(10):
            response = client.get('/api/v1/integration/annotations', params={'after': cursor, 'limit': 100})
            response.raise_for_status()
            data = response.json()
            if not data['items']:
                return cursor
            with store.db(write=True) as db:
                for event in data['items']:
                    if event['sequence'] <= cursor:
                        raise ValueError('标注增量游标没有前进')
                    apply_event(store, db, event, source)
                    cursor = event['sequence']
                if data['next_cursor'] != cursor:
                    raise ValueError('标注增量游标不一致')
                db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (key, str(cursor)))
    return cursor
