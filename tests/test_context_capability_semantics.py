import os
import unittest
from unittest.mock import patch, MagicMock
from conversation_context import get_context

class ContextCapabilityTests(unittest.TestCase):
    def test_context_does_not_claim_sending_disabled(self):
        chat="CLASSIC_2-test"
        message={"id":"message","chat_id":chat,"provider":"linkedin","is_sender":False,
                 "timestamp":"2026-12-16T22:07:44Z","text":"Could we arrange a call?"}
        conn=MagicMock()
        conn.__enter__.return_value.execute.return_value.fetchone.return_value=("recorded",)
        with patch.dict(os.environ,{"UNIPILE_ACCOUNT_ID":"acc_test","MCP_ACCOUNT_WIDE_ENABLED":"true"},clear=True),patch("conversation_context.connection",return_value=conn),patch("conversation_context.fetch",side_effect=[message,{"data":[message]}]):
            result=get_context(chat,"message")
        self.assertNotIn("sending_enabled",result)
        self.assertTrue(result["read_only"])
        self.assertIn("Not evaluated",result["reply_authorization"])
        self.assertTrue(result["provider_verified"])
        self.assertTrue(result["webhook_recorded"])
