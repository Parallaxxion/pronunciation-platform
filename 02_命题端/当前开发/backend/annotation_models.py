"""人工金标契约。位置使用去标点汉字序列，边界 0..N。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Kind = Literal['substitution', 'tone', 'intonation', 'omission', 'repetition',
               'insertion', 'filler', 'pause']
CHAR_TYPES = {'substitution', 'tone', 'intonation', 'omission', 'repetition'}


class Annotation(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    id: str = Field(min_length=1, max_length=100)
    type: Kind
    char_index: int | None = Field(default=None, ge=0, strict=True)
    boundary_index: int | None = Field(default=None, ge=0, strict=True)
    actual: str | None = Field(default=None, max_length=500)
    note: str = Field(default='', max_length=2000)
    count: int | None = Field(default=None, ge=2, le=1000, strict=True)
    duration_ms: int | None = Field(default=None, gt=0, le=3600000, strict=True)
    source_prelabel_id: str | None = Field(default=None, max_length=100)

    @model_validator(mode='after')
    def fields_for_type(self):
        if self.type in CHAR_TYPES:
            if self.char_index is None or self.boundary_index is not None:
                raise ValueError('字符级标注必须且只能设置 char_index')
        elif self.boundary_index is None or self.char_index is not None:
            raise ValueError('字间标注必须且只能设置 boundary_index')
        if self.type in {'substitution', 'tone', 'insertion', 'filler'} and not self.actual:
            raise ValueError('该类型必须填写实际读音或填充音')
        if self.type == 'intonation' and not self.note:
            raise ValueError('语调偏误必须说明问题')
        if self.type == 'repetition' and self.count is None:
            raise ValueError('重复必须填写总出现次数（至少两次）')
        if self.type == 'pause' and self.duration_ms is None:
            raise ValueError('停顿必须填写毫秒时长')
        if self.type != 'repetition' and self.count is not None:
            raise ValueError('只有重复标注可以设置 count')
        if self.type != 'pause' and self.duration_ms is not None:
            raise ValueError('只有停顿标注可以设置 duration_ms')
        return self


class Snapshot(BaseModel):
    model_config = ConfigDict(extra='ignore', str_strip_whitespace=True)
    question_id: str = Field(min_length=1, max_length=200)
    question_version: str = Field(min_length=1, max_length=100)
    content_revision: str = Field(min_length=1, max_length=200)
    display_text: str = Field(min_length=1, max_length=10000)
    level: int | None = Field(default=None, ge=1, le=9)
    tokens: list[dict] = Field(default_factory=list, max_length=10000)


class Machine(BaseModel):
    model_config = ConfigDict(extra='ignore')
    status: Literal['pending', 'processing', 'completed', 'failed']
    model_version: str | None = Field(default=None, max_length=300)
    errors: list[dict] = Field(default_factory=list, max_length=1000)
    error_message: str | None = Field(default=None, max_length=2000)


class RecordingTask(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    source_id: str = Field(min_length=1, max_length=200)
    recording_id: str = Field(min_length=1, max_length=200)
    source_version: int = Field(ge=1, strict=True)
    speaker_id: str = Field(min_length=1, max_length=200)
    question_snapshot: Snapshot
    machine: Machine
    audio_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    data_source: Literal['synthetic_fixture', 'authorized_test', 'authorized_collection']
    consent_reference: str | None = Field(default=None, max_length=500)
    recorded_at: str | None = Field(default=None, max_length=100)
    device: str | None = Field(default=None, max_length=500)
    deleted: bool = False

    @model_validator(mode='after')
    def authorized_audio(self):
        if self.data_source != 'synthetic_fixture' and not (self.consent_reference or '').strip():
            raise ValueError('真实录音必须附来源授权依据编号')
        return self


class ImportTasks(BaseModel):
    model_config = ConfigDict(extra='forbid')
    items: list[RecordingTask] = Field(min_length=1, max_length=500)


class SaveGold(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    expected_version: int = Field(ge=1, strict=True)
    status: Literal['draft', 'confirmed']
    annotator: str = Field(min_length=1, max_length=100)
    annotations: list[Annotation] = Field(default_factory=list, max_length=1000)
    machine_decisions: dict[str, Literal['accepted', 'corrected', 'rejected']] = Field(default_factory=dict)
    confirmed_no_errors: bool = False
    note: str = Field(default='', max_length=4000)
