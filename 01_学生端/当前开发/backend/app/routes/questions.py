"""Published upstream questions and immutable per-practice snapshots."""
import hashlib
import json
import os
import uuid
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Query, Depends
from sqlalchemy import select, func, and_, text as sql_text
from ..database import SessionLocal
from ..models import Question, PracticeSession, PracticeSnapshot, Recording, User
from ..services.integration import emit
from .auth import get_current_user

router = APIRouter(prefix='/api/questions', tags=['题目管理'])


def snapshot_of(value):
    text = value.get('display_text', value.get('text', ''))
    tokens = value.get('tokens')
    qid = value.get('question_id', value.get('id'))
    if (not isinstance(qid, str) or not qid or not isinstance(text, str)
            or not isinstance(tokens, list) or not tokens
            or any(not isinstance(t, dict) or not isinstance(t.get('c'), str)
                   or not isinstance(t.get('py'), str) for t in tokens)):
        raise HTTPException(502, '命题内容缺少稳定题号、正文或逐字拼音')
    han = ''.join(c for c in text if '\u3400' <= c <= '\u9fff')
    if ''.join(t['c'] for t in tokens) != han:
        raise HTTPException(502, '命题逐字拼音与正文不一致')
    revision = hashlib.sha256(json.dumps({'text': text, 'tokens': tokens},
                     ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    snapshot = {'question_id': qid, 'level': int(value['level']), 'display_text': text,
            'tokens': tokens, 'question_version': str(value.get('question_version') or 'content:' + revision),
            'grammar': value.get('grammar') or [], 'status': value.get('status', 'unknown'),
            'source': 'student' if value.get('source') == 'student' else 'proposition'}
    upstream_revision = value.get('source_content_revision') or value.get('content_revision')
    if upstream_revision is not None:
        if not isinstance(upstream_revision, str) or len(upstream_revision) != 64 or any(c not in '0123456789abcdef' for c in upstream_revision):
            raise HTTPException(502, '命题内容摘要格式不符合约定')
        snapshot['source_content_revision'] = upstream_revision
    return snapshot


def upstream_question(level):
    base = os.getenv('PROPOSITION_BASE_URL', '').rstrip('/')
    if not base:
        if os.getenv('APP_ENV') == 'production':
            raise HTTPException(503, '正式命题服务尚未配置')
        return None
    parsed = urlsplit(base)
    if (parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path
            or parsed.scheme not in ('http', 'https')
            or (parsed.scheme == 'http' and parsed.hostname not in ('127.0.0.1', 'localhost', '::1'))):
        raise HTTPException(503, '命题服务地址配置无效')
    token = os.getenv('PROPOSITION_READER_TOKEN') or os.getenv('PROPOSITION_SERVICE_TOKEN', '')
    try:
        with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
            response = client.get(base + '/api/questions/recommend', params={'level': level, 'n': 1},
                                  headers={'Authorization': 'Bearer ' + token} if token else {})
        if response.status_code == 404:
            raise HTTPException(404, '当前等级暂无可抽取的已发布题目')
        response.raise_for_status()
        items = response.json()['items']
        value = items[0]
        if value.get('status') != 'published':
            raise ValueError('unpublished')
        snapshot = snapshot_of(value)
        if snapshot['level'] != (7 if level in (8, 9) else level):
            raise ValueError('wrong level')
        return snapshot
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        raise HTTPException(502, '命题服务暂不可用或题目格式不符合约定') from None


@router.get('/next')
def get_next_question(level: int = Query(..., ge=1, le=9), user: User = Depends(get_current_user)):
    snapshot = upstream_question(level)
    with SessionLocal() as db:
        db.execute(sql_text('BEGIN IMMEDIATE'))
        if snapshot is None:
            question = db.scalars(select(Question).outerjoin(PracticeSession,
                PracticeSession.question_id == Question.id).outerjoin(Recording, and_(
                Recording.practice_session_id == PracticeSession.id, Recording.upload_status == 'uploaded'))
                .where(Question.level == level, func.json_array_length(Question.tokens) > 0)
                .group_by(Question.id).order_by(func.count(Recording.id), func.random()).limit(1)).first()
            if question is None:
                raise HTTPException(404, '当前等级暂无可用题目')
            snapshot = snapshot_of({'id': question.id, 'level': question.level, 'text': question.text,
                         'tokens': question.tokens, 'grammar': question.grammar, 'source': 'student'})
        else:
            question = db.get(Question, snapshot['question_id'])
            values = {'level': snapshot['level'], 'text': snapshot['display_text'], 'tokens': snapshot['tokens'],
                      'grammar': snapshot['grammar'], 'pinyin': ' '.join(t['py'] for t in snapshot['tokens'])}
            if question is None:
                question = Question(id=snapshot['question_id'], **values)
                db.add(question)
            else:
                for key, value in values.items():
                    setattr(question, key, value)
            db.flush()
        practice = PracticeSession(id=str(uuid.uuid4()), user_id=user.id, question_id=question.id)
        db.add(practice)
        db.flush()
        db.add(PracticeSnapshot(practice_id=practice.id, question=snapshot))
        emit(db, 'questions', question.id, snapshot)
        db.commit()
        return {'id': question.id, 'level': snapshot['level'], 'text': snapshot['display_text'],
                'tokens': snapshot['tokens'], 'pinyin': question.pinyin,
                'practice_session_id': practice.id, 'question_version': snapshot['question_version']}
