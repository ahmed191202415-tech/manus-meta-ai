"""OAuth settings shared by the MCP resource and its authorization server."""
import base64
import hashlib
import hmac
import re
from urllib.parse import urlparse

from fastapi import HTTPException

from app.config import PUBLIC_BASE_URL

READ_SCOPE = "ads.read"
WRITE_SCOPE = "ads.write"


def writes_enabled():
    import os
    return os.getenv("MCP_WRITES_ENABLED", "").lower() in {"1", "true", "yes"}


def supported_scopes():
    return [READ_SCOPE, WRITE_SCOPE] if writes_enabled() else [READ_SCOPE]
_CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_VERIFIER = re.compile(r"^[A-Za-z0-9._~\-]{43,128}$")


def issuer() -> str:
    base = PUBLIC_BASE_URL.rstrip("/")
    if not base or (urlparse(base).scheme != "https" and not base.startswith("http://localhost")):
        raise HTTPException(503, "PUBLIC_BASE_URL must be configured for MCP OAuth")
    return base


def resource() -> str:
    return issuer() + "/mcp/"


def validate_redirect(uri: str) -> None:
    parsed = urlparse(uri)
    if parsed.scheme != "https" or parsed.netloc != "chatgpt.com" or parsed.fragment or parsed.username or parsed.password:
        raise HTTPException(400, "Invalid MCP redirect_uri")
    if parsed.path != "/connector_platform_oauth_redirect" and not re.fullmatch(r"/connector/oauth/[A-Za-z0-9_-]+", parsed.path):
        raise HTTPException(400, "Invalid MCP redirect_uri")
    if parsed.query:
        raise HTTPException(400, "Invalid MCP redirect_uri")


def validate_challenge(challenge: str, method: str) -> None:
    if method != "S256" or not _CHALLENGE.fullmatch(challenge):
        raise HTTPException(400, "PKCE S256 is required")


def verify_pkce(verifier: str, challenge: str) -> bool:
    if not _VERIFIER.fullmatch(verifier):
        return False
    computed = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return hmac.compare_digest(computed, challenge)


def pending_context(request) -> dict | None:
    value = request.session.get("mcp_oauth_context")
    return value if isinstance(value, dict) else None


def code_for_request(request, tenant_id: str, meta_user_id: str, create_auth_code):
    context = pending_context(request)
    if context:
        if context.get("redirect_uri") != request.session.get("gpt_oauth_redirect_uri"):
            raise HTTPException(400, "MCP OAuth redirect mismatch")
        validate_redirect(context["redirect_uri"])
        if context.get("resource") != resource():
            raise HTTPException(400, "MCP OAuth resource mismatch")
    args = {"tenant_id": tenant_id, "meta_user_id": meta_user_id}
    if context:
        args["mcp_context"] = context
    code = create_auth_code(**args)
    request.session.pop("mcp_oauth_context", None)
    return code
