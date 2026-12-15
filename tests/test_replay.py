import concurrent.futures
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from replay import Replay

ROOT = Path(__file__).resolve().parents[1]


def event(message_id="test-1", kind="inbound", seconds=0, conversation_id="demo-chat"):
    return dict(conversation_id=conversation_id, message_id=message_id, kind=kind,
                occurred_at=f"2026-01-01T12:00:{seconds:02}Z")


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.path = Path(self.work.name) / "replay.sqlite3"
        self.replay = Replay(self.path, "demo-chat")

    def test_inbound_creates_one_internal_draft_and_replay_is_idempotent(self):
        self.assertIsNone(self.replay.draft())
        self.assertEqual(self.replay.apply(event())["result"], "recorded")
        first = self.replay.draft()
        self.assertEqual(first["status"], "review_only")
        self.assertEqual(first["source_message_id"], "test-1")
        self.assertEqual(self.replay.apply(event())["result"], "duplicate")
        self.assertEqual(Replay(self.path, "demo-chat").draft(), first)

    def test_manual_reply_suppresses_draft_and_replayed_inbound(self):
        self.replay.apply(event())
        self.replay.apply(event("human-1", "manual_reply", 1))
        self.replay.apply(event())
        self.assertIsNone(self.replay.draft())

    def test_out_of_order_and_equal_time_fail_closed(self):
        self.replay.apply(event("human-1", "manual_reply", 5))
        self.replay.apply(event("older", seconds=2))
        self.replay.apply(event("same-time", seconds=5))
        self.assertIsNone(self.replay.draft())
        self.replay.apply(event("newer", seconds=6))
        self.assertEqual(self.replay.draft()["source_message_id"], "newer")

    def test_late_older_manual_reply_preserves_newer_inbound(self):
        self.replay.apply(event("newer", seconds=9))
        self.replay.apply(event("human-1", "manual_reply", 8))
        self.assertEqual(self.replay.draft()["source_message_id"], "newer")

    def test_other_conversation_is_ignored_and_cannot_take_over_database(self):
        self.assertEqual(self.replay.apply(event(conversation_id="other"))["result"],
                         "ignored_other_conversation")
        self.assertIsNone(self.replay.draft())
        with self.assertRaises(ValueError):
            Replay(self.path, "other").apply(event(conversation_id="other"))

    def test_invalid_payload_keeps_state_unchanged(self):
        for bad in [dict(event(), body="not stored"), dict(event(), kind="send"),
                    dict(event(), occurred_at="2026-01-01T12:00:00"),
                    dict(event(), message_id=""), dict(event(), kind=[])]:
            with self.assertRaises(ValueError):
                self.replay.apply(bad)
        self.assertIsNone(self.replay.draft())

    def test_conflicting_message_id_is_rejected_atomically(self):
        self.replay.apply(event())
        with self.assertRaises(ValueError):
            self.replay.apply(event(kind="manual_reply"))
        self.assertEqual(self.replay.draft()["source_message_id"], "test-1")

    def test_timezone_aliases_are_the_same_event(self):
        self.replay.apply(event())
        alias = dict(event(), occurred_at="2026-01-01T13:00:00+01:00")
        self.assertEqual(self.replay.apply(alias)["result"], "duplicate")

    def test_simultaneous_replays_record_only_once(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as workers:
            results = list(workers.map(lambda _: self.replay.apply(event())["result"], range(12)))
        self.assertEqual(results.count("recorded"), 1)
        self.assertEqual(results.count("duplicate"), 11)

    def test_cli_end_to_end(self):
        cmd = [sys.executable, str(ROOT / "replay.py"), "--db", str(self.path),
               "--conversation", "demo-chat"]
        def run(*args):
            p = subprocess.run(cmd + list(args), check=True, capture_output=True, text=True)
            return json.loads(p.stdout)
        self.assertEqual(run("apply", str(ROOT / "fixtures/inbound.json"))["result"], "recorded")
        self.assertEqual(run("draft")["status"], "review_only")
        self.assertEqual(run("apply", str(ROOT / "fixtures/inbound.json"))["result"], "duplicate")
        self.assertEqual(run("apply", str(ROOT / "fixtures/manual-reply.json"))["result"],
                         "recorded")
        self.assertIsNone(run("draft"))


if __name__ == "__main__":
    unittest.main()
