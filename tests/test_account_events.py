import os
import unittest
from unittest.mock import patch
from mcp_events import requested_scope, account_events_enabled
from event_worker import personal_chat

class AccountEventTests(unittest.TestCase):
    def test_disabled_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(account_events_enabled())
            with self.assertRaises(ValueError):
                requested_scope({"arguments":{"conversation_id":"*"}}, "test")
            self.assertEqual(requested_scope({"arguments":{"conversation_id":"test"}}, "test"),"test")

    def test_both_flags_required(self):
        for flags in ({"MCP_ACCOUNT_EVENTS_ENABLED":"true"}, {"MCP_ACCOUNT_WIDE_ENABLED":"true"}):
            with patch.dict(os.environ, flags, clear=True):
                self.assertFalse(account_events_enabled())
        with patch.dict(os.environ, {"MCP_ACCOUNT_EVENTS_ENABLED":"true","MCP_ACCOUNT_WIDE_ENABLED":"true"}, clear=True):
            self.assertEqual(requested_scope({"arguments":{"conversation_id":"*"}}, "test"),"*")
            with self.assertRaises(ValueError):
                requested_scope({"arguments":{"conversation_id":"other"}}, "test")

    def test_personal_chat(self):
        chat="CLASSIC_2-example"
        good={"id":chat,"provider":"linkedin","type":"1to1","is_readonly":False,"folders":["INBOX"]}
        with patch("event_worker.fetch",return_value=good):
            self.assertTrue(personal_chat("account",chat))
        for bad in ({"folders":["SPAM"]},{"folders":["INBOX","SPAM"]},{"type":"group"},{"is_readonly":True},{"provider":"other"},{"id":"wrong"},{"folders":None}):
            with patch("event_worker.fetch",return_value={**good,**bad}):
                self.assertFalse(personal_chat("account",chat))
        with patch("event_worker.fetch") as fetch:
            self.assertFalse(personal_chat("account","COMPANY-example"))
            fetch.assert_not_called()
