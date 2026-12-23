"""Synthetic tests; no network calls or provider data."""
import hashlib
import hmac
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from social_receiver import app

SECRET = "synthetic-only"


def event(provider="instagram", account="acc_demo_ig", chat="chat_ig", eid="evt_1", mid="msg_1", outbound=False, stamp="2027-01-15T08:00:00Z"):
    return {"id": eid, "account_provider": provider, "account_id": account, "type": "message.new",
            "payload": {"id": mid, "chat_id": chat, "is_sender": outbound,
                        "timestamp": stamp, "text": "synthetic-private-body"}}


class ReceiverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "pilot.db"
        p = patch.dict(os.environ, {"SOCIAL_PILOT_ENABLED": "true", "SOCIAL_PILOT_WEBHOOK_SECRET": SECRET,
            "SOCIAL_PILOT_DB_PATH": str(self.path), "SOCIAL_PILOT_SCOPE_JSON": json.dumps([
                ["instagram", "acc_demo_ig", "chat_ig"], ["facebook", "acc_demo_fb", "chat_fb"]])})
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(app)

    def send(self, data, valid=True):
        raw = json.dumps(data).encode()
        stamp = str(int(time.time()))
        mac = hmac.new(SECRET.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        return self.client.post("/webhooks/social", content=raw,
            headers={"unipile-signature": f"t={stamp},v0={mac}" if valid else "invalid"})

    def rows(self):
        with sqlite3.connect(self.path) as c:
            return c.execute("SELECT provider, message_id, state FROM events ORDER BY provider,message_id").fetchall()

    def test_disabled(self):
        with patch.dict(os.environ, {"SOCIAL_PILOT_ENABLED": "false"}):
            self.assertFalse(self.client.get("/health").json()["webhook_configured"])
            self.assertEqual(self.send(event()).status_code, 503)
            self.assertFalse(self.path.exists())

    def test_no_send(self):
        self.assertFalse(self.client.get("/health").json()["sending_enabled"])
        self.assertEqual(self.client.post("/send").status_code, 404)

    def test_auth(self):
        self.assertEqual(self.send(event(), False).status_code, 400)
        self.assertFalse(self.path.exists())

    def test_scope(self):
        for e in [event(provider="linkedin"), event(chat="other"), event(account="acc_other")]:
            self.assertEqual(self.send(e).json(), {"status": "ignored"})
        self.assertFalse(self.path.exists())

    def test_replay_and_conflict(self):
        self.assertEqual(self.send(event()).json()["status"], "pending_context")
        self.assertEqual(self.send(event()).json()["status"], "duplicate")
        self.assertEqual(self.send(event(eid="evt_2")).json()["status"], "duplicate")
        self.assertEqual(self.send(event(mid="changed")).status_code, 409)
        self.assertEqual(len(self.rows()), 1)
        self.assertNotIn(b"synthetic-private-body", self.path.read_bytes())

    def test_takeover_and_platform_isolation(self):
        self.send(event())
        self.send(event(provider="facebook", account="acc_demo_fb", chat="chat_fb"))
        self.assertEqual(self.send(event(eid="evt_2", mid="msg_2", outbound=True)).json()["status"], "manual_observed")
        self.assertEqual(self.rows(), [("facebook", "msg_1", "pending_context"),
                         ("instagram", "msg_1", "suppressed"), ("instagram", "msg_2", "manual_observed")])
        self.assertEqual(self.send(event(eid="evt_3", mid="msg_3")).json()["status"], "suppressed")
        self.assertEqual(self.send(event(eid="evt_4", mid="msg_4", stamp="2027-01-15T08:00:01Z")).json()["status"], "pending_context")

    def test_wildcard_configuration_fails(self):
        with patch.dict(os.environ, {"SOCIAL_PILOT_SCOPE_JSON": '[["instagram","acc_demo_ig","*"]]'}):
            self.assertEqual(self.send(event()).status_code, 503)

    def test_oversize(self):
        self.assertEqual(self.client.post("/webhooks/social", content=b"x" * (1024*1024+1)).status_code, 413)


if __name__ == "__main__":
    unittest.main()
