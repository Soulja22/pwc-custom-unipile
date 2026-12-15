import hashlib
import hmac
import json
import unittest
from webhooks import verify, normalize

class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.event = {"id":"evt_test","type":"message.new","account_id":"acc_test",
                      "account_provider":"linkedin","payload":{"id":"msg_test","chat_id":"chat_test",
                      "timestamp":"2026-01-01T12:00:00Z","is_sender":False,"text":"not stored"}}
        self.raw = json.dumps(self.event).encode()
        self.secret = "fictional-test-secret"
        self.now = 1767268800
        sig = hmac.new(self.secret.encode(), str(self.now).encode()+b"."+self.raw, hashlib.sha256).hexdigest()
        self.header = f"t={self.now},v0={sig}"

    def test_signature(self):
        self.assertTrue(verify(self.raw,self.header,self.secret,self.now))
        self.assertFalse(verify(self.raw+b" ",self.header,self.secret,self.now))
        self.assertFalse(verify(self.raw,self.header,"wrong",self.now))
        self.assertFalse(verify(self.raw,self.header,self.secret,self.now+301))
        self.assertFalse(verify(self.raw,self.header,self.secret,self.now-301))
        self.assertFalse(verify(self.raw,None,self.secret,self.now))

    def test_scope(self):
        self.assertIsNone(normalize(self.raw,"acc_other","chat_test"))
        self.assertIsNone(normalize(self.raw,"acc_test","chat_other"))

    def test_metadata_and_direction(self):
        result = normalize(self.raw,"acc_test","chat_test")
        self.assertEqual(result[-1],"inbound")
        self.assertNotIn("not stored",result)
        for sender, expected in [(True,"outbound"),(None,"unknown")]:
            self.event["payload"]["is_sender"] = sender
            self.assertEqual(normalize(json.dumps(self.event).encode(),"acc_test","chat_test")[-1],expected)

    def test_invalid_json(self):
        with self.assertRaises(ValueError):
            normalize(b'{"id":1,"id":2}',"acc_test","chat_test")
