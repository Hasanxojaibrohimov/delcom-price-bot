"""Regression coverage for selecting a product whose photo used to be missing."""
import asyncio
import io
from unittest.mock import AsyncMock, patch

from PIL import Image

import bot
from catalog import CatalogStore, Product
from image_finder import CardQueueWorker
from product_cards_db import ProductCardsDB
from tg_bot_api import TelegramBotAPIRunner
from zero_token_search import ZeroTokenSearchEngine


def _setup(tmp_path, second="D3H WIFI"):
    store = CatalogStore(state_path=str(tmp_path / "state.json"))
    store.auto_reply_enabled = True
    products = [
        Product(model, f"MB Gigabyte H610M {model} DDR4 LGA1700", "Gigabyte",
                f"H610M {model}", "", cost, "UZS", "Bor", "Age Computers",
                "wholesale", "2026-12-31", "")
        for model, cost in (("K", 500000), (second, 750000))
    ]
    store.set_source_products("age_xlsx", products, products[0].date)
    db = ProductCardsDB(str(tmp_path / "db.sqlite"), str(tmp_path / "cards"))
    db.sync_from_catalog(store)
    for row in db.list_all_for_search():
        db.mark_missing_image(row["product_id"])
    worker = CardQueueWorker(db, seed_manifest_path=bot.SEED_MANIFEST_PATH)
    return worker, ZeroTokenSearchEngine(store, db)


async def _fixture_download(session, url):
    # Offline test data only, with a distinct pixel signature for each source.
    colors = {"32713": (10, 30, 100), "44565": (80, 130, 20)}
    assert url.startswith("https://static.gigabyte.com/")
    buf = io.BytesIO()
    fixture = Image.new("RGB", (650, 440), "white")
    fixture.paste(colors[url.split("/")[-1]], (45, 45, 605, 395))
    fixture.save(buf, format="JPEG")
    return buf.getvalue()


def test_verified_images_restore_numeric_selection_and_business_pick(tmp_path):
    worker, search = _setup(tmp_path)
    db = worker.cards_db
    q = "H610M K gigabyte"
    options = search.process_message(q, session_id="dm")
    assert options.mode == "disambiguate"
    assert not any(p["is_ready_verified"] for p in options.candidates)

    async def exercise():
        with patch("image_finder.download_image_bytes", side_effect=_fixture_download) as download:
            assert await worker.hydrate_from_seed_manifest(None, manufacturer_only=True) == 2
            assert await worker.hydrate_from_seed_manifest(None, manufacturer_only=True) == 0
            assert download.await_count == 2
        one = search.process_message("1", session_id="dm")
        assert one.has_verified_card and one.product["original_image_url"].endswith("/32713")
        assert "H610M K DDR4" in one.caption
        assert ("Chipset", "H610") in map(tuple, one.product["full_specs"])
        client = AsyncMock()
        with patch.object(bot, "cards_db", db):
            assert await bot.send_telethon_product_card(client, 42, one.product, one.caption, reply_to=7)
            client.send_message.assert_not_awaited()
            client.send_file.assert_awaited_once()
            sent = client.send_file.await_args
            assert sent.kwargs["reply_to"] == 7 and sent.kwargs["caption"] == one.caption
            with Image.open(sent.args[1]) as card:
                assert card.size == (1080, 1350) and card.format == "JPEG"
                assert card.getpixel((540, 490))[2] > 80

        search.process_message(q, session_id="dm")
        two = search.process_message("2", session_id="dm")
        assert two.has_verified_card and two.product["original_image_url"].endswith("/44565")
        assert "D3H WIFI" in two.caption
        runner = TelegramBotAPIRunner(search.store, None, db, search)
        runner._api_call = AsyncMock(return_value={"ok": True})
        await runner._handle_callback(None, "test", {
            "id": "pick-test", "data": "pick:" + two.product["product_id"],
            "from": {"id": 42}, "message": {"chat": {"id": 42}, "business_connection_id": "store"},
        })
        send = runner._api_call.await_args
        assert send.args[2] == "sendPhoto"
        fields = {opts["name"]: value for opts, _, value in send.kwargs["form"]._fields}
        assert fields["business_connection_id"] == "store" and "D3H WIFI" in fields["caption"]
        assert fields["photo"] != sent.args[1].getvalue()

    asyncio.run(exercise())


def test_wrong_variant_and_admin_revocation_stay_text_only(tmp_path):
    worker, search = _setup(tmp_path, second="D3H")
    db = worker.cards_db
    rows = db.list_all_for_search()
    assert db.flag_wrong_image(rows[0]["product_id"])
    # D3H and D3H WIFI share a normalized key, but their photos are not interchangeable.
    with patch("image_finder.download_image_bytes", new_callable=AsyncMock) as download:
        assert asyncio.run(worker.hydrate_from_seed_manifest(None, manufacturer_only=True)) == 0
        download.assert_not_awaited()
    assert not any(p["is_ready_verified"] for p in db.list_all_for_search())
    with patch.object(bot, "cards_db", db):
        client = AsyncMock()
        assert not asyncio.run(bot.send_telethon_product_card(client, 42, rows[0], "caption"))
        client.send_file.assert_not_awaited()
        client.send_message.assert_awaited_once()
