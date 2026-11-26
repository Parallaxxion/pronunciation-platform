# -*- coding: utf-8 -*-
"""检查命题端本机环境：数据库是否有题、后端是否启动、接口是否能返回题库。

用法（项目根目录）：
    python scripts/check_env.py
    python scripts/check_env.py --base http://127.0.0.1:8001 --db backend/bank.db
"""
import argparse
import json
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def get_json(base: str, path: str, timeout: float = 3.0):
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=timeout) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8001")
    ap.add_argument("--db", default=None, help="SQLite 路径；缺省 backend/bank.db")
    args = ap.parse_args()
    db_path = Path(args.db).resolve() if args.db else ROOT / "backend" / "bank.db"

    result = {"ok": False, "db": str(db_path), "checks": {}, "hints": []}
    if not db_path.exists():
        result["checks"]["db_exists"] = False
        result["hints"].append("数据库不存在：运行 python scripts/bootstrap_db.py")
    else:
        conn = sqlite3.connect(str(db_path))
        try:
            total = conn.execute("SELECT COUNT(*) FROM questions WHERE deleted=0").fetchone()[0]
            counts = {r[0]: r[1] for r in conn.execute(
                "SELECT level, COUNT(*) FROM questions WHERE deleted=0 GROUP BY level ORDER BY level")}
        finally:
            conn.close()
        result["checks"]["db_exists"] = True
        result["checks"]["questions_total"] = total
        result["checks"]["by_level"] = counts
        if total == 0:
            result["hints"].append("数据库 0 题：运行 python scripts/bootstrap_db.py")

    try:
        status, health = get_json(args.base, "/healthz")
        result["checks"]["backend"] = {"status": status, "version": health.get("version")}
        status, levels = get_json(args.base, "/api/levels")
        result["checks"]["levels"] = {
            str(x["level"]): {"status": x.get("status"), "question_count": x.get("question_count")}
            for x in levels.get("items", [])
        }
        status, q1 = get_json(args.base, "/api/questions?level=1")
        result["checks"]["level1_total"] = q1.get("total")
        if not q1.get("total"):
            result["hints"].append("接口 level=1 返回 0 题：确认导入命令和后端 --db 指向同一个数据库")
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        result["checks"]["backend"] = {"error": str(exc)}
        result["hints"].append("后端未启动或端口不对：先运行 .\\run.ps1，默认 8001")

    result["ok"] = (
        result["checks"].get("db_exists")
        and result["checks"].get("questions_total", 0) > 0
        and isinstance(result["checks"].get("backend"), dict)
        and "error" not in result["checks"]["backend"]
        and result["checks"].get("level1_total", 0) > 0
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["ok"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
