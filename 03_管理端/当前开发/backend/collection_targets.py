"""Explicit collection goals. Unspecified targets remain unknown, never invented."""
import json
from typing import Annotated

from fastapi import Depends, Request
from pydantic import Field, field_validator

from contracts import Input
from store import Conflict, encoded, now

Target = Annotated[int, Field(strict=True, ge=0, le=1000000)]


class TargetConfig(Input):
    expected_version: int = Field(strict=True, ge=0)
    default_target: Target | None = None
    levels: dict[str, Target] = Field(default_factory=dict)
    rationale: str = Field(min_length=1, max_length=500)

    @field_validator('levels')
    @classmethod
    def levels_valid(cls, value):
        if any(k not in [str(i) for i in range(1, 10)] for k in value):
            raise ValueError('等级只能为 1 至 9')
        return value

    @field_validator('rationale')
    @classmethod
    def rationale_required(cls, value):
        if not value.strip():
            raise ValueError('请填写目标依据或明确说明为测试目标')
        return value.strip()


def read_config(db):
    row = db.execute("SELECT value FROM settings WHERE key='collection_targets'").fetchone()
    return json.loads(row['value']) if row else {'version':0, 'default_target':None, 'levels':{},
                                                'rationale':'尚未配置', 'updated_at':None, 'updated_by':None}


def effective_target(question, config):
    if question.get('target_recordings') is not None:
        return question['target_recordings']
    return config['levels'].get(str(question['level']), config['default_target'])


def install(app, store, current, writer, mutate):
    @app.get('/api/v1/admin/collection-targets')
    def get_config(account=Depends(current)):
        with store.db() as db:
            return read_config(db)

    @app.put('/api/v1/admin/collection-targets')
    async def update_config(body: TargetConfig, request: Request, account=Depends(writer)):
        def change(db):
            old = read_config(db)
            if old['version'] != body.expected_version:
                raise Conflict('采集目标已被修改，请刷新配置后重试')
            value = {**body.model_dump(exclude={'expected_version'}), 'version':old['version']+1,
                     'updated_at':now(), 'updated_by':account['actor']}
            for key in ('collection_targets', 'collection_targets_history:'+str(value['version'])):
                db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           (key, encoded(value)))
            return {'item':value}
        return await mutate(request, account, change)

    @app.get('/api/v1/admin/collection-target-history')
    def history(account=Depends(current)):
        with store.db() as db:
            items = [json.loads(r['value']) for r in db.execute(
                "SELECT value FROM settings WHERE key LIKE 'collection_targets_history:%'")]
        return {'items':sorted(items, key=lambda item:item['version'], reverse=True)}
