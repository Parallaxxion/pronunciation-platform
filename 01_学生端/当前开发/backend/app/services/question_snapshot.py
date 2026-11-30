"""Read new practice snapshots and existing server recording snapshots without guessing text."""
from ..models import PracticeSession, PracticeSnapshot, RecordingSnapshot, Question


def recorded_question(db, recording):
    practice = db.get(PracticeSession, recording.practice_session_id)
    if practice is None:
        return None
    current = db.get(PracticeSnapshot, practice.id)
    if current is not None:
        return dict(current.question)
    legacy = db.get(RecordingSnapshot, recording.id)
    if legacy is None or legacy.question_id != practice.question_id:
        return None
    # The old schema did not freeze a level; retain the bank's level metadata,
    # while all diagnostic text/pinyin/version comes exclusively from the stored row.
    question = db.get(Question, legacy.question_id)
    if question is None or not legacy.tokens:
        return None
    return {'question_id':legacy.question_id, 'level':question.level,
            'display_text':legacy.text, 'tokens':legacy.tokens, 'grammar':legacy.grammar,
            'question_version':legacy.question_version, 'status':'unknown', 'source':'student'}
