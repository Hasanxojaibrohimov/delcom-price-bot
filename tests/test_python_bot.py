"""Automated tests for catalog.py: single items, full PC configs, quantities, totals, and privacy."""

import os
import re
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
    store.markup_percent = 6.0
    store.usd_rate = 12250.0
    store.currency_display = "UZS"
    store.auto_reply_enabled = True

    fp_items = []
    for fn in ("data/fortpro_1.csv", "data/fortpro_2.csv"):
        with open(fn, "rb") as f:
            fp_items.extend(parse_fortpro_csv(f.read()))
    store.set_source_products("fortpro", fp_items, "test")

    with open("data/age_fallback.xlsx", "rb") as f:
        age_items = parse_age_xlsx(f.read(), "2026-11-11")
    store.set_source_products("age_xlsx", age_items, "test")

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

    forbidden = ["delcom", "age computer", "fortpro", "fort pro", "buzzshop", "t.me/", "янгиюль", "карасу", "чилонзар"]

    def check_no_leaks(reply: str, label: str) -> None:
        low = reply.lower()
        for bad in forbidden:
            assert bad not in low, f"Supplier leak '{bad}' in {label}:\n{reply}"

    # 1. Single-item & chitchat tests
    single_cases = [
        ("i5 12400f narxi qancha", True, "12400F"),
        ("RTX 5060 bormi?", True, "RTX5060"),
        ("APEX P1 PLUS narxi", True, "APEX P1 PLUS"),
        ("A4 FK10 klaviatura necha pul", True, "FK10"),
        ("ASUS ROG HYPERION", True, "HYPERION GR701"),
        ("Audio-Technica ATH-M50X сколько стоит?", True, "ATH-M50"),
        ("Edifier M60 сколько стоит?", False, None),
        ("Assalomu alaykum", False, None),
        ("Rahmat aka", False, None),
        ("Ertaga uchrashamizmi?", False, None),
    ]
    for q, exp, must in single_cases:
        res = store.handle_query(q)
        assert res["should_reply"] == exp, f"Mismatch for {q}: got {res}"
        reply = str(res["reply"])
        check_no_leaks(reply, q)
        if must:
            assert must.lower() in reply.lower(), f"Missing '{must}' in reply for {q}:\n{reply}"
        print(f"PASS single: {q!r} -> reply={res['should_reply']} matches={res['matches_count']}")

    # 2. Full 7-part desktop PC configuration (multi-line)
    full_build = """Assalomu alaykum, shu sborka qancha bo'ladi?
CPU: i5 12400F
MB: H610M DDR4
RAM: 16GB DDR4
SSD: NVMe 512GB
GPU: RTX 5060
PSU: 650W
Case: Gigabyte C103G"""
    res_build = store.handle_query(full_build)
    assert res_build["should_reply"] is True and res_build.get("is_config") is True
    assert res_build["matches_count"] == 7, f"Expected 7 matched parts, got {res_build}"
    reply_build = str(res_build["reply"])
    check_no_leaks(reply_build, "full_build")
    assert "Intel-Core i5 - 12400F" in reply_build
    assert "AIO" not in reply_build and "Sleeve" not in reply_build
    assert "🧮 Jami:" in reply_build
    # Verify line prices sum exactly to Jami
    line_uzs = [int(m.replace(" ", "")) for m in re.findall(r"💰 ([\d ]+) so'm", reply_build)]
    jami_m = re.search(r"🧮 Jami: ([\d ]+) so'm", reply_build)
    assert jami_m and sum(line_uzs) == int(jami_m.group(1).replace(" ", "")), (
        f"Sum mismatch: lines={line_uzs} sum={sum(line_uzs)} jami={jami_m.group(1) if jami_m else None}"
    )
    print("\n=== PASS FULL 7-PART PC BUILD ===\n" + reply_build)

    # 3. Inline '+' separated build
    inline_build = "i5 12400f + B760M DDR4 + RTX 5060 + Deepcool PF650"
    res_inline = store.handle_query(inline_build)
    assert res_inline["should_reply"] is True and res_inline.get("is_config") is True
    assert res_inline["matches_count"] == 4
    check_no_leaks(str(res_inline["reply"]), "inline_build")
    print("\n=== PASS INLINE '+' BUILD ===\n" + str(res_inline["reply"]))

    # 4. Configuration with quantities & mixed USD + UZS items
    qty_build = """2x DDR4 16GB
3 ta Premier 24PRM120LEDM
2 dona A4 FK10 WHITE"""
    res_qty = store.handle_query(qty_build)
    assert res_qty["should_reply"] is True and res_qty.get("is_config") is True
    assert res_qty["matches_count"] == 3
    reply_qty = str(res_qty["reply"])
    check_no_leaks(reply_qty, "qty_build")
    assert "2× " in reply_qty and "3× " in reply_qty
    print("\n=== PASS QUANTITY MIXED USD+UZS BUILD ===\n" + reply_qty)

    # 5. Partial configuration (3 matched + 1 missing rare model)
    partial_build = """i5 12400f
H610M DDR4
RTX 5060
RTX 9999 Ultra Super"""
    res_partial = store.handle_query(partial_build)
    assert res_partial["should_reply"] is True and res_partial.get("is_config") is True
    assert res_partial["matches_count"] == 3
    reply_partial = str(res_partial["reply"])
    check_no_leaks(reply_partial, "partial_build")
    assert "Topilganlar jami:" in reply_partial and "RTX 9999 Ultra Super" in reply_partial
    print("\n=== PASS PARTIAL BUILD ===\n" + reply_partial)

    # 6. Multi-line greeting + single product -> falls back to single product search
    greet_single = "Assalomu alaykum aka\nRTX 5060 narxi qancha?"
    res_gs = store.handle_query(greet_single)
    assert res_gs["should_reply"] is True and not res_gs.get("is_config")
    assert "RTX5060" in str(res_gs["reply"])
    print("\nPASS multi-line greeting + single item -> normal single search!")

    # 7. Multi-line casual chat -> stays silent
    casual_multi = "Assalomu alaykum\nBugun soat 5 da ko'rishamizmi?\nRahmat"
    res_cm = store.handle_query(casual_multi)
    assert res_cm["should_reply"] is False
    print("PASS multi-line casual chat -> silent!")

    print("\nALL PYTHON BOT + PC CONFIGURATION TESTS PASSED!")


if __name__ == "__main__":
    main()
