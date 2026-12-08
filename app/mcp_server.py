"""Scoped MCP adapter for the existing advertising intelligence API.

Connect at /mcp with Streamable HTTP. An Authorization: Bearer header is
forwarded to the existing API authentication resolver. Write tools require separate scope and explicit approval.
"""
from urllib.parse import urlparse
import re

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel.server import request_ctx
from mcp.server.transport_security import TransportSecuritySettings

from app.config import PUBLIC_BASE_URL
from app.core.mcp_auth_transport import ProtectedMCP
from app.core.mcp_oauth import READ_SCOPE, WRITE_SCOPE, writes_enabled
from app.schemas.analysis_requests import AnalysisRunRequest
from app.schemas.meta_requests import ReadOnlyMetaQueryRequest, SmartMetaInsightsRequest
from app.schemas.gpt_tool_requests import IntentToolRequest


def _transport_security():
    allowed_hosts = ["localhost:*", "127.0.0.1:*"]
    allowed_origins = ["http://localhost:*", "http://127.0.0.1:*"]
    if PUBLIC_BASE_URL:
        parsed = urlparse(PUBLIC_BASE_URL)
        if parsed.netloc:
            allowed_hosts.append(parsed.netloc)
            allowed_origins.append(f"{parsed.scheme}://{parsed.netloc}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )


mcp = FastMCP("Super Ad Analysis", streamable_http_path="/", stateless_http=True, json_response=True, transport_security=_transport_security(), instructions=(
    "Advertising analytics and management. Use discover_accounts to discover Meta accounts; "
    "use meta_insights for campaign, ad set, or ad reporting; use run_analysis "
    "for diagnostics and recommendations. Write tools require explicit user approval and MCP_WRITES_ENABLED. Never claim data was fetched if a tool "
    "returned an error. Auth uses the caller's existing API bearer token."
))


_REDACTED_KEYS = {"access_token", "page_access_token", "meta_access_token", "refresh_token", "client_secret", "app_secret", "api_key", "authorization", "password", "appsecret_proof", "input_token", "app_token"}


def _redact_secrets(data):
    if isinstance(data, dict):
        return {key: ("[REDACTED]" if str(key).casefold() in _REDACTED_KEYS else _redact_secrets(value)) for key, value in data.items()}
    if isinstance(data, list):
        return [_redact_secrets(item) for item in data]
    if isinstance(data, str):
        return re.sub(r"(?i)([?&](?:access_token|appsecret_proof|refresh_token|client_secret)=)[^&\s]+", r"\1[REDACTED]", data)
    return data



def _bind_tenant_payload(path: str, payload: dict, tenant: str) -> dict:
    """Bind tenant-aware tool parameters to the validated app-token tenant."""
    values = dict(payload)
    supplied_top = values.get("tenant_id")
    if supplied_top and str(supplied_top) != tenant:
        raise ValueError("Cannot access a different tenant")
    nested = values.get("payload")
    if isinstance(nested, dict):
        supplied_nested = nested.get("tenant_id")
        if supplied_nested and str(supplied_nested) != tenant:
            raise ValueError("Cannot access a different tenant")
        values["payload"] = {**nested, "tenant_id": tenant}
    if path != "/tools/reports":
        values["tenant_id"] = tenant
    return values


async def _post(path: str, payload: dict) -> dict:
    return await _dispatch(path, payload, 'POST')


async def _get(path: str, payload: dict) -> dict:
    from app.core.mcp_meta_guard import validate_meta_inputs
    validate_meta_inputs(payload)
    for key, value in payload.items():
        if value is not None and (key.endswith('_id') or key == 'user_id') and not re.fullmatch(r'(?:act_)?[0-9]+(?:_[0-9]+)?|me', str(value)):
            raise ValueError('Expected a Meta object ID for ' + key)
    return await _dispatch(path, payload, 'GET')


async def _dispatch(path: str, payload: dict, method: str) -> dict:
    request = request_ctx.get().request
    if request is None:
        raise ValueError('MCP requires an HTTP request context')
    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer ") or not authorization[7:].strip():
        raise ValueError("Authorization: Bearer <existing API token> is required")
    if path in {'/meta/query', '/meta/request'}:
        from app.core.mcp_meta_guard import validate_meta_path, validate_meta_inputs
        validate_meta_path(payload.get('path', ''))
        validate_meta_inputs(payload.get('params') or {})
        validate_meta_inputs(payload.get('data') or {})
    # Tenant-aware services must never use an arbitrary tenant ID from the caller.
    tenant_services = {
        "/tools/ga4", "/tools/website", "/tools/journey", "/tools/clarity",
        "/tools/reports", "/tools/dashboards", "/api/dashboard-runtime/v2/workflow",
    }
    if path in tenant_services:
        from app.core.oauth_store import get_app_token_data
        try:
            identity = get_app_token_data(authorization[7:].strip())
        except Exception:
            identity = None
        if not identity or not identity.get('tenant_id'):
            raise ValueError("This operation requires an active tenant app credential")
        payload = _bind_tenant_payload(path, payload, str(identity["tenant_id"]))
    if path == '/analysis/run':
        payload.pop('access_token', None)
    # Local ASGI calls reuse authorization and validation without exposing an
    # internal HTTP service or duplicating analytics logic.
    from app.main import app
    from app.core.mcp_resource_guard import internal_mcp_dispatch
    marker = internal_mcp_dispatch.set(True)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://internal",
            timeout=120.0,
        ) as client:
            response = await client.request(method, path, headers={"authorization": authorization}, **({"params": payload} if method == "GET" else {"json": payload}))
    finally:
        internal_mcp_dispatch.reset(marker)
    if response.status_code >= 400:
        # Provider errors can echo credentials or submitted inputs. Do not
        # serialize their raw response into an MCP tool result.
        raise ValueError(f"API request failed with HTTP {response.status_code}")
    return _redact_secrets(response.json())


@mcp.tool()
async def discover_accounts() -> dict:
    """List authorized Meta advertising accounts and their IDs."""
    return await _post("/meta/query", {
        "path": "me/adaccounts",
        "params": {"fields": "id,name,account_id,account_status,currency,timezone_name", "limit": 100},
    })


@mcp.tool()
async def meta_insights(
    account_id: str = "",
    account_name: str = "",
    campaign_id: str = "",
    adset_id: str = "",
    ad_id: str = "",
    level: str = "campaign",
    date_preset: str = "last_7d",
    limit: int = 50,
) -> dict:
    """Read Meta ad performance using the existing smart fallback strategy."""
    payload = {
        "account_id": account_id or None,
        "account_name": account_name or None,
        "campaign_id": campaign_id or None,
        "adset_id": adset_id or None,
        "ad_id": ad_id or None,
        "level": level,
        "date_preset": date_preset,
        "limit": max(1, min(limit, 100)),
    }
    return await _post("/meta/smart_insights", SmartMetaInsightsRequest.model_validate(payload).model_dump(exclude_none=True))


@mcp.tool()
async def run_analysis(
    account_id: str,
    analysis_type: str = "executive_report",
    level: str = "campaign",
    date_preset: str = "last_7d",
    since: str = "",
    until: str = "",
    top_n: int = 10,
) -> dict:
    """Run existing AI diagnostics, KPI summaries, comparisons, or recommendations.

    Examples of analysis_type: executive_report, summary_kpis, ranking,
    intelligence_diagnostics, anomaly_scan, period_comparison, budget_reallocation.
    """
    payload = AnalysisRunRequest.model_validate({
        "account_id": account_id,
        "analysis_type": analysis_type,
        "level": level,
        "date_preset": date_preset if not (since and until) else None,
        "since": since or None,
        "until": until or None,
        "top_n": max(1, min(top_n, 50)),
    })
    return await _post("/analysis/run", payload.model_dump(exclude_none=True))


@mcp.tool()
async def route_analysis_request(request: str, meta_account_id: str = "") -> dict:
    """Map an Arabic or English marketing question to supported API operations."""
    from app.core.google_ads_gateway import _detect
    if _detect(request):
        raise ValueError("Use the dedicated Google Ads tools for Google Ads requests")
    body = IntentToolRequest.model_validate({
        "request": request,
        "meta_account_id": meta_account_id or None,
    })
    return await _post("/tools/intent", body.model_dump(exclude_none=True))


from app.mcp_capabilities import register_tools

register_tools(mcp, _post)
from app.mcp_actions import register_action_tools
register_action_tools(mcp, _post)
from app.mcp_reporting import register_reporting_tools
register_reporting_tools(mcp, _post)
from app.mcp_discovery import register_discovery_tools
register_discovery_tools(mcp, _post)
from app.mcp_google_ads import register_google_ads_tools
register_google_ads_tools(mcp, _post)
from app.mcp_legacy_meta import register_legacy_meta_tools
register_legacy_meta_tools(mcp, _get, _post)
# ChatGPT uses this metadata to request account linking for every tool.
for _tool in mcp._tool_manager.list_tools():
    from app.core.mcp_auth_transport import _WRITE_TOOLS
    _scopes = [READ_SCOPE, WRITE_SCOPE] if writes_enabled() and (_tool.name in _WRITE_TOOLS or _tool.name in {"page_comment_automation", "google_analytics", "manage_dashboards", "dashboard_runtime"}) else [READ_SCOPE]
    _tool.meta = {**(_tool.meta or {}), "securitySchemes": [{"type": "oauth2", "scopes": _scopes}]}

mcp_asgi_app = ProtectedMCP(mcp.streamable_http_app())
