"""Typed Google Ads MCP facade over the original validated gateway."""
import json
from app.core.google_ads_intent import _READ_ACTIONS, _WRITE_ACTIONS
from app.mcp_actions import require_write

def register_google_ads_tools(mcp, post):
    async def execute(action, values):
        command = {**(values or {}), "action": action}
        return await post("/tools/intent", {"request": "google_ads " + json.dumps(command, ensure_ascii=False)})

    @mcp.tool()
    async def google_ads_read(action: str, values: dict | None = None) -> dict:
        """Google Ads live status, list_accounts, inspect_campaign, audit_crm_migration, report, query (GAQL), keyword_inventory, clone_campaign preview. Reports include campaigns, ad_groups, ads, keywords, search_terms, budgets, daily, devices, conversions and negative_keywords. Provide customer_id, manager_id, dates, campaign_id and other existing gateway fields as appropriate."""
        if action not in _READ_ACTIONS:
            raise ValueError("Unsupported Google Ads read action")
        return await execute(action, values)

    @mcp.tool()
    async def google_ads_prepare_change(action: str, values: dict, confirmed: bool = False) -> dict:
        """Validate proposed Google Ads changes without applying them. Actions: prepare_mutation, prepare_negative_keywords. Show exact preview and obtain approval before committing."""
        require_write(confirmed)
        if action not in _WRITE_ACTIONS - {"commit_mutation"}:
            raise ValueError("Use a supported preparation action")
        return await execute(action, values)

    @mcp.tool()
    async def google_ads_commit_change(approval_token: str, confirmation_phrase: str, confirmed: bool = False) -> dict:
        """Apply one previously validated Google Ads proposal only after explicit human approval. The original gateway verifies the tenant, exact operations, expiry and one-time approval token."""
        require_write(confirmed)
        return await execute("commit_mutation", {"approval_token": approval_token, "confirmation_phrase": confirmation_phrase})
