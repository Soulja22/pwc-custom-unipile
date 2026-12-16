import os
import unittest
from unittest.mock import patch, MagicMock
from conversation_context import project, get_context
from mcp_discovery import dispatch

ENV={"UNIPILE_ACCOUNT_ID":"acc_test","UNIPILE_TEST_CHAT_ID":"chat_test","UNIPILE_API_KEY":"test"}
ITEM={"id":"msg_test","chat_id":"chat_test","provider":"linkedin","is_sender":False,"timestamp":"2026-12-16T09:00:00Z","text":"Test message"}

class ContextTests(unittest.TestCase):
    def test_projection(self):
        result=project(ITEM,"chat_test")
        self.assertEqual(result["direction"],"inbound")
        self.assertEqual(result["text"],"Test message")
    def test_excluded_messages(self):
        for flag in ("is_deleted","is_hidden","is_event","is_disappearing"):
            self.assertIsNone(project(dict(ITEM,**{flag:True}),"chat_test"))
    def test_wrong_scope(self):
        with self.assertRaises(ValueError):
            project(ITEM,"another_chat")
    @patch.dict(os.environ,ENV,clear=True)
    @patch("conversation_context.connection")
    @patch("conversation_context.fetch")
    def test_reject_before_provider_call(self,fetch,connection):
        with self.assertRaises(ValueError):
            get_context("another_chat","msg_test")
        connection.assert_not_called()
        fetch.assert_not_called()
    @patch.dict(os.environ,ENV,clear=True)
    @patch("conversation_context.connection")
    @patch("conversation_context.fetch")
    def test_unknown_message(self,fetch,connection):
        connection.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=None
        with self.assertRaises(ValueError):
            get_context("chat_test","msg_test")
        fetch.assert_not_called()
    @patch.dict(os.environ,ENV,clear=True)
    @patch("conversation_context.connection")
    @patch("conversation_context.fetch")
    def test_context(self,fetch,connection):
        connection.return_value.__enter__.return_value.execute.return_value.fetchone.return_value=("2026-12-16T09:00:00Z",)
        fetch.side_effect=[ITEM,{"data":[dict(ITEM,id="reply",is_sender=True,timestamp="2026-12-16T09:01:00Z"),ITEM]}]
        result=get_context("chat_test","msg_test")
        self.assertTrue(result["newer_outbound_observed"])
        self.assertNotIn("sending_enabled", result)
        self.assertTrue(result["read_only"])
        self.assertIn("Not evaluated", result["reply_authorization"])
        self.assertEqual(result["recent_messages"][0]["message_id"],"msg_test")
    @patch("mcp_discovery.context_enabled",return_value=False)
    def test_disabled_context(self,enabled):
        result=dispatch({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"pwc_get_conversation_context","arguments":{"conversation_id":"chat_test","message_id":"msg_test"}}})
        self.assertEqual(result["error"]["code"],-32601)
