"""Explicit service-token authorization for management's change feed and audio."""
import hmac
import os
import re
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, BackgroundTasks
from fastapi.responses import FileResponse
from sqlalchemy import select, text, func
from ..database import SessionLocal, DATA_DIR
from ..models import IntegrationEvent, IntegrationEntity, Recording, PracticeSnapshot, Diagnosis, User
from ..services.integration import digest
from ..services.question_snapshot import recorded_question


def authorized(authorization: str | None = Header(default=None)):
    token = os.getenv('STUDENT_SERVICE_TOKEN', '')
    if len(token) < 32:
        raise HTTPException(503, '管理同步身份尚未配置')
    if not authorization or not hmac.compare_digest(authorization, 'Bearer ' + token):
        raise HTTPException(401, '需要学生服务同步身份')


def authorized_statistics(authorization: str | None = Header(default=None)):
    token = os.getenv('STUDENT_STATS_TOKEN', '')
    if len(token) < 32:
        raise HTTPException(503, '学生汇总统计身份尚未配置')
    if not authorization or not hmac.compare_digest(authorization, 'Bearer ' + token):
        raise HTTPException(401, '需要独立的学生汇总统计身份')


statistics_router = APIRouter(prefix='/api/v1/integration', dependencies=[Depends(authorized_statistics)])


@statistics_router.get('/statistics')
def statistics():
    from ..services.integration import data_source
    with SessionLocal() as db:
        registered, verified = db.execute(select(func.count(User.id),
            func.count(User.id).filter(User.email_verified.is_(True)))).one()
    return {'registered_user_total':registered, 'verified_user_total':verified,
            'scope':'current_student_database', 'data_source':data_source()}


router = APIRouter(prefix='/api/v1/integration', dependencies=[Depends(authorized)])


@router.get('/changes')
def changes(cursor: str | None = None, limit: int = Query(100, ge=1, le=100)):
    source = os.getenv('STUDENT_SOURCE_ID', '')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,127}', source):
        raise HTTPException(503, '同步来源编号尚未配置')
    if cursor is not None and not re.fullmatch(r'[1-9][0-9]{0,17}', cursor):
        raise HTTPException(422, '无效同步游标')
    with SessionLocal() as db:
        db.execute(text('BEGIN IMMEDIATE'))
        binding = db.get(IntegrationEntity, '__source__')
        if binding and binding.fingerprint != digest(source):
            raise HTTPException(409, '当前事件日志已绑定其他来源编号')
        if binding is None:
            db.add(IntegrationEntity(key='__source__', version=1, fingerprint=digest(source)))
        db.commit()
        if cursor is not None and db.get(IntegrationEvent, int(cursor)) is None:
            raise HTTPException(409, '游标不属于当前事件日志，需核对来源或恢复状态')
        rows = db.scalars(select(IntegrationEvent).where(IntegrationEvent.sequence > int(cursor or 0))
                          .order_by(IntegrationEvent.sequence).limit(limit + 1)).all()
        if not rows:
            return {'source_id': source, 'batch': None, 'audio': [], 'has_more': False}
        selected = rows[:limit]
        audio = {(a['sha256'], a['variant']): a for row in selected for a in row.audio}
        end = str(selected[-1].sequence)
        return {'source_id': source, 'batch': {'schema_version': 1, 'source_id': source,
                'batch_id': f'events-{cursor or "start"}-{end}', 'cursor': cursor,
                'next_cursor': end, 'events': [r.payload for r in selected]},
                'audio': list(audio.values()), 'has_more': len(rows) > limit}


@router.get('/audio/{recording_id}/{variant}')
def audio(recording_id: str, variant: Literal['wav', 'original']):
    with SessionLocal() as db:
        recording = db.get(Recording, recording_id)
        if recording is None or recorded_question(db, recording) is None:
            raise HTTPException(404, '无可授权的录音快照')
        path = Path(getattr(recording, variant + '_path') or '').resolve()
        root = Path(os.getenv('STUDENT_AUDIO_DIR', str(DATA_DIR))).resolve() / variant
        if not path.is_file() or not path.is_relative_to(root.resolve()):
            raise HTTPException(404, '音频文件不存在或存储路径不匹配')
        return FileResponse(path, media_type='audio/wav' if variant == 'wav' else 'application/octet-stream')


@router.post('/recordings/{recording_id}/retry-diagnosis')
def retry_diagnosis(recording_id: str, background: BackgroundTasks):
    from .recordings import run_diagnosis, store_diagnosis
    with SessionLocal() as db:
        db.execute(text('BEGIN IMMEDIATE'))
        recording = db.get(Recording, recording_id)
        if recording is None or recorded_question(db, recording) is None:
            raise HTTPException(404, '录音或不可变快照不存在')
        diagnosis = db.scalar(select(Diagnosis).where(Diagnosis.recording_id == recording_id))
        if diagnosis and diagnosis.status in ('pending', 'processing'):
            raise HTTPException(409, '诊断任务正在执行')
        store_diagnosis(db, recording, {'status':'pending'})
        db.commit()
    background.add_task(run_diagnosis, recording_id)
    return {'recording_id': recording_id, 'status':'pending'}
