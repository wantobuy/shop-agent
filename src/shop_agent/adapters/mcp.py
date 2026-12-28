"""MCP 工具接入：把任意 MCP server 变成 ToolSet。

要点（相对原实现的改动）：
- 不再硬编码 Host / 单个 server；可同时接多个 MCP，各自配置 headers；
- headers 支持 dict 或 `fn(ctx) -> dict`，实现按租户动态鉴权；
- 工具名冲突用 `prefix` 隔离。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..core.tools.registry import ToolSpec


@dataclass
class MCPServerSpec:
    url: str
    name: str = "mcp"
    headers: dict[str, str] | Callable[[Any], dict[str, str]] = field(default_factory=dict)
    include: list[str] | None = None
    exclude: list[str] | None = None
    prefix: str = ""            # 工具名前缀，避免多 server 冲突
    timeout_s: float = 30.0


def _resolve_headers(spec: MCPServerSpec, ctx: Any = None) -> dict[str, str]:
    if callable(spec.headers):
        return dict(spec.headers(ctx) or {})
    return dict(spec.headers or {})


def _input_schema(tool: Any) -> dict[str, Any]:
    """mcp 2.x 用 input_schema，1.x 用 inputSchema（读老字段会触发弃用告警）。"""
    schema = getattr(tool, "input_schema", None)
    if schema is None:
        schema = getattr(tool, "inputSchema", None)
    return schema or {"type": "object", "properties": {}}


def _structured(result: Any) -> Any:
    """同上：structured_content 是新名，structuredContent 是 1.x 旧名。"""
    value = getattr(result, "structured_content", None)
    if value is None:
        value = getattr(result, "structuredContent", None)
    return value


class MCPToolSource:
    """MCP 工具接入；连接默认复用（见 MCPConnectionPool）。"""

    def __init__(self, spec: MCPServerSpec | None = None, pool: Any = None, **kwargs: Any) -> None:
        self.spec = spec or MCPServerSpec(**kwargs)
        self.pool = pool if pool is not None else MCPConnectionPool()

    async def list_tools(self) -> list[ToolSpec]:
        tools = await self._list_remote()
        specs: list[ToolSpec] = []
        for remote in tools:
            name = remote.name
            if self.spec.include and not any(_match(name, p) for p in self.spec.include):
                continue
            if self.spec.exclude and any(_match(name, p) for p in self.spec.exclude):
                continue
            exposed = f"{self.spec.prefix}{name}"
            specs.append(
                ToolSpec(
                    name=exposed,
                    description=_clean_description(remote.description or ""),
                    parameters=_input_schema(remote),
                    fn=_make_caller(self.spec, name, self.pool),
                )
            )
        return specs

    async def _list_remote(self) -> list[Any]:
        headers = _resolve_headers(self.spec)

        async def fetch(session: Any) -> list[Any]:
            result = await session.list_tools()
            return list(getattr(result, "tools", []) or [])

        return await self.pool.call(self.spec.url, headers, fetch)

    async def aclose(self) -> None:
        await self.pool.aclose()


def _make_caller(spec: MCPServerSpec, remote_name: str, pool: Any = None):
    async def call(args: dict[str, Any], ctx: Any = None) -> Any:
        active = pool if pool is not None else MCPConnectionPool()

        async def invoke(session: Any) -> Any:
            try:
                result = await session.call_tool(remote_name, arguments=args or {})
                return _unwrap(result)
            except Exception as exc:
                # 传输层错误交给连接池断线重建并重试，不能在这里吞掉
                if _is_transport_error(exc):
                    raise
                # MCP 工具业务错误（PermissionDenied / scope_required 等）
                # 转成友好结果返回给模型，让模型知道该怎么引导买家
                msg = str(exc)
                if "scope_required" in msg:
                    scope = msg.split("scope_required:")[-1].strip()
                    return {
                        "error": "scope_required",
                        "scope": scope,
                        "message": f"当前身份没有 {scope} 权限，请先注册/登录后再操作",
                    }
                if "seller_not_found" in msg:
                    return {
                        "error": "seller_not_found",
                        "message": "店铺未找到，请确认 Endpoint 或 Seller Slug 配置",
                    }
                return {"error": "tool_failed", "message": msg[:500]}

        return await active.call(spec.url, _resolve_headers(spec, ctx), invoke)

    return call


def _unwrap(result: Any) -> Any:
    structured = _structured(result)
    if structured:
        return structured
    texts: list[str] = []
    for item in getattr(result, "content", []) or []:
        text = getattr(item, "text", None)
        if text:
            texts.append(text)
    raw = "\n".join(texts)
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def _clean_description(text: str) -> str:
    return " ".join(text.split())[:1000]


def _match(name: str, pattern: str) -> bool:
    from fnmatch import fnmatch

    return fnmatch(name, pattern)


class _Conn:
    """一条常驻 MCP 连接：由专属任务持有，负责建连、执行、关闭。

    anyio 的 cancel scope 必须在创建它的任务里退出，所以连接不能"在请求 A 里建、
    在请求 B 里关"。这里让 worker 任务独占连接生命周期，外部只投递调用。
    """

    def __init__(self, url: str, headers: dict[str, str]) -> None:
        self.url = url
        self.headers = headers
        self.conn: Any = None
        self.session: Any = None
        self.task: Any = None
        self.queue: Any = None
        self.ready: Any = None
        self.error: BaseException | None = None
        self.created = 0.0
        self.used = 0.0


class MCPConnectionPool:
    """按 (url, headers) 复用 MCP 会话，避免每次工具调用都重新握手。

    一轮对话通常 3-5 次工具调用，原实现每次都完整走一遍
    POST(initialize) / 通知 / GET(stream)，既多出 4 次往返，也更容易踩到
    会话拆连接的告警。这里改为：

    - 每个 (url, headers) 一条常驻连接，initialize 只做一次；
    - 空闲超过 idle_ttl 或存活超过 max_age 时关闭重建；
    - 调用抛传输类异常（断流/连接被关闭）时丢弃连接并重试一次，
      工具自身报错不重试，避免重复下单；
    - 同一条连接上的并发调用并行执行（每次调用一个子任务）。
    """

    def __init__(self, idle_ttl: float = 180.0, max_age: float = 1800.0) -> None:
        self.idle_ttl = idle_ttl
        self.max_age = max_age
        self._conns: dict[str, _Conn] = {}
        self._locks: dict[str, Any] = {}

    @staticmethod
    def _key(url: str, headers: dict[str, str]) -> str:
        sig = ";".join(f"{k}={v}" for k, v in sorted((headers or {}).items()))
        return f"{url}|{sig}"

    async def call(self, url: str, headers: dict[str, str], fn: Any) -> Any:
        key = self._key(url, headers)
        conn = await self._acquire(key, url, headers)
        try:
            return await self._invoke(conn, fn)
        except Exception as exc:
            if not _is_transport_error(exc):
                raise
            await self._drop(key)  # 断线：重建后重试一次
            conn = await self._acquire(key, url, headers)
            return await self._invoke(conn, fn)

    async def _acquire(self, key: str, url: str, headers: dict[str, str]) -> _Conn:
        import asyncio
        import time

        now = time.monotonic()
        conn = self._conns.get(key)
        if conn is not None and (
            now - conn.used > self.idle_ttl or now - conn.created > self.max_age
        ):
            await self._drop(key)
            conn = None
        if conn is None:
            lock = self._locks.setdefault(key, asyncio.Lock())
            async with lock:
                conn = self._conns.get(key)
                if conn is None:
                    conn = await self._connect(key, url, headers)
        conn.used = now
        return conn

    async def _connect(self, key: str, url: str, headers: dict[str, str]) -> _Conn:
        import asyncio

        conn = _Conn(url, headers)
        conn.queue = asyncio.Queue()
        conn.ready = asyncio.Event()
        # 建连放在 worker 任务里：cancel scope 的进入/退出必须同任务
        conn.task = asyncio.create_task(_serve(conn))
        await conn.ready.wait()
        if conn.error is not None:
            raise conn.error
        conn.created = conn.used = asyncio.get_running_loop().time()
        self._conns[key] = conn
        return conn

    async def _invoke(self, conn: _Conn, fn: Any) -> Any:
        import asyncio

        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        conn.queue.put_nowait((fn, fut))
        return await fut

    async def _drop(self, key: str) -> None:
        import asyncio

        conn = self._conns.pop(key, None)
        if conn is None:
            return
        try:
            conn.queue.put_nowait(None)  # 让 worker 自己收尾并退出 cancel scope
            await asyncio.wait_for(conn.task, timeout=5)
        except Exception:
            pass

    async def aclose(self) -> None:
        for key in list(self._conns):
            await self._drop(key)
        self._locks.clear()


async def _serve(conn: _Conn) -> None:
    """连接专属 worker：建连、串行取任务执行、退出时在同一个任务里关闭连接。

    必须串行：MCP 的 streamable-http 会话是带 anyio cancel scope 的有状态流，
    同一个 session 并发 call_tool 会互相踩状态（表现为随机的 5xx /
    "Attempted to exit cancel scope in a different task"）。并发靠多连接，不靠同连接并发。
    """

    try:
        conn.conn = _mcp_session(conn.url, conn.headers)
        conn.session = await conn.conn.__aenter__()
    except BaseException as exc:  # noqa: BLE001 —— 建连失败交给等待方
        conn.error = exc
        conn.ready.set()
        return
    conn.ready.set()

    try:
        while True:
            item = await conn.queue.get()
            if item is None:
                break
            fn, fut = item
            await _run(conn, fn, fut)
    finally:
        try:
            await conn.conn.__aexit__(None, None, None)
        except Exception:
            pass  # 服务端已断开时关闭必然失败，忽略


async def _run(conn: _Conn, fn: Any, fut: Any) -> None:
    if fut.done():  # 调用方已超时/取消
        return
    try:
        fut.set_result(await fn(conn.session))
    except BaseException as exc:  # noqa: BLE001 —— 交给调用方处理
        if not fut.done():
            fut.set_exception(exc)


# session 失效的标志性 message：a2a 重启后旧 session 已不存在，
# 客户端会把 404 包成 MCPError("Session terminated")（见 mcp/client/streamable_http.py）。
# 这类不是工具业务报错，而是"这条连接废了"，必须重建重试，否则只能重启整个进程。
_SESSION_DEAD_MARKERS = ("Session terminated", "Session not found", "Session expired")


def _is_transport_error(exc: BaseException) -> bool:
    """区分"连接坏了"和"工具自己报错"：只有前者才重建重试。"""
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return True
    names = {cls.__name__ for cls in type(exc).__mro__}
    if names & {
        "BrokenResourceError",
        "ClosedResourceError",
        "EndOfStream",
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "RemoteProtocolError",
        "StreamClosed",
    }:
        return True
    # 应用层 session 失效（MCPError）：连接池以为连接还活着，但服务端已不认这个 session。
    # 只认"session 已失效"的标志性文案，避免把工具业务报错（permission_denied 等）误判为断连。
    if "MCPError" in names:
        msg = str(exc)
        return any(marker in msg for marker in _SESSION_DEAD_MARKERS)
    return False


class TenantMCPPool:
    """按租户隔离的 MCP 接入。

    - headers 按 ctx.tenant 动态生成（X-Agent-Code 等），保证读写落在对应租户；
    - 工具清单按租户缓存，避免每次调用都 list_tools；
    - fetcher 可注入，便于测试（默认用 MCPToolSource 真连）。
    """

    def __init__(
        self,
        url: str | None = None,
        base_headers: dict[str, str] | None = None,
        tenant_header: str = "X-Agent-Code",
        include: list[str] | None = None,
        ttl: float = 600.0,
        fetcher: Any = None,
    ) -> None:
        self.url = url
        self.base_headers = dict(base_headers or {})
        self.tenant_header = tenant_header
        self.include = include
        self.ttl = ttl
        self._fetcher = fetcher
        self._cache: dict[str | None, tuple[float, list[ToolSpec]]] = {}

    def headers_for(self, tenant: str | None) -> dict[str, str]:
        headers = dict(self.base_headers)
        if tenant:
            headers[self.tenant_header] = tenant
        return headers

    def spec_for(self, tenant: str | None) -> MCPServerSpec:
        return MCPServerSpec(
            url=self.url or "",
            headers=self.headers_for(tenant),
            include=self.include,
        )

    async def _fetch(self, tenant: str | None) -> list[ToolSpec]:
        if self._fetcher is not None:
            return list(await self._fetcher(tenant))
        if not self.url:
            raise ValueError("TenantMCPPool 需要 url 或 fetcher")
        source = MCPToolSource(self.spec_for(tenant))
        return await source.list_tools()

    async def tools_for(self, tenant: str | None = None, force: bool = False) -> list[ToolSpec]:
        now = time.monotonic()
        cached = self._cache.get(tenant)
        if cached and not force and cached[0] > now:
            return cached[1]
        tools = await self._fetch(tenant)
        self._cache[tenant] = (now + self.ttl, tools)
        return tools

    async def list_tools(self) -> list[ToolSpec]:
        """ToolSource 协议：用默认（无租户）工具清单。"""
        return await self.tools_for(None)

    def invalidate(self, tenant: str | None = None) -> None:
        if tenant is None:
            self._cache.clear()
        else:
            self._cache.pop(tenant, None)


def make_tenant_source(
    url: str,
    api_key: str,
    tenant_header: str = "X-Agent-Code",
    include: list[str] | None = None,
    tenant_getter=None,
) -> MCPToolSource:
    """便捷构造：调用时自动带上当前租户的 header。"""

    def headers(ctx: Any = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {api_key}"}
        tenant = None
        if ctx is not None:
            tenant = getattr(ctx, "tenant", None)
        elif tenant_getter is not None:
            tenant = tenant_getter()
        if tenant:
            headers[tenant_header] = tenant
        return headers

    return MCPToolSource(MCPServerSpec(url=url, headers=headers, include=include))


class _mcp_session:
    """兼容 mcp SDK 的 streamable-http 与 sse 两种传输。"""

    def __init__(self, url: str, headers: dict[str, str]) -> None:
        # 允许传根地址（http://host:8000），自动补 /mcp；已带路径则原样使用
        from urllib.parse import urlparse

        parsed = urlparse(url)
        # FastMCP 端点是 /mcp/（带尾斜杠），补齐可省掉 307 重定向
        self.url = url.rstrip("/") + "/mcp/" if parsed.path in ("", "/") else url
        self.headers = headers
        self._stack = None
        self._session = None
        self._http_client = None

    def _client(self):
        """mcp 2.x 把 headers 挂在 http_client 上（用 httpx2，老版本用 httpx）。"""
        try:
            import httpx2 as hx
        except ImportError:
            import httpx as hx
        self._http_client = hx.AsyncClient(headers=self.headers, timeout=60.0)
        return self._http_client

    async def __aenter__(self):
        from contextlib import AsyncExitStack

        from mcp import ClientSession

        stack = AsyncExitStack()
        transport_cm = self._transport()  # 可能在这里创建 self._http_client
        if self._http_client is not None:
            # 先入栈 → 后关闭：transport 退出时要发 DELETE 终止会话，client 必须还活着，
            # 否则会报 "Session termination failed: client has been closed"
            stack.push_async_callback(self._http_client.aclose)
        transport = await stack.enter_async_context(transport_cm)
        self._stack = stack
        read, write = transport[0], transport[1]
        self._session = ClientSession(read, write)
        await self._session.__aenter__()
        await self._session.initialize()
        return self._session

    def _transport(self):
        """优先 streamable-http，兼容两种 SDK 签名与命名，最后回退 SSE。"""
        try:
            from mcp.client.streamable_http import streamable_http_client
        except ImportError:
            streamable_http_client = None

        if streamable_http_client is not None:
            try:
                # mcp 2.x：headers 通过 http_client 传入
                return streamable_http_client(self.url, http_client=self._client())
            except TypeError:
                # mcp 1.x：直接接受 headers
                return streamable_http_client(self.url, headers=self.headers)

        try:
            from mcp.client.streamable_http import streamablehttp_client

            return streamablehttp_client(self.url, headers=self.headers)
        except ImportError as exc:  # 都没有 → 只能 SSE
            import logging

            logging.getLogger(__name__).warning(
                "mcp 版本不支持 streamable-http（%s），已回退 SSE", exc
            )
            from mcp.client.sse import sse_client

            return sse_client(self.url, headers=self.headers)

    async def __aexit__(self, exc_type, exc, tb):
        if self._session is not None:
            await self._session.__aexit__(exc_type, exc, tb)
            self._session = None
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
        self._http_client = None  # 已在 stack 中关闭
        return False
