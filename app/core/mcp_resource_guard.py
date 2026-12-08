"""Keep MCP-issued credentials within the scoped MCP transport."""
from contextvars import ContextVar
from starlette.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

internal_mcp_dispatch = ContextVar("internal_mcp_dispatch", default=False)

class MCPResourceGuard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not internal_mcp_dispatch.get():
            path = scope.get("path", "")
            if path.rstrip("/") != "/mcp":
                header = dict(scope.get("headers", [])).get(b"authorization", b"").decode("latin1")
                token = header[7:].strip() if header.lower().startswith("bearer ") else ""
                if token.startswith(("app_mcp_read_", "app_mcp_write_")):
                    return await JSONResponse({"detail": "MCP credentials are restricted to the MCP resource"}, status_code=403)(scope, receive, send)
                if token.startswith("app_"):
                    from app.core.oauth_store import get_app_token_data
                    try:
                        identity = await run_in_threadpool(get_app_token_data, token)
                    except Exception:
                        return await JSONResponse({"detail": "Credential validation unavailable"}, status_code=503)(scope, receive, send)
                    if identity and identity.get("mcp_resource"):
                        return await JSONResponse({"detail": "MCP credentials are restricted to the MCP resource"}, status_code=403)(scope, receive, send)
        return await self.app(scope, receive, send)
