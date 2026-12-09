"""Private account authority. Mutations are atomic, versioned and idempotent."""
import hashlib
import hmac
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote
from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from sqlalchemy import select, text, delete, func
from ..database import SessionLocal
from ..models import (User, LoginSession, AccountControl, AccountInvitation, AccountAction,
                      AccountMutation, PracticeSession, Recording)
from ..services.account_control import token_secret, invitation_token
from ..services.integration import emit


def authorized(authorization: str | None = Header(None), x_account_actor: str = Header('')):
    if not authorization or not hmac.compare_digest(authorization, 'Bearer ' + token_secret()):
        raise HTTPException(401, '需要独立的学生账号管理身份')
    actor = unquote(x_account_actor)
    if not actor.strip() or len(actor) > 100 or any(ord(c) < 32 for c in actor):
        raise HTTPException(400, '缺少有效操作人')
    return actor


router = APIRouter(prefix='/api/v1/accounts', dependencies=[Depends(authorized)])


class Profile(BaseModel):
    model_config = ConfigDict(extra='forbid')
    nationality: str = Field(min_length=1, max_length=100)
    native_language: str = Field(min_length=1, max_length=100)
    chinese_level: int = Field(ge=1, le=9)
    reason: str = Field(min_length=1, max_length=500)

    @field_validator('nationality', 'native_language', 'reason')
    @classmethod
    def nonblank(cls, value):
        if not value.strip() or any(ord(c) < 32 and c not in '\n\t' for c in value):
            raise ValueError('字段不得为空或包含控制字符')
        return value.strip()


class Invite(Profile):
    email: EmailStr


class Edit(Profile):
    expected_version: int = Field(ge=1)


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=500)

    @field_validator('reason')
    @classmethod
    def nonblank(cls, v):
        if not v.strip(): raise ValueError('填写原因')
        return v.strip()


class Status(Change):
    status: Literal['active', 'disabled', 'deleted']


def current(db, identity):
    user = db.scalar(select(User).where(User.anonymous_id == identity))
    if user:
        control = db.get(AccountControl, user.id)
        return user, {'anonymous_id': user.anonymous_id, 'email': user.email,
            'nationality': user.nationality, 'native_language': user.native_language,
            'chinese_level': user.chinese_level, 'status': control.status if control else 'active',
            'version': control.version if control else 1, 'kind': 'account',
            'email_verified': user.email_verified, 'created_at': user.created_at.isoformat()}
    invitation = db.get(AccountInvitation, identity)
    if invitation and invitation.status != 'consumed':
        return invitation, {'anonymous_id': invitation.anonymous_id, 'email': invitation.email,
            **invitation.profile, 'status': invitation.status, 'version': invitation.version,
            'kind': 'invitation', 'email_verified': False, 'expires_at': invitation.expires_at.isoformat(),
            'created_at': invitation.created_at.isoformat()}
    raise HTTPException(404, '学生账号不存在')


def public(db, item):
    result = dict(item)
    if item['kind'] == 'invitation' and item['status'] == 'invited':
        from .auth import PUBLIC_BASE_URL
        invitation = db.get(AccountInvitation, item['anonymous_id'])
        result['invitation_url'] = PUBLIC_BASE_URL + '/#invite=' + quote(invitation_token(invitation), safe='')
    return result


def audit(db, identity, actor, operation, reason, before, after, undo_of=None):
    entry = AccountAction(anonymous_id=identity, actor=actor, operation=operation, reason=reason,
                          before=before, after=after, undo_of=undo_of)
    db.add(entry); db.flush()
    return entry.id


def mutation(request, actor, body, operation):
    key = request.headers.get('Idempotency-Key', '')
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{8,128}', key):
        raise HTTPException(400, '写操作必须提供有效Idempotency-Key')
    identity = hashlib.sha256((actor+'\0'+key).encode()).hexdigest()
    fingerprint = hashlib.sha256((request.method+' '+request.url.path+'\n'+
        json.dumps(body.model_dump(), sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
    with SessionLocal() as db:
        db.execute(text('BEGIN IMMEDIATE'))
        old = db.get(AccountMutation, identity)
        if old:
            if old.fingerprint != fingerprint: raise HTTPException(409, '幂等键已用于其他请求')
            return old.response
        result = operation(db)
        db.add(AccountMutation(key=identity, fingerprint=fingerprint, response=result))
        db.commit()
        return result


def ensure_version(item, expected):
    if item['version'] != expected:
        raise HTTPException(409, '账号已被修改，请刷新后再操作')


def set_values(db, obj, previous, desired):
    if isinstance(obj, User):
        control = db.get(AccountControl, obj.id)
        if not control:
            control = AccountControl(user_id=obj.id, status='active', version=1); db.add(control)
        control.status = desired['status']; control.version = previous['version']+1
        for k in ('nationality', 'native_language', 'chinese_level'): setattr(obj, k, desired[k])
        # Restoring an account must not resurrect revoked sessions.
        if control.status != 'active' or previous['status'] != 'active':
            db.execute(delete(LoginSession).where(LoginSession.user_id == obj.id))
        emit(db, 'speakers', obj.anonymous_id, {'speaker_id': obj.anonymous_id,
            'nationality': obj.nationality, 'language': obj.native_language,
            'level': obj.chinese_level, 'source': 'student'})
    else:
        if desired.get('expires_at'): obj.expires_at=datetime.fromisoformat(desired['expires_at'])
        obj.status = desired['status']; obj.version = previous['version']+1
        obj.profile = {k:desired[k] for k in ('nationality', 'native_language', 'chinese_level')}
    db.flush()
    return current(db, previous['anonymous_id'])[1]


@router.get('')
def list_accounts(q: str = Query('', max_length=100), status: str = Query('', pattern='^(|active|disabled|deleted|invited)$'),
                  offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)):
    source = '''SELECT u.anonymous_id AS identity,u.email,COALESCE(c.status,'active') AS status,u.created_at
      FROM users u LEFT JOIN account_controls c ON c.user_id=u.id
      UNION ALL SELECT i.anonymous_id,i.email,i.status,i.created_at FROM account_invitations i
      WHERE i.status!='consumed' AND NOT EXISTS(SELECT 1 FROM users u WHERE u.anonymous_id=i.anonymous_id)'''
    query = ' FROM ('+source+") WHERE (:status='' OR status=:status) AND instr(lower(identity||' '||email),:q)>0"
    params={'status':status,'q':q.strip().lower(),'offset':offset,'limit':limit}
    with SessionLocal() as db:
        total=db.execute(text('SELECT count(*)'+query),params).scalar_one()
        ids=db.execute(text('SELECT identity'+query+' ORDER BY created_at DESC,identity LIMIT :limit OFFSET :offset'),params).scalars().all()
        return {'items':[current(db,x)[1] for x in ids], 'total':total,'offset':offset,'limit':limit}


@router.post('/invitations', status_code=201)
def invite(body: Invite, request: Request, actor=Depends(authorized)):
    def apply(db):
        email = str(body.email).lower().strip()
        if db.scalar(select(User.id).where(User.email == email)) or db.scalar(select(AccountInvitation).where(AccountInvitation.email == email)):
            raise HTTPException(409, '邮箱已存在，请搜索账号；已撤销的邀请可恢复')
        obj = AccountInvitation(anonymous_id='S-'+uuid.uuid4().hex.upper(), email=email,
            profile=body.model_dump(include={'nationality','native_language','chinese_level'}),
            status='invited', version=1, expires_at=datetime.now(timezone.utc)+timedelta(days=7))
        db.add(obj); db.flush(); item=current(db,obj.anonymous_id)[1]
        action=audit(db,obj.anonymous_id,actor,'invite',body.reason,None,item)
        return {'item':public(db,item),'action_id':action,'message':'邀请已创建；请将链接交给本人注册，不会自动发送邮件'}
    return mutation(request,actor,body,apply)


@router.post('/actions/{action_id}/undo')
def undo(action_id: int, body: Change, request: Request, actor=Depends(authorized)):
    def apply(db):
        action = db.get(AccountAction, action_id)
        if not action or action.undone or action.operation in ('undo','activate'):
            raise HTTPException(409, '该操作不能撤销')
        obj, before = current(db, action.anonymous_id)
        ensure_version(before, body.expected_version)
        if before['version'] != action.after['version'] or before['kind'] != action.after['kind']:
            raise HTTPException(409, '已有后续修改或本人注册，不能覆盖撤销')
        desired = action.before or {**before,'status':'deleted'}
        after = set_values(db,obj,before,desired); action.undone=True
        aid=audit(db,action.anonymous_id,actor,'undo',body.reason,before,after,action.id)
        return {'item':public(db,after),'action_id':aid}
    return mutation(request,actor,body,apply)


@router.get('/{identity}/history')
def history(identity: str, offset: int = Query(0,ge=0), limit: int = Query(20,ge=1,le=100)):
    with SessionLocal() as db:
        _, item = current(db,identity)
        rows=db.scalars(select(AccountAction).where(AccountAction.anonymous_id == identity).order_by(AccountAction.id.desc()).offset(offset).limit(limit)).all()
        total=db.scalar(select(func.count()).select_from(AccountAction).where(AccountAction.anonymous_id == identity))
        return {'items':[{'id':x.id,'operation':x.operation,'actor':x.actor,'reason':x.reason,
            'before':x.before,'after':x.after,'undone':x.undone,'undo_of':x.undo_of,'created_at':x.created_at.isoformat(),
            'can_undo':not x.undone and x.operation not in ('undo','activate') and x.after['version']==item['version'] and x.after['kind']==item['kind']} for x in rows], 'total':total}


@router.get('/{identity}')
def detail(identity: str):
    with SessionLocal() as db:
        obj,item=current(db,identity)
        count=db.scalar(select(func.count(Recording.id)).join(PracticeSession,PracticeSession.id==Recording.practice_session_id).where(PracticeSession.user_id==obj.id)) if isinstance(obj,User) else 0
        return {**public(db,item),'recording_count':count}


@router.put('/{identity}')
def edit(identity: str, body: Edit, request: Request, actor=Depends(authorized)):
    def apply(db):
        obj,before=current(db,identity);ensure_version(before,body.expected_version)
        after=set_values(db,obj,before,{**before,**body.model_dump(include={'nationality','native_language','chinese_level'})})
        return {'item':public(db,after),'action_id':audit(db,identity,actor,'update',body.reason,before,after)}
    return mutation(request,actor,body,apply)


@router.post('/{identity}/status')
def status(identity: str, body: Status, request: Request, actor=Depends(authorized)):
    def apply(db):
        obj,before=current(db,identity);ensure_version(before,body.expected_version)
        value=body.status
        if isinstance(obj,AccountInvitation):
            if value=='disabled': raise HTTPException(422,'邀请只能撤销或恢复')
            value='invited' if value=='active' else value
            if value=='invited' and obj.expires_at.replace(tzinfo=timezone.utc)<=datetime.now(timezone.utc):
                raise HTTPException(409,'邀请已过期，请联系维护者重新安排注册')
        if value==before['status']:raise HTTPException(409,'账号已处于此状态')
        after=set_values(db,obj,before,{**before,'status':value})
        return {'item':public(db,after),'action_id':audit(db,identity,actor,'status',body.reason,before,after)}
    return mutation(request,actor,body,apply)


@router.post('/{identity}/renew')
def renew(identity: str, body: Change, request: Request, actor=Depends(authorized)):
    def apply(db):
        obj,before=current(db,identity);ensure_version(before,body.expected_version)
        if not isinstance(obj,AccountInvitation):raise HTTPException(409,'已注册账号不再使用邀请')
        desired={**before,'status':'invited','expires_at':(datetime.now(timezone.utc)+timedelta(days=7)).isoformat()}
        after=set_values(db,obj,before,desired)
        return {'item':public(db,after),'action_id':audit(db,identity,actor,'renew',body.reason,before,after)}
    return mutation(request,actor,body,apply)
