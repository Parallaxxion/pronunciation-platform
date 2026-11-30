# -*- coding: utf-8 -*-
"""命题端管理接口回归（2026-11-26）。

覆盖：服务令牌/只读令牌、题目 CRUD、软删除恢复、历史与快照、批量导入、
版本冲突、Idempotency-Key、覆盖写回、统计、导出与校验、审计与撤销。

用法（项目根目录）：
    python backend/test_management.py
    python backend/test_management.py --base http://127.0.0.1:8001 --skip-server

默认自动拉起独立测试库（临时目录）与 8019 端口，不修改 bank.db。
"""
import argparse
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(BACKEND))

import exporting  # noqa: E402

SERVICE_TOKEN = "test-service-token-0123456789"
READER_TOKEN = "test-reader-token-0123456789"
PASS, FAIL = [], []


def check(name, condition, detail=""):
    if condition:
        PASS.append(name)
        print(f"  PASS {name}")
    else:
        FAIL.append(name)
        print(f"  FAIL {name}  {detail}")


def req(base, method, path, body=None, token=None, key=None):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if key:
        headers["Idempotency-Key"] = key
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            ctype = response.headers.get("Content-Type", "")
            if "application/zip" in ctype:
                return response.status, raw
            return response.status, json.loads(raw.decode("utf-8")) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw.decode("utf-8"))
        except Exception:
            return exc.code, raw.decode("utf-8", errors="replace")


def start_server():
    # 默认在仓库内 .test_tmp 建临时库，避免某些受限环境无法写系统 Temp。
    # 注意：不新建子目录，直接使用唯一文件名，规避 Windows 沙箱对新建目录的 ACL 限制。
    tmp = Path(os.environ.get("PROP_TEST_TMP", str(ROOT / ".test_tmp")))
    tmp.mkdir(parents=True, exist_ok=True)
    stamp = f"{os.getpid()}_{int(time.time() * 1000)}"
    db_path = tmp / f"bank_{stamp}.db"
    env = dict(os.environ, BANK_DB=str(db_path), PYTHONUTF8="1",
               PROPOSITION_SERVICE_TOKEN=SERVICE_TOKEN, PROPOSITION_READER_TOKEN=READER_TOKEN,
               CORS_ORIGINS="*")
    subprocess.run([sys.executable, "backend/init_db.py", "--db", str(db_path)],
                   cwd=str(ROOT), check=True, stdout=subprocess.DEVNULL, env=env)
    subprocess.run([sys.executable, "backend/import_bank.py", "--db", str(db_path), "--level", "1"],
                   cwd=str(ROOT), check=True, stdout=subprocess.DEVNULL, env=env)
    port = 8019
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(80):
        try:
            urllib.request.urlopen(base + "/healthz", timeout=1)
            return base, server, tmp, db_path
        except Exception:
            time.sleep(0.5)
    server.kill()
    for suffix in ("", "-wal", "-shm"):
        Path(str(db_path) + suffix).unlink(missing_ok=True)
    raise RuntimeError("命题后端未能启动")


def token_body(qid, text, target=None, status="draft"):
    chars = [c for c in text if "\u4e00" <= c <= "\u9fff"]
    return {
        "question_id": qid,
        "level": 1,
        "text": text,
        "tokens": [{"c": c, "py": "wo3"} for c in chars],
        "grammar": ["G1-04"],
        "status": status,
        "target_recordings": target,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=None)
    ap.add_argument("--skip-server", action="store_true")
    args = ap.parse_args()
    server = None
    tmp = None
    db_path = None
    if args.base:
        base = args.base.rstrip("/")
        tmp = Path(os.environ.get("PROP_TEST_TMP", str(ROOT / ".test_tmp")))
        tmp.mkdir(parents=True, exist_ok=True)
    else:
        base, server, tmp, db_path = start_server()
    created_ids = []
    try:
        print("=== 1. 服务信息与权限边界 ===")
        st, info = req(base, "GET", "/")
        check("服务信息返回 200", st == 200 and info.get("service"), f"{st} {info}")
        check("认证已启用", info.get("auth_enabled") is True, str(info))
        base_count = info.get("questions_total")
        check("一级题库已导入", isinstance(base_count, int) and base_count > 0, str(base_count))
        st, _ = req(base, "GET", "/api/questions?level=1")
        check("读取题库不要求令牌", st == 200, str(st))
        st, _ = req(base, "POST", "/api/questions", token_body("L1-NOAUTH", "我没有令牌"))
        check("未授权写入 → 401", st == 401, str(st))
        st, _ = req(base, "POST", "/api/questions", token_body("L1-READER", "只读令牌"),
                    token=READER_TOKEN, key="reader-key-0001")
        check("只读令牌写入 → 403", st == 403, str(st))
        st, _ = req(base, "GET", "/api/questions?level=1", token=READER_TOKEN)
        check("只读令牌可读", st == 200, str(st))

        print("=== 2. 新增、幂等与重复键 ===")
        body = token_body("L1-T001", "我学习中文", target=5)
        st, _ = req(base, "POST", "/api/questions", body, token=SERVICE_TOKEN)
        check("缺少 Idempotency-Key → 422", st == 422, str(st))
        st, first = req(base, "POST", "/api/questions", body, token=SERVICE_TOKEN, key="create-key-0001")
        check("新增题目 → 201", st == 201 and first["item"]["question_id"] == "L1-T001", f"{st} {first}")
        created_ids.append("L1-T001")
        st, replay = req(base, "POST", "/api/questions", body, token=SERVICE_TOKEN, key="create-key-0001")
        check("同键同请求重放 → 201 且同一题", st == 201 and replay["item"]["question_id"] == "L1-T001", f"{st}")
        st, conflict = req(base, "POST", "/api/questions", token_body("L1-T001", "不同内容"),
                           token=SERVICE_TOKEN, key="create-key-0001")
        check("同键不同请求 → 409", st == 409, f"{st} {conflict}")
        st, dup = req(base, "POST", "/api/questions", token_body("L1-T001", "我学习中文"),
                      token=SERVICE_TOKEN, key="create-key-0002")
        check("重复编号 → 409", st == 409, f"{st} {dup}")

        print("=== 3. 版本冲突、编辑与历史 ===")
        st, item = req(base, "GET", "/api/questions/L1-T001")
        check("新增后版本为 1", st == 200 and item["version"] == 1, f"{st} {item}")
        update = {"expected_version": 1, "text": "我学习中文。",
                  "tokens": [{"c": c, "py": "wo3"} for c in "我学习中文"],
                  "grammar": ["G1-04"]}
        st, _ = req(base, "PUT", "/api/questions/L1-T001", {"expected_version": 999, "text": "冲突"},
                    token=SERVICE_TOKEN, key="update-key-0001")
        check("旧版本编辑 → 409", st == 409, str(st))
        st, updated = req(base, "PUT", "/api/questions/L1-T001", update,
                          token=SERVICE_TOKEN, key="update-key-0002")
        check("正确版本编辑 → 200 且版本 2", st == 200 and updated["item"]["version"] == 2, f"{st} {updated}")
        check("题目内容版本递增", updated["item"].get("question_version") == "2", str(updated["item"].get("question_version")))
        st, hist = req(base, "GET", "/api/questions/L1-T001/history")
        check("历史包含两个版本", st == 200 and hist["total"] >= 2, f"{st} {hist}")
        old_texts = [h["body"].get("text") for h in hist["items"]]
        check("历史保留旧题文", "我学习中文" in old_texts, str(old_texts))
        st, snap_old = req(base, "GET", "/api/questions/L1-T001/snapshot?version=1")
        check("旧版本快照可读取", st == 200 and snap_old["display_text"] == "我学习中文", f"{st} {snap_old}")
        st, snap_new = req(base, "GET", "/api/questions/L1-T001/snapshot")
        check("当前快照为新题文", st == 200 and snap_new["display_text"] == "我学习中文。", f"{st} {snap_new}")

        print("=== 4. 软删除与恢复 ===")
        st, _ = req(base, "DELETE", "/api/questions/L1-T001", {"expected_version": 1},
                    token=SERVICE_TOKEN, key="delete-key-0001")
        check("错误版本删除 → 409", st == 409, str(st))
        st, deleted = req(base, "DELETE", "/api/questions/L1-T001", {"expected_version": 2},
                          token=SERVICE_TOKEN, key="delete-key-0002")
        check("软删除 → 200 且 deleted", st == 200 and deleted["item"]["deleted"] is True, f"{st} {deleted}")
        st, listing = req(base, "GET", "/api/questions?level=1")
        check("默认列表不含已删除题", "L1-T001" not in [x["question_id"] for x in listing["items"]], "still present")
        st, deleted_list = req(base, "GET", "/api/questions?level=1&deleted=true")
        check("deleted=true 可查看已删除题", st == 200 and "L1-T001" in [x["question_id"] for x in deleted_list["items"]], f"{st}")
        st, restored = req(base, "POST", "/api/questions/L1-T001/restore", {"expected_version": 3},
                           token=SERVICE_TOKEN, key="restore-key-0001")
        check("按版本恢复 → 200", st == 200 and restored["item"]["deleted"] is False, f"{st} {restored}")

        print("=== 5. 输入校验与批量导入 ===")
        bad = token_body("L1-BAD", "我学习中文")
        bad["tokens"] = bad["tokens"][:3]
        st, _ = req(base, "POST", "/api/questions", bad, token=SERVICE_TOKEN, key="bad-key-0001")
        check("拼音数量不一致 → 422", st == 422, str(st))
        import_body = {"level": 1, "dry_run": True, "items": [
            token_body("L1-T002", "他喜欢读书", target=3),
            token_body("L1-T003", "今天天气很好", target=2),
        ]}
        st, dry = req(base, "POST", "/api/questions/import", import_body,
                      token=SERVICE_TOKEN, key="import-dry-0001")
        check("导入 dry_run → 200 且 2 条有效", st == 200 and dry.get("valid") == 2, f"{st} {dry}")
        st, listing = req(base, "GET", "/api/questions?level=1")
        check("dry_run 不写入", "L1-T002" not in [x["question_id"] for x in listing["items"]], "written")
        import_body["dry_run"] = False
        st, imported = req(base, "POST", "/api/questions/import", import_body,
                           token=SERVICE_TOKEN, key="import-key-0001")
        check("批量导入 → 创建 2 条", st == 200 and imported.get("created") == 2, f"{st} {imported}")
        created_ids.extend(["L1-T002", "L1-T003"])
        st, replay = req(base, "POST", "/api/questions/import", import_body,
                         token=SERVICE_TOKEN, key="import-key-0001")
        check("导入同键重放不重复", st == 200 and replay.get("created") == 2, f"{st} {replay}")
        st, listing = req(base, "GET", "/api/questions?level=1")
        check("重放后总数不增加", listing.get("total") == base_count + 3, str(listing.get("total")))

        print("=== 6. 覆盖写回、冲突与统计 ===")
        coverage = {"snapshot_version": "cov-test-1", "generated_at": "2026-11-26T10:00:00+08:00",
                    "items": [{"question_id": "L1-T002", "recording_count": 3, "unique_speaker_count": 2},
                              {"question_id": "L1-T003", "recording_count": 1, "unique_speaker_count": 1}]}
        st, applied = req(base, "PUT", "/api/v1/integration/coverage", coverage, token=SERVICE_TOKEN)
        check("覆盖快照首次应用 → applied=true", st == 200 and applied.get("applied") is True, f"{st} {applied}")
        st, t2 = req(base, "GET", "/api/questions/L1-T002")
        check("rec_count 写回为 3", t2.get("rec_count") == 3, str(t2.get("rec_count")))
        st, again = req(base, "PUT", "/api/v1/integration/coverage", coverage, token=SERVICE_TOKEN)
        check("同版本重放 → applied=false", st == 200 and again.get("applied") is False, f"{st} {again}")
        changed = json.loads(json.dumps(coverage))
        changed["items"][0]["recording_count"] = 9
        st, _ = req(base, "PUT", "/api/v1/integration/coverage", changed, token=SERVICE_TOKEN)
        check("同版本不同内容 → 409", st == 409, str(st))
        stale = {"snapshot_version": "cov-test-0", "generated_at": "2026-11-26T09:00:00+08:00",
                 "items": [{"question_id": "L1-T002", "recording_count": 1, "unique_speaker_count": 1}]}
        st, _ = req(base, "PUT", "/api/v1/integration/coverage", stale, token=SERVICE_TOKEN)
        check("旧版本覆盖 → 409", st == 409, str(st))
        unknown = {"snapshot_version": "cov-test-2", "generated_at": "2026-11-26T11:00:00+08:00",
                   "items": [{"question_id": "L1-NOPE", "recording_count": 1, "unique_speaker_count": 1}]}
        st, _ = req(base, "PUT", "/api/v1/integration/coverage", unknown, token=SERVICE_TOKEN)
        check("未知题号 → 422", st == 422, str(st))
        st, stats = req(base, "GET", "/api/statistics?level=1")
        check("统计返回 200", st == 200 and stats.get("questions_total") == base_count + 3, f"{st}")
        check("统计覆盖数 >= 2", stats.get("covered_questions", 0) >= 2, str(stats.get("covered_questions")))
        check("统计保留目标与缺口", stats.get("target_recordings_total") is not None
              and stats.get("gap_total") is not None, str(stats))
        st, empty_stats = req(base, "GET", "/api/statistics?level=2")
        check("空等级统计返回 0 而非 404", st == 200 and empty_stats.get("questions_total") == 0, f"{st}")

        print("=== 7. 导出与校验 ===")
        st, _ = req(base, "GET", "/api/export/questions?level=1")
        check("未授权导出 → 401", st == 401, str(st))
        st, blob = req(base, "GET", "/api/export/questions?level=1", token=SERVICE_TOKEN)
        check("导出 ZIP → 200", st == 200 and isinstance(blob, (bytes, bytearray)), str(st))
        export_path = Path(tmp or ROOT / ".test_tmp") / f"proposition-export-test-{os.getpid()}.zip"
        export_path.write_bytes(blob)
        try:
            summary = exporting.verify_zip(str(export_path), expected_level=1)
            check("导出包校验通过", summary["ok"] is True, str(summary))
            check("导出题数为当前题库+3", summary["question_count"] == base_count + 3, str(summary["question_count"]))
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                names = set(zf.namelist())
                check("导出包包含四类文件", {"questions.jsonl", "coverage.json", "manifest.json", "SHA256SUMS"} <= names, str(names))
        finally:
            export_path.unlink(missing_ok=True)

        print("=== 8. 审计与撤销 ===")
        st, undo_item = req(base, "POST", "/api/questions", token_body("L1-UNDO", "撤销测试题"),
                            token=SERVICE_TOKEN, key="undo-create-0001")
        check("创建撤销测试题", st == 201, f"{st} {undo_item}")
        created_ids.append("L1-UNDO")
        st, changed = req(base, "PUT", "/api/questions/L1-UNDO",
                          {"expected_version": 1, "text": "撤销测试题。"},
                          token=SERVICE_TOKEN, key="undo-update-0001")
        check("更新撤销测试题 → 版本 2", st == 200 and changed["item"]["version"] == 2, f"{st}")
        st, actions = req(base, "GET", "/api/actions?question_id=L1-UNDO", token=SERVICE_TOKEN)
        check("操作记录可查", st == 200 and actions.get("total", 0) >= 2, f"{st} {actions}")
        update_action = next((a for a in actions["items"] if a["action"] == "update" and a["can_undo"]), None)
        check("更新操作可撤销", update_action is not None, str(actions))
        if update_action:
            st, undone = req(base, "POST", f"/api/actions/{update_action['id']}/undo", {},
                             token=SERVICE_TOKEN, key="undo-key-0001")
            check("撤销更新 → 200", st == 200, f"{st} {undone}")
            st, after_undo = req(base, "GET", "/api/questions/L1-UNDO")
            check("撤销后题文恢复", after_undo.get("text") == "撤销测试题", str(after_undo.get("text")))
            check("撤销产生新版本", after_undo.get("version") == 3, str(after_undo.get("version")))
            st, _ = req(base, "POST", f"/api/actions/{update_action['id']}/undo", {},
                        token=SERVICE_TOKEN, key="undo-key-0002")
            check("重复撤销 → 409", st == 409, str(st))

        total = len(PASS) + len(FAIL)
        print(f"\n=== 结果：{len(PASS)} 通过 / {len(FAIL)} 失败（共 {total} 项）===")
        report_dir = ROOT / "reports" / "level1"
        report_dir.mkdir(parents=True, exist_ok=True)
        report = report_dir / f"api_management_test_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        lines = [f"PASS {name}" for name in PASS] + [f"FAIL {name}" for name in FAIL]
        report.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"测试记录已写入：{report.relative_to(ROOT)}")
        if FAIL:
            sys.exit(1)
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
        if db_path is not None:
            for suffix in ("", "-wal", "-shm"):
                Path(str(db_path) + suffix).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
