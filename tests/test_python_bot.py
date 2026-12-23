"""Automated tests for catalog.py using real Dec 23 FortPro CSVs, Age Excel, and Telegram posts."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from catalog import (
    CatalogStore,
    parse_age_xlsx,
    parse_fortpro_csv,
    parse_telegram_price_post,
)


def main() -> None:
    store = CatalogStore(state_path="/tmp/test_bot_state.json")
    store.markup_percent = 10.0
    store.usd_rate = 12900.0
    store.currency_display = "Ikkalasi"
    store.auto_reply_enabled = True

    # Load real Dec 23 FortPro CSVs
    fp_items = []
    for fn in ("data/fortpro_1.csv", "data/fortpro_2.csv"):
        with open(fn, "rb") as f:
            fp_items.extend(parse_fortpro_csv(f.read()))
    store.set_source_products("fortpro", fp_items, "test")

    # Load real Age Excel
    with open("data/age_fallback.xlsx", "rb") as f:
        age_items = parse_age_xlsx(f.read(), "2026-11-11")
    store.set_source_products("age_xlsx", age_items, "test")

    # Sample real Telegram posts from @delcomuz and @agecomputer
    delcom_posts = [
        parse_telegram_price_post("APEX P1 PLUS GR FP MAX\n\nЦена: 160 y.e (150y.e опт)", 17713, "2026-12-17", "Delcom", "delcomuz"),
        parse_telegram_price_post("Cortex ECO P + 300W PSU\n\nЦена: 27y.e (25,5 опт)", 17709, "2026-12-15", "Delcom", "delcomuz"),
    ]
    store.set_source_products("delcom", [p for p in delcom_posts if p], "test")

    age_posts = [
        parse_telegram_price_post("Корпус - ASUS ROG HYPERION GR701 (90DC00F0-B39000) - 470 у.е.", 29293, "2026-12-22", "Age Computers", "agecomputer"),
    ]
    store.set_source_products("age_tg", [p for p in age_posts if p], "test")

    print("Counts:", store.counts())
    assert store.counts()["fortpro"] > 1500
    assert store.counts()["age_xlsx"] > 1800

    cases = [
        ("i5 12400f narxi qancha", True, "12400F"),
        ("RTX 5060 bormi?", True, "RTX5060"),
        ("APEX P1 PLUS narxi", True, "$165"),
        ("A4 FK10 klaviatura necha pul", True, "FK10"),
        ("ASUS ROG HYPERION", True, "$517"),
        ("Audio-Technica ATH-M50X сколько стоит?", True, "ATH-M50"),
        ("Edifier M60 сколько стоит?", False, None),
        ("Assalomu alaykum", False, None),
        ("Rahmat aka", False, None),
        ("Ertaga uchrashamizmi?", False, None),
    ]
    forbidden = ["delcom", "age computer", "fortpro", "fort pro", "buzzshop", "t.me/", "янгиюль", "карасу", "чилонзар"]

    for q, exp, must in cases:
        res = store.handle_query(q)
        assert res["should_reply"] == exp, f"Mismatch for {q}: got {res}"
        reply = str(res["reply"])
        low = reply.lower()
        for bad in forbidden:
            assert bad not in low, f"Supplier leak '{bad}' in reply for {q}: {reply}"
        if must:
            assert must.lower() in low, f"Missing '{must}' in reply for {q}: {reply}"
        print(f"PASS: {q!r} -> reply={res['should_reply']} matches={res['matches_count']}")

    print("\nALL PYTHON BOT TESTS PASSED!")


if __name__ == "__main__":
    main()
