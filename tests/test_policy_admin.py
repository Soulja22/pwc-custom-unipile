import json
import os
import unittest
from unittest.mock import patch
import mcp_discovery as rpc
import oauth_resource

CHAT="CLASSIC_2-policy-test"
REQ={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"pwc_set_conversation_pause","arguments":{"conversation_id":CHAT,"paused":False}}}

class PolicyAdminTests(unittest.TestCase):
    def test_reply_permission_cannot_manage_policy(self):
        with patch.object(rpc,"policy_admin_enabled",return_value=True), patch.object(rpc,"set_paused") as setter:
            result=rpc.dispatch(REQ,"operator",frozenset({oauth_resource.SCOPE,oauth_resource.WRITE_SCOPE}))
            self.assertTrue(result["result"]["isError"])
            setter.assert_not_called()
    def test_management_disabled(self):
        with patch.object(rpc,"policy_admin_enabled",return_value=False), patch.object(rpc,"set_paused") as setter:
            result=rpc.dispatch(REQ,"operator",frozenset({oauth_resource.SCOPE,oauth_resource.POLICY_SCOPE}))
            self.assertIn("error",result)
            setter.assert_not_called()
    def test_resume_preserves_optout(self):
        with patch.dict(os.environ,{"UNIPILE_ACCOUNT_ID":"acc_test"}), patch.object(rpc,"policy_admin_enabled",return_value=True), patch("event_worker.personal_chat",return_value=True), patch.object(rpc,"set_paused") as setter, patch.object(rpc,"block_reason",return_value="persistent_opt_out"):
            result=rpc.dispatch(REQ,"operator",frozenset({oauth_resource.SCOPE,oauth_resource.POLICY_SCOPE}))
            setter.assert_called_once_with("acc_test",CHAT,False)
            self.assertEqual(json.loads(result["result"]["content"][0]["text"])["block_reason"],"persistent_opt_out")
    def test_other_provider_rejected(self):
        with patch.dict(os.environ,{"UNIPILE_ACCOUNT_ID":"acc_test"}), patch.object(rpc,"policy_admin_enabled",return_value=True), patch("event_worker.personal_chat",return_value=False), patch.object(rpc,"set_paused") as setter:
            result=rpc.dispatch(REQ,"operator",frozenset({oauth_resource.SCOPE,oauth_resource.POLICY_SCOPE}))
            self.assertTrue(result["result"]["isError"])
            setter.assert_not_called()
