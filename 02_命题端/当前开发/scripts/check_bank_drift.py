# -*- coding: utf-8 -*-
"""对比题库文件与数据库，列出人工核验后需要处理的差异。

用法（项目根目录）：
    python scripts/check_bank_drift.py --level 1
    python scripts/check_bank_drift.py --level 7 --bank banks/level7/final.json --db backend/bank.db
    python scripts/check_bank_drift.py --level 1 --report-only   # 只报告，不因差异退出 1

检查：
- 题库有、数据库没有的题号；
- 数据库有、题库没有的有效题（可能是已删除但未同步的旧题）；
- 题库与数据库题文/拼音内容哈希不一致；
- 已发布但内容已变化的题（应重新走发布门禁）。
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

import db  # noqa: E402
from lib import hanzi_of, load_bank  # noqa: E402
from import_bank import build_tokens  # noqa: E402


def bank_tokens(item):
    text = (item.get("text") or "").strip()
    chars = hanzi_of(text)
    tokens = item.get("tokens")
    if tokens and len(tokens) == len(chars):
        return tokens
    built, _ = build_tokens(text, item.get("pinyin", ""))
    return built


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", type=int, default=1, help="等级 1—9；8/9 按配置合并到 7")
    ap.add_argument("--bank", default=None, help="题库路径；缺省 banks/levelN/final.json")
    ap.add_argument("--db", default=None, help="SQLite 路径；缺省 backend/bank.db 或 BANK_DB")
    ap.add_argument("--report-only", action="store_true", help="有差异也返回 0，仅输出报告")
    args = ap.parse_args()
    if args.level not in range(1, 10):
        ap.error("--level 必须在 1—9 之间")

    level = 7 if args.level in (8, 9) else args.level
    bank_path = Path(args.bank) if args.bank else ROOT / "banks" / f"level{level}" / "final.json"
    if not bank_path.exists():
        print(json.dumps({"ok": False, "error": f"题库不存在：{bank_path}"}, ensure_ascii=False))
        sys.exit(1)
    bank_items = load_bank(str(bank_path))
    bank = {}
    for item in bank_items:
        text = (item.get("text") or "").strip()
        tokens = bank_tokens(item)
        revision = db.content_revision(
            text, [{"c": t.get("c", ""), "py": db.tone3(t.get("py", ""))} for t in tokens])
        bank[item.get("id")] = {"text": text, "tokens": tokens, "content_revision": revision}

    conn = db.connect(args.db)
    try:
        rows = conn.execute("SELECT * FROM questions WHERE level=?", (level,)).fetchall()
    finally:
        conn.close()
    database = {r["id"]: db.row_to_item(r) for r in rows}

    missing_in_db = sorted(set(bank) - set(database))
    extra_active = sorted(k for k, v in database.items() if k not in bank and not v["deleted"])
    extra_deleted = sorted(k for k, v in database.items() if k not in bank and v["deleted"])
    content_mismatch = []
    published_mismatch = []
    for qid in sorted(set(bank) & set(database)):
        if bank[qid]["content_revision"] != database[qid]["content_revision"]:
            content_mismatch.append(qid)
            if database[qid]["status"] == "published":
                published_mismatch.append(qid)

    report = {
        "ok": not (missing_in_db or extra_active or content_mismatch or published_mismatch),
        "level": level,
        "bank": str(bank_path),
        "bank_count": len(bank),
        "db_count": len(database),
        "missing_in_db": missing_in_db,
        "extra_active_in_db": extra_active,
        "extra_deleted_in_db": extra_deleted,
        "content_mismatch": content_mismatch,
        "published_content_mismatch": published_mismatch,
        "next_steps": [
            "missing_in_db：运行 backend/import_bank.py --level N 导入新增题",
            "extra_active_in_db：人工确认后通过 DELETE /api/questions/{id} 软删除，不要直接删库",
            "content_mismatch：运行 backend/import_bank.py --level N 写新版本并保留录音计数",
            "published_content_mismatch：导入后状态会降为 ready，必须重新校验/统计/发布",
        ],
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report["ok"] and not args.report_only:
        sys.exit(1)


if __name__ == "__main__":
    main()
