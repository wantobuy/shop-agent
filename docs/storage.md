# 存储

`ShopAgent(store=...)` 接受一行字符串，由 `make_store()` 解析：

| spec | 介质 | 额外依赖 |
|---|---|---|
| `memory` | 进程内存 | 无 |
| `file://./data/sessions` | 本地文件 | 无 |
| `redis://127.0.0.1:6379/0` | Redis | `.[redis]` |
| `postgres://user:pass@host/db` | Postgres | `.[postgres]` |
| `postgres://...|redis://...` | PG 权威 + Redis 热缓存 | `.[postgres,redis]` |

## Postgres + Redis

```bash
docker run -d --name shop-pg \
  -e POSTGRES_USER=shop -e POSTGRES_PASSWORD=shop -e POSTGRES_DB=shop \
  -p 5432:5432 postgres:16

docker run -d --name shop-redis -p 6379:6379 redis:7
```

```bash
export SHOP_HARNESS_STORE='postgres://shop:shop@127.0.0.1:5432/shop|redis://127.0.0.1:6379/0'
PYTHONPATH=./src python examples/03_fastapi_server.py
```

`SHOP_HARNESS_STORE` 用于显式指定会话存储的 spec，优先于各示例的默认值。

Postgres Store 会在首次使用时创建 `shop_agent_*` 表；Redis 作为热缓存，缓存不可用时回退到 Postgres。

## 代码里指定

```python
agent = ShopAgent(
    llm={...},
    tools=tools,
    store="postgres://shop:shop@127.0.0.1:5432/shop",
)
```

## 多租户

- 会话按 `tenant + session_id` 隔离；
- `owner` 用于校验会话归属；
- 生产环境不要把 `memory` 用在多实例部署；
- Redis 只做缓存时，要确认 Postgres 仍是权威数据源。

## 对应示例

`examples/06_storage.py`：默认写 `file://./data/examples`，连跑两次能看到历史累积；
`--all` 逐个探测 memory/file/redis/postgres 是否可用，`--redis` / `--postgres` 用真实后端跑两轮，
代码不用改——只是换 `SHOP_HARNESS_STORE` 或命令行参数。
