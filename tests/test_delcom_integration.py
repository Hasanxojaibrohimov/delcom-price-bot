#!/usr/bin/env python3
"""
End-to-end verification tests for:
  1. Delcom_Price_6_Months.xlsx, Delcom_Retail.xlsx, Delcom_Wholesale.xlsx, Delcom_Products.json
  2. AIDelcom CatalogStore integration (Delcom #1 priority, zero duplicates, Age/FortPro/R23 intact, Telegram URLs preserved)
  3. FP MAX & PCCooler prioritization in PC Builder & MiniApp Auto-Presets
  4. Smart Search typo-tolerance & Cyrillic-Latin transliteration (zero false positives)
  5. Daily 19:00 Asia/Tashkent incremental sync mechanism
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from catalog import (
    CatalogStore,
    Product,
    merge_delcom_products,
    parse_delcom_products_json,
    parse_telegram_price_post,
)
from delcom_sync import run_incremental_delcom_sync, seconds_until_next_1900_tashkent
from miniapp_db import MiniAppStorage, build_auto_presets, build_catalog_items
from pc_builder import build_pc_for_budget

REQUIRED_17_COLS = [
    "Mahsulot rasmi",
    "Kategoriya",
    "Brend",
    "Model",
    "Mahsulot nomi",
    "Texnik parametrlar",
    "O‘lchamlari",
    "Rangi",
    "Chakana narxi",
    "Ulgurji narxi",
    "So‘mdagi chakana narxi",
    "So‘mdagi ulgurji narxi",
    "Ostatka",
    "Post joylangan sana",
    "Oxirgi yangilanish sanasi",
    "Telegram post havolasi",
    "Mahsulot holati",
]

REQUIRED_20_CATS = [
    "Protsessorlar", "Ona platalar", "Videokartalar", "Operativ xotiralar",
    "SSD va HDD", "Korpuslar", "Quvvat bloklari", "Sovitkichlar",
    "Monitorlar", "Noutbuklar", "Monobloklar", "Printerlar",
    "Klaviaturalar", "Sichqonchalar", "Quloqchinlar", "Tarmoq qurilmalari",
    "IP telefonlar", "UPS", "Aksessuarlar", "Boshqa mahsulotlar",
]


def test_excel_deliverables() -> None:
    # 1. Full 6-month catalog
    wb = openpyxl.load_workbook("/home/antigravity/Delcom_Price_6_Months.xlsx")
    assert "Summary" in wb.sheetnames
    assert "Products" in wb.sheetnames
    assert "Price History" in wb.sheetnames
    for cat in REQUIRED_20_CATS:
        assert cat in wb.sheetnames, f"Missing category sheet: {cat}"

    ws = wb["Products"]
    headers = [ws.cell(2, c).value for c in range(1, 18)]
    assert headers == REQUIRED_17_COLS, f"Header mismatch: {headers}"
    assert ws.max_row == 452 + 2, f"Expected 452 product rows, got {ws.max_row - 2}"
    assert len(ws._images) == 452, f"Expected 452 embedded images, got {len(ws._images)}"
    assert ws.auto_filter.ref is not None

    ws_hist = wb["Price History"]
    assert ws_hist.max_row > 150, f"Expected >150 price history rows, got {ws_hist.max_row - 2}"

    # 2. Retail Excel — STRICTLY UZS only (no USD column!)
    wb_ret = openpyxl.load_workbook("/home/antigravity/Delcom_Retail.xlsx")
    ws_ret = wb_ret["Products"]
    ret_headers = [ws_ret.cell(2, c).value for c in range(1, ws_ret.max_column + 1)]
    assert all("$" not in str(h) and "usd" not in str(h).lower() for h in ret_headers), f"USD leaked into retail headers: {ret_headers}"
    assert "Chakana narxi (so‘m)" in ret_headers
    assert len(ws_ret._images) == 452

    # 3. Wholesale Excel
    wb_wh = openpyxl.load_workbook("/home/antigravity/Delcom_Wholesale.xlsx")
    assert "Wholesale_Confirmed" in wb_wh.sheetnames
    ws_wh = wb_wh["Wholesale_Confirmed"]
    assert ws_wh.max_row > 50, f"Expected >50 confirmed wholesale products, got {ws_wh.max_row - 2}"
    print(f"PASS [Excel]: Full 6m (452 rows, 452 images, 20 cats + History={ws_hist.max_row-2}), Retail (UZS-only), Wholesale ({ws_wh.max_row-2} confirmed opt)!")


def test_aidelcom_integration() -> None:
    store = CatalogStore(state_path="/tmp/test_delcom_int_state.json")
    store.usd_rate = 12064.88
    store.markup_percent = 10.0

    # Load Delcom_Products.json
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(repo_root, "bundled_data", "Delcom_Products.json"), "rb") as f:
        delcom_json_items = parse_delcom_products_json(f.read())
    assert len(delcom_json_items) >= 400, f"Expected >=400 priced Delcom items, got {len(delcom_json_items)}"
    assert all(p.source_url.startswith("https://t.me/delcomuz/") for p in delcom_json_items), "Missing Telegram URLs!"

    # Simulate live post merge — must NOT create duplicate APEX P1 PLUS GR!
    live_post = parse_telegram_price_post("APEX P1 PLUS GR FP MAX\n\nЦена: 160 y.e (150y.e опт)", 17713, "2026-12-17", "Delcom", "delcomuz")
    merged = merge_delcom_products([live_post] if live_post else [], delcom_json_items)
    apex_gr = [p for p in merged if "apex p1 plus gr" in p.name.lower()]
    assert len(apex_gr) == 1, f"Duplicate APEX P1 PLUS GR found: {len(apex_gr)}"
    store.set_source_products("delcom", merged, "test")

    # Add competing Age Computers, FortPro, and R23 products — MUST remain intact!
    age_items = [
        Product("CPU-12400F", "Intel Core i5-12400F LGA1700 OEM", "Intel", "i5-12400F", "", 105.0, "USD", "10", "Age Computers", "Opt", "2026-12-22", ""),
        Product("CPU-7500F", "AMD Ryzen 5 7500F AM5 OEM", "AMD", "7500F", "", 145.0, "USD", "8", "Age Computers", "Opt", "2026-12-22", ""),
        Product("MB-H610", "MB ASUS PRIME H610M-K DDR4 LGA1700", "ASUS", "H610M-K", "", 72.0, "USD", "10", "Age Computers", "Opt", "2026-12-22", ""),
        Product("MB-B650", "MB MSI PRO B650M-P DDR5 AM5", "MSI", "B650M-P", "", 115.0, "USD", "6", "Age Computers", "Opt", "2026-12-22", ""),
        Product("RAM-16D4", "Kingston Fury 16GB DDR4 3200MHz", "Kingston", "16GB DDR4", "", 34.0, "USD", "20", "Age Computers", "Opt", "2026-12-22", ""),
        Product("RAM-16D5", "Crucial 16GB DDR5 5600MHz", "Crucial", "16GB DDR5", "", 52.0, "USD", "15", "Age Computers", "Opt", "2026-12-22", ""),
        Product("SSD-512", "SSD Lexar NM620 512GB NVMe M.2", "Lexar", "NM620 512GB", "", 36.0, "USD", "15", "Age Computers", "Opt", "2026-12-22", ""),
        Product("GPU-5060", "ASUS Dual GeForce RTX 5060 8GB GDDR7", "ASUS", "RTX 5060", "", 340.0, "USD", "5", "Age Computers", "Opt", "2026-12-22", ""),
        Product("GPU-4060", "MSI Ventus GeForce RTX 4060 8GB", "MSI", "RTX 4060", "", 295.0, "USD", "8", "Age Computers", "Opt", "2026-12-22", ""),
        # Competing non-FP MAX case/PSU/cooler at slightly cheaper price to test priority!
        Product("CASE-COMP", "Корпус Deepcool CC560 ATX Black", "Deepcool", "CC560", "", 40.0, "USD", "5", "Age Computers", "Opt", "2026-12-22", ""),
        Product("PSU-COMP", "Блок питания Deepcool PF650 650W 80+", "Deepcool", "PF650", "", 42.0, "USD", "10", "Age Computers", "Opt", "2026-12-22", ""),
        Product("COOL-COMP", "Кулер Deepcool AG400 120mm", "Deepcool", "AG400", "", 16.0, "USD", "10", "Age Computers", "Opt", "2026-12-22", ""),
    ]
    fortpro_items = [
        Product("FP-G304", "Logitech G304 Wireless Mouse", "Logitech", "G304", "", 35.0, "USD", "7", "FortPro", "Opt", "2026-12-22", ""),
    ]
    r23_items = [
        Product("R23-MON", "Monitor Samsung Odyssey G3 24\" 165Hz", "Samsung", "Odyssey G3", "", 140.0, "USD", "4", "R23", "Opt", "2026-12-22", ""),
    ]
    store.set_source_products("age_xlsx", age_items, "test")
    store.set_source_products("fortpro", fortpro_items, "test")
    store.set_source_products("r23", r23_items, "test")

    cnts = store.counts()
    assert cnts["age_xlsx"] == len(age_items)
    assert cnts["fortpro"] == 1
    assert cnts["r23"] == 1
    assert cnts["delcom"] == len(merged)

    # 1. Verify Delcom ranks #1 over FortPro for duplicate product (Logitech G304)
    g304_res = store.handle_query("Logitech G304 narxi", include_admin=True)
    assert g304_res["should_reply"] is True
    assert "[Delcom |" in str(g304_res["admin_reply"]), f"Delcom did not rank #1:\n{g304_res['admin_reply']}"
    assert "delcom" not in str(g304_res["reply"]).lower() and "t.me/" not in str(g304_res["reply"]).lower()

    # 2. Verify Smart Search typo tolerance + Cyrillic/Latin transliteration
    typo_tests = [
        ("dyamond r5 narxi", "diamond r5"),
        ("pccoler rt500 kuler", "rt500"),
        ("fpmax fox850 blok", "fox 850"),
        ("logitek g304 mishka", "g304"),
        ("dark projkt fuji", "fuji"),
        ("marsrva kp3 ups", "kp3"),
        ("merkusis mr70x router", "mr70x"),
        ("апекс п1 плюс", "apex p1 plus"),
    ]
    for query, expected_sub in typo_tests:
        res = store.handle_query(query, include_admin=True)
        assert res["should_reply"] is True, f"Smart Search failed for typo query: {query!r} -> {res}"
        assert expected_sub in str(res["reply"]).lower(), f"Expected {expected_sub!r} in reply for {query!r}:\n{res['reply']}"
    # Negative check: non-existent model number must NOT falsely match
    neg = store.handle_query("Edifier M60 сколько стоит?")
    assert neg["should_reply"] is False, f"False positive for Edifier M60: {neg}"
    print(f"PASS [Smart Search]: All {len(typo_tests)} typo/translit queries matched + 0 false positives!")

    # 3. Verify FP MAX & PCCooler prioritization in PC Builder ($900 Gaming PC)
    build = build_pc_for_budget(store, budget_usd=900.0, role="gaming")
    assert build is not None and build.compatible is True
    part_map = {slot: part.product for slot, part, _ in build.parts}
    assert "fp max" in part_map["case"].name.lower() or part_map["case"].brand.lower() == "fp max", f"Case not FP MAX: {part_map['case'].name}"
    assert "fp max" in part_map["psu"].name.lower() or part_map["psu"].brand.lower() == "fp max", f"PSU not FP MAX: {part_map['psu'].name}"
    assert "pccooler" in part_map["cooler"].name.lower() or part_map["cooler"].brand.lower() == "pccooler", f"Cooler not PCCooler: {part_map['cooler'].name}"
    print(
        f"PASS [PC Builder FP MAX & PCCooler Priority]: Case={part_map['case'].name} | "
        f"PSU={part_map['psu'].name} | Cooler={part_map['cooler'].name} | Total=${build.total_sell_usd:g}"
    )

    # 4. Verify MiniApp Catalog & Presets preserve Telegram URLs (admin) & hide them (customer)
    storage = MiniAppStorage(db_path="/tmp/test_delcom_miniapp.db")
    pub_items = build_catalog_items(store, storage, include_admin_fields=False)
    adm_items = build_catalog_items(store, storage, include_admin_fields=True)
    assert all("telegram_url" not in it for it in pub_items)
    assert any(it.get("telegram_url", "").startswith("https://t.me/delcomuz/") for it in adm_items)
    presets = build_auto_presets(pub_items)
    assert len(presets) == 4
    print(f"PASS [MiniApp]: {len(pub_items)} catalog items, Telegram URLs preserved in admin & hidden from customers, 4 presets built!")


def test_daily_1900_sync() -> None:
    tash = timezone(timedelta(hours=5))
    # 18:00 Tashkent -> 3600s until 19:00
    s1 = seconds_until_next_1900_tashkent(datetime(2026, 12, 24, 18, 0, 0, tzinfo=tash))
    assert abs(s1 - 3600.0) < 2.0, f"Expected 3600s, got {s1}"
    # 20:00 Tashkent -> 23 hours until tomorrow 19:00
    s2 = seconds_until_next_1900_tashkent(datetime(2026, 12, 24, 20, 0, 0, tzinfo=tash))
    assert abs(s2 - 23 * 3600.0) < 2.0, f"Expected 82800s, got {s2}"

    # Run incremental sync against live @delcomuz using an isolated temp dir (tests bundled_data fallback too!)
    import tempfile
    with tempfile.TemporaryDirectory(prefix="delcom_sync_test_") as tmp_dir:
        res = run_incremental_delcom_sync(
            data_dir=tmp_dir,
            excel_out_dir=tmp_dir,
            regenerate_excels=False,
            max_pages=2,
        )
    assert res["ok"] is True
    assert res["last_post_id"] >= 17833
    print(f"PASS [Daily 19:00 Sync]: Scheduler exact + live incremental check OK (last_post_id={res['last_post_id']}, rate={res['usd_rate']})!")


if __name__ == "__main__":
    test_excel_deliverables()
    test_aidelcom_integration()
    test_daily_1900_sync()
    print("\nALL DELCOM 6-MONTH CATALOG & AIDELCOM INTEGRATION TESTS PASSED!")
