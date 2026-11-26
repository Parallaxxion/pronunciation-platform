# -*- coding: utf-8 -*-
"""导出命题端题库与覆盖快照（不含音频/诊断）。

用法（项目根目录）：
    python scripts/export_bank.py --level 1
    python scripts/export_bank.py --level 7 --out reports/level7/proposition-export.zip
    python scripts/export_bank.py            # 导出全部等级

输出 ZIP 结构见 backend/exporting.py；可用 scripts/verify_export.py 校验。
"""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", type=int, default=None, help="等级 1—9；8/9 合并到 7；缺省导出全部")
    ap.add_argument("--out", default=None, help="输出 ZIP 路径；缺省写到 reports/")
    ap.add_argument("--db", default=None, help="指定 SQLite 文件；缺省 backend/bank.db 或 BANK_DB")
    args = ap.parse_args()
    if args.level is not None and args.level not in range(1, 10):
        ap.error("--level 必须在 1—9 之间")
    if args.db:
        os.environ["BANK_DB"] = str(Path(args.db).resolve())

    level = args.level
    if level in (8, 9):
        level = 7
    import exporting  # noqa: E402  （必须在设置 BANK_DB 之后导入）

    data, manifest = exporting.build_questions_zip(level)
    if args.out:
        out = Path(args.out)
    else:
        name = f"proposition-export-L{level or 'all'}-{manifest['generated_at'][:10].replace('-', '')}.zip"
        out = ROOT / "reports" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    print(json.dumps({
        "ok": True,
        "out": str(out),
        "level": level,
        "question_count": manifest["question_count"],
        "coverage_items": manifest["coverage_items"],
        "bytes": len(data),
    }, ensure_ascii=False, indent=2))
    print("校验命令：python scripts/verify_export.py " + str(out))


if __name__ == "__main__":
    main()
