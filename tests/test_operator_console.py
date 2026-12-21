import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit,parse_qs
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from app import app
import operator_console as console
import oauth_resource as auth

class OperatorConsoleTests(unittest.TestCase):
    def setUp(self):
        self.key=Fernet.generate_key()
        self.env=patch.dict(os.environ,{"MCP_OAUTH_ISSUER":"https://issuer.example/","MCP_OAUTH_JWKS_URL":"https://issuer.example/jwks","MCP_OAUTH_RESOURCE":"https://bridge.example/mcp","MCP_OAUTH_ALLOWED_SUBJECT":"operator","MCP_POLICY_OPERATOR_CLIENT_ID":"operator-client","MCP_POLICY_OPERATOR_CLIENT_SECRET":"test-only-secret","MCP_POLICY_OPERATOR_SESSION_KEY":self.key.decode(),"MCP_OPERATOR_CONSOLE_ENABLED":"true","MCP_POLICY_ADMIN_ENABLED":"false","UNIPILE_ACCOUNT_ID":"acc_test"},clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client=TestClient(app,base_url="https://bridge.example",follow_redirects=False)

    def session(self,scopes):
        self.client.cookies.set(console.COOKIE,console.seal({"token":"test-token","csrf":"test-csrf"},Fernet(self.key)))
        p=patch.object(auth,"verify_claims",return_value=("operator",frozenset(scopes)))
        p.start()
        self.addCleanup(p.stop)

    def test_login_pkce_and_secure_cookie(self):
        response=self.client.get("/operator/login")
        self.assertEqual(response.status_code,303)
        url=urlsplit(response.headers["location"])
        self.assertEqual(url.netloc,"issuer.example")
        args=parse_qs(url.query)
        self.assertEqual(args["code_challenge_method"],["S256"])
        self.assertEqual(args["redirect_uri"],["https://bridge.example/operator/callback"])
        self.assertEqual(set(args["scope"][0].split()),{auth.SCOPE,auth.POLICY_SCOPE})
        self.assertNotIn("client_secret",args)
        for attr in ("Secure","HttpOnly","SameSite=lax","Path=/"):
            self.assertIn(attr,response.headers["set-cookie"])
        self.assertEqual(response.headers["cache-control"],"no-store")

    def test_invalid_callback_never_exchanges_code(self):
        self.client.get("/operator/login")
        with patch.object(console,"build_opener") as opener:
            response=self.client.get("/operator/callback?state=wrong&code=test")
            self.assertIn("Sign-in failed",response.text)
            opener.assert_not_called()

    def test_console_disabled(self):
        with patch.dict(os.environ,{"MCP_OPERATOR_CONSOLE_ENABLED":"false"}):
            self.assertEqual(self.client.get("/operator").status_code,503)

    def test_agent_token_cannot_manage(self):
        self.session({auth.SCOPE,auth.WRITE_SCOPE})
        with patch.object(console,"set_paused") as setter:
            response=self.client.post("/operator/policy",data={"csrf":"test-csrf","conversation_id":"CLASSIC_2-test","action":"pause"})
            self.assertEqual(response.status_code,401)
            setter.assert_not_called()

    def test_csrf_mismatch_rejected(self):
        self.session({auth.SCOPE,auth.POLICY_SCOPE})
        with patch.object(console,"set_paused") as setter:
            response=self.client.post("/operator/policy",data={"csrf":"wrong","conversation_id":"CLASSIC_2-test","action":"pause"})
            self.assertEqual(response.status_code,403)
            setter.assert_not_called()

    def test_writes_disabled_lookup_allowed(self):
        self.session({auth.SCOPE,auth.POLICY_SCOPE})
        with patch.object(console,"personal_chat",return_value=True),patch.object(console,"block_reason",return_value="persistent_opt_out"),patch.object(console,"set_paused") as setter:
            data={"csrf":"test-csrf","conversation_id":"CLASSIC_2-test","action":"pause"}
            self.assertEqual(self.client.post("/operator/policy",data=data).status_code,503)
            data["action"]="lookup"
            response=self.client.post("/operator/policy",data=data)
            self.assertEqual(response.status_code,200)
            self.assertIn("persistent_opt_out",response.text)
            setter.assert_not_called()

    def test_resume_preserves_optout(self):
        self.session({auth.SCOPE,auth.POLICY_SCOPE})
        with patch.dict(os.environ,{"MCP_POLICY_ADMIN_ENABLED":"true"}),patch.object(console,"personal_chat",return_value=True),patch.object(console,"block_reason",return_value="persistent_opt_out"),patch.object(console,"set_paused") as setter:
            response=self.client.post("/operator/policy",data={"csrf":"test-csrf","conversation_id":"CLASSIC_2-test","action":"resume"})
            self.assertEqual(response.status_code,200)
            setter.assert_called_once_with("acc_test","CLASSIC_2-test",False)
            self.assertIn("persistent_opt_out",response.text)
