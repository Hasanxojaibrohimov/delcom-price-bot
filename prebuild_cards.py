"""
AIDelcom V5 — Pre-build & Seed Generator for Verified DELCOM Product Cards.

Fetches the live AIDelcom catalog (Delcom, Age Computers, FortPro, R23),
indexes @delcomuz & @agecomputer channel photos, verifies exact model matches
across official manufacturer sites and clean studio catalogs, renders 1080x1080
DELCOM cards, and outputs data_seed/verified_images_seed.json for instant
Railway hydration.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Any, Dict, List

import aiohttp

from catalog import CatalogStore, Product
from image_finder import (
    build_channel_photo_index,
    find_and_build_card_for_product,
    scrape_telegram_web_photos,
)
from product_cards_db import ProductCardsDB

LIVE_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "https://delcom-ai-agent-production.up.railway.app").rstrip("/")
PREVIEW_DIR = os.environ.get("V5_PREBUILD_DIR", "/tmp/aidelcom_v5_prebuild")
SEED_OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_seed", "verified_images_seed.json")
MAX_WEB_SEARCHES = int(os.environ.get("MAX_WEB_SEARCHES", "150"))


async def fetch_live_catalog(session: aiohttp.ClientSession) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    page = 1
    while True:
        url = f"{LIVE_BASE_URL}/api/admin/products?limit=100&page={page}"
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            data = await resp.json()
        items.extend(data.get("items") or [])
        if page >= int(data.get("pages") or 1):
            break
        page += 1
    return items


async def main() -> None:
    t0 = time.time()
    os.makedirs(PREVIEW_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(SEED_OUT_PATH), exist_ok=True)

    db_path = os.path.join(PREVIEW_DIR, "product_cards.db")
    cards_dir = os.path.join(PREVIEW_DIR, "cards")
    cards_db = ProductCardsDB(db_path=db_path, cards_dir=cards_dir)
    store = CatalogStore(state_path=os.path.join(PREVIEW_DIR, "state.json"))

    async with aiohttp.ClientSession() as session:
        print(f"1) Fetching live catalog from {LIVE_BASE_URL} ...", flush=True)
        live_items = await fetch_live_catalog(session)
        print(f"   Fetched {len(live_items)} raw items from live production.", flush=True)

        by_src: Dict[str, List[Product]] = {"delcom": [], "age_xlsx": [], "fortpro": [], "r23": []}
        for it in live_items:
            src = (it.get("source") or "FortPro").strip()
            skey = (
                "delcom" if src.lower() == "delcom"
                else ("age_xlsx" if "age" in src.lower() else ("r23" if "r23" in src.lower() else "fortpro"))
            )
            by_src[skey].append(
                Product(
                    sku=str(it.get("sku") or it.get("id") or ""),
                    name=str(it.get("name") or ""),
                    brand=str(it.get("brand") or ""),
                    model=str(it.get("name") or ""),
                    params=str(it.get("description") or ""),
                    price=float(it.get("base_price") or it.get("price_usd") or 0),
                    currency=str(it.get("base_currency") or "USD"),
                    stock="Bor" if it.get("in_stock", True) else "0",
                    source=src,
                    price_type="",
                    date=str(it.get("date") or "2026-12-23"),
                    source_url="",
                )
            )
        for k, arr in by_src.items():
            store.set_source_products(k, arr, "2026-12-24")

        sync_res = cards_db.sync_from_catalog(store)
        print(f"2) Canonical deduplication complete: {sync_res}", flush=True)

        # 3. Scrape Priority #1 Telegram channels (@delcomuz + @agecomputer)
        print("3) Indexing Priority #1 Telegram channel photos (@delcomuz & @agecomputer)...", flush=True)
        delcom_posts = await scrape_telegram_web_photos(session, "delcomuz", max_pages=20)
        age_posts = await scrape_telegram_web_photos(session, "agecomputer", max_pages=80)
        for p in delcom_posts + age_posts:
            cards_db.upsert_channel_photo(
                channel=p["channel"],
                msg_id=p["msg_id"],
                caption=p["caption"],
                image_url=p["image_url"],
                brand=p["brand"],
                model_tokens=p["model_tokens"],
                color=p["color"],
                post_date=p["post_date"],
            )
        ch_photos = cards_db.get_channel_photos()
        ch_index = build_channel_photo_index(ch_photos)
        print(f"   Indexed {len(delcom_posts)} @delcomuz + {len(age_posts)} @agecomputer photos (tokens={len(ch_index)})", flush=True)

        # 4. Pass A: O(1) concurrent match against @delcomuz & @agecomputer photos first!
        all_prods = cards_db.list_all_for_search()
        pass_a_targets = []
        for prod in all_prods:
            if prod.get("is_ready_verified"):
                continue
            toks = [__import__("re").sub(r"[^a-z0-9]", "", str(t).lower()) for t in (prod.get("model_tokens") or [])[:4]]
            if any(t in ch_index for t in toks):
                pass_a_targets.append(prod)
        print(f"4) Pass A candidates with Telegram channel photo token match: {len(pass_a_targets)}", flush=True)

        sem_a = asyncio.Semaphore(12)
        tg_matched = 0

        async def _worker_a(p: Dict[str, Any]) -> None:
            nonlocal tg_matched
            async with sem_a:
                res = await find_and_build_card_for_product(
                    p,
                    cards_db,
                    session,
                    channel_photo_index=ch_index,
                    allow_web_search=False,
                )
                if res.get("ok"):
                    tg_matched += 1

        await asyncio.gather(*[_worker_a(p) for p in pass_a_targets])
        print(f"   Pass A (@delcomuz + @agecomputer direct verified cards): {tg_matched}", flush=True)

        # 5. Pass B: Polite official manufacturer & studio catalog verification on priority models
        all_after_a = cards_db.list_all_for_search()
        candidates_b = [p for p in all_after_a if not p.get("is_ready_verified") and p.get("model_tokens")]

        def _prio_sort(p: Dict[str, Any]) -> tuple:
            name_l = (p.get("display_name") or "").lower()
            is_ax = 0 if ("archer ax" in name_l or "ax73" in name_l) else (1 if "archer" in name_l else 2)
            cat_rank = {
                "router": 0, "gpu": 1, "cpu": 2, "mb": 3, "monitor": 4,
                "cooler": 5, "ram": 6, "ssd": 7, "psu": 8, "case": 9,
                "mouse": 10, "keyboard": 11, "headset": 12, "laptop": 13,
            }.get(p.get("category") or "other", 20)
            return (is_ax, 0 if p.get("supplier") == "Delcom" else 1, cat_rank, -int(p.get("price_uzs") or 0))

        candidates_b.sort(key=_prio_sort)
        target_b = candidates_b[:MAX_WEB_SEARCHES]
        print(f"5) Pass B (Official manufacturer & studio catalog verification on {len(target_b)} priority models)...", flush=True)

        sem = asyncio.Semaphore(2)
        web_ok = 0
        web_miss = 0
        done_b = 0

        async def _worker(p: Dict[str, Any]) -> None:
            nonlocal web_ok, web_miss, done_b
            async with sem:
                res = await find_and_build_card_for_product(
                    p,
                    cards_db,
                    session,
                    channel_photos=None,
                    allow_web_search=True,
                )
                if res.get("ok"):
                    web_ok += 1
                else:
                    web_miss += 1
                done_b += 1
                if done_b % 10 == 0 or done_b == len(target_b):
                    print(f"   Pass B progress: {done_b}/{len(target_b)} (verified={web_ok}, missing/rejected={web_miss})", flush=True)
                await asyncio.sleep(0.6)

        await asyncio.gather(*[_worker(p) for p in target_b])
        print(f"   Pass B complete: verified={web_ok}, missing/rejected={web_miss}", flush=True)

        # 6. Export verified seed manifest for Railway instant hydration!
        seed: Dict[str, Dict[str, Any]] = {}
        for row in cards_db.list_all_for_search():
            if row.get("is_ready_verified"):
                seed[row["canonical_key"]] = {
                    "product_id": row["product_id"],
                    "display_name": row["display_name"],
                    "image_url": row["original_image_url"],
                    "image_source": row["image_source"],
                    "tg_channel": row.get("tg_source_channel") or "",
                    "tg_msg_id": row.get("tg_source_msg_id"),
                    "score": row["verification_score"],
                    "notes": row["verification_notes"],
                }

        with open(SEED_OUT_PATH, "w", encoding="utf-8") as f:
            json.dump(seed, f, ensure_ascii=False, indent=2)

        stats = cards_db.get_stats()
        elapsed = round(time.time() - t0, 1)
        print(f"6) Saved {len(seed)} verified seed records to {SEED_OUT_PATH} in {elapsed}s")
        print("   FINAL PREBUILD STATS:", json.dumps({k: v for k, v in stats.items() if k != "recent_events"}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
