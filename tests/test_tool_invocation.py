import unittest
import json
from unittest.mock import patch
from mcp_discovery import dispatch

class ToolInvocationTests(unittest.TestCase):
    @patch("database.database_ready",return_value=True)
    def test_health_request_variants(self,db):
        for params in [
            {"name":"pwc_get_system_health"},
            {"name":"pwc_get_system_health","arguments":{}},
            {"name":"pwc_get_system_health","arguments":{},"_meta":{"progressToken":1}},
        ]:
            with self.subTest(params=params):
                r=dispatch({"jsonrpc":"2.0","id":1,"method":"tools/call","params":params})
                status=json.loads(r["result"]["content"][0]["text"])
                self.assertTrue(status["database_ready"])
                self.assertFalse(status["sending_enabled"])
    def test_reject_unexpected_arguments(self):
        r=dispatch({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"pwc_get_system_health","arguments":{"send":True}}})
        self.assertEqual(r["error"]["code"],-32602)
