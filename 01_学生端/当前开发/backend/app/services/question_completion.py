"""Account completion is a durable successful upload, independent of diagnosis."""
from fastapi import HTTPException
from sqlalchemy import select

from ..models import PracticeSession, Recording


def completed_question_ids(db, user_id):
    # Join by practice identity, not by current text/version or snapshot presence:
    # this also recognizes older uploaded recordings without practice snapshots.
    return set(db.scalars(select(PracticeSession.question_id).join(
        Recording, Recording.practice_session_id == PracticeSession.id).where(
        PracticeSession.user_id == user_id, Recording.upload_status == 'uploaded').distinct()))


def require_unread_question(db, user_id, question_id):
    completed = db.scalar(select(Recording.id).join(
        PracticeSession, PracticeSession.id == Recording.practice_session_id).where(
        PracticeSession.user_id == user_id, PracticeSession.question_id == question_id,
        Recording.upload_status == 'uploaded').limit(1))
    if completed is not None:
        raise HTTPException(409, '这道题已成功上传录音，请刷新题库选择其他未读题目')
