"""Security checks for account linking and read-only MCP tokens."""
import base64
import hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient
from fastapi import HTTPException
import pytest

from app.main import app
from app.api import mcp_oauth as routes
from app.core import mcp_oauth, mcp_auth_transport
from app.core.gpt_oauth_state import decode_gpt_oauth_state


def test_oauth_discovery_and_redirect_validation(monkeypatch):
    monkeypatch.setattr(mcp_oauth, "PUBLIC_BASE_URL", "https://analytics.example.com")
    client = TestClient(app)
    assert client.get("/.well-known/oauth-protected-resource").json()["resource"] == "https://analytics.example.com/mcp/"
    discovery = client.get("/.well-known/oauth-authorization-server").json()
    assert discovery["code_challenge_methods_supported"] == ["S256"]
    assert discovery["token_endpoint_auth_methods_supported"] == ["client_secret_post"]
    for uri in ["https://evil.example/callback", "http://chatgpt.com/connector/oauth/abc", "https://chatgpt.com.evil.example/connector/oauth/abc"]:
        with pytest.raises(HTTPException):
            mcp_oauth.validate_redirect(uri)


def test_pkce_token_exchange_rejects_wrong_verifier_and_replay(monkeypatch):
    monkeypatch.setattr(mcp_oauth, "PUBLIC_BASE_URL", "https://analytics.example.com")
    monkeypatch.setattr(routes, "MCP_OAUTH_CLIENT_ID", "sample-client")
    monkeypatch.setattr(routes, "MCP_OAUTH_CLIENT_SECRET", "sample-secret")
    verifier = "a" * 43
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    row = {
        "tenant_id": "tenant-1", "meta_user_id": "user-1",
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        "used": False, "mcp_client_id": "sample-client",
        "mcp_redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
        "mcp_resource": "https://analytics.example.com/mcp/", "mcp_code_challenge": challenge,
    }
    calls = []
    monkeypatch.setattr(routes, "get_mcp_auth_code", lambda _: row)
    def consume(_):
        if calls:
            return None
        calls.append("consumed")
        return row
    monkeypatch.setattr(routes, "consume_mcp_auth_code", consume)
    monkeypatch.setattr(routes, "create_app_token", lambda *args, **kwargs: "issued-token")
    form = {
        "grant_type": "authorization_code", "code": "code-1", "client_id": "sample-client",
        "client_secret": "sample-secret", "redirect_uri": row["mcp_redirect_uri"],
        "resource": row["mcp_resource"], "code_verifier": "b" * 43,
    }
    client = TestClient(app)
    assert client.post("/oauth/mcp/token", data=form).status_code == 400
    assert calls == []
    form["code_verifier"] = verifier
    response = client.post("/oauth/mcp/token", data=form)
    assert response.status_code == 200, response.text
    assert response.json()["access_token"] == "issued-token"
    assert client.post("/oauth/mcp/token", data=form).status_code == 400


def test_authorization_keeps_pkce_context_through_portal(monkeypatch):
    monkeypatch.setattr(mcp_oauth, "PUBLIC_BASE_URL", "https://analytics.example.com")
    monkeypatch.setattr(routes, "MCP_OAUTH_CLIENT_ID", "sample-client")
    monkeypatch.setattr(routes, "MCP_OAUTH_CLIENT_SECRET", "sample-secret")
    client = TestClient(app)
    params = {
        "client_id": "sample-client", "redirect_uri": "https://chatgpt.com/connector_platform_oauth_redirect",
        "response_type": "code", "state": "csrf-123", "resource": "https://analytics.example.com/mcp/",
        "scope": "ads.read", "code_challenge": "A" * 43, "code_challenge_method": "S256",
    }
    response = client.get("/oauth/mcp/authorize", params=params, follow_redirects=False)
    assert response.status_code == 302
    signed = parse_qs(urlparse(response.headers["location"]).query)["gpt_oauth"][0]
    context = decode_gpt_oauth_state(signed)["mcp_context"]
    assert context["code_challenge"] == params["code_challenge"]
    assert context["resource"] == params["resource"]
    params["redirect_uri"] = "https://evil.example/callback"
    assert client.get("/oauth/mcp/authorize", params=params, follow_redirects=False).status_code == 400


def test_readonly_token_cannot_create_meta_asset(monkeypatch):
    monkeypatch.setattr(mcp_oauth, "PUBLIC_BASE_URL", "http://localhost:8000")
    monkeypatch.setattr(mcp_auth_transport, "get_app_token_data", lambda _: {"mcp_resource": "http://localhost:8000/mcp/"})
    headers = {"accept": "application/json, text/event-stream", "authorization": "Bearer valid"}
    client = TestClient(app, base_url="http://localhost:8000")
    denied = client.post("/mcp/", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "create_meta_asset", "arguments": {"kind": "campaign", "confirmed": True}},
    })
    assert denied.status_code == 403
    assert "read-only" in denied.text
    assert mcp_auth_transport._readonly_allowed({"name": "page_comment_automation", "arguments": {"action": "create_rule", "confirmed": True}}) is False
    batch = client.post("/mcp/", headers=headers, json=[{
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "create_meta_asset", "arguments": {"confirmed": True}},
    }])
    assert batch.status_code == 400
