"""跨平台发布、覆盖写回与安全升级回归。运行：python backend/test_integration_hardening.py"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient
from backend import main
from manual_review import bank_hash_matches


class IntegrationHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="proposition-regression-")
        cls.base = Path(cls.directory.name)
        cls.template = cls.base / "template.db"
        subprocess.run([sys.executable, str(ROOT / "backend/import_bank.py"),
                        "--db", str(cls.template), "--level", "1"], cwd=ROOT,
                       check=True, stdout=subprocess.DEVNULL)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def setUp(self):
        self.db_path = self.base / f"{self._testMethodName}.db"
        shutil.copy2(self.template, self.db_path)
        self.db_patch = patch.object(main.db, "DB_PATH", self.db_path)
        self.auth_patch = patch.object(main.security, "AUTH_ENABLED", False)
        self.db_patch.start()
        self.auth_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.auth_patch.stop)
        self.client = TestClient(main.app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)
        self.qid = "L1-001"

    def question(self):
        result = self.client.get(f"/api/questions/{self.qid}")
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def publish(self):
        result = self.client.post("/api/pipeline/publish", json={"level": 1})
        self.assertEqual(result.status_code, 200, result.text)
        return result.json()

    def coverage(self, version="v1", stamp="2026-11-30T12:00:00+08:00", count=3, speakers=2):
        return {"snapshot_version": version, "generated_at": stamp, "items": [
            {"question_id": self.qid, "recording_count": count, "unique_speaker_count": speakers}]}

    def put_coverage(self, body):
        return self.client.put("/api/v1/integration/coverage", json=body)

    def test_review_hash_tolerates_only_line_endings(self):
        root = self.base / "hash-review"
        bank = root / "banks/level1/final.json"
        bank.parent.mkdir(parents=True)
        bank.write_bytes(b'{\n"text": "abc"\n}\n')
        stamped = hashlib.sha256(bank.read_bytes().replace(b"\n", b"\r\n")).hexdigest()
        self.assertTrue(bank_hash_matches(root, 1, stamped))
        bank.write_bytes(bank.read_bytes().replace(b"abc", b"xyz"))
        self.assertFalse(bank_hash_matches(root, 1, stamped))
        self.assertFalse(bank_hash_matches(root, 2, stamped))

    def test_bulk_publish_creates_immutable_versions(self):
        self.assertEqual(self.publish()["published_count"], 425)
        item = self.question()
        self.assertEqual(item["status"], "published")
        snap = self.client.get(f'/api/questions/{self.qid}/snapshot?version={item["version"]}')
        self.assertEqual(snap.status_code, 200, snap.text)
        self.assertEqual(snap.json()["status"], "published")
        self.assertEqual(self.publish()["published_count"], 0)
        old = self.client.get(f"/api/questions/{self.qid}/snapshot?version=1")
        self.assertEqual(old.json()["status"], "ready")

    def test_invalid_draft_blocks_bulk_publish(self):
        # sqlite3.Connection.__exit__ commits but does not close the file handle.
        # Windows correctly refuses to remove the temporary DB until it closes.
        with closing(main.db.connect()) as conn, conn:
            conn.execute("UPDATE questions SET text='!!!', tokens='[]' WHERE id=?", (self.qid,))
        response = self.client.post("/api/pipeline/publish", json={"level": 1})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.question()["status"], "ready")

    def test_invalid_coverage_never_poison_first_snapshot(self):
        cases = [self.coverage(stamp="invalid"), self.coverage(stamp="2026-11-30T12:00:00"),
                 self.coverage(version=""), self.coverage(count=True, speakers=1),
                 self.coverage(count=1.0, speakers=1), self.coverage(count="3"),
                 self.coverage(count=-1, speakers=0), self.coverage(count=2, speakers=3)]
        for body in cases:
            with self.subTest(body=body):
                response = self.put_coverage(body)
                self.assertEqual(response.status_code, 422, response.text)
        valid = self.put_coverage(self.coverage())
        self.assertEqual(valid.status_code, 200, valid.text)
        self.assertEqual(self.question()["rec_count"], 3)

    def test_coverage_replay_stale_and_unknown_are_atomic(self):
        body = self.coverage()
        self.assertEqual(self.put_coverage(body).status_code, 200)
        self.assertFalse(self.put_coverage(body).json()["applied"])
        self.assertEqual(self.put_coverage(self.coverage(count=4)).status_code, 409)
        self.assertEqual(self.put_coverage(self.coverage("old", "2026-11-29T12:00:00Z")).status_code, 409)
        unknown = self.coverage("unknown", "2026-12-01T12:00:00Z", count=99)
        unknown["items"].append({"question_id": "MISSING-ID", "recording_count": 1, "unique_speaker_count": 1})
        self.assertEqual(self.put_coverage(unknown).status_code, 422)
        self.assertEqual(self.question()["rec_count"], 3)

    def test_api_edit_requires_republish_and_keeps_old_snapshot(self):
        self.publish()
        old = self.question()
        target = self.client.put(f"/api/questions/{self.qid}",
            headers={"Idempotency-Key": "target-only-change"},
            json={"expected_version": old["version"], "target_recordings": 8})
        self.assertEqual(target.status_code, 200, target.text)
        current = target.json()["item"]
        self.assertEqual(current["question_version"], old["question_version"])
        self.assertEqual(current["status"], "published")
        edited = self.client.put(f"/api/questions/{self.qid}",
            headers={"Idempotency-Key": "content-edited-change"},
            json={"expected_version": current["version"], "text": current["text"] + "。"})
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertEqual(edited.json()["item"]["status"], "ready")
        self.assertEqual(edited.json()["item"]["question_version"], "2")
        frozen = self.client.get(f'/api/questions/{self.qid}/snapshot?version={old["version"]}')
        self.assertEqual(frozen.json()["display_text"], old["text"])

    def test_cli_incremental_upgrade_preserves_recordings_and_history(self):
        self.publish()
        self.put_coverage(self.coverage())
        old = self.question()
        bank = self.base / "incremental-bank.json"
        data = {"id": self.qid, "level": 1, "text": old["text"], "tokens": old["tokens"],
                "grammar": old["grammar"], "target_recordings": 8}

        def load():
            bank.write_text(json.dumps([data], ensure_ascii=False))
            subprocess.run([sys.executable, str(ROOT / "backend/import_bank.py"), "--db", str(self.db_path),
                            "--bank", str(bank), "--level", "1"], check=True, stdout=subprocess.DEVNULL)

        load()
        target_only = self.question()
        self.assertEqual(target_only["target_recordings"], 8)
        self.assertEqual(target_only["question_version"], old["question_version"])
        self.assertEqual(target_only["status"], "published")
        load()
        self.assertEqual(self.question()["version"], target_only["version"])
        data["text"] += "。"
        load()
        upgraded = self.question()
        self.assertEqual(upgraded["rec_count"], 3)
        self.assertEqual(upgraded["status"], "ready")
        self.assertEqual(upgraded["question_version"], "2")
        frozen = self.client.get(f'/api/questions/{self.qid}/snapshot?version={old["version"]}')
        self.assertEqual(frozen.json()["display_text"], old["text"])

    def test_api_import_does_not_leave_edited_question_published(self):
        self.publish()
        old = self.question()
        response = self.client.post("/api/questions/import", headers={"Idempotency-Key": "import-edit-test"},
            json={"items": [{"question_id": self.qid, "level": 1, "text": old["text"] + "。",
                             "tokens": old["tokens"], "grammar": old["grammar"]}]})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["updated"], 1)
        self.assertEqual(self.question()["status"], "ready")


if __name__ == "__main__":
    unittest.main(verbosity=2)
