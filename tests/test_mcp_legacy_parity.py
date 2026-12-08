import asyncio
import pytest
from starlette.responses import JSONResponse
from starlette.testclient import TestClient
from app.core import mcp_auth_transport, mcp_oauth
from app.core.mcp_meta_guard import validate_meta_inputs, validate_meta_path
from app.core.mcp_resource_guard import MCPResourceGuard
from app.mcp_legacy_meta import META_READ_ROUTES, register_legacy_meta_tools
from app.mcp_server import _redact_secrets

class Collector:
    def __init__(self):
        self.tools = {}
    def tool(self):
        def wrap(fn):
            self.tools[fn.__name__] = fn
            return fn
        return wrap

def test_legacy_meta_routes_preserve_arguments_and_reject_unknown():
    registry = Collector()
    calls = []
    async def get(path, filters):
        calls.append((path, filters))
        return {"ok": True}
    async def post(path, payload):
        calls.append((path, payload))
        return {"ok": True}
    register_legacy_meta_tools(registry, get, post)
    args = {"account_id": "123", "date_preset": "last_30d", "fetch_all": True, "after": "cursor"}
    for resource, route in META_READ_ROUTES.items():
        assert asyncio.run(registry.tools["meta_read_legacy"](resource, args))["ok"]
        assert calls[-1] == (route, args)
    assert len(META_READ_ROUTES) == 17
    with pytest.raises(ValueError):
        asyncio.run(registry.tools["meta_read_legacy"]("../oauth/token", {}))

@pytest.mark.parametrize("path", ["me?method=POST", "../me", "https://evil.example", "debug_token", "oauth/access_token"])
def test_raw_graph_path_rejects_credentials_and_override(path):
    with pytest.raises(ValueError):
        validate_meta_path(path)

@pytest.mark.parametrize("values", [{"method": "POST"}, {"data": {"access_token": "secret"}}, {"fields": "id,access_token"}, {"batch": []}])
def test_raw_graph_inputs_reject_credential_and_method_override(values):
    with pytest.raises(ValueError):
        validate_meta_inputs(values)

def test_redacts_pagination_url_without_removing_cursor():
    assert _redact_secrets({"next": "https://graph.facebook.com/a?access_token=SECRET&after=CURSOR"})["next"] == "https://graph.facebook.com/a?access_token=[REDACTED]&after=CURSOR"

def test_write_scope_and_environment_both_required(monkeypatch):
    monkeypatch.setattr(mcp_oauth, "PUBLIC_BASE_URL", "https://analytics.example.com")
    async def downstream(scope, receive, send):
        await JSONResponse({"dispatched": True})(scope, receive, send)
    client = TestClient(mcp_auth_transport.ProtectedMCP(downstream))
    monkeypatch.setattr(mcp_auth_transport, "get_app_token_data", lambda token: {"mcp_resource": "https://analytics.example.com/mcp/", "mcp_write": token == "write"})
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "google_ads_commit_change", "arguments": {}}}
    monkeypatch.setenv("MCP_WRITES_ENABLED", "true")
    denied = client.post("/", json=body, headers={"authorization": "Bearer read"})
    assert denied.status_code == 403
    assert "ads.write" in denied.headers["www-authenticate"]
    assert client.post("/", json=body, headers={"authorization": "Bearer write"}).status_code == 200
    monkeypatch.setenv("MCP_WRITES_ENABLED", "false")
    assert client.post("/", json=body, headers={"authorization": "Bearer write"}).status_code == 403

def test_scoped_mcp_token_cannot_call_rest_directly():
    async def downstream(scope, receive, send):
        await JSONResponse({"dispatched": True})(scope, receive, send)
    client = TestClient(MCPResourceGuard(downstream))
    for token in ["app_mcp_read_fake", "app_mcp_write_fake"]:
        assert client.post("/meta/request", headers={"authorization": "Bearer " + token}).status_code == 403
