"""Authenticate MCP tool calls before the FastMCP dispatcher sees user data."""
import json

from app.core.mcp_oauth import READ_SCOPE, WRITE_SCOPE, issuer, resource, writes_enabled
from app.core.oauth_store import get_app_token_data
from starlette.concurrency import run_in_threadpool

_WRITE_TOOLS = {
    "create_meta_asset", "update_meta_asset", "create_page_post", "reply_to_page_comment",
    "moderate_page_comment", "delete_page_post", "delete_page_comment",
    "set_page_comment_visibility", "generate_report", "google_ads_prepare_change", "google_ads_commit_change", "manage_audience_users",
}
_READ_AUTOMATION = {
    "list_pages", "list_posts", "list_comments", "list_rules", "list_logs",
    "diagnose_page", "list_unmapped_posts", "list_post_aliases",
}


def _readonly_allowed(params: dict) -> bool:
    if not isinstance(params, dict):
        return False
    name = params.get("name")
    args = params.get("arguments") or {}
    if not isinstance(args, dict) or name in _WRITE_TOOLS:
        return False
    if name == "page_comment_automation":
        return args.get("action") in _READ_AUTOMATION
    if name == "google_analytics":
        return args.get("action") != "select_property"
    if name == "manage_dashboards":
        return args.get("action") in {"list_dashboards", "list_datasets", "query_dataset"}
    if name == "dashboard_runtime":
        return args.get("action") in {"capabilities", "validate", "preview", "execute"}
    return True


class ProtectedMCP:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        chunks = []
        while True:
            message = await receive()
            chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                break
        body = b"".join(chunks)
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            payload = {}
        if isinstance(payload, list):
            data = b'{"error":"MCP JSON-RPC batches are not supported"}'
            await send({"type": "http.response.start", "status": 400, "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(data)).encode()),
            ]})
            return await send({"type": "http.response.body", "body": data})

        if isinstance(payload, dict) and payload.get("method") == "tools/call":
            headers = dict(scope.get("headers", []))
            auth = headers.get(b"authorization", b"").decode("latin1")
            token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            try:
                identity = await run_in_threadpool(get_app_token_data, token) if token else None
                valid = identity and identity.get("mcp_resource") == resource()
            except Exception:
                valid = False
            if not valid:
                metadata = issuer() + "/.well-known/oauth-protected-resource"
                challenge = f'Bearer resource_metadata="{metadata}", scope="{READ_SCOPE}"'
                result = {
                    "jsonrpc": "2.0", "id": payload.get("id"),
                    "error": {"code": -32001, "message": "Authentication required"},
                    "_meta": {"mcp/www_authenticate": [challenge]},
                }
                data = json.dumps(result).encode()
                await send({"type": "http.response.start", "status": 401, "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", challenge.encode()),
                    (b"content-length", str(len(data)).encode()),
                ]})
                return await send({"type": "http.response.body", "body": data})
            if not _readonly_allowed(payload.get("params") or {}) and not (identity.get("mcp_write") and writes_enabled()):
                data = json.dumps({"jsonrpc": "2.0", "id": payload.get("id"),
                                   "error": {"code": -32003, "message": "MCP OAuth access is read-only; write access must be enabled and explicitly authorized"}}).encode()
                challenge = f'Bearer error="insufficient_scope", scope="{READ_SCOPE} {WRITE_SCOPE}", resource_metadata="{issuer()}/.well-known/oauth-protected-resource"'
                await send({"type": "http.response.start", "status": 403, "headers": [
                    (b"content-type", b"application/json"),
                    (b"www-authenticate", challenge.encode()),
                    (b"content-length", str(len(data)).encode()),
                ]})
                return await send({"type": "http.response.body", "body": data})

        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        return await self.app(scope, replay, send)
