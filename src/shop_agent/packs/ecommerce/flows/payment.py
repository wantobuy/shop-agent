"""支付确认：一次性令牌 + 批次合并。

设计要点（安全优先）：
- token = base64(payload) + HMAC-SHA256 签名，密钥只存在服务端；
- payload 内含 jti 与 exp，过期即失效；
- consume 用 SET NX 保证"一次性"：同一 token 第二次必然失败（防重放）；
- 批次合并把跨店多笔订单汇总成一个支付金额，去重且按分计算避免浮点误差。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class ConfirmError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


@runtime_checkable
class UsedTokenStore(Protocol):
    async def mark(self, jti: str, ttl: int) -> bool:
        """首次占用返回 True，已存在返回 False。"""
        ...


class MemoryUsedStore:
    def __init__(self) -> None:
        self._seen: dict[str, float] = {}

    async def mark(self, jti: str, ttl: int) -> bool:
        now = time.time()
        if self._seen.get(jti, 0) > now:
            return False
        self._seen[jti] = now + ttl
        return True


class RedisUsedStore:
    def __init__(self, redis_url: str, prefix: str = "shop_agent:confirm") -> None:
        try:
            import redis.asyncio as aioredis
        except ImportError as exc:  # pragma: no cover
            raise ImportError("需要安装: pip install 'wantobuy-shop-agent[redis]'") from exc
        self._redis = aioredis.from_url(redis_url, decode_responses=True)
        self.prefix = prefix

    async def mark(self, jti: str, ttl: int) -> bool:
        ok = await self._redis.set(f"{self.prefix}:{jti}", "1", nx=True, ex=max(1, ttl))
        return bool(ok)

    async def close(self) -> None:
        await self._redis.aclose()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


@dataclass
class ConfirmTokenManager:
    secret: str
    store: UsedTokenStore = field(default_factory=MemoryUsedStore)
    ttl: int = 300

    def issue(self, payload: dict[str, Any], ttl: int | None = None) -> tuple[str, dict[str, Any]]:
        expires_in = int(ttl or self.ttl)
        body = {
            **payload,
            "jti": secrets.token_hex(8),
            "exp": int(time.time()) + expires_in,
        }
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True).encode()
        sig = hmac.new(self.secret.encode(), raw, hashlib.sha256).digest()
        return f"{_b64(raw)}.{_b64(sig)}", body

    def verify(self, token: str) -> dict[str, Any]:
        try:
            body_part, sig_part = token.split(".", 1)
            raw = _unb64(body_part)
            expected = hmac.new(self.secret.encode(), raw, hashlib.sha256).digest()
        except (ValueError, TypeError) as exc:
            raise ConfirmError("confirm_malformed") from exc

        if not hmac.compare_digest(expected, _unb64(sig_part)):
            raise ConfirmError("confirm_bad_signature")

        payload = json.loads(raw)
        if int(payload.get("exp") or 0) <= int(time.time()):
            raise ConfirmError("confirm_expired")
        if not payload.get("jti"):
            raise ConfirmError("confirm_missing_jti")
        return payload

    async def consume(self, token: str) -> dict[str, Any]:
        payload = self.verify(token)
        ttl = max(1, int(payload["exp"]) - int(time.time()))
        if not await self.store.mark(str(payload["jti"]), ttl):
            raise ConfirmError("confirm_replayed")
        return payload


def merge_batches(batches: list[dict[str, Any]]) -> dict[str, Any]:
    """把多笔待支付批次合并成一个支付意图（按分累加、去重）。"""
    seen: list[str] = []
    amount_cents = 0
    for batch in batches or []:
        batch_id = batch.get("batch_id") or batch.get("id")
        if batch_id in (None, ""):
            continue
        key = str(batch_id)
        if key in seen:
            continue
        seen.append(key)
        raw_amount = batch.get("amount_yuan", batch.get("total_yuan", 0))
        try:
            amount_cents += int(round(float(raw_amount or 0) * 100))
        except (TypeError, ValueError):
            continue
    return {
        "batch_ids": seen,
        "amount_cents": amount_cents,
        "amount_yuan": f"{amount_cents / 100:.2f}",
    }


@dataclass
class PaymentFlow:
    """把"待支付批次 → 确认 → 支付"收敛成两个方法。"""

    tokens: ConfirmTokenManager
    kind: str = "payment"

    def prepare(
        self,
        order_batches: list[dict[str, Any]],
        user_ref: str,
        title: str = "确认支付",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        merged = merge_batches(order_batches)
        if not merged["batch_ids"]:
            raise ConfirmError("no_pending_batch", "没有待支付订单")
        payload = {**merged, "user_ref": user_ref, "kind": self.kind, **(extra or {})}
        token, body = self.tokens.issue(payload)
        return {
            "token": token,
            "payload": body,
            "approval": {
                "approval_id": f"pay:{body['jti']}",
                "kind": self.kind,
                "title": f"{title} ¥{merged['amount_yuan']}",
                "payload": {"batch_ids": merged["batch_ids"], "amount_yuan": merged["amount_yuan"]},
                "status": "pending",
            },
        }

    async def confirm(self, token: str) -> dict[str, Any]:
        return await self.tokens.consume(token)
