"""Transactional append-only changes. No email, session or password is exported."""
import hashlib
import json
import os
from datetime import timezone
from pathlib import Path

from sqlalchemy import select
from ..models import (IntegrationEntity, IntegrationEvent, PracticeSnapshot, PracticeSession,
                      Diagnosis, DiagnosisPayload, User)
from .question_snapshot import recorded_question


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def file_digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.sha256(stream.read()).hexdigest()


def emit(db, kind, entity_id, data, audio=None):
    key = kind + ':' + entity_id
    fingerprint = digest(data)
    old = db.get(IntegrationEntity, key)
    if old and old.fingerprint == fingerprint:
        return
    version = old.version + 1 if old else 1
    if old:
        old.version, old.fingerprint = version, fingerprint
    else:
        db.add(IntegrationEntity(key=key, version=version, fingerprint=fingerprint))
    event = {'event_id': f'{kind}-{entity_id}-v{version}', 'kind': kind,
             'entity_id': entity_id, 'source_version': version, 'operation': 'upsert', 'data': data}
    db.add(IntegrationEvent(payload=event, audio=audio or []))
    db.flush()


def data_source():
    source = os.getenv('STUDENT_DATA_SOURCE', 'authorized_collection')
    if source not in ('authorized_test', 'authorized_collection'):
        raise ValueError('STUDENT_DATA_SOURCE must be authorized_test or authorized_collection')
    return source


def recording_change(db, recording):
    practice = db.get(PracticeSession, recording.practice_session_id)
    snapshot = recorded_question(db, recording)
    if snapshot is None:
        # Historical rows cannot be assigned a newly invented question snapshot.
        return False
    user = db.get(User, practice.user_id)
    if not user.consent_at or not user.privacy_policy_version:
        return False
    speaker = {'speaker_id': user.anonymous_id, 'nationality': user.nationality,
               'language': user.native_language, 'level': user.chinese_level, 'source': 'student'}
    emit(db, 'speakers', user.anonymous_id, speaker)
    if db.get(IntegrationEntity, 'questions:' + snapshot['question_id']) is None:
        emit(db, 'questions', snapshot['question_id'], snapshot)
    stored = db.get(DiagnosisPayload, recording.id)
    diagnosis = db.scalar(select(Diagnosis).where(Diagnosis.recording_id == recording.id))
    result = dict(stored.result) if stored else ({'status':diagnosis.status,
        'recognized_text':diagnosis.recognized_text, 'tokens':diagnosis.tokens,
        'gap_errors':diagnosis.gap_errors, 'model_version':diagnosis.model_version,
        'error_message':diagnosis.error_message} if diagnosis else {'status':'pending'})
    result['recording_id'] = recording.id
    hashes = {variant: file_digest(getattr(recording, variant + '_path')) for variant in ('wav', 'original')}
    stamp = recording.recorded_at
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    data = {'recording_id': recording.id, 'speaker_id': user.anonymous_id,
            'question_id': practice.question_id, 'practice_session_id': practice.id,
            'take_no': recording.take_no, 'recorded_at': stamp.isoformat(),
            'device': recording.device_info or {}, 'question_snapshot': snapshot,
            'wav_sha256': hashes['wav'], 'original_sha256': hashes['original'],
            'data_source': data_source(),
            'consent_reference': 'student-consent:' + user.anonymous_id + ':' + user.privacy_policy_version,
            'diagnosis': result}
    audio = [{'sha256': hashes[variant], 'variant': variant,
              'path': f'/api/v1/integration/audio/{recording.id}/{variant}'} for variant in ('wav', 'original')]
    emit(db, 'recordings', recording.id, data, audio)
    return True
