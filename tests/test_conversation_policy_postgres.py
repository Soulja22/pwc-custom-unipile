import os
import unittest
import uuid
from datetime import datetime, timezone
from unittest.mock import patch
from database import migrate, connection, store_event
from conversation_policy import migrate_policy, set_paused, record_opt_out, block_reason

@unittest.skipUnless(os.getenv("PWC_TEST_DATABASE_URL"),"isolated PostgreSQL test database required")
class PolicyPostgresTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{"DATABASE_URL":os.environ["PWC_TEST_DATABASE_URL"]})
        self.env.start()
        self.addCleanup(self.env.stop)
        migrate()
        migrate_policy()
        self.account="policy-test-"+uuid.uuid4().hex
        self.chat="CLASSIC_2-policy-test"
        self.addCleanup(self.cleanup_rows)
    def cleanup_rows(self):
        with connection() as conn:
            for table in ("pwc_conversation_policy","pwc_webhook_events","pwc_conversation_state"):
                conn.execute("DELETE FROM "+table+" WHERE account_id=%s",(self.account,))
    def event(self):
        token=uuid.uuid4().hex
        store_event((self.account,token,"message.new",datetime.now(timezone.utc),self.chat,token,"inbound"))
    def test_pause_survives_new_events(self):
        set_paused(self.account,self.chat,True)
        self.event()
        self.assertEqual(block_reason(self.account,self.chat),"operator_paused")
        set_paused(self.account,self.chat,False)
        self.assertIsNone(block_reason(self.account,self.chat))
    def test_optout_survives_unpause_and_new_events(self):
        record_opt_out(self.account,self.chat)
        self.event()
        set_paused(self.account,self.chat,False)
        self.assertEqual(block_reason(self.account,self.chat),"persistent_opt_out")

    def test_optout_without_subscription_and_after_manual_reply(self):
        token=uuid.uuid4().hex
        now=datetime.now(timezone.utc)
        store_event((self.account,"manual-"+token,"message.new",now,self.chat,"manual-"+token,"outbound"))
        event=(self.account,token,"message.new",now,self.chat,token,"inbound")
        self.assertEqual(store_event(event,opt_out=True),"recorded")
        self.assertEqual(block_reason(self.account,self.chat),"persistent_opt_out")
        self.assertEqual(store_event(event,opt_out=True),"duplicate")
        self.assertEqual(block_reason(self.account,self.chat),"persistent_opt_out")

    def test_outbound_text_cannot_record_recipient_optout(self):
        token=uuid.uuid4().hex
        store_event((self.account,token,"message.new",datetime.now(timezone.utc),self.chat,token,"outbound"),opt_out=True)
        self.assertIsNone(block_reason(self.account,self.chat))
