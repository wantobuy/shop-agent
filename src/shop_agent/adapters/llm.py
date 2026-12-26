"""模型接入：直接传 ChatModel 实例，或用字典描述（不绑定厂商）。"""
from __future__ import annotations

from typing import Any

DEFAULT_TIMEOUT = {"connect": 5.0, "read": 120.0, "write": 10.0, "pool": 5.0}


def build_llm(config: Any) -> Any:
    """config 可以是任何 langchain ChatModel，也可以是一个 dict。"""
    if config is None:
        raise ValueError("llm 不能为空：传一个 ChatModel 实例或 dict")
    if not isinstance(config, dict):
        return config

    provider = str(config.get("provider", "openai")).lower()
    if provider in {"openai", "openai-compatible", "deepseek", "qwen", "moonshot", "zhipu"}:
        try:
            from langchain_openai import ChatOpenAI
        except ImportError as exc:  # pragma: no cover
            raise ImportError("需要安装: pip install 'wantobuy-shop-agent[openai]'") from exc

        # 只传「读超时秒数」：openai SDK 在 1.x 用 httpx、3.x 用 httpx2，
        # 传具体 Timeout 对象会因类型不匹配把连接直接判死（APIConnectionError）。
        timeout = config.get("timeout")
        if isinstance(timeout, dict):
            timeout = timeout.get("read") or DEFAULT_TIMEOUT["read"]
        elif timeout is None:
            timeout = DEFAULT_TIMEOUT["read"]

        return ChatOpenAI(
            model=config["model"],
            api_key=config.get("api_key") or "sk-noauth",
            base_url=config.get("base_url"),
            temperature=float(config.get("temperature", 0.3)),
            max_tokens=config.get("max_tokens"),
            # vLLM / Qwen 等可用 chat_template_kwargs 控制思考模式；其它厂商不传即可
            extra_body=config.get("extra_body"),
            timeout=float(timeout),
            max_retries=int(config.get("max_retries", 1)),
            streaming=bool(config.get("streaming", True)),
            # 流式下要显式要 usage，否则最后一块不带 token 统计
            stream_usage=True,
        )

    raise ValueError(f"不支持的 provider: {provider}（可自行传入 ChatModel 实例）")
