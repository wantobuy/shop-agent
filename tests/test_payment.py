import pytest

from shop_agent.packs.ecommerce.flows.payment import (
    ConfirmError,
    ConfirmTokenManager,
    MemoryUsedStore,
    PaymentFlow,
    merge_batches,
)


def _manager(ttl: int = 300) -> ConfirmTokenManager:
    return ConfirmTokenManager(secret="test-secret", store=MemoryUsedStore(), ttl=ttl)


def test_issue_and_verify_roundtrip():
    manager = _manager()
    token, body = manager.issue({"batch_ids": ["b1"], "amount_yuan": "10.00"})
    payload = manager.verify(token)
    assert payload["jti"] == body["jti"]
    assert payload["batch_ids"] == ["b1"]


def test_tampered_payload_rejected():
    manager = _manager()
    token, _ = manager.issue({"amount_yuan": "10.00"})
    body, sig = token.split(".")
    tampered = body[:-2] + ("aa" if not body.endswith("aa") else "bb") + "." + sig
    with pytest.raises(ConfirmError) as exc:
        manager.verify(tampered)
    assert exc.value.code in ("confirm_bad_signature", "confirm_malformed")


def test_expired_token_rejected():
    manager = ConfirmTokenManager(secret="s", store=MemoryUsedStore(), ttl=1)
    token, _ = manager.issue({"amount_yuan": "1.00"}, ttl=-5)
    with pytest.raises(ConfirmError) as exc:
        manager.verify(token)
    assert exc.value.code == "confirm_expired"


async def test_token_is_single_use():
    manager = _manager()
    token, _ = manager.issue({"amount_yuan": "1.00"})
    first = await manager.consume(token)
    assert first["amount_yuan"] == "1.00"
    with pytest.raises(ConfirmError) as exc:
        await manager.consume(token)
    assert exc.value.code == "confirm_replayed"


def test_merge_batches_dedupes_and_sums():
    merged = merge_batches(
        [
            {"batch_id": "b1", "amount_yuan": "10.10"},
            {"batch_id": "b2", "amount_yuan": "5.25"},
            {"batch_id": "b1", "amount_yuan": "10.10"},   # 重复
            {"id": "b3", "total_yuan": 1},                # 兼容 id/total_yuan
        ]
    )
    assert merged["batch_ids"] == ["b1", "b2", "b3"]
    assert merged["amount_cents"] == 1635
    assert merged["amount_yuan"] == "16.35"


def test_payment_flow_prepare_produces_approval():
    flow = PaymentFlow(tokens=_manager())
    result = flow.prepare(
        [{"batch_id": "b1", "amount_yuan": "99.90"}],
        user_ref="13800138000",
    )
    assert result["token"]
    approval = result["approval"]
    assert approval["kind"] == "payment"
    assert approval["status"] == "pending"
    assert "99.90" in approval["title"]
    assert approval["payload"]["batch_ids"] == ["b1"]


def test_prepare_without_batches_raises():
    flow = PaymentFlow(tokens=_manager())
    with pytest.raises(ConfirmError) as exc:
        flow.prepare([], user_ref="u1")
    assert exc.value.code == "no_pending_batch"


async def test_confirm_consumes_token():
    flow = PaymentFlow(tokens=_manager())
    prepared = flow.prepare([{"batch_id": "b1", "amount_yuan": "1.00"}], user_ref="u1")
    payload = await flow.confirm(prepared["token"])
    assert payload["user_ref"] == "u1"
    with pytest.raises(ConfirmError):
        await flow.confirm(prepared["token"])
