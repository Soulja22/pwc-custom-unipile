import os
import unittest
from unittest.mock import patch
from reply_eligibility import scope_allowed, account_replies_enabled, eligibility

PILOT="CLASSIC_2-pilot"
OTHER="CLASSIC_2-other"
BASE={"UNIPILE_ACCOUNT_ID":"acc_test","UNIPILE_TEST_CHAT_ID":PILOT,
      "MCP_ACCOUNT_WIDE_ENABLED":"true","MCP_ACCOUNT_EVENTS_ENABLED":"true",
      "MCP_ACCOUNT_REPLY_ENABLED":"true"}

class AccountReplyScopeTests(unittest.TestCase):
    def test_default_pilot_only(self):
        with patch.dict(os.environ,{"UNIPILE_ACCOUNT_ID":"acc_test","UNIPILE_TEST_CHAT_ID":PILOT},clear=True):
            self.assertTrue(scope_allowed(PILOT))
            self.assertFalse(scope_allowed(OTHER))

    def test_requires_all_rollout_flags(self):
        for flag in ("MCP_ACCOUNT_WIDE_ENABLED","MCP_ACCOUNT_EVENTS_ENABLED","MCP_ACCOUNT_REPLY_ENABLED"):
            with self.subTest(flag=flag),patch.dict(os.environ,{**BASE,flag:"false"},clear=True):
                self.assertFalse(account_replies_enabled())
                self.assertFalse(scope_allowed(OTHER))
                self.assertTrue(scope_allowed(PILOT))

    def test_personal_scope_only(self):
        with patch.dict(os.environ,BASE,clear=True):
            self.assertTrue(scope_allowed(OTHER))
            for chat in ("*", "COMPANY-other","RECRUITER-other",None,"", "CLASSIC_2-"+"x"*1024):
                self.assertFalse(scope_allowed(chat))

    def test_missing_account(self):
        with patch.dict(os.environ,{**BASE,"UNIPILE_ACCOUNT_ID":""},clear=True):
            self.assertFalse(scope_allowed(OTHER))

    def test_policy_blocks_nonpilot(self):
        with patch.dict(os.environ,BASE,clear=True):
            for reason in ("operator_paused","persistent_opt_out"):
                with self.subTest(reason=reason),patch("reply_eligibility.block_reason",return_value=reason),patch("reply_eligibility.fetch") as fetch:
                    self.assertEqual(eligibility(OTHER,"message"),{"eligible":False,"reason":reason})
                    fetch.assert_not_called()

    def test_duplicate_blocks_nonpilot(self):
        with patch.dict(os.environ,BASE,clear=True),patch("reply_eligibility.block_reason",return_value=None),patch("reply_eligibility.status_for",return_value={"status":"verified"}),patch("reply_eligibility.fetch") as fetch:
            self.assertEqual(eligibility(OTHER,"message"),{"eligible":False,"reason":"already_reserved"})
            fetch.assert_not_called()
