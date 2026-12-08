from app.core.mcp_auth_transport import _readonly_allowed
from app.mcp_google_ads import register_google_ads_tools
import pytest

def test_google_ads_scope_classification():
    assert _readonly_allowed({"name": "google_ads_read"})
    assert not _readonly_allowed({"name": "google_ads_prepare_change"})
    assert not _readonly_allowed({"name": "google_ads_commit_change"})

@pytest.mark.asyncio
async def test_read_facade_cannot_commit():
    tools = {}
    class Registry:
        def tool(self):
            def register(fn):
                tools[fn.__name__] = fn
                return fn
            return register
    async def post(path, values):
        raise AssertionError("No mutation must reach the REST dispatcher")
    register_google_ads_tools(Registry(), post)
    with pytest.raises(ValueError):
        await tools["google_ads_read"]("commit_mutation", {})
