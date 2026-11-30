# -*- coding: utf-8 -*-
"""命题端导出：只导出题库与覆盖快照，不含录音/诊断（那属于管理端）。

ZIP 结构：
    questions.jsonl   每题一行，含 question_id/version/content_revision/text/tokens/grammar/status/rec_count/target
    coverage.json     最近一次已应用覆盖快照与逐题覆盖
    manifest.json     生成时间、等级、题数、文件哈希、字段说明
    SHA256SUMS        供离线校验
"""
import hashlib
import io
import json
import zipfile
from datetime import datetime, timedelta, timezone

import db

CN_TZ = timezone(timedelta(hours=8))


def _now() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def collect_questions(conn, level: int | None = None) -> list[dict]:
    sql = "SELECT * FROM questions WHERE deleted=0"
    args = []
    if level is not None:
        sql += " AND level=?"
        args.append(level)
    sql += " ORDER BY level, id"
    return [db.row_to_item(r) for r in conn.execute(sql, args)]


def build_questions_zip(level: int | None = None) -> tuple[bytes, dict]:
    conn = db.connect()
    try:
        items = collect_questions(conn, level)
        state = conn.execute("SELECT * FROM coverage_state WHERE id=1").fetchone()
        coverage_rows = conn.execute(
            "SELECT * FROM question_coverage ORDER BY question_id").fetchall()
    finally:
        conn.close()

    jsonl_lines = []
    for item in items:
        jsonl_lines.append(json.dumps({
            "question_id": item["question_id"],
            "question_version": item["question_version"],
            "content_revision": item["content_revision"],
            "level": item["level"],
            "text": item["display_text"],
            "tokens": item["tokens"],
            "grammar": item["grammar"],
            "status": item["status"],
            "rec_count": item["rec_count"],
            "target_recordings": item["target_recordings"],
            "gap": (max(0, item["target_recordings"] - item["rec_count"])
                    if item["target_recordings"] is not None else None),
        }, ensure_ascii=False))
    questions_bytes = ("\n".join(jsonl_lines) + ("\n" if jsonl_lines else "")).encode("utf-8")

    item_ids = {i["question_id"] for i in items}
    coverage = {
        "snapshot_version": state["snapshot_version"] if state else None,
        "generated_at": state["generated_at"] if state else None,
        "applied_at": state["applied_at"] if state else None,
        "items": [
            {
                "question_id": r["question_id"],
                "recording_count": r["recording_count"],
                "unique_speaker_count": r["unique_speaker_count"],
                "snapshot_version": r["snapshot_version"],
                "updated_at": r["updated_at"],
            }
            for r in coverage_rows
            if level is None or r["question_id"] in item_ids
        ],
    }
    coverage_bytes = json.dumps(coverage, ensure_ascii=False, indent=2).encode("utf-8")

    manifest = {
        "export_schema": "proposition-export-v1",
        "generated_at": _now(),
        "level": level,
        "question_count": len(items),
        "coverage_items": len(coverage["items"]),
        "files": {
            "questions.jsonl": {"sha256": _sha256(questions_bytes), "bytes": len(questions_bytes)},
            "coverage.json": {"sha256": _sha256(coverage_bytes), "bytes": len(coverage_bytes)},
        },
        "notes": "questions.jsonl 为机器可读主清单；不含音频与诊断，录音导出由管理端负责。",
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    sums = (
        f"{_sha256(questions_bytes)}  questions.jsonl\n"
        f"{_sha256(coverage_bytes)}  coverage.json\n"
        f"{_sha256(manifest_bytes)}  manifest.json\n"
    ).encode("utf-8")

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("questions.jsonl", questions_bytes)
        zf.writestr("coverage.json", coverage_bytes)
        zf.writestr("manifest.json", manifest_bytes)
        zf.writestr("SHA256SUMS", sums)
    return out.getvalue(), manifest


def verify_zip(path: str, expected_level: int | None = None) -> dict:
    """校验导出包：成员、哈希、行数、必填字段。返回摘要，失败抛 ValueError。"""
    result = {"ok": False, "errors": [], "question_count": 0}
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        required = {"questions.jsonl", "coverage.json", "manifest.json", "SHA256SUMS"}
        missing = required - names
        if missing:
            raise ValueError(f"导出包缺少文件：{sorted(missing)}")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        questions_bytes = zf.read("questions.jsonl")
        coverage_bytes = zf.read("coverage.json")
        if _sha256(questions_bytes) != manifest["files"]["questions.jsonl"]["sha256"]:
            raise ValueError("questions.jsonl 哈希与 manifest 不一致")
        if _sha256(coverage_bytes) != manifest["files"]["coverage.json"]["sha256"]:
            raise ValueError("coverage.json 哈希与 manifest 不一致")
        if manifest.get("question_count") != len(questions_bytes.splitlines()):
            raise ValueError("manifest 题数与 questions.jsonl 行数不一致")
        if expected_level is not None and manifest.get("level") != expected_level:
            raise ValueError(f"导出等级 {manifest.get('level')} 与期望 {expected_level} 不一致")
        seen = set()
        for no, line in enumerate(questions_bytes.decode("utf-8").splitlines(), 1):
            if not line.strip():
                continue
            item = json.loads(line)
            for key in ("question_id", "question_version", "content_revision", "level",
                        "text", "tokens", "grammar", "status", "rec_count"):
                if key not in item:
                    raise ValueError(f"questions.jsonl 第 {no} 行缺少字段 {key}")
            if item["question_id"] in seen:
                raise ValueError(f"questions.jsonl 题目编号重复：{item['question_id']}")
            seen.add(item["question_id"])
        result.update({
            "ok": True,
            "question_count": len(seen),
            "coverage_items": len(json.loads(coverage_bytes.decode("utf-8")).get("items", [])),
            "manifest": manifest,
        })
    return result
