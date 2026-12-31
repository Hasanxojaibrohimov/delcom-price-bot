import io
import pytest
from PIL import Image
from card_renderer import render_live_product_card, live_stock_label


def test_live_card_uses_verified_local_photo_and_refreshes_price(tmp_path):
    # Synthetic test fixture only; never a customer product photo.
    path = tmp_path / "verified.jpg"
    base = Image.new("RGB", (1080, 1080), "white")
    base.paste((20, 40, 60), (300, 250, 780, 550))
    base.save(path)
    p = dict(card_path=str(path), is_ready_verified=True, display_name="TP-Link Archer AX73",
             model="Archer AX73", stock_qty="5", in_stock=True)
    first = render_live_product_card(p, 1250000)
    assert render_live_product_card(p, 1250000) == first
    with Image.open(io.BytesIO(first)) as card:
        assert card.size == (1080, 1350)
        assert max(card.getpixel((540, 480))) < 100
    assert render_live_product_card(p, 1300000) != first
    assert render_live_product_card(dict(p, stock_qty="0"), 1250000) != first
    with pytest.raises(ValueError):
        render_live_product_card(dict(p, is_ready_verified=False), 1250000)


def test_stock_must_not_be_invented():
    assert live_stock_label(dict(stock_qty="4", in_stock=True)) == ("Omborda bor: 4 dona", True)
    assert live_stock_label(dict(stock_qty="0", in_stock=True)) == ("Omborda yo'q", False)
    assert live_stock_label(dict(stock_qty="Bor", in_stock=True))[1] is False
    assert live_stock_label(dict(stock_qty="", in_stock=True))[1] is False
    assert live_stock_label(dict(stock_qty="8", in_stock=False))[1] is False
