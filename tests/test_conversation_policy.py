import unittest
from unittest.mock import MagicMock, patch
from conversation_policy import blocked_in_transaction, set_paused, record_opt_out
from reply_ledger import reserve
from reply_eligibility import eligibility

class ConversationPolicyTests(unittest.TestCase):
    def test_opt_out_takes_precedence_over_pause(self):
        conn=MagicMock()
        conn.execute.return_value.fetchone.return_value=(True,True)
        self.assertEqual(blocked_in_transaction(conn,"acc","chat"),"persistent_opt_out")
    def test_pause_blocks(self):
        conn=MagicMock()
        conn.execute.return_value.fetchone.return_value=(True,False)
        self.assertEqual(blocked_in_transaction(conn,"acc","chat"),"operator_paused")
    def test_missing_policy_does_not_block(self):
        conn=MagicMock()
        conn.execute.return_value.fetchone.return_value=None
        self.assertIsNone(blocked_in_transaction(conn,"acc","chat"))
    def test_reservation_checks_policy_before_event(self):
        with patch("reply_ledger.connection") as db, patch("reply_ledger.blocked_in_transaction",return_value="persistent_opt_out"):
            conn=db.return_value.__enter__.return_value
            self.assertFalse(reserve("acc","chat","msg","reply"))
            self.assertEqual(conn.execute.call_count,1)
    def test_unavailable_policy_blocks_eligibility(self):
        with patch.dict("os.environ",{"UNIPILE_ACCOUNT_ID":"acc","UNIPILE_TEST_CHAT_ID":"CLASSIC_2-test"}), patch("reply_eligibility.block_reason",side_effect=RuntimeError("unavailable")):
            self.assertEqual(eligibility("CLASSIC_2-test","msg"),{"eligible":False,"reason":"policy_unavailable"})
    def test_unpause_does_not_update_opt_out(self):
        with patch("conversation_policy.connection") as db:
            conn=db.return_value.__enter__.return_value
            set_paused("acc","chat",False)
            sql,args=conn.execute.call_args.args
            self.assertIn("SET paused=EXCLUDED.paused",sql)
            self.assertNotIn("opted_out=",sql)
            self.assertEqual(args,("acc","chat",False))
    def test_opt_out_does_not_clear_pause(self):
        with patch("conversation_policy.connection") as db:
            conn=db.return_value.__enter__.return_value
            record_opt_out("acc","chat")
            sql,args=conn.execute.call_args.args
            self.assertIn("SET opted_out=true",sql)
            self.assertNotIn("paused=",sql)
            self.assertEqual(args,("acc","chat"))
