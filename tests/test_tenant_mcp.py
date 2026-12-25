from shop_agent import ExecutionContext, ToolSpec
from shop_agent.adapters.mcp import TenantMCPPool, make_tenant_source


def _spec(name: str) -> ToolSpec:
    async def call(args, ctx=None):
        return {"ok": True}

    return ToolSpec(name=name, description=name, fn=call)


async def test_headers_are_tenant_scoped():
    pool = TenantMCPPool(base_headers={"Authorization": "Bearer k"}, tenant_header="X-Agent-Code")
    assert pool.headers_for("demo")["X-Agent-Code"] == "demo"
    assert pool.headers_for("demo")["Authorization"] == "Bearer k"
    assert "X-Agent-Code" not in pool.headers_for(None)


async def test_tools_cached_per_tenant_without_leak():
    calls: list[str | None] = []

    async def fetcher(tenant):
        calls.append(tenant)
        return [_spec(f"tool_{tenant or 'default'}")]

    pool = TenantMCPPool(fetcher=fetcher, ttl=60)
    demo = await pool.tools_for("demo")
    official = await pool.tools_for("official")
    demo_again = await pool.tools_for("demo")

    assert demo[0].name == "tool_demo"
    assert official[0].name == "tool_official"
    assert demo_again[0].name == "tool_demo"
    assert calls == ["demo", "official"]          # 第三次命中缓存


async def test_force_refresh_bypasses_cache():
    calls: list[str | None] = []

    async def fetcher(tenant):
        calls.append(tenant)
        return [_spec("x")]

    pool = TenantMCPPool(fetcher=fetcher, ttl=600)
    await pool.tools_for("t1")
    await pool.tools_for("t1", force=True)
    assert calls == ["t1", "t1"]


async def test_invalidate_specific_tenant():
    calls: list[str | None] = []

    async def fetcher(tenant):
        calls.append(tenant)
        return [_spec("x")]

    pool = TenantMCPPool(fetcher=fetcher, ttl=600)
    await pool.tools_for("a")
    await pool.tools_for("b")
    pool.invalidate("a")
    await pool.tools_for("a")
    await pool.tools_for("b")
    assert calls == ["a", "b", "a"]


def test_make_tenant_source_injects_header_from_ctx():
    source = make_tenant_source(url="https://example.com/mcp", api_key="k")
    spec = source.spec
    ctx = ExecutionContext(session_id="s", tenant="demo")
    headers = spec.headers(ctx) if callable(spec.headers) else spec.headers
    assert headers["X-Agent-Code"] == "demo"
    assert headers["Authorization"] == "Bearer k"
