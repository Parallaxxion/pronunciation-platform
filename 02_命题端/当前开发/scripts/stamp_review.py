# -*- coding: utf-8 -*-
"""把当前题库哈希写入人工复核文件，防止题库更新后用旧复核结论发布。

用法（项目根目录）：
    python scripts/stamp_review.py --level 1
    python scripts/stamp_review.py --level 1 --review reports/level1/manual_review.json
    python scripts/stamp_review.py --level 1 --dry-run

说明：
- 更新 bank_sha256、bank_path、stamped_at，并重算已有的 p0_open/p1_open/p2_open 汇总。
- 不改动 issues 和 status，不代替人工复核或关闭问题。
- 发布门禁读取到 bank_sha256 时会与 banks/levelN/final.json 的实际哈希比较；
  不一致则拒绝发布，提示重新复核。
- 复核文件不存在时会创建最小骨架，仍需人工填写 issues。
"""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CN = timezone(timedelta(hours=8))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--level", type=int, required=True, help="等级 1—9")
    ap.add_argument("--review", default=None, help="复核文件；缺省 reports/levelN/manual_review.json")
    ap.add_argument("--bank", default=None, help="题库文件；缺省 banks/levelN/final.json")
    ap.add_argument("--create", action="store_true", help="复核文件不存在时创建 pending 骨架")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.level not in range(1, 10):
        ap.error("--level 必须在 1—9 之间")
    bank = Path(args.bank) if args.bank else ROOT / "banks" / f"level{args.level}" / "final.json"
    review = Path(args.review) if args.review else ROOT / "reports" / f"level{args.level}" / "manual_review.json"
    if not bank.exists():
        print(json.dumps({"ok": False, "error": f"题库不存在：{bank}"}, ensure_ascii=False))
        sys.exit(1)
    digest = hashlib.sha256(bank.read_bytes()).hexdigest()
    if review.exists():
        try:
            data = json.loads(review.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(json.dumps({"ok": False, "error": f"复核文件不是合法 JSON：{exc}"}, ensure_ascii=False))
            sys.exit(1)
    elif args.create:
        data = {"level": args.level, "status": "pending", "issues": []}
    else:
        print(json.dumps({"ok": False, "error": f"复核文件不存在：{review}；如确需新建骨架请加 --create"},
                         ensure_ascii=False))
        sys.exit(1)
    data.setdefault("level", args.level)
    data.setdefault("issues", [])
    for severity in ("P0", "P1", "P2"):
        field = severity.lower() + "_open"
        if field in data:
            data[field] = sum(1 for issue in data["issues"]
                              if issue.get("severity") == severity and issue.get("status") != "resolved")
    data["bank_sha256"] = digest
    data["bank_path"] = str(bank.relative_to(ROOT)) if bank.is_relative_to(ROOT) else str(bank)
    data["stamped_at"] = datetime.now(CN).isoformat(timespec="seconds")
    if not args.dry_run:
        review.parent.mkdir(parents=True, exist_ok=True)
        review.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "ok": True,
        "dry_run": args.dry_run,
        "review": str(review),
        "bank": str(bank),
        "bank_sha256": digest,
        "issues": len(data.get("issues", [])),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
