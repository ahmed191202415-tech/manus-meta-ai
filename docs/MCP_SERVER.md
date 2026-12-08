# Super Ad Analysis — MCP integration

This project now exposes its existing FastAPI business logic through MCP
**Streamable HTTP**, without removing the REST API.

## URL and transport

The FastAPI application mounts the MCP subapplication at `/mcp`, and the
internal transport route is `/`. Connect using the **trailing slash**:

```
https://YOUR-RAILWAY-HOST/mcp/
```

For ChatGPT, configure **OAuth with a predefined client** using the
`MCP_OAUTH_CLIENT_ID` and `MCP_OAUTH_CLIENT_SECRET` set in Railway. If these
are omitted, the existing `GPT_OAUTH_CLIENT_ID` and `GPT_OAUTH_CLIENT_SECRET`
are reused. Enter the secret only in the secure plugin configuration, never in
the URL, repository, or chat. Account linking uses the existing tenant portal,
and access tokens are bound to the MCP resource and checked on every tool call.
The selected tenant's Meta, Google and Clarity permissions still determine
which data is available.

`PUBLIC_BASE_URL` must match the public Railway service origin for MCP
Host/Origin security validation.

## Tool inventory

- Discover ad accounts, campaigns, ad sets, ads, Pages, posts and comments
- Read Meta Graph and run Meta Insights and campaign diagnostics
- Create campaigns, ad sets, ads, creatives, custom audiences and Pixels
- Update/pause/resume existing assets using validated Meta write operations
- Publish/schedule Page posts, publicly reply to comments, hide/unhide comments
- Read and manage comment automation rules, Page subscription, ad-scoped rules,
  verified post aliases, webhook diagnostics and execution logs
- Read Pixel events, custom conversions, lead forms and form leads
- GA4 reports, custom reports, property selection, realtime and funnels
- Microsoft Clarity, website conversion/landing-page and customer-journey audits
- Export PDF, Excel, PPTX, DOCX and HTML reports
- Manage stored dashboards and arbitrary tenant datasets
- Universal dashboard runtime: capabilities, validate, preview, execute and
  confirmed publish_section operations

The MCP adapter reuses the exact existing route handlers rather than
reimplementing Meta APIs. Availability depends on Meta/GA4/Clarity permissions
and configured tenant connections.

## Writes and safeguards

ChatGPT MCP OAuth defaults to read-only. To opt into write access, configure
`MCP_WRITES_ENABLED=true`, then reconnect with both `ads.read ads.write`.
Existing read-only credentials are not upgraded automatically. Google Ads uses
the restored legacy gateway and its validate-only / one-time approval flow.
MCP-issued tokens are restricted to the MCP resource.

Every write tool also requires `confirmed=true` after the connecting client
has shown the exact target, proposed values, likely external effects and
received human approval. This boolean alone is not cryptographic proof of
human confirmation; configure your client to enforce approval, and restrict
who can access the MCP endpoint. Never allow unreviewed autonomous spending,
posting, deleting or mass replying.

Meta campaigns, Ad Sets and Ads default to PAUSED when creating via the typed
endpoints unless a different status is explicitly supplied. Financial edits
and deletions should be separately confirmed.

Keep this flag `false` until regression and live permission checks pass.

## Railway deployment

No additional service process is required. Keep:

```
uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}
```

Merge after tests pass and deploy the main branch. Verify both:

- `/docs` — existing REST API is available
- `/mcp/` — MCP initialize, tools/list and authenticated tools/call work

Before deployment, apply the new `oauth_codes` and `app_tokens` columns in
`supabase/multi_tenant_schema.sql`; they store PKCE, redirect, resource and
token audience. Set `PUBLIC_BASE_URL` to the exact HTTPS Railway origin and
configure the MCP OAuth client credentials. ChatGPT's OAuth callback must be
one of its documented `chatgpt.com` connector callbacks.

Check the OAuth metadata at `/.well-known/oauth-protected-resource` and
`/.well-known/oauth-authorization-server`, then use the MCP URL above to create
the private ChatGPT plugin and link a test tenant. Expect the server to reject
unauthenticated tool calls with a resource metadata challenge. Existing GPT
Actions login and REST routes remain separate.

Run `python -m pytest -q tests/test_mcp_adapter.py tests/test_mcp_comprehensive.py`
plus the existing app regression tests. The GitHub workflow
`.github/workflows/mcp-validation.yml` also runs these checks.

## Google Ads

Use google_ads_read, google_ads_prepare_change and google_ads_commit_change. See [legacy Google Ads capabilities](google-ads-gpt-action.md). Google authorization must include the adwords scope. Campaign clone remains preview-only, as in the restored implementation.

## Limitations

- The integration has not been deployed to your Railway service by a commit
  alone. Deployment and live Meta Page permissions must be tested separately.
- OAuth issues 24-hour access tokens without refresh tokens; expired connections
  need to be relinked. A refresh flow is needed for long-lived installations.
- The OAuth connection accepts the two ChatGPT callback formats documented by
  OpenAI. Other MCP clients need a separately registered callback policy.
- Background Meta webhook subscriptions rely on the existing public webhook
  route and correct Meta App configuration, not just the MCP endpoint.
