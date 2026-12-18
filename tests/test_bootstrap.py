import asyncio
import unittest
from unittest.mock import patch
from app import health, ready, webhook
from fastapi import HTTPException

class BootstrapTests(unittest.TestCase):
    def test_health(self):
        self.assertEqual(health()["status"], "ok")
        self.assertFalse(health()["sending_enabled"])

    @patch("app.configured", return_value=False)
    @patch("app.database_ready", return_value=True)
    def test_ready(self, check, config):
        self.assertTrue(ready()["database_connected"])
        self.assertFalse(ready()["webhook_enabled"])
        self.assertFalse(ready()["mcp_enabled"])

    @patch("app.database_ready", return_value=False)
    def test_database_unavailable(self, check):
        self.assertEqual(ready().status_code, 503)

    @patch("app.configured", return_value=False)
    def test_webhook_fails_closed(self, config):
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(webhook(None))
        self.assertEqual(ctx.exception.status_code, 503)
