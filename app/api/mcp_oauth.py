"""OAuth 2.1 discovery and PKCE token exchange for the ChatGPT MCP plugin.

The legacy GPT Actions OAuth endpoints are preserved. The MCP flow reuses
the existing tenant portal and stores PKCE-bound, single-use authorization codes.
"""
from datetime import datetime, timezone
import hmac

from fastapi import APIRouter, Form, HTTPException, Request

from app.config import MCP_OAUTH_CLIENT_ID, MCP_OAUTH_CLIENT_SECRET
from app.core.mcp_oauth import (
    READ_SCOPE, WRITE_SCOPE, supported_scopes, issuer, resource, validate_challenge, validate_redirect, verify_pkce,
)
from app.core.oauth_store import (
    consume_mcp_auth_code, create_app_token, get_mcp_auth_code,
)
from app.api.oauth_gpt import oauth_authorize

router = APIRouter(tags=["mcp-oauth"])


@router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
@router.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
async def protected_resource_metadata():
    return {"resource": resource(), "authorization_servers": [issuer()], "scopes_supported": supported_scopes()}


@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
async def authorization_server_metadata():
    origin = issuer()
    return {
        "issuer": origin,
        "authorization_endpoint": origin + "/oauth/mcp/authorize",
        "token_endpoint": origin + "/oauth/mcp/token",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post"],
        "scopes_supported": supported_scopes(),
    }


@router.get("/oauth/mcp/authorize", include_in_schema=False)
async def mcp_authorize(
    request: Request, client_id: str, redirect_uri: str, response_type: str = "code",
    state: str = "", scope: str = READ_SCOPE, resource_uri: str = "",
    code_challenge: str = "", code_challenge_method: str = "",
):
    # ChatGPT uses the standard query parameter `resource`, which FastAPI
    # exposes below from the query rather than the similarly named helper.
    requested_resource = request.query_params.get("resource", resource_uri)
    if not MCP_OAUTH_CLIENT_SECRET or client_id != MCP_OAUTH_CLIENT_ID:
        raise HTTPException(400, "Unknown MCP OAuth client")
    if response_type != "code" or requested_resource != resource():
        raise HTTPException(400, "Invalid MCP OAuth resource or response type")
    scopes = set(scope.split())
    if READ_SCOPE not in scopes or not scopes.issubset(supported_scopes()):
        raise HTTPException(400, "Unsupported OAuth scope")
    validate_redirect(redirect_uri)
    validate_challenge(code_challenge, code_challenge_method)
    request.session["mcp_oauth_context"] = {
        "client_id": client_id, "redirect_uri": redirect_uri,
        "resource": requested_resource, "code_challenge": code_challenge, "scope": scope,
    }
    return await oauth_authorize(request, client_id, redirect_uri, response_type, state, scope)


@router.post("/oauth/mcp/token", include_in_schema=False)
async def mcp_token(
    grant_type: str = Form(...), code: str = Form(...),
    client_id: str = Form(...), client_secret: str = Form(...),
    redirect_uri: str = Form(...), code_verifier: str = Form(...),
    requested_resource: str = Form("", alias="resource"),
):
    if not MCP_OAUTH_CLIENT_SECRET or not hmac.compare_digest(client_id, MCP_OAUTH_CLIENT_ID) or not hmac.compare_digest(client_secret, MCP_OAUTH_CLIENT_SECRET):
        raise HTTPException(401, "Invalid MCP OAuth client")
    if grant_type != "authorization_code" or requested_resource != resource():
        raise HTTPException(400, "Invalid MCP token request")
    validate_redirect(redirect_uri)
    row = get_mcp_auth_code(code)
    if not row or not row.get("mcp_code_challenge") or row.get("used"):
        raise HTTPException(400, "Invalid or expired MCP authorization code")
    expires_at = datetime.fromisoformat(str(row["expires_at"]).replace("Z", "+00:00"))
    if expires_at <= datetime.now(timezone.utc):
        raise HTTPException(400, "Invalid or expired MCP authorization code")
    if not (hmac.compare_digest(str(row["mcp_client_id"]), client_id)
            and hmac.compare_digest(str(row["mcp_redirect_uri"]), redirect_uri)
            and hmac.compare_digest(str(row["mcp_resource"]), requested_resource)
            and verify_pkce(code_verifier, str(row["mcp_code_challenge"]))):
        raise HTTPException(400, "MCP authorization code binding failed")
    row = consume_mcp_auth_code(code)
    if not row:
        raise HTTPException(400, "MCP authorization code already used")
    write = code.startswith("code_mcp_write_") and WRITE_SCOPE in supported_scopes()
    token = create_app_token(row["tenant_id"], row["meta_user_id"], mcp_resource=requested_resource, mcp_write=write)
    from fastapi.responses import JSONResponse
    return JSONResponse({"access_token": token, "token_type": "Bearer", "expires_in": 86400, "scope": READ_SCOPE + (" " + WRITE_SCOPE if write else "")}, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})
