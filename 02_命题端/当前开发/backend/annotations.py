"""Recording annotation service; never changes questions, audio, or machine diagnoses."""
import hashlib
import json
import os
import io
import sqlite3
import wave
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse

import db
import security
from backend.annotation_models import Annotation, ImportTasks, SaveGold, CHAR_TYPES
from lib import hanzi_of

router = APIRouter()
SCHEMA_VERSION = 'human-gold-v1'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS annotation_tasks (
 id TEXT PRIMARY KEY, source_id TEXT NOT NULL, recording_id TEXT NOT NULL,
 source_version INTEGER NOT NULL, input_hash TEXT NOT NULL, payload TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', version INTEGER NOT NULL DEFAULT 1,
 gold TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
 UNIQUE(source_id, recording_id)
);
CREATE INDEX IF NOT EXISTS annotation_status ON annotation_tasks(status, id);
CREATE TABLE IF NOT EXISTS annotation_history (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL,
 version INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(task_id, version)
);
CREATE TABLE IF NOT EXISTS annotation_requests (
 key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, response TEXT NOT NULL
);
'''


def data_dir():
    return Path(os.environ.get('ANNOTATION_DATA_DIR', str(Path(__file__).parent / 'annotation-data')))


@contextmanager
def connection():
    root = data_dir()
    root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(root / 'gold.sqlite3'), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA journal_mode=WAL')
    conn.executescript(SCHEMA)
    try:
        yield conn
    finally:
        conn.close()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def characters(text):
    return hanzi_of(text)


def access(authorization, write=False):
    if write:
        return security.require_write(authorization)
    if not security.AUTH_ENABLED:
        return {'actor': 'local-dev', 'role': 'service'}
    role = security._role_of(security._bearer_token(authorization))
    if role is None:
        raise HTTPException(401, '标注数据需要有效的服务或只读令牌')
    return {'actor': role, 'role': role}


def get_row(conn, task_id):
    row = conn.execute('SELECT * FROM annotation_tasks WHERE id=?', (task_id,)).fetchone()
    if row is None:
        raise HTTPException(404, '标注任务不存在')
    return row


def proposals(payload):
    result = []
    n = len(characters(payload['question_snapshot']['display_text']))
    for i, error in enumerate(payload['machine']['errors']):
        proposal = {'id': f'machine-{i}', 'raw': error, 'annotation': None, 'validation_error': None}
        try:
            candidate = Annotation.model_validate({
                'id': f'machine-{i}', 'type': error.get('type'),
                'char_index': error.get('char_index'), 'boundary_index': error.get('boundary_index'),
                'actual': error.get('actual'), 'note': error.get('note', ''),
                'count': error.get('count'), 'duration_ms': error.get('duration_ms'),
                'source_prelabel_id': f'machine-{i}',
            })
            check_position(candidate, n)
            proposal['annotation'] = candidate.model_dump()
        except (ValueError, HTTPException):
            proposal['validation_error'] = '预标类型、位置或字段不符合金标规范，请修正或驳回'
        result.append(proposal)
    return result


def check_position(annotation, n):
    if annotation.type in CHAR_TYPES:
        if annotation.char_index >= n:
            raise HTTPException(422, 'char_index 超出冻结题面的汉字范围')
    elif annotation.boundary_index > n:
        raise HTTPException(422, 'boundary_index 超出冻结题面边界')


def item(row):
    payload = json.loads(row['payload'])
    return {'id': row['id'], **payload, 'status': row['status'], 'version': row['version'],
            'gold': json.loads(row['gold']) if row['gold'] else None,
            'created_at': row['created_at'], 'updated_at': row['updated_at'],
            'characters': characters(payload['question_snapshot']['display_text']),
            'prelabels': proposals(payload),
            'audio_available': (data_dir() / 'audio' / payload['audio_sha256']).is_file()}


def history(conn, task_id):
    row = get_row(conn, task_id)
    conn.execute('INSERT INTO annotation_history(task_id,version,body,created_at) VALUES(?,?,?,?)',
                 (task_id, row['version'], encoded(item(row)), db.now_iso()))


@router.post('/api/v1/integration/annotation-tasks')
def import_tasks(body: ImportTasks, authorization: str | None = Header(default=None)):
    access(authorization, write=True)
    results = []
    with connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        try:
            seen = set()
            for task in body.items:
                value = task.model_dump()
                pair = (task.source_id, task.recording_id)
                if pair in seen:
                    raise HTTPException(422, '同一批次不能重复包含同一录音')
                seen.add(pair)
                if not characters(task.question_snapshot.display_text):
                    raise HTTPException(422, '冻结题面必须包含可标注的汉字')
                value_hash = hashlib.sha256(encoded(value).encode()).hexdigest()
                task_id = hashlib.sha256(encoded(pair).encode()).hexdigest()[:32]
                row = conn.execute('SELECT * FROM annotation_tasks WHERE id=?', (task_id,)).fetchone()
                stamp = db.now_iso()
                if row:
                    old = json.loads(row['payload'])
                    if task.source_version < row['source_version']:
                        raise HTTPException(409, '拒绝旧来源版本')
                    if task.source_version == row['source_version']:
                        if value_hash != row['input_hash']:
                            raise HTTPException(409, '同一来源版本的录音内容冲突')
                        results.append({'id': task_id, 'created': False, 'version': row['version']})
                        continue
                    for key in ('question_snapshot', 'audio_sha256', 'speaker_id'):
                        if old[key] != value[key]:
                            raise HTTPException(409, '已建任务的音频、说话人或冻结题面不能被覆盖')
                    conn.execute('UPDATE annotation_tasks SET payload=?,input_hash=?,source_version=?, '
                                 'version=version+1,updated_at=? WHERE id=?',
                                 (encoded(value), value_hash, task.source_version, stamp, task_id))
                else:
                    conn.execute('INSERT INTO annotation_tasks '
                                 '(id,source_id,recording_id,source_version,input_hash,payload,created_at,updated_at) '
                                 'VALUES(?,?,?,?,?,?,?,?)',
                                 (task_id, *pair, task.source_version, value_hash, encoded(value), stamp, stamp))
                history(conn, task_id)
                results.append({'id': task_id, 'created': row is None,
                                'version': get_row(conn, task_id)['version']})
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {'ok': True, 'items': results}


@router.get('/api/annotations/tasks')
def list_tasks(status: str | None = None, recording_id: str | None = None,
               source_id: str | None = None, speaker_id: str | None = None,
               offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
               authorization: str | None = Header(default=None)):
    access(authorization)
    if status not in (None, 'pending', 'draft', 'confirmed', 'unfinished'):
        raise HTTPException(422, '非法任务状态')
    conditions = ["json_extract(payload,'$.deleted')=0"]
    args = []
    if status == 'unfinished':
        conditions.append("status!='confirmed'")
    elif status:
        conditions.append('status=?'); args.append(status)
    for key, value in [('recording_id', recording_id), ('source_id', source_id)]:
        if value:
            conditions.append(key+'=?'); args.append(value)
    if speaker_id:
        conditions.append("json_extract(payload,'$.speaker_id')=?"); args.append(speaker_id)
    where = ' AND '.join(conditions)
    with connection() as conn:
        total = conn.execute('SELECT count(*) FROM annotation_tasks WHERE '+where, args).fetchone()[0]
        rows = conn.execute('SELECT * FROM annotation_tasks WHERE '+where+
                            ' ORDER BY created_at,id LIMIT ? OFFSET ?', [*args, limit, offset]).fetchall()
        return {'items': [item(row) for row in rows], 'total': total, 'offset': offset, 'limit': limit}


@router.get('/api/annotations/next')
def next_task(exclude_id: str | None = None, authorization: str | None = Header(default=None)):
    access(authorization)
    with connection() as conn:
        row = conn.execute("SELECT * FROM annotation_tasks WHERE status!='confirmed' "
                           "AND json_extract(payload,'$.deleted')=0 AND id!=? ORDER BY created_at,id LIMIT 1",
                           (exclude_id or '',)).fetchone()
        return {'item': item(row) if row else None}


@router.get('/api/annotations/export')
def export_gold(task_id: str | None = None, authorization: str | None = Header(default=None)):
    access(authorization)
    with connection() as conn:
        sql = "SELECT * FROM annotation_tasks WHERE status='confirmed' AND json_extract(payload,'$.deleted')=0"
        args = []
        if task_id:
            sql += ' AND id=?'; args.append(task_id)
        rows = conn.execute(sql+' ORDER BY id', args).fetchall()
        if task_id and not rows:
            raise HTTPException(404, '没有已确认的金标')
        result = {'schema_version': SCHEMA_VERSION, 'exported_at': db.now_iso(),
                  'index_unit': 'hanzi_without_punctuation_zero_based',
                  'repetition_count_unit': 'total_occurrences',
                  'count': len(rows), 'items': [item(row) for row in rows]}
        return Response(encoded(result), media_type='application/json',
                        headers={'Content-Disposition': 'attachment; filename="human-gold.json"'})


@router.get('/api/v1/integration/annotations')
def changes(after: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500),
            authorization: str | None = Header(default=None)):
    access(authorization)
    with connection() as conn:
        rows = conn.execute('SELECT * FROM annotation_history WHERE sequence>? ORDER BY sequence LIMIT ?',
                            (after, limit)).fetchall()
        return {'items': [{'sequence': row['sequence'], 'item': json.loads(row['body'])} for row in rows],
                'next_cursor': rows[-1]['sequence'] if rows else after}


@router.get('/api/annotations/tasks/{task_id}')
def get_task(task_id: str, authorization: str | None = Header(default=None)):
    access(authorization)
    with connection() as conn:
        return {'item': item(get_row(conn, task_id))}


@router.get('/api/annotations/tasks/{task_id}/history')
def get_history(task_id: str, authorization: str | None = Header(default=None)):
    access(authorization)
    with connection() as conn:
        get_row(conn, task_id)
        return {'items': [json.loads(r['body']) for r in conn.execute(
            'SELECT body FROM annotation_history WHERE task_id=? ORDER BY version', (task_id,))]}


@router.put('/api/annotations/tasks/{task_id}/gold')
def save_gold(task_id: str, body: SaveGold, authorization: str | None = Header(default=None),
              idempotency_key: str | None = Header(default=None, alias='Idempotency-Key')):
    actor = access(authorization, write=True)['actor']
    if not idempotency_key or not 8 <= len(idempotency_key) <= 128:
        raise HTTPException(422, '保存金标需要 8—128 字符的 Idempotency-Key')
    fingerprint = hashlib.sha256(encoded([actor, task_id, body.model_dump()]).encode()).hexdigest()
    with connection() as conn:
        conn.execute('BEGIN IMMEDIATE')
        try:
            replay = conn.execute('SELECT * FROM annotation_requests WHERE key=?', (idempotency_key,)).fetchone()
            if replay:
                if replay['fingerprint'] != fingerprint:
                    raise HTTPException(409, '幂等键已用于不同请求')
                return json.loads(replay['response'])
            row = get_row(conn, task_id)
            if row['version'] != body.expected_version:
                raise HTTPException(409, '任务已更新，请重新加载后合并修改')
            payload = json.loads(row['payload'])
            if payload['deleted']:
                raise HTTPException(409, '来源录音已删除，不能保存金标')
            n = len(characters(payload['question_snapshot']['display_text']))
            ids = set()
            known = {p['id']: p for p in proposals(payload)}
            linked = {}
            for annotation in body.annotations:
                check_position(annotation, n)
                if annotation.id in ids:
                    raise HTTPException(422, '标注 id 重复')
                ids.add(annotation.id)
                if annotation.source_prelabel_id:
                    key = annotation.source_prelabel_id
                    if key not in known or key in linked:
                        raise HTTPException(422, '来源预标不存在或被重复关联')
                    linked[key] = annotation.model_dump()
            if not set(body.machine_decisions).issubset(known):
                raise HTTPException(422, '确认了不存在的机器预标')
            if body.status == 'confirmed':
                if not (data_dir() / 'audio' / payload['audio_sha256']).is_file():
                    raise HTTPException(409, '音频尚未同步，不能确认金标')
                if set(body.machine_decisions) != set(known):
                    raise HTTPException(422, '请逐条确认、修正或驳回全部机器预标')
                for key, decision in body.machine_decisions.items():
                    if decision == 'rejected' and key in linked:
                        raise HTTPException(422, '已驳回的预标不能仍关联金标')
                    if decision in ('accepted', 'corrected') and key not in linked:
                        raise HTTPException(422, '已确认或修正的预标必须关联金标')
                    if decision == 'accepted' and linked[key] != known[key]['annotation']:
                        raise HTTPException(422, '确认的金标必须与预标一致；有修改请使用修正')
                if not body.annotations and not body.confirmed_no_errors:
                    raise HTTPException(422, '空金标需要明确勾选已确认无偏误')
                if body.annotations and body.confirmed_no_errors:
                    raise HTTPException(422, '存在偏误时不能同时声明无偏误')
            gold = {**body.model_dump(exclude={'expected_version', 'status'}),
                    'schema_version': SCHEMA_VERSION, 'actor': actor,
                    'machine_at_review': payload['machine'], 'saved_at': db.now_iso(),
                    'confirmed_at': db.now_iso() if body.status == 'confirmed' else None}
            conn.execute('UPDATE annotation_tasks SET gold=?,status=?,version=version+1,updated_at=? WHERE id=?',
                         (encoded(gold), body.status, db.now_iso(), task_id))
            history(conn, task_id)
            result = {'ok': True, 'item': item(get_row(conn, task_id))}
            conn.execute('INSERT INTO annotation_requests VALUES(?,?,?)',
                         (idempotency_key, fingerprint, encoded(result)))
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise


@router.put('/api/annotations/tasks/{task_id}/audio')
async def put_audio(task_id: str, request: Request, authorization: str | None = Header(default=None)):
    access(authorization, write=True)
    with connection() as conn:
        payload = json.loads(get_row(conn, task_id)['payload'])
    # Stream with a hard limit; never load an unbounded upload into memory.
    chunks = bytearray()
    async for chunk in request.stream():
        if len(chunks) + len(chunk) > 32 * 1024 * 1024:
            raise HTTPException(413, '单条音频不能超过 32 MiB')
        chunks.extend(chunk)
    digest = hashlib.sha256(chunks).hexdigest()
    if digest != payload['audio_sha256']:
        raise HTTPException(422, '音频 SHA256 与来源记录不一致')
    if not chunks:
        raise HTTPException(422, '音频不能为空')
    try:
        with wave.open(io.BytesIO(chunks), 'rb') as audio:
            if (audio.getnchannels(), audio.getframerate(), audio.getsampwidth(), audio.getcomptype()) != (1, 16000, 2, 'NONE'):
                raise ValueError('format')
            if not audio.getnframes() or len(audio.readframes(audio.getnframes())) != audio.getnframes() * 2:
                raise ValueError('truncated')
    except (wave.Error, EOFError, ValueError):
        raise HTTPException(422, '需要完整的 16kHz、单声道、16bit PCM WAV')
    root = data_dir() / 'audio'
    root.mkdir(exist_ok=True)
    # Content-addressed immutable bytes; concurrent writes carry identical content.
    path = root / digest
    if not path.exists():
        temporary = root / (digest + '.' + os.urandom(8).hex() + '.tmp')
        try:
            temporary.write_bytes(chunks)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return {'ok': True, 'sha256': digest}


@router.get('/api/annotations/tasks/{task_id}/audio')
def get_audio(task_id: str, authorization: str | None = Header(default=None)):
    access(authorization)
    with connection() as conn:
        payload = json.loads(get_row(conn, task_id)['payload'])
    if payload['deleted']:
        raise HTTPException(404, '来源录音已删除')
    path = data_dir() / 'audio' / payload['audio_sha256']
    if not path.is_file():
        raise HTTPException(404, '音频尚未同步，请运行管理端标注同步')
    return FileResponse(path, media_type='audio/wav', headers={'Cache-Control': 'no-store'})
