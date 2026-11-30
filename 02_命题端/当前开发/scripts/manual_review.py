# -*- coding: utf-8 -*-
"""人工复核结果读取与发布门禁。

人工语义问题无法由正则校验完全覆盖，因此发布前必须读取
reports/levelN/manual_review.json，并确认所有 P0 问题均已解决。
"""
import json
import hashlib
from pathlib import Path


def review_path(root: Path, level: int) -> Path:
    return root / "reports" / f"level{level}" / "manual_review.json"


def bank_path(root: Path, level: int) -> Path:
    return root / "banks" / f"level{level}" / "final.json"


def bank_sha256(root: Path, level: int) -> str | None:
    path = bank_path(root, level)
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def bank_hash_matches(root: Path, level: int, expected: str) -> bool:
    """Git checkout may change LF/CRLF; tolerate only this byte-level difference.

    Older review stamps were produced on Windows. Keep their original evidence,
    and never normalize JSON fields, spaces, or ordering to manufacture a match.
    """
    try:
        raw = bank_path(root, level).read_bytes()
    except OSError:
        return False
    lf = raw.replace(b"\r\n", b"\n")
    return expected in {
        hashlib.sha256(candidate).hexdigest()
        for candidate in (raw, lf, lf.replace(b"\n", b"\r\n"))
    }


def load_review(root: Path, level: int) -> dict:
    path = review_path(root, level)
    if not path.exists():
        return {
            "level": level,
            "status": "missing",
            "issues": [],
            "path": str(path),
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "level": level,
            "status": "invalid",
            "issues": [],
            "path": str(path),
            "error": str(exc),
        }
    data.setdefault("level", level)
    data.setdefault("issues", [])
    data["path"] = str(path)
    return data


def blocking_p0(review: dict) -> list[dict]:
    """返回仍未 resolved 的 P0 问题。缺失/无效复核文件由调用方单独处理。"""
    return [
        issue for issue in review.get("issues", [])
        if issue.get("severity") == "P0" and issue.get("status") != "resolved"
    ]


def manual_review_gate(root: Path, level: int) -> dict:
    review = load_review(root, level)
    if review.get("status") in {"missing", "invalid"}:
        return {
            "ok": False,
            "reason": "manual_review_missing_or_invalid",
            "review": review,
            "blocking_p0": [],
        }
    if review.get("status") in {"pending", "draft"}:
        return {
            "ok": False,
            "reason": "review_pending",
            "review": review,
            "blocking_p0": [],
        }
    expected = review.get("bank_sha256")
    if expected:
        actual = bank_sha256(root, level)
        if not bank_hash_matches(root, level, expected):
            return {
                "ok": False,
                "reason": "stale_review",
                "review": review,
                "blocking_p0": [],
                "bank_sha256_expected": expected,
                "bank_sha256_actual": actual,
            }
    blocking = blocking_p0(review)
    return {
        "ok": not blocking,
        "reason": "pass" if not blocking else "unresolved_p0",
        "review": review,
        "blocking_p0": blocking,
    }
