"""Management half of the annotation handoff; machine output never overwrites gold."""
import os
import hashlib
import json
from typing import Literal

from fastapi import Depends, Query, Request, HTTPException
from pydantic import Field, model_validator

from contracts import Input, Digest, ContractError
from store import Conflict, Missing, encoded, now

SCHEMA = '''
CREATE TABLE IF NOT EXISTS annotation_tasks(
 recording_id TEXT PRIMARY KEY REFERENCES recordings(id), created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gold_annotations(
 recording_id TEXT PRIMARY KEY REFERENCES recordings(id), version INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gold_history(
 recording_id TEXT NOT NULL REFERENCES recordings(id), version INTEGER NOT NULL,
 body TEXT NOT NULL, PRIMARY KEY(recording_id,version));
'''


class Annotation(Input):
    type: Literal['substitution', 'tone', 'intonation', 'omission', 'repetition', 'insertion', 'filler', 'pause']
    char_index: int | None = Field(default=None, strict=True, ge=0)
    boundary_index: int | None = Field(default=None, strict=True, ge=0)
    actual: str | None = Field(default=None, max_length=2000)
    detail: str | None = Field(default=None, max_length=2000)
    repeat_count: int | None = Field(default=None, strict=True, ge=1, le=1000)
    duration_ms: int | None = Field(default=None, strict=True, gt=0, le=3600000)

    @model_validator(mode='after')
    def shape(self):
        gap = self.type in ('insertion', 'filler', 'pause')
        if (gap and (self.boundary_index is None or self.char_index is not None) or
                not gap and (self.char_index is None or self.boundary_index is not None)):
            raise ValueError('字级用 char_index；字间级用 boundary_index，不能混用')
        if self.type in ('substitution', 'tone', 'insertion', 'filler') and not (self.actual or '').strip():
            raise ValueError('此类标注必须记录实际读音或填充内容')
        if self.type == 'intonation' and not (self.detail or '').strip():
            raise ValueError('语调标注必须说明问题')
        if (self.type == 'repetition') != (self.repeat_count is not None):
            raise ValueError('重复标注必须填写额外重复次数，其他类型不得填写')
        if (self.type == 'pause') != (self.duration_ms is not None):
            raise ValueError('停顿标注必须填写时长，其他类型不得填写')
        return self


class GoldSubmission(Input):
    expected_version: int = Field(strict=True, ge=0)
    task_revision: Digest
    annotations: list[Annotation] = Field(max_length=2000)
    note: str = Field(default='', max_length=4000)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def task(store, db, recording_id):
    record = store.get(db, 'recordings', recording_id)
    if record['deleted']:
        raise Missing('录音已删除，标注任务暂不开放')
    saved = db.execute('SELECT body FROM gold_annotations WHERE recording_id=?', (recording_id,)).fetchone()
    gold = json.loads(saved['body']) if saved else None
    machine = record['diagnosis'] if record['diagnosis_available'] else {'status': 'pending', 'errors': []}
    machine_revision = digest(machine)
    revision = digest({'question_snapshot': record['question_snapshot'], 'wav_sha256': record['wav_sha256']})
    return {'schema_version': 'annotation-task-v1', 'recording_id': recording_id,
            'speaker_id': record['speaker_id'], 'question_id': record['question_id'],
            'question_snapshot': record['question_snapshot'], 'task_revision': revision,
            'data_source': record['data_source'], 'wav_sha256': record['wav_sha256'],
            'audio_path': '/api/v1/admin/recordings/' + recording_id + '/audio',
            'machine_prelabel': machine, 'machine_revision': machine_revision,
            'prelabel_ready': machine.get('status') == 'completed',
            'status': 'confirmed' if gold else 'pending', 'gold_version': gold['version'] if gold else 0,
            'machine_changed_since_confirmation': bool(gold and gold['machine_revision'] != machine_revision),
            'gold': gold}


def save_gold(store, db, recording_id, body, actor):
    current = task(store, db, recording_id)
    if body.task_revision != current['task_revision']:
        raise Conflict('录音或题面快照不一致，请重新读取标注任务')
    if body.expected_version != current['gold_version']:
        raise Conflict('人工金标已有新版本，请刷新后提交')
    count = len(current['question_snapshot']['tokens'])
    entries, seen = [], set()
    for item in body.annotations:
        entry = item.model_dump(exclude_none=True)
        gap = item.boundary_index is not None
        position = item.boundary_index if gap else item.char_index
        if position >= count + int(gap):
            raise ContractError('标注位置超过冻结题面的汉字范围')
        key = encoded(entry)
        if key in seen:
            raise ContractError('同一标注重复，请合并后提交')
        seen.add(key)
        entries.append(entry)
    gold = {'schema_version': 'human-gold-v1', 'recording_id': recording_id,
            'question_id': current['question_id'],
            'question_version': current['question_snapshot'].get('question_version'),
            'question_snapshot': current['question_snapshot'], 'wav_sha256': current['wav_sha256'],
            'data_source': current['data_source'], 'task_revision': current['task_revision'],
            'machine_revision': current['machine_revision'], 'annotations': entries,
            'note': body.note, 'version': current['gold_version'] + 1,
            'confirmed_at': now(), 'confirmed_by': actor, 'status': 'confirmed'}
    db.execute('INSERT INTO gold_annotations VALUES(?,?,?) ON CONFLICT(recording_id) '
               'DO UPDATE SET version=excluded.version,body=excluded.body',
               (recording_id, gold['version'], encoded(gold)))
    db.execute('INSERT INTO gold_history VALUES(?,?,?)', (recording_id, gold['version'], encoded(gold)))
    return {'item': gold}


def export_gold(db, recording_ids=None):
    rows = db.execute('SELECT g.recording_id,g.body FROM gold_annotations g '
                      'JOIN recordings r ON r.id=g.recording_id WHERE r.deleted=0 ORDER BY g.recording_id')
    return [json.loads(r['body']) for r in rows if recording_ids is None or r['recording_id'] in recording_ids]


def install(app, store, current, writer, mutate):
    @app.get('/api/v1/admin/annotation-tasks')
    def tasks(status: Literal['pending', 'confirmed'] | None = None,
              recording_id: str | None = None, speaker_id: str | None = None,
              offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
              account=Depends(current)):
        with store.db() as db:
            conditions, params = ['r.deleted=0'], []
            if status:
                conditions.append('g.recording_id IS ' + ('NULL' if status == 'pending' else 'NOT NULL'))
            for column, value in [('r.id', recording_id), ('r.speaker_id', speaker_id)]:
                if value is not None:
                    conditions.append(column + '=?'); params.append(value)
            query = (' FROM annotation_tasks t JOIN recordings r ON r.id=t.recording_id '
                     'LEFT JOIN gold_annotations g ON g.recording_id=t.recording_id WHERE ' + ' AND '.join(conditions))
            total = db.execute('SELECT count(*)' + query, params).fetchone()[0]
            ids = db.execute('SELECT r.id' + query + ' ORDER BY t.created_at,r.id LIMIT ? OFFSET ?',
                             (*params, limit, offset)).fetchall()
            return {'items': [task(store, db, r['id']) for r in ids], 'total': total, 'offset': offset, 'limit': limit}

    @app.get('/api/v1/admin/annotation-tasks/{recording_id}')
    def get_task(recording_id: str, account=Depends(current)):
        with store.db() as db:
            return task(store, db, recording_id)

    @app.put('/api/v1/admin/annotations/{recording_id}')
    async def put_gold(recording_id: str, body: GoldSubmission, request: Request, account=Depends(writer)):
        if os.environ.get('ANNOTATION_INTEGRATION') == '1':
            raise HTTPException(409, '请在人工标注工作台保存，管理端仅同步确认结果')
        return await mutate(request, account, lambda db: save_gold(store, db, recording_id, body, account['actor']))

    @app.get('/api/v1/admin/annotations/{recording_id}/history')
    def gold_history(recording_id: str, account=Depends(current)):
        with store.db() as db:
            task(store, db, recording_id)
            return {'items': [json.loads(r['body']) for r in db.execute(
                'SELECT body FROM gold_history WHERE recording_id=? ORDER BY version DESC', (recording_id,))]}

    @app.get('/api/v1/admin/annotations-export')
    def download_gold(account=Depends(writer)):
        from fastapi.responses import JSONResponse
        with store.db() as db:
            data = export_gold(db)
        return JSONResponse({'schema_version': 'human-gold-export-v1', 'generated_at': now(),
                             'scope': 'confirmed_non_deleted_recordings', 'items': data, 'total': len(data)},
                            headers={'Content-Disposition': 'attachment; filename="human-gold.json"'})
