import os
import unittest
import uuid
from datetime import datetime,timezone,timedelta
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from database import connection,migrate,store_event
from reply_ledger import migrate_replies,reserve,transition,status_for,authorize_submission
from conversation_policy import migrate_policy,set_paused,record_opt_out

@unittest.skipUnless(os.getenv("PWC_TEST_DATABASE_URL"),"Isolated PostgreSQL required")
class ReplyLedgerTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{"DATABASE_URL":os.environ["PWC_TEST_DATABASE_URL"]})
        self.env.start()
        self.addCleanup(self.env.stop)
        migrate()
        migrate_replies()
        migrate_policy()
        self.account="reply-test-"+uuid.uuid4().hex
        self.chat="CLASSIC_2-test"
        self.now=datetime.now(timezone.utc)
        self.addCleanup(self.cleanup_rows)

    def cleanup_rows(self):
        with connection() as conn:
            for table in ("pwc_reply_attempts","pwc_webhook_events","pwc_conversation_state","pwc_conversation_policy"):
                conn.execute("DELETE FROM "+table+" WHERE account_id=%s",(self.account,))

    def event(self,message,direction="inbound",offset=0):
        return store_event((self.account,message,"message.new",self.now+timedelta(seconds=offset),self.chat,message,direction))

    def test_concurrent_duplicate_reservation(self):
        self.event("m1")
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(lambda _:reserve(self.account,self.chat,"m1","reply"),range(2)))
        self.assertEqual(sorted(outcomes),[False,True])

    def test_uncertain_blocks_new_attempts(self):
        self.event("m1")
        self.assertTrue(reserve(self.account,self.chat,"m1","reply"))
        self.assertTrue(transition(self.account,self.chat,"m1","reserved","uncertain"))
        self.event("m2",offset=1)
        self.assertFalse(reserve(self.account,self.chat,"m1","reply"))
        self.assertFalse(reserve(self.account,self.chat,"m2","reply"))
        self.assertEqual(status_for(self.account,self.chat,"m1")["status"],"uncertain")

    def test_manual_outbound_blocks_reservation(self):
        self.event("m1")
        self.event("m2","outbound",1)
        self.assertFalse(reserve(self.account,self.chat,"m1","reply"))

    def test_newer_inbound_blocks_old_message(self):
        self.event("m1")
        self.event("m2",offset=1)
        self.assertFalse(reserve(self.account,self.chat,"m1","reply"))
        self.assertTrue(reserve(self.account,self.chat,"m2","reply"))

    def test_verified_reply_state(self):
        self.event("m1")
        self.assertTrue(reserve(self.account,self.chat,"m1","reply"))
        self.assertTrue(transition(self.account,self.chat,"m1","reserved","accepted","out1"))
        self.assertTrue(transition(self.account,self.chat,"m1","accepted","verified","out1"))
        self.assertEqual(status_for(self.account,self.chat,"m1")["status"],"verified")
        self.assertFalse(reserve(self.account,self.chat,"m1","reply"))

    def test_pause_after_reservation_blocks_authorization(self):
        self.event("m1")
        self.assertTrue(reserve(self.account,self.chat,"m1","reply"))
        set_paused(self.account,self.chat,True)
        self.assertFalse(authorize_submission(self.account,self.chat,"m1"))

    def test_optout_after_reservation_blocks_authorization(self):
        self.event("m1")
        self.assertTrue(reserve(self.account,self.chat,"m1","reply"))
        record_opt_out(self.account,self.chat)
        self.assertFalse(authorize_submission(self.account,self.chat,"m1"))

    def test_new_outbound_after_reservation_blocks_authorization(self):
        self.event("m1")
        self.assertTrue(reserve(self.account,self.chat,"m1","reply"))
        self.event("m2","outbound",1)
        self.assertFalse(authorize_submission(self.account,self.chat,"m1"))

    def test_unchanged_reservation_authorized(self):
        self.event("m1")
        self.assertTrue(reserve(self.account,self.chat,"m1","reply"))
        self.assertTrue(authorize_submission(self.account,self.chat,"m1"))

if __name__=="__main__":
    unittest.main()
