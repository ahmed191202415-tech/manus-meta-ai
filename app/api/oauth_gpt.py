from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from urllib.parse import urlencode

from app.config import GPT_OAUTH_CLIENT_ID, GPT_OAUTH_CLIENT_SECRET, PORTAL_PATH, PUBLIC_BASE_URL
from app.core.connection_resolver import resolve_tenant_connection_state
from app.core.gpt_oauth_state import encode_gpt_oauth_state
from app.core.mcp_oauth import code_for_request, pending_context
from app.core.auth import _clear_meta_session, _validate_meta_access_token
from app.core.oauth_store import (
    create_app_token,
    create_auth_code,
    consume_auth_code,
    get_active_meta_connection_for_tenant,
    get_tenant_meta_app,
    purge_meta_connection,
)

router = APIRouter(prefix="/oauth", tags=["oauth"])


@router.get("/config", include_in_schema=False)
async def oauth_config():
    base_url = str(PUBLIC_BASE_URL or "").rstrip("/")
    return {
        "authentication_type": "OAuth",
        "client_id": GPT_OAUTH_CLIENT_ID,
        "authorization_url": f"{base_url}/oauth/authorize",
        "token_url": f"{base_url}/oauth/token",
        "scope": "",
        "client_secret": "Use the GPT_OAUTH_CLIENT_SECRET value from Railway. It is intentionally not exposed here.",
    }


def _portal_url_with_gpt_state(client_id: str, redirect_uri: str, state: str, request: Request | None = None) -> str:
    # The caller's signed session carries the MCP PKCE context through the portal.
    token = encode_gpt_oauth_state(client_id=client_id, redirect_uri=redirect_uri, state=state,
                                   mcp_context=pending_context(request) if request else None)
    return f"{PORTAL_PATH}?{urlencode({'gpt_oauth': token})}"


def _oauth_redirect_url(redirect_uri: str, code: str, state: str | None = None) -> str:
    separator = "&" if "?" in redirect_uri else "?"
    params = {"code": code}
    if state:
        params["state"] = state
    return f"{redirect_uri}{separator}{urlencode(params)}"


@router.get("/authorize")
async def oauth_authorize(
    request: Request,
    client_id: str,
    redirect_uri: str,
    response_type: str = "code",
    state: str = "",
    scope: str = ""
):
    del scope

    context = pending_context(request)
    if context:
        if context.get("client_id") != client_id or context.get("redirect_uri") != redirect_uri:
            raise HTTPException(status_code=400, detail="MCP OAuth request mismatch")
    elif client_id != GPT_OAUTH_CLIENT_ID:
        raise HTTPException(status_code=400, detail="Invalid client_id")

    if response_type != "code":
        raise HTTPException(status_code=400, detail="Unsupported response_type")

    tenant_id = str(request.session.get("tenant_id") or "").strip()
    if not tenant_id:
        request.session["gpt_oauth_redirect_uri"] = redirect_uri
        request.session["gpt_oauth_state"] = state
        request.session["gpt_oauth_client_id"] = client_id
        return RedirectResponse(url=_portal_url_with_gpt_state(client_id, redirect_uri, state, request), status_code=302)

    request.session["gpt_oauth_redirect_uri"] = redirect_uri
    request.session["gpt_oauth_state"] = state
    request.session["gpt_oauth_client_id"] = client_id

    resolution = resolve_tenant_connection_state(tenant_id)
    next_action = resolution.get("next_action")

    if next_action in {"show_setup", "show_email_gate", "show_blocked"}:
        return RedirectResponse(url=_portal_url_with_gpt_state(client_id, redirect_uri, state, request), status_code=302)
    if next_action in {"show_reconnect", "show_support"}:
        return RedirectResponse(url=_portal_url_with_gpt_state(client_id, redirect_uri, state, request), status_code=302)

    meta_user_id = request.session.get("meta_user_id") or resolution.get("connection", {}).get("meta_user_id")

    conn = get_active_meta_connection_for_tenant(tenant_id)
    if not conn:
        _clear_meta_session(request)
        return RedirectResponse(url=f"/auth/meta/login?tenant_id={tenant_id}", status_code=302)

    try:
        meta_app = get_tenant_meta_app(tenant_id)
        app_secret = meta_app.get("meta_app_secret") if meta_app and conn.get("connection_mode") != "manual_token" else None
        _validate_meta_access_token(conn["meta_access_token"], app_secret=app_secret)
    except HTTPException:
        purge_meta_connection(meta_user_id, tenant_id=tenant_id)
        _clear_meta_session(request)
        request.session["tenant_id"] = tenant_id
        return RedirectResponse(url=f"/auth/meta/login?tenant_id={tenant_id}", status_code=302)

    code = code_for_request(request, tenant_id, meta_user_id, create_auth_code)
    return RedirectResponse(url=_oauth_redirect_url(redirect_uri, code, state), status_code=302)


@router.post("/token")
async def oauth_token(
    grant_type: str = Form(...),
    code: str = Form(...),
    client_id: str = Form(...),
    client_secret: str = Form(...),
    redirect_uri: str = Form(...)
):
    del redirect_uri

    if client_id != GPT_OAUTH_CLIENT_ID:
        raise HTTPException(status_code=400, detail="Invalid client_id")

    if client_secret != GPT_OAUTH_CLIENT_SECRET:
        raise HTTPException(status_code=400, detail="Invalid client_secret")

    if grant_type != "authorization_code":
        raise HTTPException(status_code=400, detail="Unsupported grant_type")

    auth_data = consume_auth_code(code)
    if not auth_data:
        raise HTTPException(status_code=400, detail="Invalid or expired code")

    app_token = create_app_token(tenant_id=auth_data["tenant_id"], meta_user_id=auth_data["meta_user_id"])

    return {
        "access_token": app_token,
        "token_type": "bearer",
        "expires_in": 86400
    }


@router.get("/continue")
async def oauth_continue(request: Request):
    tenant_id = str(request.session.get("tenant_id") or "").strip()
    redirect_uri = str(request.session.get("gpt_oauth_redirect_uri") or "").strip()
    state = str(request.session.get("gpt_oauth_state") or "").strip()

    if not tenant_id or not redirect_uri:
        return RedirectResponse(url=PORTAL_PATH, status_code=302)

    resolution = resolve_tenant_connection_state(tenant_id)
    next_action = resolution.get("next_action")
    if next_action in {"show_setup", "show_email_gate", "show_blocked"}:
        return RedirectResponse(url=PORTAL_PATH, status_code=302)
    if next_action in {"show_reconnect", "show_support"}:
        return RedirectResponse(url=PORTAL_PATH, status_code=302)

    meta_user_id = request.session.get("meta_user_id") or resolution.get("connection", {}).get("meta_user_id")
    if not meta_user_id:
        return RedirectResponse(url=f"/auth/meta/login?tenant_id={tenant_id}", status_code=302)

    conn = get_active_meta_connection_for_tenant(tenant_id)
    if not conn:
        _clear_meta_session(request)
        return RedirectResponse(url=f"/auth/meta/login?tenant_id={tenant_id}", status_code=302)

    try:
        meta_app = get_tenant_meta_app(tenant_id)
        app_secret = meta_app.get("meta_app_secret") if meta_app and conn.get("connection_mode") != "manual_token" else None
        _validate_meta_access_token(conn["meta_access_token"], app_secret=app_secret)
    except HTTPException:
        purge_meta_connection(meta_user_id, tenant_id=tenant_id)
        _clear_meta_session(request)
        request.session["tenant_id"] = tenant_id
        return RedirectResponse(url=f"/auth/meta/login?tenant_id={tenant_id}", status_code=302)

    code = code_for_request(request, tenant_id, meta_user_id, create_auth_code)
    final_url = _oauth_redirect_url(redirect_uri, code, state)
    request.session.pop("gpt_oauth_redirect_uri", None)
    request.session.pop("gpt_oauth_state", None)
    request.session.pop("gpt_oauth_client_id", None)
    return RedirectResponse(url=final_url, status_code=302)
