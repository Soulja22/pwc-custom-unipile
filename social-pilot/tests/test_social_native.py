"""Offline native event safety tests. Synthetic data and mocked HTTPS only."""
import base64
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet
import social_events as e
import social_mcp as m
from social_pilot import SocialEvent

KEY=("instagram","acc_demo","chat_demo")
SECRET="whsec_"+base64.b64encode(b"x"*32).decode()


class NativeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"pilot.sqlite3"
        self.settings=("synthetic",self.db,{KEY})
        env=patch.dict(os.environ,{"SOCIAL_MCP_ENABLED":"true","SOCIAL_MCP_EVENTS_ENABLED":"true",
            "SOCIAL_MCP_DELIVERY_ENABLED":"true","SOCIAL_MCP_SUBSCRIPTION_KEY":Fernet.generate_key().decode(),
            "SOCIAL_MCP_CALLBACK_HOST":"callback.example.test"})
        env.start()
        self.addCleanup(env.stop)
        self.params={"name":e.EVENT,"arguments":{"provider":KEY[0],"conversation_id":KEY[2]},
            "delivery":{"mode":"webhook","url":"https://callback.example.test/events","secret":SECRET}}
        with sqlite3.connect(self.db) as c:
            c.execute("CREATE TABLE events(provider TEXT, account TEXT, chat TEXT,event_id TEXT,message_id TEXT,stamp TEXT,direction TEXT,state TEXT)")
        self.p=patch("social_events.post",side_effect=self.callback)
        self.transport=self.p.start()
        self.addCleanup(self.p.stop)

    def callback(self,url,body,headers,host):
        value=json.loads(body)
        if value.get("type")=="verification":
            return 200,json.dumps({"challenge":value["challenge"]}).encode()
        return 200,b"{}"

    def register(self):
        return e.change_subscription(self.params,"demo-operator",self.settings)

    def insert(self,mid="msg1",when=None,direction="inbound"):
        dt=datetime.fromtimestamp(when if when is not None else time.time(),timezone.utc)
        event=SocialEvent(*KEY,"evt_"+mid,mid,dt,direction)
        stamp=dt.isoformat()
        with sqlite3.connect(self.db) as c:
            c.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",KEY+(event.event_id,mid,stamp,direction,"pending_context"))
            e.enqueue(c,event,stamp,self.settings)

    def jobs(self):
        with sqlite3.connect(self.db) as c:
            return c.execute("SELECT state,attempts FROM social_jobs ORDER BY message_id").fetchall()

    def test_read_only_discovery(self):
        r=m.dispatch({"jsonrpc":"2.0","id":1,"method":"server/discover"},"demo",self.settings)
        self.assertIn("events",r["result"]["capabilities"])
        self.assertEqual({t["name"] for t in m.tools()},{"pwc_social_health","pwc_social_verify_event"})
        self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in m.tools()))

    def test_disabled(self):
        with patch.dict(os.environ,{"SOCIAL_MCP_ENABLED":"false"}):
            self.assertFalse(e.configured(self.settings))
            self.assertFalse(e.delivery_enabled(self.settings))
            with self.assertRaises(ValueError):
                m.oauth_config()

    def test_scope_and_callback(self):
        for provider,chat in [("linkedin",KEY[2]),("instagram","*"),("facebook",KEY[2])]:
            with self.assertRaises(ValueError):
                e.scope(self.settings,{"provider":provider,"conversation_id":chat})
        with patch.dict(os.environ,{"SOCIAL_MCP_CALLBACK_HOST":""}):
            with self.assertRaises(e.CallbackNotApproved):
                self.register()
        self.transport.assert_not_called()

    def test_subscribe_encrypts(self):
        self.register()
        self.assertNotIn(SECRET.encode(),self.db.read_bytes())
        self.assertEqual(e.health(self.settings)["active_subscriptions"],1)

    def test_no_replay_and_outbound(self):
        self.register()
        self.insert("old",time.time()-60)
        self.insert("out",direction="outbound")
        self.assertEqual(self.jobs(),[])

    def test_delivery_and_dedup(self):
        self.register()
        self.insert()
        e.tick(self.settings)
        e.tick(self.settings)
        self.assertEqual(self.jobs(),[("delivered",1)])
        self.assertEqual(self.transport.call_count,2)
        self.assertEqual(e.health(self.settings)["delivered_events"],1)
        self.assertTrue(e.verify_event(self.settings,{"provider":KEY[0],"conversation_id":KEY[2],"message_id":"msg1"})["draft_eligible"])

    def test_manual_reply_suppresses(self):
        self.register()
        self.insert()
        with sqlite3.connect(self.db) as c:
            c.execute("UPDATE events SET state='suppressed'")
        e.tick(self.settings)
        self.assertEqual(self.jobs(),[("cancelled",0)])
        self.assertEqual(self.transport.call_count,1)

    def test_uncertain_not_retried(self):
        self.register()
        self.insert()
        self.transport.side_effect=TimeoutError
        e.tick(self.settings)
        e.tick(self.settings)
        self.assertEqual(self.jobs(),[("uncertain",1)])

    def test_unsubscribe(self):
        self.register()
        self.insert()
        e.change_subscription(self.params,"demo-operator",self.settings,cancel=True)
        e.tick(self.settings)
        self.assertEqual(self.jobs(),[("cancelled",0)])
        self.assertEqual(e.health(self.settings)["active_subscriptions"],0)


if __name__=="__main__":
    unittest.main()
