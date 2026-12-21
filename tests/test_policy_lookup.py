import json
import os
import unittest
from unittest.mock import patch
import mcp_discovery as rpc
import oauth_resource

CHAT="CLASSIC_2-policy-test"
REQ={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"pwc_get_conversation_policy","arguments":{"conversation_id":CHAT}}}

class PolicyLookupTests(unittest.TestCase):
    def setUp(self):
        for p in (patch.dict(os.environ,{"UNIPILE_ACCOUNT_ID":"acc_test","MCP_ACCOUNT_WIDE_ENABLED":"true"}),patch.object(rpc,"context_enabled",return_value=True),patch("event_worker.personal_chat",return_value=True)):
            p.start()
            self.addCleanup(p.stop)
    def call(self):
        return rpc.dispatch(REQ,"operator",frozenset({oauth_resource.SCOPE}))["result"]
    def test_clear_is_not_send_authorization(self):
        with patch.object(rpc,"block_reason",return_value=None):
            data=json.loads(self.call()["content"][0]["text"])
            self.assertTrue(data["policy_clear"])
            self.assertFalse(data["send_authorized"])
    def test_blocked_policy(self):
        for reason in ("persistent_opt_out","operator_paused"):
            with patch.object(rpc,"block_reason",return_value=reason):
                data=json.loads(self.call()["content"][0]["text"])
                self.assertFalse(data["policy_clear"])
                self.assertEqual(data["block_reason"],reason)
    def test_database_failure(self):
        with patch.object(rpc,"block_reason",side_effect=RuntimeError):
            self.assertTrue(self.call()["isError"])
    def test_invalid_provider(self):
        with patch("event_worker.personal_chat",return_value=False),patch.object(rpc,"block_reason") as lookup:
            self.assertTrue(self.call()["isError"])
            lookup.assert_not_called()
    def test_read_scope_required(self):
        with patch.object(rpc,"block_reason") as lookup:
            self.assertTrue(rpc.dispatch(REQ,"operator",frozenset())["result"]["isError"])
            lookup.assert_not_called()
