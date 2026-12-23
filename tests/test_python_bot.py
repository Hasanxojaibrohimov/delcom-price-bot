"""
Comprehensive automated tests for AIDelcom bot:
  1. Existing single-item search, custom multi-line configs, quantities, and chitchat (no regressions)
  2. Autonomous Budget PC Builder across $500 - $5000 (500, 700, 900, 1200, 1800, 3000, 5000)
  3. All 4 roles: Gaming, Office (iGPU), Design, Render
  4. With and without Monitor / Keyboard / Mouse
  5. UZS budget conversion ("12 mln so'mlik kompyuter")
  6. Hardware compatibility verification (socket, DDR, iGPU, PSU wattage, ATX case, cooler)
  7. Both USD and UZS displayed on customer replies
  8. Strict separation: Customer sees selling price ONLY (0 leaks), Admin sees Cost/Sell/Profit/Supplier/Stock
  9. Free AI Router status (zero paid APIs)
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_router import FreeAIRouter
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
    store.currency_display = "Ikkalasi"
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
        parse_telegram_price_post("HF-662 LGA Cooler\n\n17y.e", 17669, "2026-12-13", "Delcom", "delcomuz"),
    ]
    store.set_source_products("delcom", [p for p in delcom_posts if p], "test")

    age_posts = [
        parse_telegram_price_post("Корпус - ASUS ROG HYPERION GR701 (90DC00F0-B39000) - 470 у.е.", 29293, "2026-12-22", "Age Computers", "agecomputer"),
    ]
    store.set_source_products("age_tg", [p for p in age_posts if p], "test")

    forbidden_customer_leaks = [
        "delcom", "age computer", "fortpro", "fort pro", "buzzshop", "t.me/",
        "янгиюль", "карасу", "чилонзар", "tannarx", "sof foyda", "ostatka:",
    ]

    def assert_customer_clean(reply: str, label: str) -> None:
        low = reply.lower()
        for bad in forbidden_customer_leaks:
            assert bad not in low, f"LEAK '{bad}' in customer reply ({label}):\n{reply}"

    # 1. Free AI Router check
    router = FreeAIRouter()
    assert any("local_nlu" in p for p in router.active_providers())

    # 2. Regression: Single-item & chitchat tests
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
        res = store.handle_query(q, include_admin=True)
        assert res["should_reply"] == exp, f"Regression fail for {q}: {res}"
        assert_customer_clean(str(res["reply"]), q)
        if must:
            assert must.lower() in str(res["reply"]).lower()
            assert "Tannarx:" in str(res.get("admin_reply", ""))
    print("PASS: All 10 single-item & chitchat regression tests!")

    # 3. Regression: Custom multi-line PC configuration
    custom_build = """CPU: i5 12400F
MB: H610M DDR4
RAM: 16GB DDR4
SSD: NVMe 512GB
GPU: RTX 5060
PSU: 650W
Case: Gigabyte C103G"""
    res_custom = store.handle_query(custom_build, include_admin=True)
    assert res_custom["should_reply"] is True and res_custom.get("is_config") is True
    assert res_custom["matches_count"] == 7
    assert_customer_clean(str(res_custom["reply"]), "custom_build")
    assert "Jami tannarx:" in str(res_custom["admin_reply"])
    assert "Sof foyda:" in str(res_custom["admin_reply"])
    print("PASS: Custom 7-part configuration regression + Admin P&L!")

    # 4. Budget PC Builder tests across $500 - $5000 & all 4 roles & peripherals
    budget_tests = [
        ("900$ lik kompyuter yig'ib ber", 900, "universal", False, False),
        ("500$ ofis kompyuter yig'ib ber", 500, "office", False, False),
        ("700$ ofis kompyuter monitor, klaviatura va mishka bilan", 700, "office", True, True),
        ("1200$ gaming kompyuter monitor bilan", 1200, "gaming", True, False),
        ("1800$ dizayn kompyuter monitor va klaviatura mishka bilan", 1800, "design", True, True),
        ("3000$ render kompyuter monitorsiz", 3000, "render", False, False),
        ("5000$ render kompyuter monitor bilan", 5000, "render", True, False),
        ("12 mln so'mlik gaming kompyuter yig'ib ber", 980, "gaming", False, False),
    ]

    for query, exp_budget, exp_role, exp_mon, exp_periph in budget_tests:
        res = store.handle_query(query, include_admin=True)
        assert res["should_reply"] is True and res.get("is_budget_build") is True, f"Failed routing/build for: {query} -> {res}"
        assert res.get("compatible") is True, f"Incompatible build for: {query}"
        assert res.get("role") == exp_role, f"Role mismatch for {query}: {res.get('role')} != {exp_role}"

        reply = str(res["reply"])
        admin = str(res["admin_reply"])
        assert_customer_clean(reply, query)

        # Must display BOTH $ and so'm
        assert "$" in reply and "so'm" in reply, f"Missing USD/UZS in reply for {query}"
        assert "Moslik tekshirildi:" in reply, f"Missing compatibility note for {query}"

        # Peripherals assertions
        if exp_mon:
            assert "Monitor:" in reply, f"Expected Monitor in reply for {query}:\n{reply}"
        else:
            assert "Monitor:" not in reply, f"Unexpected Monitor in reply for {query}:\n{reply}"
        if exp_periph:
            assert "Klaviatura:" in reply and "Sichqoncha" in reply, f"Expected Keyboard & Mouse for {query}:\n{reply}"

        # Office build must NOT force a discrete GPU, Gaming/Design/Render MUST have GPU
        if exp_role == "office":
            assert "Videokarta (GPU):" not in reply, f"Office build should use iGPU: {query}"
        else:
            assert "Videokarta (GPU):" in reply, f"{exp_role} build missing GPU: {query}"

        # Budget adherence: never wildly over budget
        tot_usd = float(res["total_sell_usd"])
        assert tot_usd <= exp_budget * 1.05, f"Over budget for {query}: ${tot_usd} > ${exp_budget}"

        # Admin breakdown assertions
        for kw in ("ADMIN HISOBOTI", "Tannarx:", "Sotuv:", "Foyda:", "Ostatka:", "Jami tannarx:", "Sof foyda:"):
            assert kw in admin, f"Missing '{kw}' in admin report for {query}"

        print(f"PASS budget build: {query!r} -> ${tot_usd:g} / ${exp_budget} ({res['matches_count']} parts, role={exp_role})")

    # Print sample $900 customer & admin outputs for visual inspection
    sample900 = store.handle_query("900$ lik kompyuter yig'ib ber", include_admin=True)
    print("\n=== SAMPLE CUSTOMER VIEW ($900) ===\n" + str(sample900["reply"]))
    print("\n=== SAMPLE ADMIN VIEW ($900) ===\n" + str(sample900["admin_reply"]))

    # 5. Out-of-range budget test ($250)
    oob = store.handle_query("250$ lik kompyuter yig'ib ber", include_admin=True)
    assert oob["should_reply"] is True and "$500" in str(oob["reply"])
    print("\nPASS: Out-of-range budget ($250) handled politely!")

    print("\nALL 10-POINT AIDELCOM TESTS PASSED 100%!")


if __name__ == "__main__":
    main()
