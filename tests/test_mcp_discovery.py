import unittest
from unittest.mock import patch
from mcp_discovery import dispatch, enabled

class MCPDiscoveryTests(unittest.TestCase):
    def test_discovery(self):
        r=dispatch({"jsonrpc":"2.0","id":1,"method":"server/discover"})
        self.assertEqual(r["result"]["supportedVersions"],["2026-07-28"])
        self.assertNotIn("events",r["result"]["capabilities"])
    def test_list(self):
        r=dispatch({"jsonrpc":"2.0","id":2,"method":"tools/list"})
        self.assertEqual(len(r["result"]["tools"]),1)
    def test_no_subscription_or_send(self):
        for method in ("events/subscribe","events/list","send"):
            self.assertEqual(dispatch({"jsonrpc":"2.0","id":3,"method":method})["error"]["code"],-32601)
    @patch.dict("os.environ",{},clear=True)
    def test_disabled(self):
        self.assertFalse(enabled())
    @patch.dict("os.environ",{"MCP_ENABLED":"true","MCP_AUTH_MODE":"internal","MCP_ACCESS_TOKEN":"x"*32},clear=True)
    def test_configured(self):
        self.assertTrue(enabled())

    @patch.dict("os.environ",{"MCP_ENABLED":"true","MCP_ACCESS_TOKEN":"x"*32},clear=True)
    def test_default_oauth_does_not_fall_back_to_static_token(self):
        self.assertFalse(enabled())
