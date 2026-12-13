"""Student account authority; passwords and consent never enter anonymous sync."""
import hashlib
import hmac
import os
from datetime import datetime, timezone
from fastapi import HTTPException
from sqlalchemy import select
from ..models import AccountControl, AccountInvitation, User


def token_secret():
    value = os.getenv('STUDENT_ACCOUNT_TOKEN', '')
    if len(value) < 32:
        raise HTTPException(503, '学生账号管理身份尚未配置')
    return value


def require_active(db, user_id):
    control = db.get(AccountControl, user_id)
    if control and control.status != 'active':
        raise HTTPException(403, '账号已停用或删除，请联系管理员')


def invitation_token(invitation):
    claim = invitation.anonymous_id + ':' + str(invitation.version)
    signature = hmac.new(token_secret().encode(), claim.encode(), hashlib.sha256).hexdigest()
    return claim + ':' + signature


def invitation_for_token(db, raw):
    if not isinstance(raw, str) or len(raw) > 256 or not raw.isascii():
        raise HTTPException(400, '邀请链接无效')
    parts = raw.split(':')
    invitation = db.get(AccountInvitation, parts[0]) if len(parts) == 3 else None
    if (invitation is None or invitation.status != 'invited'
            or invitation.expires_at.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)
            or not hmac.compare_digest(raw, invitation_token(invitation))):
        raise HTTPException(400, '邀请已失效、过期或已使用，请联系管理员')
    if db.scalar(select(User.id).where(User.email == invitation.email)) is not None:
        raise HTTPException(409, '此邮箱已注册，请直接登录')
    return invitation
