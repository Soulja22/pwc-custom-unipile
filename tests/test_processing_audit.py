import json
import unittest
from unittest.mock import patch
from processing_audit import outcome_code, observe, reconcile_one

def response(obj):
    return {"result":{"content":[{"type":"text","text":json.dumps(obj)}]}}

class ProcessingAuditTests(unittest.TestCase):
    def test_eligibility_reason(self):
        self.assertEqual(outcome_code("pwc_validate_reply_eligibility",response({"eligible":False,"reason":"stale_trigger"})),"stale_trigger")
    def test_context_has_no_content_in_outcome(self):
        self.assertEqual(outcome_code("pwc_get_conversation_context",response({"provider_verified":True,"webhook_recorded":True,"text":"private"})),"context_verified")
    def test_error(self):
        self.assertEqual(outcome_code("pwc_send_conversation_reply",{"result":{"isError":True}}),"tool_error")
    def test_arbitrary_reason_not_persisted(self):
        self.assertEqual(outcome_code("pwc_send_conversation_reply",response({"reason":"private text here"})),"unknown_outcome")
    @patch("processing_audit.connection")
    def test_no_message_no_audit(self, db):
        observe({"method":"tools/call","params":{"name":"pwc_get_conversation_context","arguments":{"conversation_id":"CLASSIC_2-x"}}},response({}))
        db.assert_not_called()
