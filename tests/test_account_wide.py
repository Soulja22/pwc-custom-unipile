import json
import os
import unittest
from unittest.mock import patch
from conversation_context import get_context
from webhooks import normalize

ENV={"UNIPILE_ACCOUNT_ID":"acc_test","UNIPILE_TEST_CHAT_ID":"chat_test","UNIPILE_API_KEY":"test","MCP_ACCOUNT_WIDE_ENABLED":"true"}
ITEM={"id":"new_msg","chat_id":"new_chat","provider":"linkedin","is_sender":False,"timestamp":"2026-12-16T09:00:00Z","text":"Hello, first message"}
def event(account="acc_test",provider="linkedin",chat="new_chat"):
    return json.dumps({"account_id":account,"account_provider":provider,"id":"evt_new","type":"message.new","payload":{"chat_id":chat,"id":"new_msg","is_sender":False,"timestamp":ITEM["timestamp"]}}).encode()

class AccountWideTests(unittest.TestCase):
    def test_unfamiliar_chat_ingested(self):
        result=normalize(event(),"acc_test",None)
        self.assertEqual(result[4:7],("new_chat","new_msg","inbound"))
    def test_test_mode_still_restricts_scope(self):
        self.assertIsNone(normalize(event(),"acc_test","chat_test"))
    def test_other_account_rejected(self):
        self.assertIsNone(normalize(event(account="acc_other"),"acc_test",None))
    def test_other_provider_rejected(self):
        self.assertIsNone(normalize(event(provider="whatsapp"),"acc_test",None))
    @patch.dict(os.environ,ENV,clear=True)
    @patch("conversation_context.connection")
    @patch("conversation_context.fetch")
    def test_unrecorded_inbound_recovers_from_provider(self,fetch,connection):
        connection.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=None
        fetch.side_effect=[ITEM,{"data":[ITEM]}]
        result=get_context("new_chat","new_msg")
        self.assertFalse(result["webhook_recorded"])
        self.assertTrue(result["provider_verified"])
        self.assertNotIn("sending_enabled", result)
        self.assertTrue(result["read_only"])
        self.assertIn("Not evaluated", result["reply_authorization"])
        self.assertEqual(result["trigger"]["text"],ITEM["text"])
        self.assertTrue(fetch.call_args_list[0].args[0].startswith("acc_test/chats/new_chat/messages/"))
    @patch.dict(os.environ,ENV,clear=True)
    @patch("conversation_context.connection")
    @patch("conversation_context.fetch")
    def test_mismatched_chat_rejected_even_in_wide_mode(self,fetch,connection):
        connection.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=None
        fetch.return_value=dict(ITEM,chat_id="other_chat")
        with self.assertRaises(ValueError):
            get_context("new_chat","new_msg")
        self.assertEqual(fetch.call_count,1)
    @patch.dict(os.environ,ENV,clear=True)
    @patch("conversation_context.connection")
    @patch("conversation_context.fetch")
    def test_outbound_trigger_rejected(self,fetch,connection):
        connection.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=None
        fetch.return_value=dict(ITEM,is_sender=True)
        with self.assertRaises(ValueError):
            get_context("new_chat","new_msg")
    @patch.dict(os.environ,ENV,clear=True)
    @patch("conversation_context.connection")
    @patch("conversation_context.fetch")
    def test_provider_failure_does_not_invent_context(self,fetch,connection):
        connection.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=None
        fetch.side_effect=OSError("Provider unavailable")
        with self.assertRaises(OSError):
            get_context("new_chat","new_msg")
