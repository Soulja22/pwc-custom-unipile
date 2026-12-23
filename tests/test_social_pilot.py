"""Synthetic fixtures only. No live messages, credentials, or networking."""
import hashlib
import hmac
import json
import unittest
from social_pilot import normalize_social

SECRET = "synthetic-test-secret"
NOW = 1800000000
SCOPE = {("instagram", "acc_demo_ig", "chat_demo_ig"),
         ("facebook", "acc_demo_fb", "chat_demo_fb")}


def fixture(provider="instagram", account="acc_demo_ig", chat="chat_demo_ig"):
    return {"id": "evt_demo", "type": "message.new", "account_provider": provider,
            "account_id": account, "payload": {"id": "msg_demo", "chat_id": chat,
            "timestamp": "2027-01-15T08:00:00Z", "is_sender": False,
            "text": "synthetic body never returned"}}


def signed(raw, at=NOW):
    sig = hmac.new(SECRET.encode(), str(at).encode() + b"." + raw,
                   hashlib.sha256).hexdigest()
    return f"t={at},v0={sig}"


def apply(event):
    raw = json.dumps(event).encode()
    return normalize_social(raw, signed(raw), SECRET, SCOPE, now=NOW)


class PilotGateTests(unittest.TestCase):
    def test_instagram_and_facebook(self):
        self.assertEqual(apply(fixture()).direction, "inbound")
        self.assertEqual(apply(fixture("facebook", "acc_demo_fb", "chat_demo_fb")).provider, "facebook")

    def test_linkedin_excluded(self):
        self.assertIsNone(apply(fixture("linkedin")))

    def test_missing_provider(self):
        event = fixture()
        del event["account_provider"]
        self.assertIsNone(apply(event))

    def test_scope_isolation(self):
        self.assertIsNone(apply(fixture(account="acc_other")))
        self.assertIsNone(apply(fixture(chat="chat_other")))
        self.assertIsNone(apply(fixture("facebook")))
        self.assertIsNone(apply(fixture(chat="*")))

    def test_outbound_observed_not_inbound(self):
        event = fixture()
        event["payload"]["is_sender"] = True
        self.assertEqual(apply(event).direction, "outbound")

    def test_unknown_hidden_deleted_ignored(self):
        for key, value in [("is_sender", None), ("is_hidden", True), ("is_deleted", True)]:
            event = fixture()
            event["payload"][key] = value
            self.assertIsNone(apply(event))

    def test_non_message_ignored(self):
        event = fixture()
        event["type"] = "message.update"
        self.assertIsNone(apply(event))

    def test_no_body_returned(self):
        self.assertFalse(hasattr(apply(fixture()), "text"))
        self.assertNotIn("synthetic body", repr(apply(fixture())))

    def test_invalid_signature_and_stale_signature(self):
        raw = json.dumps(fixture()).encode()
        for header in ["invalid", signed(raw, NOW - 301), signed(raw + b" ")]:
            with self.assertRaises(ValueError):
                normalize_social(raw, header, SECRET, SCOPE, now=NOW)

    def test_duplicate_keys_rejected(self):
        raw = b'{"id":"one","id":"two"}'
        with self.assertRaises(ValueError):
            normalize_social(raw, signed(raw), SECRET, SCOPE, now=NOW)

    def test_missing_timezone_rejected(self):
        event = fixture()
        event["payload"]["timestamp"] = "2027-01-15T08:00:00"
        with self.assertRaises(ValueError):
            apply(event)


if __name__ == "__main__":
    unittest.main()
