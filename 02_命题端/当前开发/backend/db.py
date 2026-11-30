# -*- coding: utf-8 -*-
"""SQLite 数据库公共层：连接、建表、读写辅助。

数据库文件：backend/bank.db（可用 init_db.py 重建，已加入 .gitignore 的 *.db）。
2026-11-26 起增加：行版本、软删除、题目历史、操作审计、幂等键、覆盖状态。
旧 bank.db 通过 init_schema 自动增量迁移，无需删库。
"""
import json
import os
import sqlite3
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("BANK_DB", str(BACKEND_DIR / "bank.db")))
CN_TZ = timezone(timedelta(hours=8))

SCHEMA = """
CREATE TABLE IF NOT EXISTS questions (
    id               TEXT PRIMARY KEY,
    level            INTEGER NOT NULL,
    text             TEXT NOT NULL,
    tokens           TEXT NOT NULL,              -- JSON: [{"c":"我","py":"wo3"}, ...]
    grammar          TEXT NOT NULL,              -- JSON: ["G1-04", ...]
    status           TEXT NOT NULL DEFAULT 'ready',
    rec_count        INTEGER NOT NULL DEFAULT 0,
    last_selected_at TEXT,                      -- ISO 时间，未抽取过为 NULL
    question_version TEXT NOT NULL DEFAULT '1',
    content_revision TEXT,
    version          INTEGER NOT NULL DEFAULT 1, -- 管理写入的乐观锁版本
    deleted          INTEGER NOT NULL DEFAULT 0, -- 软删除
    target_recordings INTEGER,                   -- NULL 表示目标未确认
    source           TEXT,                       -- manual / import / bank
    created_at       TEXT,
    updated_at       TEXT
);

CREATE TABLE IF NOT EXISTS run_records (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,                    -- import / validate / stats / publish / draw
    level      INTEGER,
    detail     TEXT,                             -- JSON 摘要
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recording_events (
    recording_id TEXT PRIMARY KEY,
    question_id TEXT NOT NULL,
    speaker_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coverage_snapshots (
    snapshot_version TEXT PRIMARY KEY,
    generated_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS question_coverage (
    question_id TEXT PRIMARY KEY,
    recording_count INTEGER NOT NULL DEFAULT 0,
    unique_speaker_count INTEGER NOT NULL DEFAULT 0,
    snapshot_version TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coverage_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    snapshot_version TEXT,
    generated_at TEXT,
    applied_at TEXT
);

CREATE TABLE IF NOT EXISTS question_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    question_id TEXT NOT NULL,
    version     INTEGER NOT NULL,
    body        TEXT NOT NULL,
    actor       TEXT,
    created_at  TEXT NOT NULL,
    UNIQUE(question_id, version)
);

CREATE TABLE IF NOT EXISTS question_actions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,                   -- create/update/delete/restore/import/status/publish/coverage/undo
    question_id TEXT,
    before      TEXT,
    after       TEXT,
    created_at  TEXT NOT NULL,
    undone      INTEGER NOT NULL DEFAULT 0,
    undo_of     INTEGER
);

CREATE TABLE IF NOT EXISTS idempotency_keys (
    actor        TEXT NOT NULL,
    key          TEXT NOT NULL,
    method       TEXT NOT NULL,
    path         TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status       INTEGER NOT NULL DEFAULT 0,
    response     TEXT,
    created_at   TEXT NOT NULL,
    PRIMARY KEY(actor, key)
);

CREATE INDEX IF NOT EXISTS idx_questions_level ON questions(level);
CREATE INDEX IF NOT EXISTS idx_questions_status ON questions(status);
CREATE INDEX IF NOT EXISTS idx_questions_deleted ON questions(deleted);
CREATE INDEX IF NOT EXISTS idx_history_qid ON question_history(question_id);
CREATE INDEX IF NOT EXISTS idx_actions_qid ON question_actions(question_id);
"""

ALLOWED_STATUS = ["draft", "validated", "rejected", "ready", "published"]

# 旧库缺少的列：列名 → 增量迁移 DDL
MIGRATION_COLUMNS = {
    "question_version": "TEXT NOT NULL DEFAULT '1'",
    "content_revision": "TEXT",
    "version": "INTEGER NOT NULL DEFAULT 1",
    "deleted": "INTEGER NOT NULL DEFAULT 0",
    "target_recordings": "INTEGER",
    "source": "TEXT",
    "created_at": "TEXT",
    "updated_at": "TEXT",
}


def now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


def connect(db_path=None):
    conn = sqlite3.connect(str(db_path or DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA journal_mode=WAL")
    except sqlite3.DatabaseError:
        pass
    init_schema(conn)
    return conn


def init_schema(conn):
    conn.executescript(SCHEMA)
    # 兼容已存在的 bank.db：统一契约字段采用增量迁移，不要求用户删除数据库。
    columns = {r[1] for r in conn.execute("PRAGMA table_info(questions)")}
    for name, ddl in MIGRATION_COLUMNS.items():
        if name not in columns:
            conn.execute(f"ALTER TABLE questions ADD COLUMN {name} {ddl}")
    # 补默认时间，便于历史与导出排序；不覆盖已有值。只有确实存在 NULL 时才写。
    if conn.execute("SELECT 1 FROM questions WHERE created_at IS NULL LIMIT 1").fetchone():
        conn.execute("UPDATE questions SET created_at=COALESCE(created_at, updated_at, ?) WHERE created_at IS NULL",
                     (now_iso(),))
    if conn.execute("SELECT 1 FROM questions WHERE updated_at IS NULL LIMIT 1").fetchone():
        conn.execute("UPDATE questions SET updated_at=COALESCE(updated_at, created_at, ?) WHERE updated_at IS NULL",
                     (now_iso(),))
    if not conn.execute("SELECT 1 FROM coverage_state WHERE id=1").fetchone():
        conn.execute("INSERT INTO coverage_state(id) VALUES (1)")
    conn.commit()


def row_to_item(row) -> dict:
    """把数据库行还原为统一字段的题目对象。"""
    raw_tokens = json.loads(row["tokens"])
    text = row["text"]
    cursor = 0
    tokens = []
    for token in raw_tokens:
        char = token.get("c", "")
        pos = text.find(char, cursor)
        if pos < 0:
            pos = None
        else:
            cursor = pos + len(char)
        display_py = token.get("display_py") or token.get("py", "")
        tokens.append({
            "c": char,
            "py": tone3(display_py),
            "display_py": display_py,
            "display_start": pos,
        })
    revision = row["content_revision"] if "content_revision" in row.keys() else None
    if not revision:
        revision = content_revision(text, tokens)
    version = row["question_version"] if "question_version" in row.keys() else "1"
    keys = row.keys()
    return {
        "id": row["id"],
        "question_id": row["id"],
        "question_version": version,
        "content_revision": revision,
        "level": row["level"],
        "text": text,
        "display_text": text,
        "tokens": tokens,
        "grammar": json.loads(row["grammar"]),
        "status": row["status"],
        "rec_count": row["rec_count"],
        "last_selected_at": row["last_selected_at"],
        "version": row["version"] if "version" in keys else 1,
        "deleted": bool(row["deleted"]) if "deleted" in keys else False,
        "target_recordings": row["target_recordings"] if "target_recordings" in keys else None,
        "source": row["source"] if "source" in keys else None,
        "created_at": row["created_at"] if "created_at" in keys else None,
        "updated_at": row["updated_at"] if "updated_at" in keys else None,
    }


def tone3(value: str) -> str:
    """将常见带调拼音转为总仓库约定的小写数字声调格式。"""
    tone_map = {
        "ā": "a1", "á": "a2", "ǎ": "a3", "à": "a4",
        "ē": "e1", "é": "e2", "ě": "e3", "è": "e4",
        "ī": "i1", "í": "i2", "ǐ": "i3", "ì": "i4",
        "ō": "o1", "ó": "o2", "ǒ": "o3", "ò": "o4",
        "ū": "u1", "ú": "u2", "ǔ": "u3", "ù": "u4",
        "ǖ": "v1", "ǘ": "v2", "ǚ": "v3", "ǜ": "v4",
    }
    out, tone = [], ""
    for ch in (value or "").lower():
        if ch in tone_map:
            base = tone_map[ch]
            out.append(base[0])
            tone = base[1]
        elif ch == "ü":
            out.append("v")
        else:
            out.append(ch)
    normalized = "".join(out)
    if normalized and not normalized[-1].isdigit():
        normalized += tone or "5"
    return normalized


def content_revision(text: str, tokens: list[dict]) -> str:
    payload = text + "\n" + " ".join(f"{t['c']}:{t['py']}" for t in tokens)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def item_to_row(item: dict):
    return (
        item["id"], item["level"], item["text"],
        json.dumps(item["tokens"], ensure_ascii=False),
        json.dumps(item["grammar"], ensure_ascii=False),
        item.get("status", "ready"),
        int(item.get("rec_count", 0)),
        item.get("last_selected_at"),
        item.get("question_version", "1"),
        item.get("content_revision"),
    )


def add_run(conn, kind: str, level=None, detail=None):
    conn.execute(
        "INSERT INTO run_records (kind, level, detail, created_at) VALUES (?, ?, ?, ?)",
        (kind, level, json.dumps(detail, ensure_ascii=False) if detail is not None else None,
         now_iso()),
    )
    conn.commit()


def add_history(conn, question_id: str, version: int, body: dict, actor: str = "local-dev"):
    """保存某个版本的完整题目正文；重复版本忽略，保证不可变快照。"""
    conn.execute(
        "INSERT OR IGNORE INTO question_history(question_id, version, body, actor, created_at) "
        "VALUES (?,?,?,?,?)",
        (question_id, version, json.dumps(body, ensure_ascii=False), actor, now_iso()),
    )


def add_action(conn, actor: str, action: str, question_id: str | None,
               before: dict | None = None, after: dict | None = None,
               undo_of: int | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO question_actions(actor, action, question_id, before, after, created_at, undo_of) "
        "VALUES (?,?,?,?,?,?,?)",
        (actor, action, question_id,
         json.dumps(before, ensure_ascii=False) if before is not None else None,
         json.dumps(after, ensure_ascii=False) if after is not None else None,
         now_iso(), undo_of),
    )
    return cur.lastrowid


def get_question_row(conn, question_id: str, include_deleted: bool = True):
    sql = "SELECT * FROM questions WHERE id=?"
    if not include_deleted:
        sql += " AND deleted=0"
    return conn.execute(sql, (question_id,)).fetchone()
