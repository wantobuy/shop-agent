"""示例共用：读 .env + 从环境变量组装 LLM / MCP / Store。

配置放在 examples/.env，同一份文件可被所有示例复用（仓库根目录的 .env 也会读）：

    cp examples/.env.example examples/.env
    $EDITOR examples/.env

仓库根目录的 .env 也会读取（已存在的环境变量优先，不会被覆盖）。
"""
from __future__ import annotations

import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def load_env() -> None:
    """加载 examples/.env 和仓库根目录的 .env；不覆盖已有环境变量。"""
    for base in (HERE, ROOT):
        path = base / ".env"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key:
                os.environ.setdefault(key, value)


def llm_config() -> dict | None:
    """有 SHOP_LLM_API_KEY 就返回模型配置；没有则返回 None，示例退化成脚本模型。"""
    key = os.getenv("SHOP_LLM_API_KEY", "").strip()
    if not key:
        return None
    config: dict = {
        "provider": os.getenv("SHOP_LLM_PROVIDER", "openai-compatible"),
        "model": os.getenv("SHOP_LLM_MODEL", "gpt-4o-mini"),
        "api_key": key,
    }
    base_url = os.getenv("SHOP_LLM_BASE_URL", "").strip()
    if base_url:
        config["base_url"] = base_url
    max_tokens = os.getenv("SHOP_LLM_MAX_TOKENS", "").strip()
    if max_tokens:
        config["max_tokens"] = int(max_tokens)
    extra_body = os.getenv("SHOP_LLM_EXTRA_BODY", "").strip()
    if extra_body:
        import json

        try:
            config["extra_body"] = json.loads(extra_body)
        except json.JSONDecodeError as exc:
            raise ValueError(f"SHOP_LLM_EXTRA_BODY 必须是合法 JSON：{exc}") from exc
    elif "qwen" in config["model"].lower():
        # Qwen3 的 thinking 会占满 completion 预算，
        # 且 vLLM 新版返回 delta.reasoning，langchain-openai 会整段丢弃 → 前端像卡死
        config["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
    return config


def mcp_spec(include: list[str] | None = None, prefix: str = ""):
    """有 SHOP_MCP_URL + SHOP_MCP_KEY 就返回 MCPServerSpec。

    URL 要带完整路径（官方 MCP 是 .../mcp/）。
    本地用 127.0.0.1 时 Host 不是子域，a2a 无法从 Host 解析店铺，
    需要显式带 X-Seller-Slug 头（DEBUG 模式下生效）。
    """
    url = os.getenv("SHOP_MCP_URL", "").strip()
    key = os.getenv("SHOP_MCP_KEY", "").strip()
    if not (url and key):
        return None
    from shop_agent import MCPServerSpec

    headers = {"Authorization": f"Bearer {key}"}
    seller_slug = os.getenv("SHOP_MCP_SELLER_SLUG", "").strip()
    if seller_slug:
        headers["X-Seller-Slug"] = seller_slug

    return MCPServerSpec(
        url=url,
        headers=headers,
        include=include,
        prefix=prefix,
    )


def store_spec(default: str = "memory") -> str:
    """显式存储用 SHOP_HARNESS_STORE。

    不自动读 SHOP_DATABASE_URL / SHOP_REDIS_URL：示例不该默认写进真实库。
    """
    return os.getenv("SHOP_HARNESS_STORE", "").strip() or default


def describe() -> str:
    """启动时打印一行，确认当前走的是真实配置还是本地假数据。"""
    has_llm = bool(os.getenv("SHOP_LLM_API_KEY"))
    has_mcp = bool(os.getenv("SHOP_MCP_URL") and os.getenv("SHOP_MCP_KEY"))
    llm = f"真实模型({os.getenv('SHOP_LLM_MODEL', 'gpt-4o-mini')})" if has_llm else "脚本模型"
    mcp = "官方 MCP" if has_mcp else "本地假工具"
    return f"llm={llm} tools={mcp} store={store_spec()}"


class ThinkingPrinter:
    """思考阶段没有正文：第一次收到 thinking 事件时提示一次，避免看起来像卡死。"""

    def __init__(self, text: str = "[thinking] 模型正在思考…") -> None:
        self.text = text
        self.shown = False

    def __call__(self) -> None:
        if not self.shown:
            self.shown = True
            print(f"\n{self.text}", flush=True)
