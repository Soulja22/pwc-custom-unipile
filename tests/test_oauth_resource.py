import os
import time
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
import oauth_resource as auth

ENV={"MCP_OAUTH_ISSUER":"https://issuer.example/","MCP_OAUTH_JWKS_URL":"https://issuer.example/jwks","MCP_OAUTH_RESOURCE":"https://bridge.example/mcp","MCP_OAUTH_ALLOWED_SUBJECT":"operator"}
class OAuthTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    def token(self,**changes):
        now=int(time.time())
        claims={"iss":ENV["MCP_OAUTH_ISSUER"],"aud":ENV["MCP_OAUTH_RESOURCE"],"sub":"operator","scope":auth.SCOPE,"iat":now,"exp":now+300}
        claims.update(changes)
        return jwt.encode(claims,self.key,algorithm="RS256",headers={"kid":"test"})
    @patch.dict(os.environ,ENV,clear=True)
    def test_metadata(self):
        self.assertEqual(auth.metadata()["resource"],ENV["MCP_OAUTH_RESOURCE"])
    @patch.dict(os.environ,ENV,clear=True)
    def test_claim_validation(self):
        with patch.object(auth,"jwks") as client:
            client.return_value.get_signing_key_from_jwt.return_value=SimpleNamespace(key=self.key.public_key())
            self.assertEqual(auth.verify(self.token()),"operator")
            for changes in [{"sub":"other"},{"aud":"other"},{"iss":"other"},{"scope":"other"},{"exp":int(time.time())-100}]:
                with self.subTest(changes=changes):
                    with self.assertRaises((ValueError,jwt.PyJWTError)):
                        auth.verify(self.token(**changes))
    @patch.dict(os.environ,{},clear=True)
    def test_missing_config(self):
        self.assertFalse(auth.configured())

    @patch.dict(os.environ,{**ENV,"MCP_POLICY_OPERATOR_CLIENT_ID":"dedicated-operator"},clear=True)
    def test_signed_client_scope_isolation(self):
        with patch.object(auth,"jwks") as client:
            client.return_value.get_signing_key_from_jwt.return_value=SimpleNamespace(key=self.key.public_key())
            scopes=" ".join((auth.SCOPE,auth.WRITE_SCOPE,auth.POLICY_SCOPE))
            for azp in ("chatgpt-agent","unknown-client",None):
                with self.subTest(azp=azp):
                    _,granted=auth.verify_claims(self.token(azp=azp,scope=scopes))
                    self.assertNotIn(auth.POLICY_SCOPE,granted)
                    self.assertIn(auth.WRITE_SCOPE,granted)
            _,granted=auth.verify_claims(self.token(azp="dedicated-operator",scope=scopes))
            self.assertIn(auth.POLICY_SCOPE,granted)
            self.assertNotIn(auth.WRITE_SCOPE,granted)
            _,granted=auth.verify_claims(self.token(azp="dedicated-operator",scope=auth.SCOPE))
            self.assertNotIn(auth.POLICY_SCOPE,granted)

    @patch.dict(os.environ,{**ENV,"MCP_POLICY_ADMIN_ENABLED":"true"},clear=True)
    def test_missing_operator_identity_fails_closed(self):
        with patch.object(auth,"jwks") as client:
            client.return_value.get_signing_key_from_jwt.return_value=SimpleNamespace(key=self.key.public_key())
            _,granted=auth.verify_claims(self.token(azp="dedicated-operator",scope=auth.SCOPE+" "+auth.POLICY_SCOPE))
            self.assertNotIn(auth.POLICY_SCOPE,granted)
            self.assertNotIn(auth.POLICY_SCOPE,auth.metadata()["scopes_supported"])
