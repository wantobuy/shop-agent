from shop_agent import Block, BlockEvent, Done, TextDelta, to_wire


def test_text_delta_wire():
    assert to_wire(TextDelta(text="hi")) == {"type": "text.delta", "v": 1, "text": "hi"}


def test_block_wire_keeps_card_type():
    wire = to_wire(BlockEvent(block=Block(kind="card", card_type="product", data={"sku_id": 1})))
    assert wire["type"] == "block"
    assert wire["block"]["card_type"] == "product"
    assert wire["block"]["data"]["sku_id"] == 1


def test_done_wire():
    assert to_wire(Done(reason="stop"))["reason"] == "stop"


def test_unknown_event_rejected():
    try:
        to_wire("not-an-event")  # type: ignore[arg-type]
    except TypeError:
        return
    raise AssertionError("未知事件应当抛 TypeError")
