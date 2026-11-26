# -*- coding: utf-8 -*-
"""首次启动/换机时初始化数据库，并导入 1—7 级现有题库。

用法（项目根目录）：
    python scripts/bootstrap_db.py                 # 建库并导入 1—7 级
    python scripts/bootstrap_db.py --levels 1-3     # 只导入 1—3 级
    python scripts/bootstrap_db.py --db backend/bank.db
    python scripts/bootstrap_db.py --reset          # 清空重建（会丢历史/录音计数，仅测试环境）

默认是“增量初始化”：库不存在就建，题已存在则按 import_bank 的安全更新规则处理，
不会清空 rec_count、历史、审计和覆盖快照。
"""
import argparse
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def parse_levels(value: str) -> list[int]:
    if "-" in value:
        start, end = value.split("-", 1)
        return list(range(int(start), int(end) + 1))
    return [int(x) for x in value.split(",") if x.strip()]


def run(cmd: list[str]):
    print("[bootstrap] " + " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None, help="SQLite 路径；缺省 backend/bank.db")
    ap.add_argument("--levels", default="1-7", help="要导入的等级，例如 1-7 或 1,2,7")
    ap.add_argument("--reset", action="store_true", help="清空重建（会丢历史/录音计数，仅测试环境）")
    args = ap.parse_args()
    levels = parse_levels(args.levels)
    db_path = Path(args.db).resolve() if args.db else ROOT / "backend" / "bank.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    init_cmd = [sys.executable, "backend/init_db.py", "--db", str(db_path)]
    if args.reset:
        init_cmd.append("--reset")
    run(init_cmd)

    imported = []
    missing = []
    for level in levels:
        bank = ROOT / "banks" / f"level{level}" / "final.json"
        if not bank.exists():
            missing.append(level)
            print(f"[bootstrap] 跳过 {level} 级：题库不存在 {bank}", flush=True)
            continue
        run([sys.executable, "backend/import_bank.py", "--db", str(db_path),
             "--level", str(level), "--bank", str(bank)])
        imported.append(level)

    conn = sqlite3.connect(str(db_path))
    try:
        total = conn.execute("SELECT COUNT(*) FROM questions WHERE deleted=0").fetchone()[0]
        counts = {r[0]: r[1] for r in conn.execute(
            "SELECT level, COUNT(*) FROM questions WHERE deleted=0 GROUP BY level ORDER BY level")}
    finally:
        conn.close()
    summary = {
        "ok": total > 0,
        "db": str(db_path),
        "levels_imported": imported,
        "levels_missing": missing,
        "questions_total": total,
        "by_level": counts,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if total == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
