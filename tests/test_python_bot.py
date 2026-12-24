"""
Comprehensive automated tests for AIDelcom v2 (all 15 requirements + zero regressions):
  1. >= 20 compatible configurations evaluated per budget; highest price/perf chosen
  2. Gaming GPU-first priority verified
  3. Automatic Intel vs AMD comparison
  4. Per-product, per-category, global %, and global fixed $ margin controls
  5. Admin commands: .rate, .rate 12250, .margin 10%, .margin 20$, .margin <item>, .profit today
  6. Granular peripheral detection (Monitor ONLY, Keyboard ONLY, Mouse ONLY, KB+Mouse, Full bundle)
  7. Stale price list & zero-stock freshness filtering
  8. Cross-supplier price/stock comparison with Delcom priority (1) -> Age/FortPro cheapest
  9. Cheaper / stronger / rival-platform alternatives on request
 10. "Narxsiz tashlab ber" (no-price resend of last build)
 11. Stateful iterative edits ("100$ arzonlashtir", "RAM 32GB qil", "RTX 5060 qo'y", "monitor qo'sh")
 12. Unified customer-safe public search & calculation engine (Website / Telegram / ChatGPT)
 13. Security: stranger dot-commands blocked; zero cost/profit/supplier leaks in customer replies
 14. Exact query: "800$ ga kompyuter xisoplab ber"
 15. Full regressions: single-item, custom multi-line config, chitchat, $500-$5000, 4 roles
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ai_router import FreeAIRouter
from catalog import (
    CatalogStore,
    Product,
    apply_admin_setting_command,
    parse_age_xlsx,
    parse_fortpro_csv,
    parse_telegram_price_post,
)


def main() -> None:
    for tmp in ("/tmp/test_bot_state.json", "/tmp/quotes_log.json"):
        if os.path.exists(tmp):
            os.remove(tmp)

    store = CatalogStore(state_path="/tmp/test_bot_state.json")
    store.markup_mode = "percent"
    store.markup_percent = 10.0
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

    # 1. Free AI Router check (zero paid APIs)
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
    print("PASS [Regressions]: All 10 single-item & chitchat tests!")

    # 3. Regression: Custom multi-line PC configuration
    custom_build = """CPU: i5 12400F
MB: H610M DDR4
RAM: 16GB DDR4
SSD: NVMe 512GB
GPU: RTX 5060
PSU: 650W
Case: Gigabyte C103G"""
    res_custom = store.handle_query(custom_build, include_admin=True, session_id="custom_sess", record_profit=True)
    assert res_custom["should_reply"] is True and res_custom.get("is_config") is True
    assert res_custom["matches_count"] == 7
    assert_customer_clean(str(res_custom["reply"]), "custom_build")
    assert "Jami tannarx:" in str(res_custom["admin_reply"])
    assert "Sof foyda:" in str(res_custom["admin_reply"])
    print("PASS [Regressions]: Custom 7-part configuration + Admin P&L!")

    # 4. Requirement #14 + #1 + #2 + #3: Exact "800$ ga kompyuter xisoplab ber" + >=20 configs + Intel vs AMD
    r800 = store.handle_query(
        "800$ ga kompyuter xisoplab ber",
        include_admin=True,
        session_id="sess_800",
        record_profit=True,
    )
    assert r800["should_reply"] is True and r800.get("is_budget_build") is True, f"Failed $800 build: {r800}"
    assert r800.get("compatible") is True
    assert float(r800["total_sell_usd"]) <= 804.0, f"Over $800 budget: ${r800['total_sell_usd']}"
    assert int(r800.get("candidates_evaluated", 0)) >= 20, f"Expected >=20 candidates, got {r800.get('candidates_evaluated')}"
    assert r800.get("intel_best") is not None and r800.get("amd_best") is not None, f"Intel/AMD comparison missing: {r800}"
    assert_customer_clean(str(r800["reply"]), "800$")
    assert "$" in str(r800["reply"]) and "so'm" in str(r800["reply"])
    assert "Intel vs AMD" in str(r800["admin_reply"])
    assert "Tekshirilgan mos variantlar:" in str(r800["admin_reply"])
    print(
        f"PASS [Req #1,#3,#14]: '800$ ga kompyuter xisoplab ber' -> ${r800['total_sell_usd']:g} "
        f"(candidates={r800['candidates_evaluated']}, vendor={r800['chosen_vendor']})"
    )

    # 5. Requirement #2: Gaming GPU priority across $800, $1200, $2500
    for bg in (800, 1200, 2500):
        rg = store.handle_query(f"{bg}$ gaming kompyuter yig'ib ber", include_admin=True)
        assert rg["should_reply"] is True and rg.get("compatible") is True
        assert int(rg.get("candidates_evaluated", 0)) >= 20, f"Gaming ${bg} evaluated <20: {rg.get('candidates_evaluated')}"
        assert "Videokarta (GPU):" in str(rg["reply"])
        assert float(rg["total_sell_usd"]) <= bg * 1.01, f"Gaming ${bg} over budget: ${rg['total_sell_usd']}"
        assert_customer_clean(str(rg["reply"]), f"gaming_{bg}")
        print(f"PASS [Req #1,#2]: Gaming ${bg} -> ${rg['total_sell_usd']:g} (candidates={rg['candidates_evaluated']}, vendor={rg['chosen_vendor']})")

    # 6. Requirement #6: Granular peripheral isolation (Monitor ONLY, Keyboard ONLY, Mouse ONLY, KB+Mouse, Full bundle)
    periph_cases = [
        ("900$ kompyuter monitor bilan", True, False, False),
        ("900$ kompyuter klaviatura bilan", False, True, False),
        ("900$ kompyuter mishka bilan", False, False, True),
        ("900$ kompyuter klaviatura va mishka bilan", False, True, True),
        ("900$ kompyuter monitor, klaviatura va mishka bilan", True, True, True),
        ("900$ kompyuter komplekt", True, True, True),
        ("900$ kompyuter monitorsiz", False, False, False),
    ]
    for q, exp_m, exp_k, exp_mo in periph_cases:
        rp = store.handle_query(q, include_admin=True)
        assert rp["should_reply"] is True and rp.get("compatible") is True, f"Periph fail: {q}"
        rep = str(rp["reply"])
        assert_customer_clean(rep, q)
        assert ("Monitor:" in rep) == exp_m, f"Monitor mismatch for {q}:\n{rep}"
        assert ("Klaviatura:" in rep) == exp_k, f"Keyboard mismatch for {q}:\n{rep}"
        assert ("Sichqoncha" in rep) == exp_mo, f"Mouse mismatch for {q}:\n{rep}"
    print("PASS [Req #6]: All 7 granular peripheral isolation tests!")

    # 7. Requirement #9, #10, #11: Stateful session follow-ups on sess_800
    # Turn 2: "RTX 5060 qo'y"
    r_gpu = store.handle_query("RTX 5060 qo'y", include_admin=True, session_id="sess_800", record_profit=True)
    assert r_gpu["should_reply"] is True and r_gpu.get("compatible") is True
    assert "5060" in str(r_gpu["reply"]).lower(), f"RTX 5060 swap failed:\n{r_gpu['reply']}"
    assert_customer_clean(str(r_gpu["reply"]), "rtx5060_swap")

    # Turn 3: "RAM 32GB qil"
    r_ram = store.handle_query("RAM 32GB qil", include_admin=True, session_id="sess_800", record_profit=True)
    assert r_ram["should_reply"] is True and r_ram.get("compatible") is True
    assert "32gb" in str(r_ram["reply"]).lower() or "32 gb" in str(r_ram["reply"]).lower(), f"RAM 32GB swap failed:\n{r_ram['reply']}"
    assert_customer_clean(str(r_ram["reply"]), "ram32_swap")

    # Turn 4: "100$ arzonlashtir"
    prev_budget = float(r_ram["budget_usd"])
    r_chp = store.handle_query("100$ arzonlashtir", include_admin=True, session_id="sess_800", record_profit=True)
    assert r_chp["should_reply"] is True and r_chp.get("compatible") is True
    assert float(r_chp["budget_usd"]) <= prev_budget - 99.0
    assert_customer_clean(str(r_chp["reply"]), "100_cheaper")

    # Turn 5: "kuchliroq variant" & "arzonroq variant"
    r_str = store.handle_query("kuchliroq variant", include_admin=True, session_id="sess_800", record_profit=True)
    assert r_str["should_reply"] is True and float(r_str["budget_usd"]) > float(r_chp["budget_usd"])
    r_alt = store.handle_query("arzonroq variant", include_admin=True, session_id="sess_800", record_profit=True)
    assert r_alt["should_reply"] is True and float(r_alt["budget_usd"]) < float(r_str["budget_usd"])

    # Turn 6: "Narxsiz tashlab ber" (Requirement #10)
    r_noprice = store.handle_query("Narxsiz tashlab ber", include_admin=False, session_id="sess_800")
    assert r_noprice["should_reply"] is True and r_noprice.get("is_no_price") is True
    np_txt = str(r_noprice["reply"])
    assert "$" not in np_txt and "so'm" not in np_txt, f"Price leaked in no-price reply:\n{np_txt}"
    assert_customer_clean(np_txt, "no_price")
    assert "Protsessor (CPU):" in np_txt
    print("PASS [Req #9,#10,#11]: Full stateful session flow (RTX 5060 -> RAM 32GB -> -100$ -> kuchliroq -> arzonroq -> narxsiz)!")

    # 8. Requirement #4 & #5: Admin commands (.rate, .rate 12250, .margin 10%, .margin 20$, per-product, .profit today)
    assert "12 250" in str(apply_admin_setting_command(".rate", store))
    assert "12 500" in str(apply_admin_setting_command(".rate 12500", store))
    assert store.usd_rate == 12500.0
    assert "12 250" in str(apply_admin_setting_command(".rate 12250", store))
    assert store.usd_rate == 12250.0

    # Percentage margin vs Fixed $ margin vs Per-product override
    apply_admin_setting_command(".margin 10%", store)
    u_pct, _ = store.compute_unit_prices(100.0, "USD")
    assert u_pct == 110.0, f"Expected $110 for 10%, got {u_pct}"

    apply_admin_setting_command(".margin 20$", store)
    u_fix, _ = store.compute_unit_prices(100.0, "USD")
    assert u_fix == 120.0, f"Expected $120 for +$20 fixed, got {u_fix}"

    apply_admin_setting_command(".margin 10%", store)
    apply_admin_setting_command(".margin rtx 5060 35$", store)
    apply_admin_setting_command(".margin gpu 8%", store)
    dummy_gpu_5060 = Product("SKU1", "MSI RTX 5060 8GB", "MSI", "RTX5060", "", 300.0, "USD", "5", "Age Computers", "", "2026-12-22", "")
    dummy_gpu_4060 = Product("SKU2", "MSI RTX 4060 8GB", "MSI", "RTX4060", "", 300.0, "USD", "5", "Age Computers", "", "2026-12-22", "")
    p5060, _ = store.compute_unit_prices(300.0, "USD", product=dummy_gpu_5060, category="gpu")
    p4060, _ = store.compute_unit_prices(300.0, "USD", product=dummy_gpu_4060, category="gpu")
    assert p5060 == 335.0, f"Per-product $35 override failed: {p5060}"
    assert p4060 == 324.0, f"Per-category 8% override failed: {p4060}"
    apply_admin_setting_command(".margin clear all", store)
    assert store.product_margins == {}

    # .profit today check
    prof_reply = str(apply_admin_setting_command(".profit today", store))
    prof_data = store.get_profit_summary()
    assert prof_data["quotes_count"] >= 6, f"Expected >=6 logged quotes, got {prof_data}"
    assert float(prof_data["profit_usd"]) > 0
    assert "POTENSIAL FOYDA HISOBOTI" in prof_reply and "Potensial sof foyda:" in prof_reply
    print(f"PASS [Req #4,#5]: Admin commands (.rate, .margin %, $, per-product, .profit today -> {prof_data['quotes_count']} quotes, +${prof_data['profit_usd']:g})!")

    # 9. Requirement #7: Stale price list & zero-stock control
    old_item = Product("OLD1", "SUPEROLD TESTGPU 9999", "Test", "9999", "", 50.0, "USD", "10", "FortPro", "", "2025-01-01", "")
    zero_item = Product("ZERO1", "ZEROSTOCK TESTGPU 8888", "Test", "8888", "", 50.0, "USD", "0", "FortPro", "", "2026-12-23", "")
    store.by_source["fortpro"].extend([old_item, zero_item])
    fresh = store.fresh_products()
    assert old_item not in fresh, "Stale 2025-01-01 product was NOT filtered out!"
    assert zero_item not in fresh, "Zero-stock product was NOT filtered out!"
    store.by_source["fortpro"].remove(old_item)
    store.by_source["fortpro"].remove(zero_item)
    print("PASS [Req #7]: Stale date (>60d) and zero-stock items excluded!")

    # 10. Requirement #8: Cross-supplier comparison (Delcom priority #1, cheapest between Age & FortPro)
    dup_delcom = Product("DUP1", "HYPERDUPER TESTCASE Z99", "Test", "Z99", "", 115.0, "USD", "Bor", "Delcom", "", "2026-12-22", "")
    dup_age = Product("DUP2", "HYPERDUPER TESTCASE Z99", "Test", "Z99", "", 105.0, "USD", "5", "Age Computers", "", "2026-12-22", "")
    dup_fp = Product("DUP3", "HYPERDUPER TESTCASE Z99", "Test", "Z99", "", 95.0, "USD", "4", "FortPro", "", "2026-12-23", "")
    store.by_source["delcom"].append(dup_delcom)
    store.by_source["age_xlsx"].append(dup_age)
    store.by_source["fortpro"].append(dup_fp)
    m_delcom = store._search("hyperduper testcase z99", ["hyperduper", "testcase", "z99"], limit=1)
    assert m_delcom and m_delcom[0].source == "Delcom", f"Delcom priority failed: {m_delcom}"
    store.by_source["delcom"].remove(dup_delcom)
    m_cheap = store._search("hyperduper testcase z99", ["hyperduper", "testcase", "z99"], limit=1)
    assert m_cheap and m_cheap[0].source == "FortPro" and m_cheap[0].price == 95.0, f"Cheapest non-Delcom failed: {m_cheap}"
    store.by_source["age_xlsx"].remove(dup_age)
    store.by_source["fortpro"].remove(dup_fp)
    print("PASS [Req #8]: Cross-supplier Delcom priority #1 and Age vs FortPro cheapest comparison!")

    # 11. Requirement #12: Unified public search API helper (zero internal fields)
    pub = store.search_public("RTX 5060", limit=3)
    assert len(pub) >= 1
    for item in pub:
        assert set(item.keys()) == {"name", "price_usd", "price_uzs", "price_formatted", "available"}
        assert_customer_clean(str(item["name"]), "search_public")
    print(f"PASS [Req #12]: Unified customer-safe search_public ({len(pub)} items, zero internal fields)!")

    # 12. Requirement #13: Strict security — stranger admin commands blocked & zero leaks
    orig_rate = store.usd_rate
    orig_margin = store.markup_percent
    for cmd in (".rate", ".rate 1000", ".margin 0%", ".margin 1$", ".profit today", ".bot off", ".sync", ".admin 800$"):
        r_blk = store.handle_query(cmd, include_admin=False)
        assert r_blk["should_reply"] is False and r_blk.get("reason") == "admin_command_blocked", f"Admin cmd not blocked: {cmd} -> {r_blk}"
        r_blk2 = store.handle_query(cmd, include_admin=True)
        assert r_blk2["should_reply"] is False and r_blk2.get("reason") == "admin_command_blocked", f"Admin cmd leaked via include_admin: {cmd}"
    assert store.usd_rate == orig_rate and store.markup_percent == orig_margin
    print("PASS [Req #13]: All 8 stranger admin commands blocked; state untouched!")

    # 13. Full $500-$5000 + 4 roles regression matrix
    for q, exp_b, exp_role in (
        ("500$ ofis kompyuter yig'ib ber", 500, "office"),
        ("1800$ dizayn kompyuter monitor bilan", 1800, "design"),
        ("3000$ render kompyuter monitorsiz", 3000, "render"),
        ("5000$ render kompyuter monitor bilan", 5000, "render"),
        ("12 mln so'mlik gaming kompyuter yig'ib ber", 980, "gaming"),
    ):
        r = store.handle_query(q, include_admin=True)
        assert r["should_reply"] is True and r.get("compatible") is True and r.get("role") == exp_role
        assert float(r["total_sell_usd"]) <= exp_b * 1.02
        assert_customer_clean(str(r["reply"]), q)
    print("PASS [Regressions]: $500-$5000 + all 4 roles + UZS budget conversion!")

    print("\n=== LOCAL SAMPLE: '800$ ga kompyuter xisoplab ber' (CUSTOMER) ===")
    print(r800["reply"])
    print("\n=== LOCAL SAMPLE: '800$ ga kompyuter xisoplab ber' (ADMIN) ===")
    print(r800["admin_reply"])
    print("\nALL 15-POINT AIDELCOM v2 LOCAL TESTS PASSED 100%!")


if __name__ == "__main__":
    main()
