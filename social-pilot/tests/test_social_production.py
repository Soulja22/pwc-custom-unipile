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
        self.raw={"is_archived":False,"muted_until":False,"folders":["INBOX_INSTAGRAM_GENERAL"],"restrictions":[],"user_id":"user","user":{"id":"user","type":"individual"},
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
        del self.history["next_cursor"]
        self.assertTrue(self.eligible())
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
            self.assertIn(p.PWC_SIGNATURE,send.call_args.args[1]["text"])


    def test_pending_request_allowed_for_preflight_only(self):
        self.raw["folders"]=["PENDING"]
        self.raw["restrictions"]=["send_message"]
        self.assertFalse(self.eligible())
        self.assertIsNone(p.history_reason(self.settings,KEY,self.raw,"canonical",self.history,self.history["data"],self.msg,True))
        self.raw["restrictions"]=["send_message","other"]
        self.assertFalse(p.permitted_chat(self.raw,KEY,"canonical",True))
        self.raw["folders"]=["SPAM"]
        self.raw["restrictions"]=[]
        self.assertFalse(p.permitted_chat(self.raw,KEY,"canonical",True))

    def test_automatic_request_acceptance_once_and_readback(self):
        ctx={"production_eligible":True,"draft_eligible":True,"request_pending":True,"_participant_id":"user",
             "canonical_chat_id":"canonical","trigger":self.msg}
        with patch("social_messaging.get_context",return_value=ctx) as read, patch("social_messaging.accept_pending") as accept:
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp)),"retry")
            accept.assert_called_once_with(self.settings,KEY,"canonical")
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp),1),"retry")
            accept.assert_called_once()
            read.return_value={**ctx,"request_pending":False}
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp),2),"ready")
        self.assertEqual(p.acceptance_state(self.settings,KEY),("user","verified"))
        self.assertEqual(p.get_diagnostic(self.settings,KEY,"mid")["reason"],"request_accepted_verified")

    def test_uncertain_acceptance_is_not_repeated(self):
        ctx={"production_eligible":True,"draft_eligible":True,"request_pending":True,"_participant_id":"user",
             "canonical_chat_id":"canonical","trigger":self.msg}
        with patch("social_messaging.get_context",return_value=ctx), patch("social_messaging.accept_pending",side_effect=TimeoutError()) as accept:
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp)),"retry")
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp),1),"retry")
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp),8),"failed")
            accept.assert_called_once()
        self.assertEqual(p.get_diagnostic(self.settings,KEY,"mid")["reason"],"request_accept_readback_unconfirmed")

    def test_excluded_and_disabled_never_accept(self):
        ctx={"production_eligible":False,"draft_eligible":False,"reason":"historical_conversation"}
        with patch("social_messaging.get_context",return_value=ctx), patch("social_messaging.accept_pending") as accept:
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp)),"skipped")
            with patch.dict(os.environ,{"SOCIAL_MCP_PRODUCTION_SENDING_ENABLED":"false"}):
                self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp)),"skipped")
            accept.assert_not_called()

    def test_provider_request_path_and_scope(self):
        with patch("social_messaging.request",return_value={"id":"canonical"}) as transport:
            s.accept_pending(self.settings,KEY,"canonical")
            transport.assert_called_once_with("acc_demo/inboxes/PENDING/chats/canonical/accept",accept=True)
            with self.assertRaises(ValueError):
                s.accept_pending(self.settings,PILOT,"canonical")
            transport.assert_called_once()


    def test_readback_distinguishes_missing_trigger_from_superseded(self):
        old={**self.msg,"message_id":"old","timestamp":iso(self.stamp-5)}
        self.assertEqual(p.readback_reason(self.raw,[old],self.msg),"trigger_missing_from_history")
        self.assertEqual(p.readback_reason(self.raw,[],self.msg),"trigger_missing_from_history")
        self.assertIsNone(p.readback_reason(self.raw,[old,self.msg],self.msg))
        newer={**self.msg,"message_id":"newer","timestamp":iso(self.stamp+1)}
        self.assertEqual(p.readback_reason(self.raw,[old,newer],self.msg),"superseded_message")
        self.assertEqual(p.readback_reason(self.raw,[old,{**newer,"direction":"outbound"}],self.msg),"human_takeover")
        self.assertEqual(p.readback_reason(self.raw,[{**self.msg,"text":"changed"}],self.msg),"message_history_inconsistent")
        self.raw["last_message_timestamp"]=iso(self.stamp-5)
        self.assertEqual(p.readback_reason(self.raw,[self.msg],self.msg),"latest_message_not_verified")

    def test_history_lag_retries_without_accept_or_write(self):
        ctx={"production_eligible":False,"draft_eligible":False,"reason":"trigger_missing_from_history"}
        with patch("social_messaging.get_context",return_value=ctx), patch("social_messaging.accept_pending") as accept:
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp)),"retry")
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp),10),"failed")
            accept.assert_not_called()
        self.assertEqual(p.get_diagnostic(self.settings,KEY,"mid"),{"state":"failed","reason":"trigger_missing_from_history"})

    def test_actual_superseded_turn_never_retried(self):
        ctx={"production_eligible":False,"draft_eligible":False,"reason":"superseded_message"}
        with patch("social_messaging.get_context",return_value=ctx), patch("social_messaging.accept_pending") as accept:
            self.assertEqual(p.prepare_event(self.settings,KEY,"mid",iso(self.stamp)),"skipped")
            accept.assert_not_called()


    def test_current_inbox_can_reconcile_stale_pending_chat(self):
        base={**self.raw,"provider":"instagram","id":"canonical","type":"1to1",
              "is_1to1":True,"is_group":False,"is_readonly":False}
        old={**base,"folders":["PENDING"],"restrictions":["send_message"],"last_message_timestamp":iso(self.stamp-5)}
        with patch("social_messaging.request",side_effect=[{"data":[base]},{"data":[]}]):
            self.assertEqual(s.reconcile_chat(old,KEY,"canonical",iso(self.stamp)),base)
        pending={**base,"folders":["PENDING"],"restrictions":["send_message"]}
        with patch("social_messaging.request",side_effect=[{"data":[base]},{"data":[pending]}]):
            with self.assertRaisesRegex(s.ReadbackMismatch,"inbox_state_inconsistent"):
                s.reconcile_chat(old,KEY,"canonical",iso(self.stamp))
        foreign={**base,"user_id":"other","user":{"id":"other","type":"individual"}}
        with patch("social_messaging.request",side_effect=[{"data":[foreign]}]):
            with self.assertRaisesRegex(s.ReadbackMismatch,"inbox_identity_mismatch"):
                s.reconcile_chat(old,KEY,"canonical",iso(self.stamp))
        restricted={**old,"restrictions":["send_message","other"]}
        with patch("social_messaging.request") as read:
            self.assertEqual(s.reconcile_chat(restricted,KEY,"canonical",iso(self.stamp)),restricted)
            read.assert_not_called()

    def test_history_fallback_crosschecks_current_trigger(self):
        def raw(m):
            return {"id":m["message_id"],"timestamp":m["timestamp"],"provider":"instagram",
                "chat_id":"canonical","text":m["text"],"is_sender":m["direction"]=="outbound"}
        old={**self.msg,"message_id":"old","timestamp":iso(self.stamp-5)}
        stale={"data":[raw(old)]}
        current={"data":[raw(self.msg),raw(old)]}
        path="acc_demo/chats/canonical/messages"
        with patch("social_messaging.request",side_effect=[current,{"data":[raw(self.msg)],"next_cursor":"more"}]) as read:
            h,m=s.reconcile_history(path,"instagram","canonical",20,stale,[old],self.msg,self.raw)
            self.assertEqual(h,current)
            self.assertEqual(m,[old,self.msg])
            self.assertEqual(read.call_count,2)
        newer={**self.msg,"message_id":"newer","direction":"outbound","timestamp":iso(self.stamp+1)}
        with patch("social_messaging.request",side_effect=[current,{"data":[raw(newer)]}]):
            with self.assertRaisesRegex(s.ReadbackMismatch,"human_takeover"):
                s.reconcile_history(path,"instagram","canonical",20,stale,[old],self.msg,self.raw)
        with patch("social_messaging.request",side_effect=[{"data":[raw(self.msg)]}]):
            with self.assertRaisesRegex(s.ReadbackMismatch,"message_history_inconsistent"):
                s.reconcile_history(path,"instagram","canonical",20,stale,[old],self.msg,self.raw)
        with patch("social_messaging.request") as read:
            s.reconcile_history(path,"instagram","canonical",20,{"data":[raw(old)],"next_cursor":"more"},[old],self.msg,self.raw)
            read.assert_not_called()


    def test_production_read_permissions_are_not_a_false_send_denial(self):
        import social_mcp as m
        args={"provider":KEY[0],"conversation_id":KEY[2],"message_id":"mid"}
        ctx={"send_authorized":False,"provider_verified":True,"production_eligible":True,
             "draft_eligible":True,"latest_inbound":True,"newer_outbound_observed":False,"policy_blocked":False}
        for scopes in (frozenset({m.SCOPE}),frozenset({m.SCOPE,m.WRITE_SCOPE})):
            value=m.production_read_result("context",ctx,self.settings,args,scopes)
            self.assertNotIn("send_authorized",value)
            self.assertTrue(value["reply_submission_eligible"])
            self.assertEqual(value["write_scope_present_on_read_request"],m.WRITE_SCOPE in scopes)
            self.assertTrue(value["production_send_gate_enabled"])
        status=m.production_read_result("status",{"status":"not_attempted","send_authorized":False},self.settings,args,{m.SCOPE})
        self.assertNotIn("send_authorized",status)
        self.assertEqual(status["status"],"not_attempted")
        with patch.dict(os.environ,{"SOCIAL_MCP_PRODUCTION_SENDING_ENABLED":"false"}):
            value=m.production_read_result("context",ctx,self.settings,args,{m.SCOPE,m.WRITE_SCOPE})
            self.assertFalse(value["reply_submission_eligible"])
        value=m.production_read_result("context",{**ctx,"policy_blocked":True},self.settings,args,{m.SCOPE,m.WRITE_SCOPE})
        self.assertFalse(value["reply_submission_eligible"])
        # No change to the actual OAuth write guard.
        req={"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"pwc_social_send_reply","arguments":{**args,"text":"Synthetic"}}}
        with patch("social_messaging.send_reply") as send:
            r=m.dispatch(req,"demo",self.settings,frozenset({m.SCOPE}))
            self.assertTrue(r["result"]["isError"])
            send.assert_not_called()

    def test_production_dispatch_queue_and_verified_delivery(self):
        import social_mcp as m
        args={"provider":KEY[0],"conversation_id":KEY[2],"message_id":"mid"}
        raw_msg={"id":"mid","timestamp":self.msg["timestamp"],"provider":"instagram","chat_id":"canonical",
                 "text":self.msg["text"],"is_sender":False}
        raw_chat={**self.raw,"id":"canonical","provider":"instagram","type":"1to1",
                  "user":{**self.raw["user"],"display_name":"Tunde Adeyemi","public_identifier":"tunde_ade"},
                  "is_1to1":True,"is_group":False,"is_readonly":False}
        submitted=[]
        def transport(path,text=None,**kw):
            if path.endswith("/messages/send"):
                submitted.append(text)
                return {"id":"sent"}
            if path.endswith("/messages/sent"):
                return {**raw_msg,"id":"sent","text":submitted[0],"is_sender":True}
            if path.endswith("/messages/mid"):
                return raw_msg
            if "/messages?limit=" in path:
                return {"data":[raw_msg]}
            return raw_chat
        def call(name,values,scopes):
            r=m.dispatch({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":name,"arguments":values}},
                         "demo",self.settings,frozenset(scopes))
            self.assertFalse(r["result"].get("isError",False))
            return json.loads(r["result"]["content"][0]["text"])
        with patch("social_messaging.request",side_effect=transport):
            ctx=call("pwc_social_get_conversation_context",{**args,"limit":20},{m.SCOPE})
            self.assertTrue(ctx["reply_submission_eligible"])
            self.assertEqual(ctx["recipient_first_name"],"Tunde")
            self.assertEqual(call("pwc_social_get_reply_status",args,{m.SCOPE})["status"],"not_attempted")
            queued=call("pwc_social_send_reply",{**args,"text":"Thanks for your enquiry."},{m.SCOPE,m.WRITE_SCOPE})
            self.assertEqual(queued["status"],"queued")
            self.assertEqual(submitted,[])
            p.tick(self.settings)
            self.assertEqual(submitted,[])
            with patch("time.time",return_value=self.stamp+61):
                p.tick(self.settings)
                p.tick(self.settings)
                self.assertEqual(call("pwc_social_get_reply_status",args,{m.SCOPE})["status"],"verified")
            self.assertEqual(len(submitted),1)
            self.assertIn(p.PWC_SIGNATURE,submitted[0])
            self.assertTrue(submitted[0].startswith("Hi Tunde,\n\n"))

    def test_instagram_production_signature(self):
        self.assertEqual(p.signed_reply("Thank you."),"Thank you.\n\nDr Daniel Moses\nProperty Wealth Corporation")
        signed=p.signed_reply("Thank you.")
        self.assertEqual(p.signed_reply(signed),signed)
        self.assertEqual(p.signed_reply("Thank you.\n\n"+p.LEGACY_SIGNATURE),signed)
        # Signature normalization does not remove a truthful answer to an
        # explicit question about automation or who is responding.
        self.assertEqual(p.signed_reply("This account uses automated assistance."),
                         "This account uses automated assistance.\n\n"+p.PWC_SIGNATURE)


    def test_recipient_name_from_profile_and_conversation(self):
        user={"id":"user","type":"individual","display_name":"Tunde Adeyemi","public_identifier":"tunde_ade"}
        raw={**self.raw,"name":"Tunde Adeyemi","user":user}
        self.assertEqual(p.recipient_first_name(raw,[self.msg]),"Tunde")
        self.assertEqual(p.recipient_first_name({**raw,"user":{**user,"display_name":"Dr Sunday Afolabi"}} ,[]),"Sunday")
        self.assertEqual(p.recipient_first_name({**raw,"user":{**user,"display_name":"builvanta","public_identifier":"builvanta"}},[]),None)
        self.assertEqual(p.recipient_first_name({**raw,"user":{**user,"display_name":"Property Wealth Corporation"}},[]),None)
        self.assertEqual(p.recipient_first_name({**raw,"user":{**user,"display_name":"Tunde_2026"}},[]),None)
        self.assertEqual(p.recipient_first_name({**raw,"user":{**user,"display_name":"builvanta","first_name":"Tunde"}},[]),"Tunde")
        self.assertEqual(p.recipient_first_name(raw,[{**self.msg,"text":"My name is Chidi. I would like to invest."}]),"Chidi")
        self.assertIsNone(p.recipient_first_name(raw,[{**self.msg,"text":"My name is Chidi."},{**self.msg,"text":"My name is Tunde."}]))
        self.assertIsNone(p.recipient_first_name({**raw,"user_id":"different"},[]))

    def test_greeting_and_signature_format(self):
        expected="Hi Tunde,\n\nThank you for your enquiry."
        self.assertEqual(p.greeting_reply("Thank you for your enquiry.","Tunde"),expected)
        self.assertEqual(p.greeting_reply("Hello Tunde,\n\nThank you for your enquiry.","Tunde"),expected)
        self.assertEqual(p.greeting_reply(expected,"Tunde"),expected)
        self.assertEqual(p.greeting_reply("Hi Builvanta,\n\nThank you."),"Hello,\n\nThank you.")
        self.assertEqual(p.signed_reply(p.greeting_reply("Thank you.","Tunde")),
                         "Hi Tunde,\n\nThank you.\n\nDr Daniel Moses\nProperty Wealth Corporation")


    def test_enrolled_pilot_is_exact_and_requires_fresh_event(self):
        prior=self.start-20
        enrolled=self.stamp-5
        config=[list(PILOT)+["canonical","user","anchor",iso(prior),iso(enrolled)]]
        anchor={**self.msg,"message_id":"anchor","timestamp":iso(prior)}
        old={**self.msg,"message_id":"old","timestamp":iso(prior-5)}
        current=self.msg
        history={"data":[current,anchor],"next_cursor":None}
        with patch.dict(os.environ,{"SOCIAL_MCP_ENROLLED_PILOTS_JSON":json.dumps(config)}):
            self.assertTrue(p.production_key(self.settings[2],PILOT))
            self.assertFalse(p.production_key(self.settings[2],MARK))
            self.assertFalse(p.permitted_chat({**self.raw,"user_id":"wrong","user":{"id":"wrong","type":"individual"}},PILOT,"canonical"))
            self.assertFalse(p.permitted_chat(self.raw,PILOT,"other"))
            self.assertFalse(p.permitted_chat({**self.raw,"folders":["PENDING"],"restrictions":["send_message"]},PILOT,"canonical",True))
            self.assertTrue(p.history_allowed(self.settings,PILOT,self.raw,"canonical",history,[anchor,current],current))
            self.assertFalse(p.history_allowed(self.settings,PILOT,self.raw,"canonical",history,[old,anchor,current],current))
            self.assertFalse(p.history_allowed(self.settings,PILOT,self.raw,"canonical",{"data":[current]},[current],current))
            self.assertFalse(p.history_allowed(self.settings,PILOT,self.raw,"canonical",history,[anchor,current],anchor))
            self.assertFalse(p.history_allowed(self.settings,KEY,self.raw,"canonical",history,[anchor,current],current))
            def raw(m):
                return {"id":m["message_id"],"provider":"instagram","chat_id":"canonical",
                        "timestamp":m["timestamp"],"text":m["text"],"is_sender":m["direction"]=="outbound"}
            window,projected=s.enrolled_history_window({"data":[raw(current),raw(anchor),raw(old)],"next_cursor":"older"},PILOT,"canonical",20)
            self.assertEqual(projected,[anchor,current])
            self.assertIsNone(window["next_cursor"])
            with self.assertRaises(s.ReadbackMismatch):
                s.enrolled_history_window({"data":[raw(current)],"next_cursor":"older"},PILOT,"canonical",20)
        self.assertFalse(p.production_key(self.settings[2],PILOT))

if __name__=="__main__":
    unittest.main()
