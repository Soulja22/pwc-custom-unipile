import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import mcp_discovery as rpc
import reply_transport as transport
from reply_eligibility import SIGNATURE, validate_text

CHAT="CLASSIC_2-test"
TEXT="Thanks for testing.\n\n"+SIGNATURE
REQ={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"pwc_send_conversation_reply","arguments":{"conversation_id":CHAT,"message_id":"m1","text":TEXT}}}

class ReplyPilotTests(unittest.TestCase):
    def test_read_token_cannot_send(self):
        with patch.object(rpc,"context_enabled",return_value=True), patch.object(rpc,"send_reply") as send:
            result=rpc.dispatch(REQ,"operator",frozenset({"pwc.linkedin.read"}))
            self.assertTrue(result["result"]["isError"])
            send.assert_not_called()

    def test_disabled_sending_never_submits(self):
        with patch.object(transport,"sending_enabled",return_value=False), patch.object(transport,"submit") as send:
            self.assertEqual(transport.send_reply(CHAT,"m1",TEXT)["status"],"blocked")
            send.assert_not_called()

    def test_signature(self):
        self.assertEqual(validate_text(TEXT),TEXT)
        for invalid in ("Hello",SIGNATURE,"\n\n"+SIGNATURE):
            with self.assertRaises(ValueError):
                validate_text(invalid)

    def test_pilot_outcomes(self):
        context={"webhook_recorded":True,"provider_verified":True,"newer_outbound_observed":False,
                 "trigger":{"timestamp":"2026-12-16T12:00:00+00:00"},
                 "recent_messages":[{"message_id":"m1","timestamp":"2026-12-16T12:00:00+00:00","direction":"inbound","text":"Please share a booking link."}]}
        with patch.dict(os.environ,{"UNIPILE_ACCOUNT_ID":"acc_test"}), patch.object(transport,"sending_enabled",return_value=True), patch.object(transport,"scope_allowed",return_value=True), patch.object(transport,"eligibility",return_value={"eligible":True}), patch.object(transport,"reserve",return_value=True), patch.object(transport,"get_context",return_value=context), patch.object(transport,"block_reason",return_value=None), patch.object(transport,"authorize_submission",return_value=True), patch.object(transport,"transition",return_value=True) as transition, patch.object(transport,"submit") as send:
            send.side_effect=TimeoutError()
            self.assertEqual(transport.send_reply(CHAT,"m1",TEXT)["status"],"uncertain")
            send.assert_called_once()
            transition.assert_called_with("acc_test",CHAT,"m1","reserved","uncertain")
            send.reset_mock()
            send.side_effect=HTTPError("https://example.invalid",403,"Denied",{},None)
            self.assertEqual(transport.send_reply(CHAT,"m1",TEXT)["status"],"rejected")
            send.assert_called_once()
            transition.assert_called_with("acc_test",CHAT,"m1","reserved","rejected")

    def test_duplicate_reservation_blocks_write(self):
        with patch.dict(os.environ,{"UNIPILE_ACCOUNT_ID":"acc_test"}), patch.object(transport,"sending_enabled",return_value=True), patch.object(transport,"scope_allowed",return_value=True), patch.object(transport,"eligibility",return_value={"eligible":True}), patch.object(transport,"reserve",return_value=False), patch.object(transport,"submit") as send:
            self.assertEqual(transport.send_reply(CHAT,"m1",TEXT)["reason"],"reservation_denied")
            send.assert_not_called()

if __name__=="__main__":
    unittest.main()
