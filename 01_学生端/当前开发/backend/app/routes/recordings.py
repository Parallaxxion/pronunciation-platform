"""Authorized recording upload/history and immutable-snapshot diagnosis."""
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import (APIRouter, BackgroundTasks, Depends, File, Form, HTTPException,
                     UploadFile, Request, Query)
from fastapi.responses import FileResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from ..database import SessionLocal, DATA_DIR
from ..models import (Diagnosis, DiagnosisPayload, PracticeSession, PracticeSnapshot,
                      Recording, User)
from ..services.audio import to_wav, wav_duration_ms
from ..services.diagnosis import diagnose
from ..services.integration import recording_change, file_digest
from ..services.question_snapshot import recorded_question
from ..services.question_completion import require_unread_question
from .auth import get_current_user, check_origin

router = APIRouter(prefix='/api/recordings', tags=['录音'])
AUDIO_DIR = Path(os.getenv('STUDENT_AUDIO_DIR', str(DATA_DIR))).resolve()
ORIGINAL_DIR, WAV_DIR = AUDIO_DIR/'original', AUDIO_DIR/'wav'
for path in (ORIGINAL_DIR, WAV_DIR):
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
MAX_AUDIO = 20 * 1024 * 1024


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)
    except ValueError:
        raise HTTPException(422, '录音时间必须包含时区') from None


def parse_device(value):
    try:
        data = json.loads(value)
        if not isinstance(data, dict) or len(value) > 8192:
            raise ValueError()
        return data
    except ValueError:
        raise HTTPException(422, '设备信息必须是有效 JSON 对象') from None


def receipt(recording, duplicate=False):
    return {'recording_id': recording.id, 'take_no': recording.take_no,
            'duration_ms': recording.duration_ms, 'status': recording.upload_status, 'duplicate': duplicate}


def check_practice(db, practice_id, client_id, user_id):
    from ..services.account_control import require_active
    require_active(db, user_id)
    practice = db.get(PracticeSession, practice_id)
    if practice is None or practice.user_id != user_id:
        raise HTTPException(404, '练习记录不存在')
    existing = db.scalar(select(Recording).where(Recording.client_recording_id == client_id))
    if existing is not None and existing.practice_session_id != practice_id:
        raise HTTPException(409, '客户端录音编号已使用，请为新录音生成新编号')
    # A retry of an accepted upload returns its original receipt, including old
    # recordings whose per-practice snapshot was never stored. No new audio is made.
    if existing is not None and existing.upload_status == 'uploaded':
        return existing
    if db.get(PracticeSnapshot, practice_id) is None:
        raise HTTPException(409, '旧练习缺少不可变题目快照，请重新获取题目后录音')
    require_unread_question(db, user_id, practice.question_id)
    return existing


@router.post('', status_code=201)
async def upload_recording(request: Request, background: BackgroundTasks, audio: UploadFile = File(...),
    practice_session_id: str = Form(..., min_length=1, max_length=36),
    client_recording_id: str = Form(..., min_length=1, max_length=36),
    recorded_at: str = Form(...), duration_ms: int = Form(0), device_info: str = Form('{}'),
    user: User = Depends(get_current_user)):
    check_origin(request)
    stamp, device = parse_time(recorded_at), parse_device(device_info)
    with SessionLocal() as db:
        existing = check_practice(db, practice_session_id, client_recording_id, user.id)
        if existing is not None and existing.upload_status == 'uploaded':
            return receipt(existing, True)
    rid = str(uuid.uuid4())
    mime = audio.content_type or ''
    suffix = '.webm' if 'webm' in mime else '.mp4' if 'mp4' in mime else '.wav' if 'wav' in mime else '.bin'
    original, wav = ORIGINAL_DIR/(rid+suffix), WAV_DIR/(rid+'.wav')
    committed = False
    try:
        size = 0
        with original.open('xb') as stream:
            os.chmod(original, 0o600)
            while chunk := await audio.read(1024*1024):
                size += len(chunk)
                if size > MAX_AUDIO:
                    raise HTTPException(413, '录音文件不能超过 20 MiB')
                stream.write(chunk)
        if size == 0:
            raise HTTPException(422, '录音不能为空')
        try:
            to_wav(original, wav)
            os.chmod(wav, 0o600)
            duration = wav_duration_ms(wav)
            if duration <= 0 or wav.stat().st_size > MAX_AUDIO:
                raise ValueError()
        except (OSError, ValueError, RuntimeError):
            raise HTTPException(422, '音频无法转换为有效的标准 WAV，请重新录音') from None
        with SessionLocal() as db:
            db.execute(text('BEGIN IMMEDIATE'))
            existing = check_practice(db, practice_session_id, client_recording_id, user.id)
            if existing is not None and existing.upload_status == 'uploaded':
                return receipt(existing, True)
            last = db.scalar(select(func.max(Recording.take_no)).where(
                Recording.practice_session_id == practice_session_id)) or 0
            recording = existing
            if recording is None:
                recording = Recording(id=rid, client_recording_id=client_recording_id,
                    practice_session_id=practice_session_id, take_no=last+1)
                db.add(recording)
            # Legacy pending/failed uploads can retry the same client identifier.
            # Only a successful transaction replaces their incomplete metadata;
            # any prior files remain intact. Accepted uploads never reach here.
            for key, value in dict(recorded_at=stamp, duration_ms=duration, mime_type=mime,
                device_info=device, original_path=str(original), wav_path=str(wav),
                file_sha256=file_digest(original), upload_status='uploaded').items():
                setattr(recording, key, value)
            db.flush()
            store_diagnosis(db, recording, {'status':'pending'})
            db.commit()
            committed = True
            answer = receipt(recording)
        background.add_task(run_diagnosis, answer['recording_id'])
        return answer
    except IntegrityError:
        raise HTTPException(409, '录音提交冲突，请保持原录音编号重试') from None
    finally:
        if not committed:
            original.unlink(missing_ok=True)
            wav.unlink(missing_ok=True)


def store_diagnosis(db, recording, result):
    """Persist result and its event in the caller's transaction."""
    diagnosis = db.scalar(select(Diagnosis).where(Diagnosis.recording_id == recording.id))
    if diagnosis is None:
        diagnosis = Diagnosis(recording_id=recording.id)
        db.add(diagnosis)
    diagnosis.status = result['status']
    diagnosis.recognized_text = result.get('recognized_text')
    diagnosis.tokens = result.get('tokens', [])
    diagnosis.gap_errors = result.get('gap_errors', {})
    diagnosis.model_version = result.get('model_version')
    diagnosis.error_message = result.get('error_message')
    stored = db.get(DiagnosisPayload, recording.id)
    if stored:
        stored.result = result
    else:
        db.add(DiagnosisPayload(recording_id=recording.id, result=result))
    db.flush()
    recording_change(db, recording)


def update_diagnosis(recording_id, result):
    with SessionLocal() as db:
        db.execute(text('BEGIN IMMEDIATE'))
        recording = db.get(Recording, recording_id)
        if recording is not None:
            store_diagnosis(db, recording, result)
            db.commit()


def recover_interrupted_diagnoses():
    """Single-worker startup: interrupted tasks need an explicit service retry."""
    with SessionLocal() as db:
        db.execute(text('BEGIN IMMEDIATE'))
        interrupted = db.scalars(select(Recording).join(Diagnosis,
            Diagnosis.recording_id == Recording.id).join(PracticeSnapshot,
            PracticeSnapshot.practice_id == Recording.practice_session_id)
            .where(Diagnosis.status.in_(['pending', 'processing']))).all()
        for recording in interrupted:
            store_diagnosis(db, recording, {'status':'failed',
                'error_message':'服务重启中断了诊断；录音已保留，请重新发起诊断'})
        db.commit()


def run_diagnosis(recording_id):
    with SessionLocal() as db:
        recording = db.get(Recording, recording_id)
        if recording is None:
            return
        question = recorded_question(db, recording)
        if question is None:
            return
        wav = recording.wav_path
    if os.getenv('STUDENT_DIAGNOSIS_ENABLED', '0') != '1':
        update_diagnosis(recording_id, {'status':'failed', 'error_message':'算法尚未启用；录音已保存，可在模型配置完成后重试'})
        return
    update_diagnosis(recording_id, {'status':'processing'})
    try:
        result = diagnose(wav, question['display_text'], question['tokens'])
        if result.get('status') not in ('done', 'completed'):
            raise ValueError('incomplete result')
    except Exception:
        result = {'status':'failed', 'error_message':'诊断未完成，请检查模型依赖或资源后重试'}
    update_diagnosis(recording_id, result)


@router.get('')
def my_recordings(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                  user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        query = select(Recording, PracticeSession, PracticeSnapshot).join(PracticeSession,
            PracticeSession.id == Recording.practice_session_id).outerjoin(PracticeSnapshot,
            PracticeSnapshot.practice_id == PracticeSession.id).where(PracticeSession.user_id == user.id)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(Recording.created_at.desc(), Recording.id).limit(limit).offset(offset)).all()
        items = []
        for recording, practice, frozen in rows:
            snapshot = recorded_question(db, recording)
            items.append(dict(receipt(recording), question_id=practice.question_id,
                question_text=snapshot['display_text'] if snapshot else '历史题目快照未留存',
                question_version=snapshot['question_version'] if snapshot else None,
                recorded_at=recording.recorded_at.replace(tzinfo=timezone.utc).isoformat(),
                practice_session_id=practice.id))
        return {'total':total, 'items':items}


@router.get('/{recording_id}/audio')
def my_audio(recording_id: str, variant: Literal['wav','original']='wav', user: User=Depends(get_current_user)):
    with SessionLocal() as db:
        row = db.execute(select(Recording).join(PracticeSession,
            PracticeSession.id == Recording.practice_session_id).where(Recording.id == recording_id,
            PracticeSession.user_id == user.id)).scalar_one_or_none()
        if row is None:
            raise HTTPException(404, '录音不存在')
        path = Path(getattr(row, variant+'_path') or '').resolve()
        if not path.is_file() or not path.is_relative_to((AUDIO_DIR/variant).resolve()):
            raise HTTPException(404, '录音文件不存在')
        return FileResponse(path, media_type='audio/wav' if variant=='wav' else 'application/octet-stream')


@router.get('/{recording_id}/diagnosis')
def student_diagnosis(recording_id: str, user: User=Depends(get_current_user)):
    # Dec 7 requirement: students may read their own result, never another user's.
    from ..services.public_result import public_result
    with SessionLocal() as db:
        row = db.execute(select(Recording).join(PracticeSession,
            PracticeSession.id == Recording.practice_session_id).where(Recording.id == recording_id,
            PracticeSession.user_id == user.id)).scalar_one_or_none()
        if row is None:
            raise HTTPException(404, '录音不存在')
        snapshot = recorded_question(db, row)
        if snapshot is None:
            raise HTTPException(409, '历史录音缺少题面快照，暂不能展示逐字结果')
        payload = db.get(DiagnosisPayload, recording_id)
        diagnosis = public_result(payload.result if payload else {'status':'pending'}, recording_id, snapshot)
        return {'recording_id':recording_id, 'question_id':snapshot['question_id'],
                'question_snapshot':snapshot, 'diagnosis':diagnosis,
                'diagnosis_available':True, 'data_source':'own_recording'}
