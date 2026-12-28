"""Synthetic production safeguards. No actual provider calls."""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from cryptography.fernet import Fernet
import social_production as p
import social_events as e
import social_messaging as s

KEY=("instagram","acc_demo","new_chat")
PILOT=("instagram","acc_demo","test_chat")
MARK=("instagram","acc_demo",p.MARKER)
def iso(t): return datetime.fromtimestamp(t,timezone.utc).isoformat()

class ProductionTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"test.db"
        self.settings=("synthetic",self.db,{PILOT,MARK})
        self.start=time.time()-120
        self.stamp=time.time()-10
        env=patch.dict(os.environ,{"SOCIAL_MCP_PRODUCTION_ACCOUNT":"acc_demo","SOCIAL_MCP_PRODUCTION_START":iso(self.start),
            "SOCIAL_MCP_PRODUCTION_SENDING_ENABLED":"true","SOCIAL_MCP_MESSAGING_TOOLS_ENABLED":"true",
            "SOCIAL_MCP_UNIPILE_API_KEY":"fake","SOCIAL_MCP_SENDING_ENABLED":"false",
            "SOCIAL_MCP_SUBSCRIPTION_KEY":Fernet.generate_key().decode()})
        env.start()
        self.addCleanup(env.stop)
        with sqlite3.connect(self.db) as c:
            e.schema(c)
            c.execute("INSERT INTO social_subscriptions VALUES (?,?,?,?,?,?,?,?,1)",("sub",)+MARK+("https://callback.example.test/","fake",self.start,time.time()+300))
            c.execute("CREATE TABLE events(provider TEXT, account TEXT, chat TEXT,event_id TEXT,message_id TEXT,stamp TEXT,direction TEXT,state TEXT)")
            c.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",KEY+("evt","mid",iso(self.stamp),"inbound","pending_context"))
        self.raw={"is_archived":False,"muted_until":False,"restrictions":[],"user_id":"user","user":{"id":"user","type":"individual"},
                  "last_message_timestamp":iso(self.stamp)}
        self.msg={"message_id":"mid","timestamp":iso(self.stamp),"direction":"inbound","text":"I'm interested in property investment, can you help?","text_truncated":False}
        self.history={"data":[self.msg],"next_cursor":None}

    def eligible(self):
        return p.history_allowed(self.settings,KEY,self.raw,"canonical",self.history,self.history["data"],self.msg)

    def test_scope_and_intent(self):
        self.assertTrue(p.production_key(self.settings[2],KEY))
        self.assertFalse(p.production_key(self.settings[2],("linkedin","acc_demo","new_chat")))
        self.assertFalse(p.production_key(self.settings[2],PILOT))
        self.assertTrue(p.candidate(self.msg["text"]))
        self.assertFalse(p.candidate("Hi brother, interested in property investment?"))
        self.assertFalse(p.candidate("hello"))
        self.assertEqual(e.scope(self.settings,{"provider":"instagram","conversation_id":p.MARKER},subscription=True),MARK)
        with self.assertRaises(ValueError):
            e.scope(self.settings,{"provider":"instagram","conversation_id":"unknown"},subscription=True)

    def test_eligible_new_only(self):
        self.assertTrue(self.eligible())
        self.history["next_cursor"]="next"
        self.assertFalse(self.eligible())
        self.history["next_cursor"]=None
        self.history["data"].insert(0,{"message_id":"old","timestamp":iso(self.start-1),"direction":"inbound","text":"hello","text_truncated":False})
        self.assertFalse(self.eligible())

    def test_manual_and_denied(self):
        self.history["data"].insert(0,{"message_id":"human","timestamp":iso(self.stamp-1),"direction":"outbound","text":"Hi","text_truncated":False})
        self.assertFalse(self.eligible())
        self.history["data"].pop(0)
        with patch.dict(os.environ,{"SOCIAL_MCP_PERSONAL_IDS_JSON":'["user"]'}):
            self.assertFalse(self.eligible())
        self.raw["last_message_timestamp"]=iso(self.stamp+10)
        self.assertFalse(self.eligible())

    def test_queue_delay_dedupe_and_kill_switch(self):
        ctx={"timestamp":iso(self.stamp)}
        self.assertEqual(p.queue_reply(self.settings,KEY,"mid","Synthetic reply",ctx)["status"],"queued")
        self.assertEqual(p.queue_reply(self.settings,KEY,"mid","Synthetic reply",ctx)["status"],"blocked")
        self.assertNotIn(b"Synthetic reply",self.db.read_bytes())
        with patch("social_messaging.send_reply") as send:
            p.tick(self.settings)
            send.assert_not_called()
            with patch.dict(os.environ,{"SOCIAL_MCP_PRODUCTION_SENDING_ENABLED":"false"}):
                p.tick(self.settings)
            send.assert_not_called()
        with sqlite3.connect(self.db) as c:
            self.assertEqual(c.execute("SELECT state FROM social_reply_ledger").fetchone(),("rejected",))
            self.assertEqual(c.execute("SELECT count(*) FROM social_delayed_replies").fetchone(),(0,))

    def test_delay_recheck_at_due(self):
        self.stamp=time.time()-61
        self.assertEqual(p.queue_reply(self.settings,KEY,"mid","Synthetic reply",{"timestamp":iso(self.stamp)})["status"],"queued")
        with patch("social_messaging.send_reply",return_value={"status":"blocked"}) as send:
            p.tick(self.settings)
            p.tick(self.settings)
            send.assert_called_once()
            self.assertTrue(send.call_args.kwargs["_queued"])
            self.assertIn(p.AI_SIGNATURE,send.call_args.args[1]["text"])

if __name__=="__main__":
    unittest.main()
