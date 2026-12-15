import unittest
from app import health, ready, webhook
from fastapi import HTTPException

class BootstrapTests(unittest.TestCase):
    def test_health(self):
        self.assertEqual(health()["status"], "ok")
        self.assertFalse(health()["sending_enabled"])

    def test_ready(self):
        self.assertFalse(ready()["webhook_enabled"])
        self.assertFalse(ready()["mcp_enabled"])

    def test_webhook_fails_closed(self):
        with self.assertRaises(HTTPException) as ctx:
            webhook()
        self.assertEqual(ctx.exception.status_code, 503)
