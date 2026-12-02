"""Statistics must remain fresh and preserve target/level/deletion semantics."""
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fastapi.testclient import TestClient
from backend import main


class StatisticsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db_patch = patch.object(main.db, "DB_PATH", Path(self.directory.name) / "bank.db")
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.client = TestClient(main.app)
        self.addCleanup(self.client.close)
        with closing(main.db.connect()) as conn, conn:
            conn.executemany(
                "INSERT INTO questions(id,level,text,tokens,grammar,status,rec_count,target_recordings,deleted) "
                "VALUES (?,?,'我','[{\"c\":\"我\",\"py\":\"wo3\"}]','[]',?,?,?,?)",
                [("a", 1, "published", 3, 5, 0), ("b", 1, "ready", 0, None, 0),
                 ("c", 7, "draft", 2, 0, 0), ("d", 1, "published", 99, 100, 1)])

    def stats(self, query=""):
        response = self.client.get("/api/statistics" + query)
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_aggregate_targets_and_deleted(self):
        body = self.stats()
        self.assertEqual(body["questions_total"], 3)
        self.assertEqual(body["rec_count_total"], 5)
        self.assertEqual(body["covered_questions"], 2)
        self.assertEqual(body["coverage_rate"], 66.67)
        self.assertEqual(body["target_recordings_total"], 5)
        self.assertEqual(body["target_unknown_questions"], 1)
        self.assertEqual(body["gap_total"], 2)
        self.assertEqual({i["question_id"]: i["gap"] for i in body["items"]}, {"a": 2, "b": None, "c": 0})
        self.assertEqual(body["by_status"], {"published": 1, "ready": 1, "draft": 1})

    def test_level_alias_and_zero_target(self):
        for level in (7, 8, 9):
            with self.subTest(level=level):
                body = self.stats(f"?level={level}")
                self.assertEqual(body["level"], 7)
                self.assertEqual(body["requested_level"], level)
                self.assertEqual(body["questions_total"], 1)
                self.assertEqual(body["target_recordings_total"], 0)
                self.assertEqual(body["gap_total"], 0)

    def test_empty_level(self):
        body = self.stats("?level=2")
        self.assertEqual(body["questions_total"], 0)
        self.assertEqual(body["coverage_rate"], 0)
        self.assertIsNone(body["target_recordings_total"])
        self.assertIsNone(body["gap_total"])
        self.assertEqual(body["items"], [])

    def test_unknown_targets_are_not_zero(self):
        with closing(main.db.connect()) as conn, conn:
            conn.execute("UPDATE questions SET target_recordings=NULL")
        body = self.stats()
        self.assertIsNone(body["target_recordings_total"])
        self.assertIsNone(body["gap_total"])
        self.assertEqual(body["target_unknown_questions"], 3)

    def test_fresh_coverage_and_filtered_rows(self):
        self.stats()
        with closing(main.db.connect()) as conn, conn:
            conn.execute("UPDATE questions SET rec_count=7 WHERE id='a'")
            conn.execute("UPDATE coverage_state SET snapshot_version='fresh',generated_at='now',applied_at='now' WHERE id=1")
            conn.executemany("INSERT INTO question_coverage VALUES (?,7,2,'fresh','now')", [("a",), ("c",), ("d",), ("missing",)])
        body = self.stats("?level=1")
        self.assertEqual(body["rec_count_total"], 7)
        self.assertEqual(body["snapshot_version"], "fresh")
        self.assertEqual([i["question_id"] for i in body["coverage"]], ["a"])

    def test_stats_do_not_decode_unneeded_question_content(self):
        with patch.object(main.db, "row_to_item", side_effect=AssertionError("expensive content conversion")):
            self.assertEqual(self.stats()["questions_total"], 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
