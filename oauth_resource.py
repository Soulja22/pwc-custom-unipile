"""OAuth resource-server verification for a single authorised PWC operator."""
import os
import jwt
from jwt import PyJWKClient
from functools import lru_cache
from urllib.parse import urlsplit

SCOPE="pwc.linkedin.read"
WRITE_SCOPE="pwc.linkedin.write"
POLICY_SCOPE="pwc.linkedin.policy.manage"
KEYS=("MCP_OAUTH_ISSUER","MCP_OAUTH_JWKS_URL","MCP_OAUTH_RESOURCE","MCP_OAUTH_ALLOWED_SUBJECT")

def config():
    c={k:os.getenv(k,"").strip() for k in KEYS}
    if not all(c.values()):
        raise ValueError("OAuth configuration incomplete")
    for k in KEYS[:3]:
        p=urlsplit(c[k])
        if p.scheme!="https" or not p.hostname or p.username or p.password or p.fragment or p.query:
            raise ValueError("Invalid OAuth URL")
    return c

def configured():
    try:
        config()
        return True
    except ValueError:
        return False

@lru_cache(maxsize=4)
def jwks(url):
    return PyJWKClient(url,cache_jwk_set=True,lifespan=300,timeout=5)

def policy_operator_configured():
    return bool(os.getenv("MCP_POLICY_OPERATOR_CLIENT_ID","").strip())

def metadata():
    c=config()
    return {"resource":c["MCP_OAUTH_RESOURCE"],"authorization_servers":[c["MCP_OAUTH_ISSUER"]],"scopes_supported":[SCOPE,WRITE_SCOPE]+([POLICY_SCOPE] if policy_operator_configured() and os.getenv("MCP_POLICY_ADMIN_ENABLED","").lower()=="true" else []),"bearer_methods_supported":["header"]}

def verify_claims(token):
    c=config()
    if not isinstance(token,str) or len(token)>16384 or not token:
        raise ValueError("Invalid token")
    header=jwt.get_unverified_header(token)
    if header.get("alg")!="RS256" or not isinstance(header.get("kid"),str):
        raise ValueError("Unsupported token")
    key=jwks(c["MCP_OAUTH_JWKS_URL"]).get_signing_key_from_jwt(token)
    claims=jwt.decode(token,key.key,algorithms=["RS256"],issuer=c["MCP_OAUTH_ISSUER"],audience=c["MCP_OAUTH_RESOURCE"],options={"require":["exp","iss","aud","sub","iat"]},leeway=15)
    if claims["sub"]!=c["MCP_OAUTH_ALLOWED_SUBJECT"]:
        raise ValueError("Subject not authorised")
    scopes=claims.get("scope","")
    if not isinstance(scopes,str) or SCOPE not in scopes.split():
        raise ValueError("Scope not authorised")
    granted=set(scopes.split())
    operator=os.getenv("MCP_POLICY_OPERATOR_CLIENT_ID","").strip()
    client=claims.get("azp")
    # Only a signed token issued to the dedicated operator client can manage policy.
    if not operator or client!=operator:
        granted.discard(POLICY_SCOPE)
    else:
        granted.discard(WRITE_SCOPE)
    return claims["sub"], frozenset(granted)

def verify(token):
    return verify_claims(token)[0]
