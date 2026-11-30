# -*- coding: utf-8 -*-
"""命题服务的最小安全层：服务令牌、只读令牌、幂等键。

设计目标：
- 未配置令牌时保持本机联调模式（写接口可用，等同 local-dev），兼容原有测试。
- 配置 PROPOSITION_SERVICE_TOKEN 后，所有写接口必须带 Bearer 服务令牌；
  只读令牌 PROPOSITION_READER_TOKEN 只能读，写操作返回 403。
- 新写接口统一要求 Idempotency-Key：同键同请求重放，同键不同请求 409，
  处理中重复请求 409，避免网络重试造成重复写入。
"""
import hashlib
import hmac
import json
import os
import sqlite3

from fastapi import HTTPException

SERVICE_TOKEN = os.environ.get("PROPOSITION_SERVICE_TOKEN", "").strip()
READER_TOKEN = os.environ.get("PROPOSITION_READER_TOKEN", "").strip()
AUTH_ENABLED = bool(SERVICE_TOKEN or READER_TOKEN)


def _bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    parts = authorization.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip()


def _role_of(token: str | None) -> str | None:
    if not token:
        return None
    if SERVICE_TOKEN and hmac.compare_digest(token, SERVICE_TOKEN):
        return "service"
    if READER_TOKEN and hmac.compare_digest(token, READER_TOKEN):
        return "reader"
    return None


def require_write(authorization: str | None) -> dict:
    """写接口依赖：返回 {actor, role}；未配置令牌时为 local-dev。"""
    if not AUTH_ENABLED:
        return {"actor": "local-dev", "role": "service"}
    if not authorization:
        raise HTTPException(401, "缺少服务令牌；请使用 Authorization: Bearer <PROPOSITION_SERVICE_TOKEN>")
    token = _bearer_token(authorization)
    role = _role_of(token)
    if role is None:
        raise HTTPException(403, "服务令牌无效")
    if role != "service":
        raise HTTPException(403, "只读令牌不能修改题库")
    return {"actor": "service", "role": role}


def require_export(authorization: str | None) -> dict:
    """导出包含完整题库，配置令牌时要求服务令牌。"""
    return require_write(authorization)


def payload_fingerprint(method: str, path: str, payload) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    raw = f"{method.upper()}\n{path}\n{canonical}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def idempotent_start(conn, actor: str, key: str | None, method: str, path: str, payload) -> dict:
    """在事务前占位。返回 {replay: bool, status, body}。"""
    if not key:
        raise HTTPException(422, "写操作必须提供 Idempotency-Key（8—128 字符，建议 UUID）")
    key = key.strip()
    if len(key) < 8 or len(key) > 128:
        raise HTTPException(422, "Idempotency-Key 长度必须为 8—128 字符")
    request_hash = payload_fingerprint(method, path, payload)

    def _existing(row):
        if row["request_hash"] != request_hash:
            raise HTTPException(409, "同一 Idempotency-Key 已用于不同请求，请换一个新的键")
        if row["status"] == 0:
            raise HTTPException(409, "相同 Idempotency-Key 的请求正在处理，请稍后重试")
        return {"replay": True, "status": row["status"], "body": json.loads(row["response"])}

    row = conn.execute(
        "SELECT * FROM idempotency_keys WHERE actor=? AND key=?", (actor, key)).fetchone()
    if row:
        return _existing(row)
    try:
        conn.execute(
            "INSERT INTO idempotency_keys(actor, key, method, path, request_hash, status, response, created_at) "
            "VALUES (?,?,?,?,?,0,NULL,datetime('now'))",
            (actor, key, method.upper(), path, request_hash),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        row = conn.execute(
            "SELECT * FROM idempotency_keys WHERE actor=? AND key=?", (actor, key)).fetchone()
        if row:
            return _existing(row)
        raise
    return {"replay": False}


def idempotent_finish(conn, actor: str, key: str, status: int, body) -> None:
    conn.execute(
        "UPDATE idempotency_keys SET status=?, response=? WHERE actor=? AND key=?",
        (int(status), json.dumps(body, ensure_ascii=False), actor, key),
    )
    conn.commit()


def idempotent_abort(conn, actor: str, key: str) -> None:
    """业务失败时释放键，允许客户端用同一个键重试。"""
    if not key:
        return
    try:
        conn.execute("DELETE FROM idempotency_keys WHERE actor=? AND key=? AND status=0", (actor, key))
        conn.commit()
    except sqlite3.DatabaseError:
        pass


def static_token_status() -> dict:
    return {
        "auth_enabled": AUTH_ENABLED,
        "service_token": bool(SERVICE_TOKEN),
        "reader_token": bool(READER_TOKEN),
    }
