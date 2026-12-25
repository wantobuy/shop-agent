"""FastAPI 装配：路由 + CORS + 可选静态页。

    from shop_agent.hosts.fastapi import create_app
    app = create_app(agent, static_dir="examples/web")
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .router import create_router


def create_app(
    agent: Any,
    *,
    cors_origins: tuple[str, ...] | list[str] = ("*",),
    static_dir: str | Path | None = None,
    title: str = "shop-agent",
) -> FastAPI:
    app = FastAPI(title=title)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(cors_origins),
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(create_router(agent))

    if static_dir:
        directory = Path(static_dir)
        if directory.exists():
            # 挂在根路径，但 FastAPI 路由优先，所以 /v1/* 不会被静态文件拦截
            app.mount("/", StaticFiles(directory=str(directory), html=True), name="web")
    return app
