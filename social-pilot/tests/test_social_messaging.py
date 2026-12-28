"""Synthetic tests for scoped read and write. No real provider calls."""
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime,timezone
from pathlib import Path
from unittest.mock import patch

import social_messaging as s
import social_mcp as m

KEY=("instagram","acc_demo","webhook_demo")
CANON="canonical_demo"
ARGS={"provider":"instagram","conversation_id":"webhook_demo","message_id":"inbound"}
STAMP=datetime.now(timezone.utc).isoformat()

def item(mid="inbound",out=False,text="A test question",stamp=STAMP):
    return {"id":mid,"provider":"instagram","chat_id":CANON,"timestamp":stamp,"is_sender":out,"text":text}

class MessagingTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings=("fake",Path(tmp.name)/"db.sqlite",{KEY})
        env=patch.dict(os.environ,{"SOCIAL_MCP_MESSAGING_TOOLS_ENABLED":"true","SOCIAL_MCP_UNIPILE_API_KEY":"synthetic",
            "SOCIAL_MCP_SENDING_ENABLED":"true","SOCIAL_MCP_CHAT_ALIASES_JSON":json.dumps([list(KEY)+[CANON]])})
        env.start()
        self.addCleanup(env.stop)
        with sqlite3.connect(self.settings[1]) as c:
            c.execute("CREATE TABLE events(provider TEXT, account TEXT, chat TEXT,event_id TEXT,message_id TEXT,stamp TEXT,direction TEXT,state TEXT)")
            c.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",KEY+("event","inbound",STAMP,"inbound","pending_context"))
        self.history=[item()]
        self.transport=patch("social_messaging.request",side_effect=self.provider)
        self.mock=self.transport.start()
        self.addCleanup(self.transport.stop)
        self.sends=0

    def provider(self,path,text=None):
        if path.endswith("/messages/send"):
            self.sends+=1
            if text=="uncertain":
                raise TimeoutError()
            return {"id":"sent"}
        if path.endswith("/messages/sent"):
            return item("sent",True,"Pilot reply")
        if path.endswith("/messages/inbound"):
            return self.history[0]
        if "/messages?limit=" in path:
            return {"data":self.history}
        return {"provider":"instagram","id":CANON,"is_1to1":True,"is_group":False,"type":"1to1","is_readonly":False,"folders":["INBOX"]}

    def send(self,text="Pilot reply"):
        return s.send_reply(self.settings,{**ARGS,"text":text})

    def test_read_write_tool_scopes(self):
        tools={x["name"]:x for x in m.tools()}
        read=tools["pwc_social_get_conversation_context"]
        write=tools["pwc_social_send_reply"]
        self.assertTrue(read["annotations"]["readOnlyHint"])
        self.assertFalse(write["annotations"]["readOnlyHint"])
        self.assertEqual(write["securitySchemes"][0]["scopes"],[m.SCOPE,m.WRITE_SCOPE])
        req={"jsonrpc":"2.0","id":1,"method":"tools/call",
             "params":{"name":"pwc_social_send_reply","arguments":{**ARGS,"text":"Pilot reply"}}}
        r=m.dispatch(req,"demo",self.settings,frozenset({m.SCOPE}))
        self.assertTrue(r["result"]["isError"])
        self.mock.assert_not_called()
        with patch.dict(os.environ,{"SOCIAL_MCP_SENDING_ENABLED":"false"}):
            r=m.dispatch(req,"demo",self.settings,frozenset({m.SCOPE,m.WRITE_SCOPE}))
        self.assertEqual(json.loads(r["result"]["content"][0]["text"])["reason"],"sending_disabled")
        self.mock.assert_not_called()

    def test_context_alias(self):
        c=s.get_context(self.settings,ARGS)
        self.assertTrue(c["draft_eligible"])
        self.assertEqual(c["trigger"]["text"],"A test question")
        self.assertFalse(c["send_authorized"])

    def test_disabled(self):
        with patch.dict(os.environ,{"SOCIAL_MCP_SENDING_ENABLED":"false"}):
            self.assertEqual(self.send()["reason"],"sending_disabled")
        self.mock.assert_not_called()

    def test_no_outside_scope(self):
        with self.assertRaises(ValueError):
            s.get_context(self.settings,{**ARGS,"provider":"facebook"})
        self.mock.assert_not_called()

    def test_suppression(self):
        self.history.append(item("manual",True,"Already answered",datetime.now(timezone.utc).isoformat()))
        self.assertEqual(self.send()["status"],"blocked")
        self.assertEqual(self.sends,0)

    def test_optout(self):
        self.history=[item(text="Do not contact me")]
        self.assertEqual(self.send()["status"],"blocked")
        self.history=[item()]
        self.assertEqual(self.send()["status"],"blocked")
        self.assertEqual(self.sends,0)

    def test_verified_and_no_duplicate(self):
        self.assertEqual(self.send()["status"],"verified")
        self.assertEqual(self.send()["status"],"blocked")
        self.assertEqual(self.sends,1)
        self.assertEqual(s.reply_status(self.settings,ARGS)["status"],"verified")

    def test_uncertain_not_retried(self):
        self.assertEqual(self.send("uncertain")["status"],"uncertain")
        self.assertEqual(self.send()["status"],"blocked")
        self.assertEqual(self.sends,1)

if __name__=="__main__":
    unittest.main()
