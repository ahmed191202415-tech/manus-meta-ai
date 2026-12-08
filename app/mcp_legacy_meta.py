"""Expose the exact existing Meta GET routes without an unrestricted REST proxy."""
from app.mcp_actions import require_write
from app.core.mcp_meta_guard import validate_meta_inputs
from app.schemas.meta_requests import AudienceUsersRequest, SmartMetaInsightsRequest

META_READ_ROUTES = {
    "accounts": "/accounts", "campaigns": "/campaigns", "adsets": "/adsets",
    "ads": "/ads", "creatives": "/adcreatives", "images": "/adimages",
    "videos": "/advideos", "audiences": "/custom_audiences", "pixels": "/pixels",
    "insights": "/insights", "lead_forms": "/leadgen_forms", "leads": "/leads",
    "pages": "/pages", "page_posts": "/page_posts", "page_comments": "/page_comments",
    "page_insights": "/page_insights", "instagram_accounts": "/instagram_accounts",
}

def register_legacy_meta_tools(mcp, get, post):
    @mcp.tool()
    async def meta_read_legacy(resource: str, filters: dict | None = None) -> dict:
        """Exact original Meta API read endpoints: accounts, campaigns, adsets, ads, creatives, images, videos, audiences, pixels, insights, lead_forms, leads, pages, page_posts, page_comments, page_insights, instagram_accounts. Pass the original API query parameters, including fields, account_id, date_preset, time_range, filtering, breakdowns, after, fetch_all, max_pages, creative_id and include_details where supported. Prefer specific fields and bounded pagination."""
        if resource not in META_READ_ROUTES:
            raise ValueError("Unsupported Meta resource")
        return await get(META_READ_ROUTES[resource], filters or {})

    @mcp.tool()
    async def meta_insights_advanced(values: dict) -> dict:
        """Full smart Meta insights request, including exact since/until, account or entity ID, level, breakdowns, time increment and limit."""
        body = SmartMetaInsightsRequest.model_validate(values)
        return await post("/meta/smart_insights", body.model_dump(exclude_none=True))

    @mcp.tool()
    async def manage_audience_users(audience_id: str, values: dict, confirmed: bool = False) -> dict:
        """Run the existing Custom Audience users endpoint. Requires explicit approval, valid consent and Meta authorization for the audience. Never submit raw personal identifiers if a lawful hashed payload is required."""
        require_write(confirmed)
        if not audience_id.isascii() or not audience_id.isdigit():
            raise ValueError("Invalid audience ID")
        validate_meta_inputs(values)
        body = AudienceUsersRequest.model_validate(values)
        return await post("/custom_audiences/" + audience_id + "/users", body.model_dump(exclude_none=True))
