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
