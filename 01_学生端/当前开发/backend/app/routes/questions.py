"""Published upstream questions and immutable per-practice snapshots."""
import hashlib
import json
import os
import secrets
import uuid
from urllib.parse import quote, urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Query, Depends, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select, func, and_, text as sql_text
from ..database import SessionLocal
from ..models import Question, PracticeSession, PracticeSnapshot, Recording, User
from ..services.integration import emit
from ..services.question_completion import completed_question_ids, require_unread_question
from .auth import get_current_user, check_origin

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


def upstream_configuration(required=False):
    base = os.getenv('PROPOSITION_BASE_URL', '').rstrip('/')
    if not base:
        if required or os.getenv('APP_ENV') == 'production':
            raise HTTPException(503, '正式命题服务尚未配置')
        return None
    parsed = urlsplit(base)
    if (parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path
            or parsed.scheme not in ('http', 'https')
            or (parsed.scheme == 'http' and parsed.hostname not in ('127.0.0.1', 'localhost', '::1'))):
        raise HTTPException(503, '命题服务地址配置无效')
    return base


def upstream_request(base, path, params):
    token = os.getenv('PROPOSITION_READER_TOKEN') or os.getenv('PROPOSITION_SERVICE_TOKEN', '')
    try:
        with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
            response = client.get(base + path, params=params,
                                  headers={'Authorization': 'Bearer ' + token} if token else {})
        if response.status_code == 404:
            raise HTTPException(404, '题目不存在或当前暂无已发布题目')
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        raise HTTPException(502, '命题服务暂不可用或题目格式不符合约定') from None


def upstream_published_questions(level, required=False):
    base = upstream_configuration(required=required)
    if base is None:
        return None
    try:
        canonical_level = 7 if level in (8, 9) else level
        payload = upstream_request(base, '/api/questions', {'level': canonical_level, 'status': 'published'})
        items = payload['items']
        if not isinstance(items, list) or len(items) > 10000:
            raise ValueError('invalid question page')
        snapshots, seen = [], set()
        for value in items:
            if not isinstance(value, dict):
                raise ValueError('invalid question')
            if value.get('status') != 'published' or value.get('deleted'):
                continue
            snapshot = snapshot_of(value)
            count = value.get('rec_count', 0)
            if type(count) is not int or count < 0:
                raise ValueError('invalid recording coverage')
            snapshot['_coverage_count'] = count
            if snapshot['level'] != canonical_level or snapshot['question_id'] in seen:
                raise ValueError('invalid level or duplicate identity')
            seen.add(snapshot['question_id'])
            snapshots.append(snapshot)
        return snapshots
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        raise HTTPException(502, '命题服务暂不可用或题目格式不符合约定') from None


def public_question(snapshot):
    """Student-facing allowlist: no review metadata, credentials or diagnosis."""
    return {'id': snapshot['question_id'], 'level': snapshot['level'],
            'text': snapshot['display_text'], 'tokens': snapshot['tokens'],
            'pinyin': ' '.join(t['py'] for t in snapshot['tokens']),
            'question_version': snapshot['question_version']}


def create_practice(db, snapshot, user):
    snapshot = {k:v for k,v in snapshot.items() if not k.startswith('_')}
    from ..services.account_control import require_active
    require_active(db, user.id)
    # Caller holds BEGIN IMMEDIATE, serialized with the successful upload commit.
    require_unread_question(db, user.id, snapshot['question_id'])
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
    return {**public_question(snapshot), 'practice_session_id': practice.id}


@router.get('/published')
def list_published_questions(level: int = Query(..., ge=1, le=9),
                             q: str = Query('', max_length=100),
                             limit: int = Query(20, ge=1, le=100),
                             offset: int = Query(0, ge=0, le=100000),
                             user: User = Depends(get_current_user)):
    canonical_level = 7 if level in (8, 9) else level
    snapshots = upstream_published_questions(level, required=True)
    with SessionLocal() as db:
        completed = completed_question_ids(db, user.id)
    selected, keyword = [], q.strip().casefold()
    for snapshot in sorted(snapshots, key=lambda item:(item.get('_coverage_count', 0), item['question_id'])):
        if snapshot['question_id'] in completed:
            continue
        item = public_question(snapshot)
        if keyword and keyword not in (item['id'] + ' ' + item['text'] + ' ' + item['pinyin']).casefold():
            continue
        selected.append(item)
    # Filter before counting/pagination so completed rows never leave empty gaps.
    # Browsing never creates sessions or emits integration events.
    total = len(selected)
    return {'items': selected[offset:offset + limit], 'total': total, 'limit': limit,
            'offset': offset, 'level': canonical_level, 'requested_level': level,
            'has_more': offset + limit < total, 'selection_policy':'low_coverage_unread_first'}


class SelectQuestion(BaseModel):
    question_id: str = Field(min_length=1, max_length=128)
    question_version: str | None = Field(default=None, min_length=1, max_length=256)

    @field_validator('question_id')
    @classmethod
    def safe_question_id(cls, value):
        if value in {'.', '..'} or any(ord(c) < 32 or c in '/\\?#' for c in value):
            raise ValueError('题号包含不支持的字符')
        return value


@router.post('/select')
def select_question(body: SelectQuestion, request: Request, user: User = Depends(get_current_user)):
    check_origin(request)
    base = upstream_configuration(required=True)
    # Read the current row, not /snapshot?version: the latter may return a
    # historic or soft-deleted published snapshot. Students cannot select those.
    value = upstream_request(base, '/api/questions/' + quote(body.question_id, safe=''), {})
    try:
        if not isinstance(value, dict):
            raise ValueError('invalid question')
        if value.get('status') != 'published' or value.get('deleted'):
            raise HTTPException(404, '该题目当前未发布或已下架，请刷新题库')
        snapshot = snapshot_of(value)
        if snapshot['question_id'] != body.question_id or not 1 <= snapshot['level'] <= 7:
            raise ValueError('incorrect identity')
        if body.question_version is not None and body.question_version != snapshot['question_version']:
            raise HTTPException(409, '题目版本已更新，请刷新题库后重新选择')
    except (ValueError, KeyError, TypeError):
        raise HTTPException(502, '命题服务暂不可用或题目格式不符合约定') from None
    with SessionLocal() as db:
        db.execute(sql_text('BEGIN IMMEDIATE'))
        return create_practice(db, snapshot, user)


@router.get('/next')
def get_next_question(level: int = Query(..., ge=1, le=9), user: User = Depends(get_current_user)):
    snapshots = upstream_published_questions(level)
    with SessionLocal() as db:
        db.execute(sql_text('BEGIN IMMEDIATE'))
        completed = completed_question_ids(db, user.id)
        if snapshots is None:
            question = db.scalars(select(Question).outerjoin(PracticeSession,
                PracticeSession.question_id == Question.id).outerjoin(Recording, and_(
                Recording.practice_session_id == PracticeSession.id, Recording.upload_status == 'uploaded'))
                .where(Question.level == (7 if level in (8, 9) else level),
                       Question.id.not_in(completed), func.json_array_length(Question.tokens) > 0)
                .group_by(Question.id).order_by(func.count(Recording.id), func.random()).limit(1)).first()
            if question is None:
                raise HTTPException(404, '当前等级暂无未读题目，已完成的题目不会重复出现')
            snapshot = snapshot_of({'id': question.id, 'level': question.level, 'text': question.text,
                         'tokens': question.tokens, 'grammar': question.grammar, 'source': 'student'})
        else:
            remaining = [item for item in snapshots if item['question_id'] not in completed]
            if not remaining:
                raise HTTPException(404, '当前等级暂无未读题目，已完成的题目不会重复出现')
            lowest = min(item.get('_coverage_count', 0) for item in remaining)
            snapshot = secrets.choice([item for item in remaining if item.get('_coverage_count', 0) == lowest])
        return create_practice(db, snapshot, user)
