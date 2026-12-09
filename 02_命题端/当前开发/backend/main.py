# -*- coding: utf-8 -*-
"""命题子系统后端服务（成员B 交付物，支持一级至九级按等级查询）。

统一字段：id / level / text / tokens / grammar / status / rec_count / last_selected_at
抽题权重（按历史覆盖程度）：w = max(0, C - rec_count)，C 默认 10，可通过 ?C= 调整。

启动（项目根目录）：
    python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
    Swagger 文档：http://127.0.0.1:8001/docs

等级约定：
    level 取值范围 1—9；数据文件 data/levels/levelN.json，题库 banks/levelN/，报告 reports/levelN/。
    七至九级按标准合并：data/levels/level8.json、level9.json 的 merged_into=7，
    所有 level=8/9 的请求统一归一到 level=7 读写；响应保留 requested_level 便于调用方追踪。
    尚未建立题库的等级返回标准空题库响应（见 docs/九级空题库返回示例.json）。
"""
import json
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CN_TZ = timezone(timedelta(hours=8))  # 北京时间（UTC+8）

import os
import re
import secrets

from fastapi import FastAPI, HTTPException, Query, Header, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator, model_validator

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db  # noqa: E402
import security  # noqa: E402
import exporting  # noqa: E402
from lib import SUPPORTED_LEVELS, hanzi_of, load_level, validate_bank, validate_item  # noqa: E402
import stats as stats_mod  # noqa: E402
from manual_review import manual_review_gate  # noqa: E402

CORS_ORIGINS = [x.strip() for x in os.environ.get("CORS_ORIGINS", "*").split(",") if x.strip()]

app = FastAPI(title="命题子系统后端 API", version="0.4.0",
              description="题库查询 / 管理增删改 / 校验 / 统计 / 发布 / 抽题 / 覆盖回写 / 导出（一级至九级；7-9 合并为 level 7）")

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS or ["*"], allow_methods=["*"], allow_headers=["*"],
)


# Annotation storage remains independent of the question bank.
from backend.annotations import router as annotation_router
from fastapi.staticfiles import StaticFiles
app.include_router(annotation_router)
app.mount("/annotation", StaticFiles(directory=str(ROOT / "frontend" / "annotation"), html=True), name="annotation-workbench")

@app.middleware("http")
async def no_cache_api(request, call_next):
    """题库会导入/发布更新，API 响应禁止浏览器缓存，避免读到旧题库。"""
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


DEFAULT_C = 10            # w = max(0, C - rec_count) 的常数
DEFAULT_CANDIDATE = 20    # 最低覆盖候选集大小
DEFAULT_RECENT_MIN = 10   # 短时间内不重复返回同一题（分钟）
MAX_N = 20

STATUS_FLOW = {
    "draft": {"validated", "rejected"},
    "validated": {"ready", "rejected", "draft"},
    "rejected": {"draft"},
    "ready": {"rejected"},
    "published": {"rejected"},
}


def _load_level_aliases() -> dict[int, int]:
    """读取配置中的 merged_into，建立 8/9 → 7 的别名表。"""
    aliases: dict[int, int] = {}
    for n in SUPPORTED_LEVELS:
        path = ROOT / "data" / "levels" / f"level{n}.json"
        if not path.exists():
            continue
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        target = cfg.get("merged_into")
        if target:
            aliases[int(n)] = int(target)
    return aliases


LEVEL_ALIASES = _load_level_aliases()


def canonical_level(level: int | None) -> int | None:
    """把 8/9 等合并级别归一到实际存储级别（7）；支持多跳别名。"""
    if level is None:
        return None
    seen = set()
    while level in LEVEL_ALIASES and level not in seen:
        seen.add(level)
        level = LEVEL_ALIASES[level]
    return level


def level_meta(requested: int | None, canonical: int | None) -> dict:
    """响应中的等级元数据：level 为实际读写级别，requested_level 保留入参。"""
    merged = requested if requested != canonical else None
    return {
        "level": canonical,
        "requested_level": requested,
        "merged_into": canonical if merged is not None else None,
    }


def now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


def fetch_items(conn, level=None, status=None, deleted: bool = False):
    sql = "SELECT * FROM questions WHERE deleted=?"
    args = [1 if deleted else 0]
    if level is not None:
        level = canonical_level(level)
        sql += " AND level=?"
        args.append(level)
    if status is not None:
        sql += " AND status=?"
        args.append(status)
    return [db.row_to_item(r) for r in conn.execute(sql, args)]


def level_has_data(conn, level) -> bool:
    level = canonical_level(level)
    return conn.execute(
        "SELECT COUNT(*) FROM questions WHERE level=? AND deleted=0", (level,)).fetchone()[0] > 0


# ── 查询接口 ────────────────────────────────────────────────

@app.get("/")
def service_info():
    conn = db.connect()
    try:
        n = conn.execute("SELECT COUNT(*) FROM questions WHERE deleted=0").fetchone()[0]
    finally:
        conn.close()
    return {"service": "命题子系统后端", "version": "0.4.0",
            "questions_total": n, "docs": "/docs",
            "merged_levels": LEVEL_ALIASES,
            **security.static_token_status()}


@app.get("/healthz")
def healthz():
    conn = db.connect()
    try:
        conn.execute("SELECT 1").fetchone()
    finally:
        conn.close()
    return {"ok": True, "version": "0.4.0", "time": now_iso()}


MAX_LEVEL = max(SUPPORTED_LEVELS)  # 9


@app.get("/api/questions")
def list_questions(level: int | None = Query(None, ge=1, le=MAX_LEVEL),
                   status: str | None = Query(None),
                   deleted: bool = Query(False, description="true 时只返回已软删除题目")):
    if status is not None and status not in db.ALLOWED_STATUS:
        raise HTTPException(400, f"非法状态 {status}，允许：{', '.join(db.ALLOWED_STATUS)}")
    requested_level = level
    level = canonical_level(level)
    conn = db.connect()
    try:
        if level is not None and not deleted and not level_has_data(conn, level):
            # 标准空题库响应：明确区分“题库尚未完成”与“查询出错”，绝不返回其他等级的题目
            payload = {"total": 0, "items": [], "detail": "该等级题库尚未完成"}
            if requested_level is not None:
                payload.update(level_meta(requested_level, level))
            return payload
        items = fetch_items(conn, level, status, deleted=deleted)
    finally:
        conn.close()
    payload = {"total": len(items), "items": items, "deleted": deleted}
    if requested_level is not None:
        payload.update(level_meta(requested_level, level))
    return payload


@app.get("/api/levels")
def list_levels():
    """九级题库状态总览：每级题目数量与是否可查询（供状态看板使用）。"""
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT level, COUNT(*) AS n FROM questions WHERE deleted=0 GROUP BY level").fetchall()
    finally:
        conn.close()
    counts = {r["level"]: r["n"] for r in rows}
    items = []
    for lv in SUPPORTED_LEVELS:
        canonical = canonical_level(lv)
        if canonical != lv:
            items.append({
                "level": lv,
                "question_count": 0,
                "status": "merged",
                "merged_into": canonical,
                "detail": f"该等级合并至 level {canonical}，请使用 level={canonical} 查询",
            })
            continue
        n = counts.get(lv, 0)
        items.append({
            "level": lv,
            "question_count": n,
            "status": "available" if n > 0 else "pending",
            "merged_into": None,
            "detail": None if n > 0 else "该等级题库尚未完成",
        })
    merged_groups = []
    for canonical in sorted({canonical_level(n) for n in SUPPORTED_LEVELS}):
        members = [n for n in SUPPORTED_LEVELS if canonical_level(n) == canonical]
        if len(members) > 1:
            merged_groups.append({
                "levels": members,
                "level": canonical,
                "question_count": counts.get(canonical, 0),
            })
    return {"total": len(items), "items": items, "merged_groups": merged_groups}


# ── 题目管理：增删改查、批量导入、历史与快照 ──────────────────
# 说明：管理写入使用行版本 version 做乐观锁；published 题目的历史快照不可变。

class TokenModel(BaseModel):
    c: str = Field(min_length=1, max_length=4)
    py: str = Field(min_length=1)
    display_py: str | None = None


class QuestionCreate(BaseModel):
    question_id: str | None = None
    id: str | None = None
    level: int = Field(ge=1, le=9)
    text: str = Field(min_length=1)
    tokens: list[TokenModel] = Field(min_length=1)
    grammar: list[str] = []
    status: str = "draft"
    target_recordings: int | None = Field(default=None, ge=0)
    source: str | None = None


class QuestionUpdate(BaseModel):
    expected_version: int = Field(ge=1)
    level: int | None = Field(default=None, ge=1, le=9)
    text: str | None = Field(default=None, min_length=1)
    tokens: list[TokenModel] | None = None
    grammar: list[str] | None = None
    status: str | None = None
    target_recordings: int | None = Field(default=None, ge=0)


class VersionBody(BaseModel):
    expected_version: int = Field(ge=1)


class ImportBody(BaseModel):
    level: int | None = Field(default=None, ge=1, le=9)
    items: list[QuestionCreate] = Field(min_length=1)
    dry_run: bool = False


def _normalize_tokens(text: str, raw_tokens) -> list[dict]:
    chars = hanzi_of(text)
    if not chars:
        raise HTTPException(422, "题目文本没有汉字")
    if len(raw_tokens) != len(chars):
        raise HTTPException(422, f"拼音数量({len(raw_tokens)})必须与汉字数量({len(chars)})一致，标点不计")
    tokens = []
    for i, (token, char) in enumerate(zip(raw_tokens, chars)):
        data = token.model_dump() if hasattr(token, "model_dump") else dict(token)
        c = (data.get("c") or "").strip()
        py = (data.get("py") or "").strip()
        if c != char:
            raise HTTPException(422, f"第 {i + 1} 个 token 的汉字 '{c}' 与文本 '{char}' 不一致")
        if not py:
            raise HTTPException(422, f"第 {i + 1} 个汉字 '{char}' 缺少拼音")
        tokens.append({"c": char, "py": db.tone3(py), "display_py": data.get("display_py") or py})
    return tokens


def _build_question(body: dict, current: dict | None = None) -> dict:
    level = int(body.get("level") if body.get("level") is not None
                else (current or {}).get("level") or 1)
    level = canonical_level(level)
    text = (body.get("text") if body.get("text") is not None
            else (current or {}).get("text") or "").strip()
    raw_tokens = (body.get("tokens") if body.get("tokens") is not None
                  else (current or {}).get("tokens") or [])
    tokens = _normalize_tokens(text, raw_tokens)
    grammar = body.get("grammar") if body.get("grammar") is not None else (current or {}).get("grammar") or []
    if not isinstance(grammar, list) or any(not isinstance(g, str) for g in grammar):
        raise HTTPException(422, "grammar 必须是字符串数组")
    status = body.get("status") or (current or {}).get("status") or "draft"
    if status not in db.ALLOWED_STATUS:
        raise HTTPException(422, f"非法状态 {status}，允许：{', '.join(db.ALLOWED_STATUS)}")
    target = body.get("target_recordings") if "target_recordings" in body else (current or {}).get("target_recordings")
    if target is not None and (not isinstance(target, int) or target < 0):
        raise HTTPException(422, "target_recordings 必须是非负整数或 null")
    revision = db.content_revision(text, tokens)
    qid = (body.get("question_id") or body.get("id") or (current or {}).get("question_id") or "").strip()
    if qid and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", qid):
        raise HTTPException(422, "question_id 只允许字母、数字、下划线、连字符，长度 1—64")
    return {
        "question_id": qid,
        "level": level, "text": text, "tokens": tokens, "grammar": grammar,
        "status": status, "target_recordings": target,
        "content_revision": revision,
        "source": body.get("source") or (current or {}).get("source") or "manual",
    }


def _unique_text(conn, text: str, level: int, exclude_id: str | None = None):
    sql = "SELECT id FROM questions WHERE text=? AND level=? AND deleted=0"
    args = [text, level]
    if exclude_id:
        sql += " AND id<>?"
        args.append(exclude_id)
    row = conn.execute(sql, args).fetchone()
    if row:
        raise HTTPException(409, f"同等级已存在相同文本的题目：{row['id']}")


def _save_before_history(conn, conn_row, actor: str):
    item = db.row_to_item(conn_row)
    db.add_history(conn, item["question_id"], int(item["version"]), item, actor)


def _insert_question(conn, item: dict, actor: str) -> dict:
    qid = item["question_id"]
    now = now_iso()
    conn.execute(
        "INSERT INTO questions(id, level, text, tokens, grammar, status, rec_count, last_selected_at, "
        "question_version, content_revision, version, deleted, target_recordings, source, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,0,NULL,'1',?,1,0,?,?,?,?)",
        (qid, item["level"], item["text"], json.dumps(item["tokens"], ensure_ascii=False),
         json.dumps(item["grammar"], ensure_ascii=False), item["status"], item["content_revision"],
         item["target_recordings"], item["source"], now, now),
    )
    row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    created = db.row_to_item(row)
    db.add_history(conn, qid, 1, created, actor)
    return created


@app.post("/api/questions", status_code=201)
def create_question(body: QuestionCreate,
                    authorization: str | None = Header(default=None),
                    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    actor = security.require_write(authorization)["actor"]
    payload = body.model_dump()
    conn = db.connect()
    try:
        state = security.idempotent_start(conn, actor, idempotency_key, "POST", "/api/questions", payload)
        if state["replay"]:
            return JSONResponse(status_code=state["status"], content=state["body"])
        item = _build_question(payload)
        if item["status"] == "published":
            raise HTTPException(400, "新增题目不能直接设为 published，请先保存为 draft/ready 再走发布门禁")
        if not item["question_id"]:
            item["question_id"] = f"L{item['level']}-{secrets.token_hex(4).upper()}"
        existing = conn.execute("SELECT * FROM questions WHERE id=?", (item["question_id"],)).fetchone()
        if existing:
            raise HTTPException(409, f"题目编号已存在：{item['question_id']}")
        _unique_text(conn, item["text"], item["level"])
        created = _insert_question(conn, item, actor)
        db.add_action(conn, actor, "create", item["question_id"], None, created)
        conn.commit()
        result = {"ok": True, "item": created}
        security.idempotent_finish(conn, actor, idempotency_key, 201, result)
        return JSONResponse(status_code=201, content=result)
    except Exception:
        security.idempotent_abort(conn, actor, idempotency_key)
        raise
    finally:
        conn.close()


@app.put("/api/questions/{qid}")
def update_question(qid: str, body: QuestionUpdate,
                    authorization: str | None = Header(default=None),
                    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    actor = security.require_write(authorization)["actor"]
    payload = body.model_dump(exclude_unset=True)
    path = f"/api/questions/{qid}"
    conn = db.connect()
    try:
        state = security.idempotent_start(conn, actor, idempotency_key, "PUT", path, payload)
        if state["replay"]:
            return JSONResponse(status_code=state["status"], content=state["body"])
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if row is None or row["deleted"]:
            raise HTTPException(404, f"题目不存在或已删除：{qid}")
        current = db.row_to_item(row)
        if int(body.expected_version) != int(current["version"]):
            raise HTTPException(409, f"版本冲突：当前版本 {current['version']}，请刷新后重试")
        changes = {k: v for k, v in payload.items() if k != "expected_version"}
        merged = _build_question(changes, current)
        merged["question_id"] = qid
        if merged["status"] != current["status"]:
            if merged["status"] == "published":
                raise HTTPException(400, "发布请调用 /publish 接口，经过校验、统计和人工复核门禁")
            allowed = STATUS_FLOW.get(current["status"], set())
            if merged["status"] not in allowed:
                raise HTTPException(400, f"状态不能从 {current['status']} 变更为 {merged['status']}"
                                         f"（允许：{', '.join(sorted(allowed))}）")
        content_changed = merged["content_revision"] != current["content_revision"]
        review_changed = content_changed or merged["level"] != current["level"] or merged["grammar"] != current["grammar"]
        if current["status"] == "published" and merged["status"] == "published" and review_changed:
            merged["status"] = "ready"
        if content_changed:
            old_ver = str(current.get("question_version") or "1")
            merged["question_version"] = str(int(old_ver) + 1) if old_ver.isdigit() else old_ver
        else:
            merged["question_version"] = current.get("question_version") or "1"
        _unique_text(conn, merged["text"], merged["level"], exclude_id=qid)
        _save_before_history(conn, row, actor)
        new_version = int(current["version"]) + 1
        now = now_iso()
        cur = conn.execute(
            "UPDATE questions SET level=?, text=?, tokens=?, grammar=?, status=?, target_recordings=?, "
            "content_revision=?, question_version=?, version=?, updated_at=? WHERE id=? AND version=?",
            (merged["level"], merged["text"], json.dumps(merged["tokens"], ensure_ascii=False),
             json.dumps(merged["grammar"], ensure_ascii=False), merged["status"], merged["target_recordings"],
             merged["content_revision"], merged["question_version"], new_version, now, qid, current["version"]),
        )
        if cur.rowcount != 1:
            raise HTTPException(409, f"版本冲突：题目已被其他请求修改，当前版本 {current['version']}")
        updated = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        db.add_history(conn, qid, new_version, updated, actor)
        db.add_action(conn, actor, "update", qid, current, updated)
        conn.commit()
        result = {"ok": True, "item": updated}
        security.idempotent_finish(conn, actor, idempotency_key, 200, result)
        return result
    except Exception:
        security.idempotent_abort(conn, actor, idempotency_key)
        raise
    finally:
        conn.close()


@app.delete("/api/questions/{qid}")
def delete_question(qid: str, body: VersionBody,
                    authorization: str | None = Header(default=None),
                    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    actor = security.require_write(authorization)["actor"]
    payload = body.model_dump()
    path = f"/api/questions/{qid}"
    conn = db.connect()
    try:
        state = security.idempotent_start(conn, actor, idempotency_key, "DELETE", path, payload)
        if state["replay"]:
            return JSONResponse(status_code=state["status"], content=state["body"])
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if row is None or row["deleted"]:
            raise HTTPException(404, f"题目不存在或已删除：{qid}")
        current = db.row_to_item(row)
        if int(body.expected_version) != int(current["version"]):
            raise HTTPException(409, f"版本冲突：当前版本 {current['version']}，请刷新后重试")
        new_version = int(current["version"]) + 1
        cur = conn.execute("UPDATE questions SET deleted=1, version=?, updated_at=? WHERE id=? AND version=?",
                           (new_version, now_iso(), qid, current["version"]))
        if cur.rowcount != 1:
            raise HTTPException(409, "版本冲突：题目已被其他请求修改，请刷新后重试")
        updated = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        db.add_history(conn, qid, new_version, updated, actor)
        db.add_action(conn, actor, "delete", qid, current, updated)
        conn.commit()
        result = {"ok": True, "item": updated}
        security.idempotent_finish(conn, actor, idempotency_key, 200, result)
        return result
    except Exception:
        security.idempotent_abort(conn, actor, idempotency_key)
        raise
    finally:
        conn.close()


@app.post("/api/questions/{qid}/restore")
def restore_question(qid: str, body: VersionBody,
                     authorization: str | None = Header(default=None),
                     idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    actor = security.require_write(authorization)["actor"]
    payload = body.model_dump()
    path = f"/api/questions/{qid}/restore"
    conn = db.connect()
    try:
        state = security.idempotent_start(conn, actor, idempotency_key, "POST", path, payload)
        if state["replay"]:
            return JSONResponse(status_code=state["status"], content=state["body"])
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if row is None:
            raise HTTPException(404, f"题目不存在：{qid}")
        current = db.row_to_item(row)
        if not current["deleted"]:
            return {"ok": True, "item": current, "detail": "题目未删除，无需恢复"}
        if int(body.expected_version) != int(current["version"]):
            raise HTTPException(409, f"版本冲突：当前版本 {current['version']}，请刷新后重试")
        _unique_text(conn, current["text"], current["level"], exclude_id=qid)
        new_version = int(current["version"]) + 1
        cur = conn.execute("UPDATE questions SET deleted=0, version=?, updated_at=? WHERE id=? AND version=?",
                           (new_version, now_iso(), qid, current["version"]))
        if cur.rowcount != 1:
            raise HTTPException(409, "版本冲突：题目已被其他请求修改，请刷新后重试")
        updated = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        db.add_history(conn, qid, new_version, updated, actor)
        db.add_action(conn, actor, "restore", qid, current, updated)
        conn.commit()
        result = {"ok": True, "item": updated}
        security.idempotent_finish(conn, actor, idempotency_key, 200, result)
        return result
    except Exception:
        security.idempotent_abort(conn, actor, idempotency_key)
        raise
    finally:
        conn.close()


@app.post("/api/questions/import")
def import_questions(body: ImportBody,
                     authorization: str | None = Header(default=None),
                     idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    """批量导入：先全量校验，再在单个事务内写入；任一条不合法则整批不落库。"""
    actor = security.require_write(authorization)["actor"]
    payload = body.model_dump()
    conn = db.connect()
    try:
        state = security.idempotent_start(conn, actor, idempotency_key, "POST", "/api/questions/import", payload)
        if state["replay"]:
            return JSONResponse(status_code=state["status"], content=state["body"])
        if len(body.items) > 2000:
            raise HTTPException(422, "单批最多导入 2000 题")
        prepared, errors, seen_ids, seen_text = [], [], set(), set()
        for index, raw in enumerate(body.items, 1):
            data = raw.model_dump()
            if body.level is not None:
                data["level"] = body.level
            try:
                item = _build_question(data)
            except HTTPException as exc:
                errors.append({"index": index, "error": exc.detail})
                continue
            if not item["question_id"]:
                errors.append({"index": index, "error": "缺少 question_id"})
                continue
            if item["status"] == "published":
                errors.append({"index": index, "error": "导入不能直接设为 published，请导入为 ready/draft 后走发布门禁"})
                continue
            if item["question_id"] in seen_ids:
                errors.append({"index": index, "error": f"批次内编号重复：{item['question_id']}"})
                continue
            key_text = (item["level"], item["text"])
            if key_text in seen_text:
                errors.append({"index": index, "error": f"批次内同等级文本重复：{item['text']}"})
                continue
            seen_ids.add(item["question_id"])
            seen_text.add(key_text)
            prepared.append(item)
        if errors:
            raise HTTPException(422, {"message": "导入校验失败，整批未写入", "errors": errors})
        if body.dry_run:
            result = {"ok": True, "dry_run": True, "total": len(prepared), "valid": len(prepared),
                      "errors": []}
            security.idempotent_finish(conn, actor, idempotency_key, 200, result)
            return result

        created = updated = skipped = 0
        now = now_iso()
        for item in prepared:
            existing = conn.execute("SELECT * FROM questions WHERE id=?", (item["question_id"],)).fetchone()
            if existing is None:
                _unique_text(conn, item["text"], item["level"])
                _insert_question(conn, item, actor)
                db.add_action(conn, actor, "import", item["question_id"], None, item)
                created += 1
                continue
            current = db.row_to_item(existing)
            if not current["deleted"] and current["content_revision"] == item["content_revision"] \
                    and current["target_recordings"] == item["target_recordings"] \
                    and current["level"] == item["level"] and current["grammar"] == item["grammar"]:
                skipped += 1
                continue
            if current["deleted"]:
                _unique_text(conn, item["text"], item["level"], exclude_id=item["question_id"])
            merged = _build_question(item, current)
            merged["question_id"] = item["question_id"]
            merged["status"] = item["status"] if current["deleted"] else current["status"]
            content_changed = current["content_revision"] != merged["content_revision"]
            review_changed = content_changed or current["level"] != merged["level"] or current["grammar"] != merged["grammar"]
            if merged["status"] == "published" and review_changed:
                merged["status"] = "ready"
            old_ver = str(current.get("question_version") or "1")
            merged["question_version"] = str(int(old_ver) + 1) if content_changed and old_ver.isdigit() else old_ver
            new_version = int(current["version"]) + 1
            _save_before_history(conn, existing, actor)
            conn.execute(
                "UPDATE questions SET level=?, text=?, tokens=?, grammar=?, status=?, target_recordings=?, "
                "content_revision=?, question_version=?, version=?, deleted=0, updated_at=? "
                "WHERE id=? AND version=?",
                (merged["level"], merged["text"], json.dumps(merged["tokens"], ensure_ascii=False),
                 json.dumps(merged["grammar"], ensure_ascii=False), merged["status"], merged["target_recordings"],
                 merged["content_revision"], merged["question_version"], new_version, now,
                 item["question_id"], current["version"]),
            )
            after = db.row_to_item(conn.execute(
                "SELECT * FROM questions WHERE id=?", (item["question_id"],)).fetchone())
            db.add_history(conn, item["question_id"], new_version, after, actor)
            db.add_action(conn, actor, "import", item["question_id"], current, after)
            updated += 1
        conn.commit()
        result = {"ok": True, "dry_run": False, "total": len(prepared),
                  "created": created, "updated": updated, "skipped": skipped}
        security.idempotent_finish(conn, actor, idempotency_key, 200, result)
        return result
    except Exception:
        conn.rollback()
        security.idempotent_abort(conn, actor, idempotency_key)
        raise
    finally:
        conn.close()


@app.get("/api/statistics")
def question_statistics(level: int | None = Query(None, ge=1, le=MAX_LEVEL)):
    conn = db.connect()
    try:
        # Counts do not need text, pinyin conversion or immutable content hashes.
        # Read one snapshot so simultaneous coverage writes cannot mix versions.
        conn.execute("BEGIN")
        sql = ("SELECT id AS question_id, level, status, rec_count, target_recordings "
               "FROM questions WHERE deleted=0")
        args = []
        if level is not None:
            sql += " AND level=?"
            args.append(canonical_level(level))
        items = conn.execute(sql, args).fetchall()
        state = conn.execute("SELECT * FROM coverage_state WHERE id=1").fetchone()
        coverage_rows = conn.execute(
            "SELECT * FROM question_coverage ORDER BY question_id").fetchall()
    finally:
        conn.close()
    ids = {i["question_id"] for i in items}
    by_status = {}
    for item in items:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
    rec_total = sum(int(i["rec_count"] or 0) for i in items)
    covered = sum(1 for i in items if int(i["rec_count"] or 0) > 0)
    targets = [i["target_recordings"] for i in items if i["target_recordings"] is not None]
    target_total = sum(targets) if targets else None
    target_unknown = sum(1 for i in items if i["target_recordings"] is None)
    gap_total = (sum(max(0, int(i["target_recordings"]) - int(i["rec_count"] or 0))
                     for i in items if i["target_recordings"] is not None)
                 if targets else None)
    by_level = {}
    for item in items:
        bucket = by_level.setdefault(item["level"], {"level": item["level"], "question_count": 0,
                                                     "rec_count": 0, "covered_questions": 0})
        bucket["question_count"] += 1
        bucket["rec_count"] += int(item["rec_count"] or 0)
        if int(item["rec_count"] or 0) > 0:
            bucket["covered_questions"] += 1
    coverage = [
        {"question_id": r["question_id"], "recording_count": r["recording_count"],
         "unique_speaker_count": r["unique_speaker_count"], "snapshot_version": r["snapshot_version"],
         "updated_at": r["updated_at"]}
        for r in coverage_rows if r["question_id"] in ids
    ]
    return {
        "level": canonical_level(level) if level is not None else None,
        "requested_level": level,
        "questions_total": len(items),
        "by_status": by_status,
        "by_level": [by_level[k] for k in sorted(by_level)],
        "rec_count_total": rec_total,
        "covered_questions": covered,
        "uncovered_questions": len(items) - covered,
        "coverage_rate": round(covered / len(items) * 100, 2) if items else 0.0,
        "target_recordings_total": target_total,
        "target_unknown_questions": target_unknown,
        "gap_total": gap_total,
        "snapshot_version": state["snapshot_version"] if state else None,
        "snapshot_generated_at": state["generated_at"] if state else None,
        "snapshot_applied_at": state["applied_at"] if state else None,
        "target_unknown_note": "target_recordings 为 null 时 gap 返回 null，不按 0 处理",
        "coverage": coverage,
        "items": [
            {"question_id": i["question_id"], "level": i["level"], "status": i["status"],
             "rec_count": i["rec_count"], "target_recordings": i["target_recordings"],
             "gap": (max(0, int(i["target_recordings"]) - int(i["rec_count"] or 0))
                     if i["target_recordings"] is not None else None)}
            for i in items
        ],
    }


@app.get("/api/export/questions")
def export_questions(level: int | None = Query(None, ge=1, le=MAX_LEVEL),
                     authorization: str | None = Header(default=None)):
    security.require_export(authorization)
    canonical = canonical_level(level) if level is not None else None
    data, manifest = exporting.build_questions_zip(canonical)
    stamp = datetime.now(CN_TZ).strftime("%Y%m%d_%H%M%S")
    filename = f"proposition-export-L{canonical or 'all'}-{stamp}.zip"
    return Response(
        content=data, media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Question-Count": str(manifest["question_count"]),
            "X-Export-Schema": manifest["export_schema"],
        },
    )


@app.get("/api/actions")
def list_actions(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                 question_id: str | None = Query(None),
                 authorization: str | None = Header(default=None)):
    security.require_export(authorization)
    sql = "SELECT * FROM question_actions"
    args = []
    if question_id:
        sql += " WHERE question_id=?"
        args.append(question_id)
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    args.extend([limit, offset])
    conn = db.connect()
    try:
        rows = conn.execute(sql, args).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM question_actions" +
                             (" WHERE question_id=?" if question_id else ""),
                             ([question_id] if question_id else [])).fetchone()[0]
        items = []
        for r in rows:
            after = json.loads(r["after"]) if r["after"] else None
            current = conn.execute("SELECT version, deleted FROM questions WHERE id=?",
                                   (r["question_id"],)).fetchone() if r["question_id"] else None
            can_undo = (not r["undone"] and after is not None and current is not None
                        and int(current["version"]) == int(after.get("version", -1)))
            items.append({
                "id": r["id"], "actor": r["actor"], "action": r["action"],
                "question_id": r["question_id"],
                "before": json.loads(r["before"]) if r["before"] else None,
                "after": after, "created_at": r["created_at"],
                "undone": bool(r["undone"]), "undo_of": r["undo_of"],
                "can_undo": bool(can_undo),
            })
    finally:
        conn.close()
    return {"total": total, "items": items}


def _restore_item_body(conn, qid: str, body: dict, actor: str, action: str, undo_of: int | None = None):
    """把历史正文写成新版本；用于撤销 update/delete/restore。"""
    row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if row is None:
        raise HTTPException(404, f"题目不存在：{qid}")
    current = db.row_to_item(row)
    merged = _build_question(body, current)
    merged["question_id"] = qid
    merged["status"] = body.get("status") or current["status"]
    old_ver = str(current.get("question_version") or "1")
    merged["question_version"] = str(int(old_ver) + 1) if old_ver.isdigit() else old_ver
    new_version = int(current["version"]) + 1
    _save_before_history(conn, row, actor)
    cur = conn.execute(
        "UPDATE questions SET level=?, text=?, tokens=?, grammar=?, status=?, target_recordings=?, "
        "content_revision=?, question_version=?, version=?, deleted=0, updated_at=? WHERE id=? AND version=?",
        (merged["level"], merged["text"], json.dumps(merged["tokens"], ensure_ascii=False),
         json.dumps(merged["grammar"], ensure_ascii=False), merged["status"], merged["target_recordings"],
         merged["content_revision"], merged["question_version"], new_version, now_iso(), qid, current["version"]),
    )
    if cur.rowcount != 1:
        raise HTTPException(409, "版本冲突：题目已被其他请求修改，不能撤销")
    after = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    db.add_history(conn, qid, new_version, after, actor)
    db.add_action(conn, actor, action, qid, current, after, undo_of=undo_of)
    return after


@app.post("/api/actions/{action_id}/undo")
def undo_action(action_id: int,
                authorization: str | None = Header(default=None),
                idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    actor = security.require_write(authorization)["actor"]
    path = f"/api/actions/{action_id}/undo"
    conn = db.connect()
    try:
        state = security.idempotent_start(conn, actor, idempotency_key, "POST", path, {"action_id": action_id})
        if state["replay"]:
            return JSONResponse(status_code=state["status"], content=state["body"])
        action = conn.execute("SELECT * FROM question_actions WHERE id=?", (action_id,)).fetchone()
        if action is None:
            raise HTTPException(404, f"操作记录不存在：{action_id}")
        if action["undone"]:
            raise HTTPException(409, "该操作已经撤销")
        if not action["after"]:
            raise HTTPException(409, "该操作没有可撤销的完整记录")
        after = json.loads(action["after"])
        before = json.loads(action["before"]) if action["before"] else None
        qid = action["question_id"]
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if row is None:
            raise HTTPException(404, f"题目不存在：{qid}")
        current = db.row_to_item(row)
        if int(current["version"]) != int(after.get("version", -1)):
            raise HTTPException(409, f"题目已被后续修改为版本 {current['version']}，不能撤销旧操作")
        kind = action["action"]
        if kind == "create":
            conn.execute("UPDATE questions SET deleted=1, version=version+1, updated_at=? WHERE id=?",
                         (now_iso(), qid))
            undone_item = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
            db.add_action(conn, actor, "undo", qid, current, undone_item, undo_of=action_id)
        elif kind == "delete":
            if before is None:
                raise HTTPException(409, "删除记录缺少恢复正文")
            undone_item = _restore_item_body(conn, qid, {**before, "deleted": False}, actor, "undo", action_id)
        elif kind == "restore":
            conn.execute("UPDATE questions SET deleted=1, version=version+1, updated_at=? WHERE id=?",
                         (now_iso(), qid))
            undone_item = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
            db.add_action(conn, actor, "undo", qid, current, undone_item, undo_of=action_id)
        elif kind in {"update", "import"}:
            if before is None:
                raise HTTPException(409, "该操作缺少撤销正文")
            undone_item = _restore_item_body(conn, qid, before, actor, "undo", action_id)
        elif kind in {"status", "publish"}:
            if before is None:
                raise HTTPException(409, "该操作缺少撤销状态")
            conn.execute("UPDATE questions SET status=?, version=version+1, updated_at=? WHERE id=?",
                         (before.get("status") or "draft", now_iso(), qid))
            undone_item = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
            db.add_action(conn, actor, "undo", qid, current, undone_item, undo_of=action_id)
        else:
            raise HTTPException(409, f"操作类型 {kind} 不支持撤销")
        conn.execute("UPDATE question_actions SET undone=1 WHERE id=?", (action_id,))
        conn.commit()
        result = {"ok": True, "item": undone_item, "undo_of": action_id}
        security.idempotent_finish(conn, actor, idempotency_key, 200, result)
        return result
    except Exception:
        conn.rollback()
        security.idempotent_abort(conn, actor, idempotency_key)
        raise
    finally:
        conn.close()


@app.get("/api/questions/{qid}/history")
def question_history(qid: str):
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM question_history WHERE question_id=? ORDER BY version", (qid,)).fetchall()
        if not rows:
            row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            if row is None:
                raise HTTPException(404, f"题目不存在：{qid}")
            item = db.row_to_item(row)
            return {"question_id": qid, "total": 1,
                    "items": [{"version": item["version"], "body": item, "actor": None, "created_at": None}]}
        items = [{"version": r["version"], "body": json.loads(r["body"]), "actor": r["actor"],
                  "created_at": r["created_at"]} for r in rows]
    finally:
        conn.close()
    return {"question_id": qid, "total": len(items), "items": items}


@app.get("/api/questions/{qid}/snapshot")
def question_snapshot(qid: str, version: int | None = Query(None, ge=1)):
    conn = db.connect()
    try:
        if version is not None:
            row = conn.execute(
                "SELECT * FROM question_history WHERE question_id=? AND version=?", (qid, version)).fetchone()
            if row is None:
                raise HTTPException(404, f"题目 {qid} 没有版本 {version} 的快照")
            item = json.loads(row["body"])
        else:
            row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            if row is None:
                raise HTTPException(404, f"题目不存在：{qid}")
            item = db.row_to_item(row)
    finally:
        conn.close()
    return {
        "snapshot_version": f"{qid}@{item.get('version')}",
        "question_id": qid,
        "question_version": item.get("question_version"),
        "content_revision": item.get("content_revision"),
        "level": item.get("level"),
        "display_text": item.get("display_text") or item.get("text"),
        "tokens": item.get("tokens") or [],
        "grammar": item.get("grammar") or [],
        "status": item.get("status"),
        "captured_at": now_iso(),
        "immutable": True,
    }


# ── 抽题接口（必须先于 /api/questions/{qid} 注册，避免路径抢占）──

@app.get("/api/questions/random")
def random_questions(level: int = Query(..., ge=1, le=MAX_LEVEL),
                     n: int = Query(1, ge=1, le=MAX_N)):
    """按等级抽题：仅在 published 题中等概率抽取；8/9 自动归一到 7。"""
    requested_level = level
    level = canonical_level(level)
    conn = db.connect()
    try:
        pool = fetch_items(conn, level=level, status="published")
        if not pool:
            raise HTTPException(404, f"等级 {level} 没有已发布（published）题目，请先发布题库")
        if n > len(pool):
            n = len(pool)
        picked = random.sample(pool, n)
        stamp = now_iso()
        for it in picked:
            conn.execute("UPDATE questions SET last_selected_at=? WHERE id=?", (stamp, it["id"]))
            it["last_selected_at"] = stamp
        db.add_run(conn, "draw", level, {"mode": "random", "n": n, "requested_level": requested_level,
                                         "ids": [i["id"] for i in picked]})
    finally:
        conn.close()
    return {"mode": "random", **level_meta(requested_level, level), "items": picked}


@app.get("/api/questions/recommend")
def recommend_questions(level: int = Query(..., ge=1, le=MAX_LEVEL),
                        n: int = Query(1, ge=1, le=MAX_N),
                        C: float = Query(DEFAULT_C, gt=0),
                        candidate_size: int = Query(DEFAULT_CANDIDATE, ge=1),
                        recent_minutes: int = Query(DEFAULT_RECENT_MIN, ge=0)):
    """按历史覆盖程度抽题（成员B 第六天任务，权重已改为 w = max(0, C - rec_count)）。

    两阶段：
      1. 候选集 = 该等级 published 题中 rec_count 最低的前 candidate_size 题。
      2. 排除最近 recent_minutes 内抽过的题后，按 w = max(0, C - rec_count) 加权不放回抽取 n 题。
    若候选被时间窗排空，自动放宽时间窗；若候选权重全为 0（录音数已达 C），返回 404。
    """
    requested_level = level
    level = canonical_level(level)
    conn = db.connect()
    try:
        pool = fetch_items(conn, level=level, status="published")
        if not pool:
            raise HTTPException(404, f"等级 {level} 没有已发布（published）题目，请先发布题库")

        pool.sort(key=lambda x: x["rec_count"])
        cand = pool[:candidate_size]
        weights = {i["id"]: max(0.0, C - i["rec_count"]) for i in cand}
        if all(w <= 0 for w in weights.values()):
            raise HTTPException(404, f"等级 {level} 候选题目录音数均已达到上限 C={C}，无题可推荐")

        window = timedelta(minutes=recent_minutes)
        relaxed = None
        while True:
            cutoff = datetime.now(CN_TZ) - window
            avail = [i for i in cand if not i["last_selected_at"]
                     or datetime.fromisoformat(i["last_selected_at"]) < cutoff]
            if len(avail) >= min(n, len(cand)):
                break
            if window <= timedelta(0):
                avail = cand
                relaxed = 0
                break
            window //= 2
            relaxed = int(window.total_seconds() // 60)

        if not avail:
            raise HTTPException(404, f"等级 {level} 当前无可推荐题目")

        picked, picked_ids, stamp = [], set(), now_iso()
        for _ in range(min(n, len(avail))):
            wsum = sum(weights[i["id"]] for i in avail if i["id"] not in picked_ids)
            if wsum <= 0:
                break
            r = random.random() * wsum
            acc = 0.0
            for it in avail:
                if it["id"] in picked_ids:
                    continue
                acc += weights[it["id"]]
                if acc >= r:
                    picked.append(it)
                    picked_ids.add(it["id"])
                    break
        if not picked:
            raise HTTPException(404, f"等级 {level} 当前无可推荐题目（权重全为 0）")

        for it in picked:
            conn.execute("UPDATE questions SET last_selected_at=? WHERE id=?", (stamp, it["id"]))
            it["last_selected_at"] = stamp
        db.add_run(conn, "draw", level, {"mode": "recommend", "n": len(picked),
                                         "requested_level": requested_level,
                                         "C": C, "candidate_size": candidate_size,
                                         "recent_minutes": recent_minutes,
                                         "window_relaxed_min": relaxed,
                                         "ids": [i["id"] for i in picked]})
    finally:
        conn.close()
    return {
        **level_meta(requested_level, level), "mode": "recommend",
        "algorithm": {
            "formula": "w = max(0, C - rec_count)",
            "C": C, "candidate_size": candidate_size,
            "recent_window_min": recent_minutes,
            "window_relaxed_min": relaxed,
            "weights_used": {i["id"]: weights[i["id"]] for i in picked},
        },
        "items": picked,
    }


@app.get("/api/questions/{qid}")
def get_question(qid: str, include_deleted: bool = Query(False)):
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    finally:
        conn.close()
    if row is None or (row["deleted"] and not include_deleted):
        raise HTTPException(404, f"题目不存在：{qid}")
    return db.row_to_item(row)


# ── 录音计数（覆盖口径：学生端成功上传并保存的有效录音）──────

class RecordedBody(BaseModel):
    recording_id: str | None = None
    speaker_id: str | None = None


@app.post("/api/questions/{qid}/recorded")
def mark_recorded(qid: str, body: RecordedBody | None = None,
                  authorization: str | None = Header(default=None)):
    actor = security.require_write(authorization)["actor"]
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if row is None or row["deleted"]:
            raise HTTPException(404, f"题目不存在或已删除：{qid}")
        before = db.row_to_item(row)
        recording_id = body.recording_id if body else None
        if recording_id:
            existing = conn.execute(
                "SELECT recording_id FROM recording_events WHERE recording_id=?", (recording_id,)
            ).fetchone()
            if existing:
                row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
                return {"ok": True, "duplicate": True, "item": db.row_to_item(row)}
            conn.execute(
                "INSERT INTO recording_events(recording_id, question_id, speaker_id, created_at) VALUES (?,?,?,?)",
                (recording_id, qid, body.speaker_id if body else None, now_iso()),
            )
        conn.execute("UPDATE questions SET rec_count = rec_count + 1, updated_at=? WHERE id=?", (now_iso(), qid))
        after = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        db.add_action(conn, actor, "recorded", qid, before, after)
        db.add_run(conn, "record", row["level"], {"id": qid})
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "item": after}


class CoverageItem(BaseModel):
    question_id: str = Field(min_length=1)
    recording_count: int = Field(ge=0, strict=True)
    unique_speaker_count: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def valid_speaker_count(self):
        if self.unique_speaker_count > self.recording_count:
            raise ValueError("独立说话人数不能超过录音数")
        return self


class CoverageSnapshot(BaseModel):
    snapshot_version: str = Field(min_length=1, max_length=128)
    generated_at: str
    items: list[CoverageItem]

    @field_validator("generated_at")
    @classmethod
    def timezone_required(cls, value: str) -> str:
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            raise ValueError("generated_at 必须是带时区的 ISO 8601 时间") from None
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("generated_at 必须包含时区，如 +08:00 或 Z")
        return value


@app.put("/api/v1/integration/coverage")
def update_coverage(snapshot: CoverageSnapshot,
                    authorization: str | None = Header(default=None)):
    """接收管理端覆盖快照，并在同一事务内写回题库 rec_count。

    - 同版本同内容：applied=false，不重复应用；
    - 同版本不同内容：409；
    - 比已应用版本更旧：409（stale）；
    - 含未知题号：422，整批不写入。
    """
    actor = security.require_write(authorization)["actor"]
    for item in snapshot.items:
        if item.recording_count < 0 or item.unique_speaker_count < 0:
            raise HTTPException(422, "录音数和独立说话人数不能为负数")
    payload = snapshot.model_dump()
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT payload FROM coverage_snapshots WHERE snapshot_version=?",
            (snapshot.snapshot_version,),
        ).fetchone()
        if existing:
            stored = json.loads(existing["payload"])
            if stored != payload:
                raise HTTPException(409, f"同一覆盖版本 {snapshot.snapshot_version} 的内容不一致")
            conn.rollback()
            return {"ok": True, "applied": False, "snapshot": stored, "reason": "duplicate_version"}

        state = conn.execute("SELECT * FROM coverage_state WHERE id=1").fetchone()
        if state and state["generated_at"]:
            try:
                newer = datetime.fromisoformat(snapshot.generated_at)
                current = datetime.fromisoformat(state["generated_at"])
                if newer < current:
                    raise HTTPException(
                        409, f"覆盖快照过期：当前已应用 {state['snapshot_version']}（{state['generated_at']}）")
            except (ValueError, TypeError):
                raise HTTPException(422, "generated_at 必须是 ISO 8601 时间")

        ids = [i.question_id for i in snapshot.items]
        if len(set(ids)) != len(ids):
            raise HTTPException(422, "同一快照内题号重复")
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT id FROM questions WHERE id IN ({placeholders}) AND deleted=0", ids).fetchall() if ids else []
        known = {r["id"] for r in rows}
        unknown = [i for i in ids if i not in known]
        if unknown:
            raise HTTPException(422, {"message": "覆盖快照包含未知或已删除题号，整批未写入",
                                      "unknown_question_ids": unknown})

        now = now_iso()
        for item in snapshot.items:
            conn.execute(
                "UPDATE questions SET rec_count=?, updated_at=? WHERE id=? AND deleted=0",
                (item.recording_count, now, item.question_id),
            )
            conn.execute(
                "INSERT INTO question_coverage(question_id, recording_count, unique_speaker_count, "
                "snapshot_version, updated_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(question_id) DO UPDATE SET recording_count=excluded.recording_count, "
                "unique_speaker_count=excluded.unique_speaker_count, snapshot_version=excluded.snapshot_version, "
                "updated_at=excluded.updated_at",
                (item.question_id, item.recording_count, item.unique_speaker_count,
                 snapshot.snapshot_version, now),
            )
        conn.execute(
            "INSERT INTO coverage_snapshots(snapshot_version, generated_at, payload, created_at) VALUES (?,?,?,?)",
            (snapshot.snapshot_version, snapshot.generated_at,
             json.dumps(payload, ensure_ascii=False), now),
        )
        before_state = {"snapshot_version": state["snapshot_version"] if state else None,
                        "generated_at": state["generated_at"] if state else None}
        conn.execute(
            "UPDATE coverage_state SET snapshot_version=?, generated_at=?, applied_at=? WHERE id=1",
            (snapshot.snapshot_version, snapshot.generated_at, now),
        )
        conn.execute(
            "INSERT INTO run_records(kind, level, detail, created_at) VALUES ('coverage', NULL, ?, ?)",
            (json.dumps({"snapshot_version": snapshot.snapshot_version, "items": len(snapshot.items)},
                        ensure_ascii=False), now),
        )
        db.add_action(conn, actor, "coverage", None, before_state,
                      {"snapshot_version": snapshot.snapshot_version, "items": len(snapshot.items),
                       "generated_at": snapshot.generated_at})
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"ok": True, "applied": True, "updated": len(snapshot.items), "snapshot": payload}


# ── 状态管理与发布（第四/七天任务）──────────────────────────

class StatusBody(BaseModel):
    status: str


@app.post("/api/questions/{qid}/status")
def set_status(qid: str, body: StatusBody,
               authorization: str | None = Header(default=None)):
    actor = security.require_write(authorization)["actor"]
    if body.status not in db.ALLOWED_STATUS:
        raise HTTPException(400, f"非法状态 {body.status}，允许：{', '.join(db.ALLOWED_STATUS)}")
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if row is None or row["deleted"]:
            raise HTTPException(404, f"题目不存在或已删除：{qid}")
        before = db.row_to_item(row)
        allowed = STATUS_FLOW.get(row["status"], set())
        if body.status not in allowed and body.status != row["status"]:
            raise HTTPException(400, f"状态不能从 {row['status']} 变更为 {body.status}（允许：{', '.join(sorted(allowed))}）")
        conn.execute("UPDATE questions SET status=?, version=version+1, updated_at=? WHERE id=?",
                     (body.status, now_iso(), qid))
        after = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        db.add_history(conn, qid, int(after["version"]), after, actor)
        db.add_action(conn, actor, "status", qid, before, after)
        db.add_run(conn, "status", row["level"], {"id": qid, "from": row["status"], "to": body.status})
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "item": after}


def _publish_gate(conn, level, qid):
    """发布前检查：自动校验、统计达标和人工 P0 复核全部通过。"""
    items = fetch_items(conn, level=level)
    target = next((i for i in items if i["id"] == qid), None)
    if target is None:
        raise HTTPException(404, f"题目不存在：{qid}")
    cfg = load_level(level)
    check = validate_item(target, cfg)
    if not check["ok"]:
        raise HTTPException(400, f"题目 {qid} 校验不通过，不能发布：{'；'.join(check['errors'])}")
    s, _ = stats_mod.compute(cfg, items)
    if s["verdict"] != "pass":
        raise HTTPException(400, f"题库整体未达标，不能发布：{'；'.join(s['failed_checks'])}")
    if cfg.get("manual_review_required", True):
        review_gate = manual_review_gate(ROOT, level)
        if not review_gate["ok"]:
            if review_gate["reason"] == "manual_review_missing_or_invalid":
                raise HTTPException(400, f"人工复核门禁未通过：复核文件缺失或无效（{review_gate['review'].get('path')}）")
            if review_gate["reason"] == "review_pending":
                raise HTTPException(400, "人工复核门禁未通过：复核文件仍是 pending/draft，请完成复核并更新状态")
            if review_gate["reason"] == "stale_review":
                raise HTTPException(400, "人工复核门禁未通过：复核文件与当前题库不一致，请重新复核并更新 manual_review.json")
            ids = '、'.join(i.get("id", "?") for i in review_gate["blocking_p0"])
            raise HTTPException(400, f"人工复核门禁未通过：仍有未解决的 P0 问题（{ids}）")
    return target


@app.post("/api/questions/{qid}/publish")
def publish_one(qid: str, authorization: str | None = Header(default=None)):
    actor = security.require_write(authorization)["actor"]
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        if row is None or row["deleted"]:
            raise HTTPException(404, f"题目不存在或已删除：{qid}")
        before = db.row_to_item(row)
        _publish_gate(conn, row["level"], qid)
        conn.execute("UPDATE questions SET status='published', version=version+1, updated_at=? WHERE id=?",
                     (now_iso(), qid))
        after = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
        db.add_history(conn, qid, int(after["version"]), after, actor)
        db.add_action(conn, actor, "publish", qid, before, after)
        db.add_run(conn, "publish", row["level"], {"id": qid, "scope": "single"})
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "message": f"{qid} 已发布", "item": after}


class PublishBody(BaseModel):
    level: int = Field(ge=1, le=9, description="等级 1—9")


@app.post("/api/pipeline/publish")
def publish_level(body: PublishBody, authorization: str | None = Header(default=None)):
    """整级发布：先做题库整体达标检查，通过后把该等级全部 ready/validated/draft 题置为 published；8/9 归一到 7。"""
    actor = security.require_write(authorization)["actor"]
    requested_level = body.level
    level = canonical_level(requested_level)
    conn = db.connect()
    try:
        if not level_has_data(conn, level):
            raise HTTPException(404, f"等级 {level} 题库尚未完成（该等级题库尚未完成，请先导入）")
        items = fetch_items(conn, level=level)
        cfg = load_level(level)
        _, validation, duplicate_ids, _ = validate_bank(items, cfg)
        invalid_ids = [r["item"]["id"] for r in validation if not r["ok"]]
        if invalid_ids or duplicate_ids:
            raise HTTPException(400, {"message": "存在校验失败或重复题号，不能整级发布",
                                      "invalid_question_ids": invalid_ids,
                                      "duplicate_question_ids": duplicate_ids})
        s, _ = stats_mod.compute(cfg, items)
        if s["verdict"] != "pass":
            raise HTTPException(400, f"题库整体未达标，不能发布：{'；'.join(s['failed_checks'])}")
        if cfg.get("manual_review_required", True):
            review_gate = manual_review_gate(ROOT, level)
            if not review_gate["ok"]:
                if review_gate["reason"] == "manual_review_missing_or_invalid":
                    raise HTTPException(400, f"人工复核门禁未通过：复核文件缺失或无效（{review_gate['review'].get('path')}）")
                if review_gate["reason"] == "review_pending":
                    raise HTTPException(400, "人工复核门禁未通过：复核文件仍是 pending/draft，请完成复核并更新状态")
                if review_gate["reason"] == "stale_review":
                    raise HTTPException(400, "人工复核门禁未通过：复核文件与当前题库不一致，请重新复核并更新 manual_review.json")
                ids = '、'.join(i.get("id", "?") for i in review_gate["blocking_p0"])
                raise HTTPException(400, f"人工复核门禁未通过：仍有未解决的 P0 问题（{ids}）")
        publishing = [item for item in items if item["status"] in {"ready", "validated", "draft"}]
        for item in publishing:
            db.add_history(conn, item["id"], int(item["version"]), item, actor)
        cur = conn.execute(
            "UPDATE questions SET status='published', version=version+1, updated_at=? "
            "WHERE level=? AND deleted=0 AND status IN ('ready','validated','draft')",
            (now_iso(), level)).rowcount
        for item in publishing:
            after = db.row_to_item(conn.execute("SELECT * FROM questions WHERE id=?", (item["id"],)).fetchone())
            db.add_history(conn, item["id"], int(after["version"]), after, actor)
        db.add_action(conn, actor, "publish", None,
                      {"level": level, "published_count": 0},
                      {"level": level, "requested_level": requested_level, "published_count": cur})
        db.add_run(conn, "publish", level, {"scope": "level", "requested_level": requested_level, "count": cur})
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, **level_meta(requested_level, level), "published_count": cur,
            "message": f"等级 {level} 已发布 {cur} 题（仅 published 题目可被抽取）"}


# ── 校验 / 统计接入（第三天任务）────────────────────────────

def _save_round(level, kind, payload):
    d = ROOT / "reports" / f"level{level}"
    d.mkdir(parents=True, exist_ok=True)
    fname = d / f"api_{kind}_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.json"
    fname.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return fname


@app.post("/api/pipeline/validate")
def pipeline_validate(level: int = Query(1, ge=1, le=MAX_LEVEL)):
    requested_level = level
    level = canonical_level(level)
    conn = db.connect()
    try:
        items = fetch_items(conn, level=level)
        if not items:
            raise HTTPException(404, f"等级 {level} 题库尚未完成（该等级题库尚未完成，请先导入）")
        cfg = load_level(level)
        _, results, dup_ids, dup_texts = validate_bank(items, cfg)
        bad = [{"id": r["item"]["id"], "text": r["item"]["text"],
                "errors": r["errors"]} for r in results if not r["ok"]]
        payload = {
            "kind": "validate", **level_meta(requested_level, level),
            "run_at": now_iso(), "total": len(items),
            "valid": len(items) - len(bad), "invalid": len(bad),
            "dup_ids": dup_ids, "dup_texts": dup_texts,
            "verdict": "pass" if not bad and not dup_ids else "fail",
            "bad_items": bad,
        }
        fname = _save_round(level, "validate", payload)
        db.add_run(conn, "validate", level, {"verdict": payload["verdict"],
                                             "requested_level": requested_level,
                                             "valid": payload["valid"],
                                             "invalid": payload["invalid"], "file": str(fname)})
    finally:
        conn.close()
    return {**payload, "saved_to": str(fname.relative_to(ROOT))}


@app.post("/api/pipeline/stats")
def pipeline_stats(level: int = Query(1, ge=1, le=MAX_LEVEL)):
    requested_level = level
    level = canonical_level(level)
    conn = db.connect()
    try:
        items = fetch_items(conn, level=level)
        if not items:
            raise HTTPException(404, f"等级 {level} 题库尚未完成（该等级题库尚未完成，请先导入）")
        cfg = load_level(level)
        s, plan = stats_mod.compute(cfg, items)
        payload = {"kind": "stats", **level_meta(requested_level, level), "run_at": now_iso(), **s,
                   "plan": {"suggested_new_items": plan["suggested_new_items"],
                            "uncovered_chars": plan["new_chars"],
                            "uncovered_grammar": plan["new_grammar"]}}
        fname = _save_round(level, "stats", payload)
        db.add_run(conn, "stats", level, {"verdict": s["verdict"],
                                          "requested_level": requested_level, "file": str(fname)})
    finally:
        conn.close()
    return {**payload, "saved_to": str(fname.relative_to(ROOT))}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8001)
