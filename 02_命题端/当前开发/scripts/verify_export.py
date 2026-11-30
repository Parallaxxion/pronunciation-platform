# -*- coding: utf-8 -*-
"""校验命题端导出 ZIP：成员、SHA-256、题数、必填字段、题号唯一。

用法（项目根目录）：
    python scripts/verify_export.py reports/proposition-export-L1-20261126.zip
    python scripts/verify_export.py export.zip --level 1
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("zip_path")
    ap.add_argument("--level", type=int, default=None, help="期望导出的等级；可选")
    args = ap.parse_args()
    path = Path(args.zip_path)
    if not path.exists():
        print(json.dumps({"ok": False, "error": f"文件不存在：{path}"}, ensure_ascii=False))
        sys.exit(1)
    try:
        import exporting  # noqa: E402
        summary = exporting.verify_zip(str(path), expected_level=args.level)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        sys.exit(1)
    manifest = summary.get("manifest", {})
    print(json.dumps({
        "ok": True,
        "zip": str(path),
        "question_count": summary["question_count"],
        "coverage_items": summary["coverage_items"],
        "level": manifest.get("level"),
        "generated_at": manifest.get("generated_at"),
        "schema": manifest.get("export_schema"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
