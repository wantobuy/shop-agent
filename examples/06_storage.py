"""06 · 存储：换一行 spec 就换介质；顺带探测 Redis / Postgres 是否可用。

    PYTHONPATH=./src python examples/06_storage.py                  # 默认 file://./data/examples
    PYTHONPATH=./src python examples/06_storage.py --all            # 逐个探测 memory/file/redis/postgres
    PYTHONPATH=./src python examples/06_storage.py --redis          # 用 Redis 跑两轮
    PYTHONPATH=./src python examples/06_storage.py --postgres       # 用 Postgres 跑两轮

连接串用独立变量，不会写进你自己的业务库：

    REDIS_URL=redis://127.0.0.1:6379/0
    SHOP_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/postgres

Redis 走独立前缀 `shop_agent_example:`，探测写完会删掉自己的 key。
SHOP_HARNESS_STORE 仍然优先。
"""
from __future__ import annotations

import asyncio
import os
import sys

from _env import ThinkingPrinter, llm_config, load_env

from shop_agent import (
    ErrorEvent,
    MemoryStore,
    Message,
    ShopAgent,
    TextDelta,
    Thinking,
    make_store,
    ports_for_store,
)

SESSION = "demo-storage"
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
PG_URL = os.getenv("SHOP_DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/postgres")
REDIS_PREFIX = "shop_agent_example"


def open_store(kind: str):
    """按名字打开存储；其余字符串一律当 spec 交给 make_store。"""
    if kind == "memory":
        return MemoryStore()
    if kind == "file":
        return make_store("file://./data/examples")
    if kind == "redis":
        from shop_agent.core.store.redis_store import RedisStore

        return RedisStore(REDIS_URL, prefix=REDIS_PREFIX)
    if kind == "postgres":
        from shop_agent.core.store.sql_store import SqlStore

        return SqlStore(PG_URL)
    if kind == "cached":
        # PG 权威 + Redis 热缓存（生产常见装配）
        return make_store(f"{PG_URL}|{REDIS_URL}")
    return make_store(kind)


async def close_quietly(store) -> None:
    close = getattr(store, "close", None)
    if close is None:
        return
    try:
        await close()
    except Exception:
        pass


async def probe(kind: str) -> None:
    """写一条测试消息再删掉，只验证这条链路通不通。"""
    label = {"memory": "memory", "file": "file", "redis": "redis", "postgres": "postgres", "cached": "pg+redis"}[kind]
    sid = f"probe-{kind}"
    try:
        store = open_store(kind)
    except Exception as exc:
        print(f"  {label:<9} 不可用：{type(exc).__name__}: {str(exc)[:90]}")
        return

    try:
        await store.append(sid, [Message(role="user", content="ping")])
        rows = await store.load(sid)
        print(f"  {label:<9} OK  写入 {len(rows)} 条")
    except Exception as exc:
        print(f"  {label:<9} 不可用：{type(exc).__name__}: {str(exc)[:90]}")
    finally:
        try:
            await store.delete(sid)
        except Exception:
            pass
        await close_quietly(store)


async def run_turn(agent: ShopAgent, message: str) -> None:
    text: list[str] = []
    errors: list[str] = []
    thinking = ThinkingPrinter()
    async for event in agent.stream(SESSION, message):
        if isinstance(event, Thinking):
            thinking()
        elif isinstance(event, TextDelta):
            text.append(event.text)
        elif isinstance(event, ErrorEvent):
            errors.append(f"{event.code}: {event.message}")
    print(f"  user      {message}")
    print(f"  assistant {''.join(text)}")
    if errors:
        print(f"  error     {'; '.join(errors)}")


def print_connect_hint(kind: str) -> None:
    """连不上时给出可操作提示，而不是抛原始异常栈。"""
    if kind == "redis":
        print(f"  当前 REDIS_URL = {REDIS_URL}")
        print("  本地起一个：docker run -d --name shop-redis -p 6379:6379 redis:7")
        print("  或用已有实例：REDIS_URL=redis://host:6379/0 PYTHONPATH=./src python examples/06_storage.py --redis")
    elif kind in ("postgres", "cached"):
        print(f"  当前 SHOP_DATABASE_URL = {PG_URL}")
        print("  本地起一个：docker run -d --name shop-pg -p 5432:5432 -e POSTGRES_PASSWORD=postgres postgres:16")
        print(
            "  或用已有实例：SHOP_DATABASE_URL=postgresql://user@host:5432/db "
            "PYTHONPATH=./src python examples/06_storage.py --postgres"
        )
        if kind == "cached":
            print(f"  pg+redis 还要求 Redis 可用：{REDIS_URL}")
    print("  先看哪个后端能通：PYTHONPATH=./src python examples/06_storage.py --all")


async def demo(kind: str) -> None:
    store = None
    try:
        store = open_store(kind)
        # Redis / Postgres 是懒连接，真正建连发生在第一次读写
        history = await store.load(SESSION)
    except Exception as exc:
        print(f"无法使用 {kind} 存储：{type(exc).__name__}: {str(exc)[:120]}")
        print_connect_hint(kind)
        if store is not None:
            await close_quietly(store)
        return

    print(f"store = {kind}（历史累积，第二次运行会看到上次的）")
    stateful = all(hasattr(store, name) for name in ("load_state", "save_state"))
    print(f"历史：{len(history)} 条")

    llm = llm_config()
    if llm is None:
        from shop_agent.testing import ai_text, scripted

        llm = scripted(
            ai_text("记下了：你偏好 4 层抽纸。"),
            ai_text("你说过偏好 4 层抽纸。"),
        )

    # ports_for_store：有能力的存储会把 trace / 账本 / run 快照 / 审批自动接上
    ports = ports_for_store(store)
    print(
        "ports = "
        f"trace:{type(ports.trace).__name__} ledger:{type(ports.ledger).__name__} "
        f"run:{type(ports.run_store).__name__} approval:{type(ports.approval).__name__}"
    )

    agent = ShopAgent(llm=llm, store=store, ports=ports, plan="none")
    try:
        await run_turn(agent, "我偏好 4 层抽纸")
        await run_turn(agent, "我刚才说了什么偏好？")

        if stateful:
            await store.save_state(SESSION, {"cart_items": [{"sku_id": 54457, "quantity": 2}]})
            snapshot = await store.load_state(SESSION)
            print(f"\n会话级 state：{snapshot}")

        history = await store.load(SESSION)
        print(f"\n会话 {SESSION} 现有 {len(history)} 条消息：")
        for msg in history:
            print(f"  {msg.role:<9} {msg.content[:60]}")

        print("\n会话列表：")
        for meta in await store.list_sessions():
            print(f"  {meta.session_id}  updated_at={meta.updated_at:.0f}")
    except Exception as exc:
        # 跑到一半连接断了也要说人话，别把 redis/asyncpg 的栈甩给用户
        print(f"\n运行中存储出错：{type(exc).__name__}: {str(exc)[:120]}")
        print_connect_hint(kind)
    finally:
        await close_quietly(store)


async def main() -> None:
    load_env()
    args = sys.argv[1:]

    if "--all" in args:
        print(f"redis = {REDIS_URL}\npostgres = {PG_URL}\n")
        print("后端探测：")
        for kind in ("memory", "file", "redis", "postgres", "cached"):
            await probe(kind)
        print("\nredis 不可用时的本地启动方式：docker run -d -p 6379:6379 redis:7")
        print("postgres 同理：docker run -d -p 5432:5432 -e POSTGRES_PASSWORD=postgres postgres:16")
        return

    if "--redis" in args:
        kind = "redis"
    elif "--postgres" in args:
        kind = "postgres"
    else:
        # SHOP_HARNESS_STORE 显式指定时按 spec 打开，否则用文件存储演示
        kind = os.getenv("SHOP_HARNESS_STORE", "").strip() or "file"
    await demo(kind)


if __name__ == "__main__":
    asyncio.run(main())
