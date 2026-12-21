import unittest
from unittest.mock import patch
from mcp_discovery import dispatch
from mcp_events import EVENT

class IntegrationTests(unittest.TestCase):
    @patch("mcp_discovery.events_enabled", return_value=True)
    def test_discover_events(self, enabled):
        result=dispatch({"jsonrpc":"2.0","id":1,"method":"server/discover"})
        self.assertIn("events",result["result"]["capabilities"])
        result=dispatch({"jsonrpc":"2.0","id":2,"method":"events/list"})
        self.assertEqual(result["result"]["events"][0]["name"],EVENT)

    @patch("mcp_discovery.events_enabled", return_value=False)
    def test_disabled(self, enabled):
        result=dispatch({"jsonrpc":"2.0","id":1,"method":"events/subscribe","params":{}})
        self.assertEqual(result["error"]["code"],-32601)

    @patch.dict("os.environ",{"UNIPILE_ACCOUNT_ID":"acc_test","UNIPILE_TEST_CHAT_ID":"chat_test","MCP_CALLBACK_HOST":"example.com"},clear=True)
    @patch("mcp_discovery.events_enabled",return_value=True)
    @patch("mcp_discovery.verify_and_register")
    def test_invalid_scope(self,register,enabled):
        result=dispatch({"jsonrpc":"2.0","id":1,"method":"events/subscribe","params":{"name":EVENT,"arguments":{"conversation_id":"other"}}})
        self.assertEqual(result["error"]["code"],-32602)
        register.assert_not_called()
