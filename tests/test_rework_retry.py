"""Rework idempotency across clients, rounds and restarts. Temporary databases only."""

import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from video_agent_bridge.db import BridgeDB


class ReworkRetryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = BridgeDB(self.root / "test.sqlite")
        self.db.create_room("isolated", workspace_dir=tmp.name, allowed_roots=[tmp.name], web_enabled=False)
        self.tid = self.make_task()
        self.submit()

    def make_task(self):
        task = self.db.create_task("isolated", "review", "codex", "antigravity")
        return task["task"]["id"]

    def submit(self):
        self.assertTrue(self.db.claim_task(self.tid, "antigravity")["ok"])
        self.assertTrue(self.db.update_task(self.tid, actor="antigravity", status="review")["ok"])

    def request(self, key="r1", feedback="adjust", task=None, **extra):
        return self.db.update_task(task or self.tid, actor="codex", status="changes_requested",
                                   review_feedback=feedback, request_id=key, **extra)

    def snapshot(self):
        with self.db.connect() as conn:
            return list(conn.iterdump())

    def test_done_retry_after_restart_and_attachment_removed(self):
        path = self.root / "notes.txt"
        path.write_text("test", encoding="utf-8")
        sent = self.request(attachments=[str(path)])
        self.submit()
        self.db.update_task(self.tid, actor="codex", status="done")
        path.unlink()
        self.db = BridgeDB(self.db.db_path)
        before = self.snapshot()
        retry = self.request(attachments=[str(path)])
        self.assertTrue(retry["deduplicated"])
        self.assertEqual(retry["task"]["status"], "done")
        self.assertEqual(retry["notification_message"]["id"], sent["notification_message"]["id"])
        self.assertEqual(before, self.snapshot())

    def test_conflicting_id_and_unauthorized_actor(self):
        other = self.make_task()
        self.request()
        before = self.snapshot()
        self.assertTrue(self.request(feedback="different")["conflict"])
        self.assertTrue(self.request(task=other)["conflict"])
        self.assertTrue(self.request(notify_on_rework=False)["conflict"])
        self.assertTrue(self.request(key="early-second")["conflict"])
        self.assertTrue(self.db.update_task(self.tid, actor="antigravity", status="changes_requested",
                                           request_id="r1", review_feedback="adjust")["forbidden"])
        self.assertEqual(before, self.snapshot())

    def test_new_round_same_feedback_then_replay_first(self):
        first = self.request()
        self.submit()
        second = self.request("r2")
        self.assertEqual(second["rework_round"], 2)
        self.assertFalse(second["deduplicated"])
        self.assertTrue(self.db.claim_task(self.tid, "antigravity")["ok"])
        before = self.snapshot()
        retry = self.request()
        self.assertEqual(retry["original_rework_round"], 1)
        self.assertEqual(retry["task"]["notification_message_id"], second["notification_message"]["id"])
        self.assertEqual(retry["notification_message"]["id"], first["notification_message"]["id"])
        self.assertEqual(before, self.snapshot())

    def test_concurrent_requests(self):
        start = Barrier(6, timeout=10)
        def send(_):
            start.wait()
            return self.request()
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(send, range(6)))
        self.assertEqual(sum(not x["deduplicated"] for x in results), 1)
        self.assertEqual({x["task"]["rework_round"] for x in results}, {1})
        self.assertEqual(len({x["notification_message"]["id"] for x in results}), 1)
        with self.db.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM messages WHERE kind='handoff'").fetchone()[0], 1)

    def test_implicit_requests(self):
        first = self.request(None)
        self.submit()
        self.assertTrue(self.request(None)["deduplicated"])
        self.assertEqual(self.request(None, feedback="second")["rework_round"], 2)
        before = self.snapshot()
        self.assertEqual(self.request(None)["notification_message"]["id"], first["notification_message"]["id"])
        self.assertEqual(before, self.snapshot())

    def test_silent_request_and_metadata_edit(self):
        sent = self.request(notify_on_rework=False)
        self.assertIsNone(sent["task"]["notification_message_id"])
        edit = self.db.update_task(self.tid, actor="codex", description="revision")
        self.assertNotIn("notification_message", edit)
        self.submit()
        before = self.snapshot()
        self.assertTrue(self.request(notify_on_rework=False)["deduplicated"])
        self.assertEqual(before, self.snapshot())

    def test_legacy_notification_without_journal(self):
        sent = self.request()
        self.submit()
        with self.db.connect() as conn:
            conn.execute("DROP TABLE task_rework_requests")
        self.db = BridgeDB(self.db.db_path)
        before = self.snapshot()
        retry = self.request()
        self.assertTrue(retry["deduplicated"])
        self.assertEqual(retry["notification_message"]["id"], sent["notification_message"]["id"])
        self.assertEqual(before, self.snapshot())

    def test_journal_failure_rolls_back_all_writes(self):
        with self.db.connect() as conn:
            conn.execute("""CREATE TRIGGER fail_write BEFORE INSERT ON task_rework_requests
                            BEGIN SELECT RAISE(ABORT, 'rollback test'); END""")
        before = self.snapshot()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "rollback test"):
            self.request()
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
