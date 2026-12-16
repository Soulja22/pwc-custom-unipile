import base64
import os
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from cryptography.fernet import Fernet
from database import connection, migrate, migrate_subscriptions, store_event
from subscriptions import save_verified_subscription, cancel_subscription
from delivery_queue import enqueue_new_messages, claim, finish

@unittest.skipUnless(os.getenv("PWC_TEST_DATABASE_URL"), "Isolated PostgreSQL test database required")
class AccountEventsPostgresTests(unittest.TestCase):
    def setUp(self):
        self.env=patch.dict(os.environ,{
            "DATABASE_URL":os.environ["PWC_TEST_DATABASE_URL"],
            "MCP_SUBSCRIPTION_ENCRYPTION_KEY":Fernet.generate_key().decode(),
            "MCP_ACCOUNT_EVENTS_ENABLED":"true",
            "MCP_ACCOUNT_WIDE_ENABLED":"true",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        migrate()
        migrate_subscriptions()
        with connection() as conn:
            conn.execute("TRUNCATE pwc_mcp_deliveries,pwc_mcp_subscriptions,pwc_webhook_events,pwc_conversation_state")
        self.account="integration-account"
        self.host="example.com"
        self.chat="CLASSIC_2-test"
        self.other="CLASSIC_2-other"

    def params(self, chat, suffix="one"):
        return {"name":"messaging.inbound.received","arguments":{"conversation_id":chat},
                "delivery":{"mode":"webhook","url":"https://example.com/"+suffix,
                            "secret":"whsec_"+base64.b64encode(b"x"*32).decode()}}

    def register(self,chat,suffix="one"):
        return save_verified_subscription(self.params(chat,suffix),"principal",self.account,chat,self.host)

    def event(self,chat,message,event_id=None,direction="inbound",occurred=None):
        return store_event((self.account,event_id or message,"message.new",
                            occurred or datetime.now(timezone.utc),chat,message,direction))

    def test_overlap_rejected_and_refresh_preserved(self):
        sid,_=self.register(self.chat)
        self.assertEqual(self.register(self.chat)[0],sid)
        with self.assertRaisesRegex(ValueError,"overlapping_subscription"):
            self.register("*","two")
        cancel_subscription(self.params(self.chat),"principal",self.account,self.chat,self.host)
        self.register("*","two")
        with self.assertRaisesRegex(ValueError,"overlapping_subscription"):
            self.register(self.chat)

    def test_concurrent_registration(self):
        def register(chat):
            try:
                self.register(chat)
                return True
            except ValueError as exc:
                if str(exc)!="overlapping_subscription":
                    raise
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(register,[self.chat,"*"]))
        self.assertEqual(sorted(results),[False,True])

    def test_queue_scope_and_dedup(self):
        self.register("*")
        self.event(self.other,"new")
        self.event(self.other,"new","different-event-id")
        self.event("COMPANY-example","company")
        self.event(self.chat,"old",occurred=datetime.now(timezone.utc)-timedelta(days=1))
        self.event(self.chat,"answered")
        self.event(self.chat,"response",direction="outbound")
        self.assertEqual(enqueue_new_messages(),1)
        self.assertEqual(enqueue_new_messages(),0)
        job=claim()
        self.assertEqual(job[2],"new")
        finish(job,True)
        self.assertIsNone(claim())

    def test_disabled_wildcard_queue(self):
        self.register("*")
        self.event(self.other,"new")
        with patch.dict(os.environ,{"MCP_ACCOUNT_EVENTS_ENABLED":"false"}):
            self.assertEqual(enqueue_new_messages(),0)

if __name__=="__main__":
    unittest.main()
