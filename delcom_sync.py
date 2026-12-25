#!/usr/bin/env python3
"""
Daily Incremental Delcom Telegram Channel Sync (Asia/Tashkent 19:00)
====================================================================
Checks https://t.me/s/delcomuz for ONLY new posts (post_id > last_post_id)
and edited posts (content hash changed since last sync).
Automatically:
  1. Fetches official CBU USD/UZS rate (https://cbu.uz/uz/arkhiv-kursov-valyut/json/USD/)
  2. Updates data/Delcom_Products.json (preserving Price History, avoiding duplicates)
  3. Regenerates Delcom_Price_6_Months.xlsx, Delcom_Retail.xlsx, Delcom_Wholesale.xlsx
  4. Refreshes live AIDelcom CatalogStore without disturbing Age Computers, FortPro, or R23!
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from catalog import (
    CatalogStore,
    extract_brand,
    merge_delcom_products,
    normalize_key,
    parse_delcom_products_json,
    parse_number,
    sanitize_title,
)

logger = logging.getLogger("delcom-sync")

TASHKENT_TZ = timezone(timedelta(hours=5))
CBU_USD_URL = "https://cbu.uz/uz/arkhiv-kursov-valyut/json/USD/"
TG_CHANNEL_URL = "https://t.me/s/delcomuz"

AD_SKIP_RE = re.compile(
    r"(delcom\s*sale|chegirmalar\s*kanal|@delcomuzsale|pinned\s+a\s+file|https?://(www\.)?youtube\.com)",
    re.I,
)
BG_URL_RE = re.compile(r"url\(['\"]?(https?://[^'\")]+)['\"]?\)")


def seconds_until_next_1900_tashkent(now: Optional[datetime] = None) -> float:
    """Return exact seconds until next 19:00:00 Asia/Tashkent (UTC+5)."""
    cur = (now or datetime.now(timezone.utc)).astimezone(TASHKENT_TZ)
    target = cur.replace(hour=19, minute=0, second=0, microsecond=0)
    if cur >= target:
        target += timedelta(days=1)
    return max(1.0, (target - cur).total_seconds())


def fetch_cbu_usd_rate(fallback_rate: float = 12064.88, fallback_date: str = "24.12.2026") -> Tuple[float, str]:
    """Fetch official USD/UZS rate from Central Bank of Uzbekistan (cbu.uz)."""
    try:
        req = urllib.request.Request(CBU_USD_URL, headers={"User-Agent": "AIDelcom-Sync/2.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, list) and data:
            rate = float(data[0].get("Rate") or fallback_rate)
            dt = str(data[0].get("Date") or fallback_date)
            if 1000 < rate < 100000:
                return rate, dt
    except Exception as exc:
        logger.warning("CBU rate fetch failed, using fallback %.2f: %s", fallback_rate, exc)
    return fallback_rate, fallback_date


def _parse_web_posts(html: str) -> Tuple[List[Dict[str, Any]], Optional[int]]:
    """Lightweight HTML parser for https://t.me/s/delcomuz (works with bs4 if installed, regex fallback)."""
    posts: List[Dict[str, Any]] = []
    prev_before: Optional[int] = None

    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "lxml" if "lxml" in str(type(html)) else "html.parser")
        for wrap in soup.select(".tgme_widget_message_wrap"):
            msg = wrap.select_one(".tgme_widget_message")
            if not msg:
                continue
            m_id = re.search(r"/(\d+)$", msg.get("data-post", ""))
            if not m_id:
                continue
            pid = int(m_id.group(1))
            t_el = msg.select_one("time[datetime]")
            dt_utc = t_el.get("datetime", "") if t_el else ""
            date_tash = ""
            if dt_utc:
                try:
                    date_tash = datetime.fromisoformat(dt_utc.replace("Z", "+00:00")).astimezone(TASHKENT_TZ).strftime("%Y-%m-%d")
                except Exception:
                    pass
            text = ""
            for tel in msg.select(".tgme_widget_message_text"):
                if tel.find_parent(class_="tgme_widget_message_reply"):
                    continue
                for br in tel.find_all("br"):
                    br.replace_with("\n")
                text = tel.get_text("").strip()
                break
            meta_el = msg.select_one(".tgme_widget_message_meta")
            edited = "edited" in (meta_el.get_text(" ", strip=True).lower() if meta_el else "")
            photos: List[str] = []
            for a in msg.select(".tgme_widget_message_photo_wrap"):
                m_bg = BG_URL_RE.search(a.get("style", ""))
                if m_bg and m_bg.group(1) not in photos:
                    photos.append(m_bg.group(1))
            posts.append(
                {
                    "post_id": pid,
                    "url": f"https://t.me/delcomuz/{pid}",
                    "date_tashkent": date_tash,
                    "edited": edited,
                    "text": text,
                    "photos": photos,
                }
            )
        prev_el = soup.select_one("a.tme_messages_more[data-before]")
        if prev_el and prev_el.get("data-before"):
            prev_before = int(prev_el["data-before"])
        return posts, prev_before
    except ImportError:
        pass

    # Pure-stdlib fallback
    for m in re.finditer(r'data-post="delcomuz/(\d+)"', html):
        pid = int(m.group(1))
        chunk = html[m.start() : m.start() + 3500]
        m_dt = re.search(r'datetime="([^"]+)"', chunk)
        date_tash = ""
        if m_dt:
            try:
                date_tash = datetime.fromisoformat(m_dt.group(1).replace("Z", "+00:00")).astimezone(TASHKENT_TZ).strftime("%Y-%m-%d")
            except Exception:
                pass
        m_txt = re.search(r'tgme_widget_message_text[^>]*>(.*?)</div>', chunk, re.S)
        txt = re.sub(r"<br\s*/?>", "\n", m_txt.group(1)) if m_txt else ""
        txt = re.sub(r"<[^>]+>", "", txt).strip()
        edited = "edited" in chunk[:1500].lower()
        photos = BG_URL_RE.findall(chunk)
        posts.append(
            {
                "post_id": pid,
                "url": f"https://t.me/delcomuz/{pid}",
                "date_tashkent": date_tash,
                "edited": edited,
                "text": txt,
                "photos": photos[:10],
            }
        )
    m_prev = re.search(r'data-before="(\d+)"', html)
    if m_prev:
        prev_before = int(m_prev.group(1))
    return posts, prev_before


def _post_hash(post: Dict[str, Any]) -> str:
    raw = f"{post.get('text', '')}|{post.get('edited', False)}|{len(post.get('photos', []))}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _classify_uz_category(text: str) -> str:
    low = text.lower()
    if re.search(r"(корпус|korpus|computer\s*case|fp\s*max.*(?:apex|diamond|wind|air\s*cube|z[69]|g5|cortex))", low):
        return "Korpuslar"
    if re.search(r"(блок\s*пит|power\s*supply|\bpsu\b|80\s*\+|fp\s*max.*(?:cf|cs|fox|fx)\d{3})", low):
        return "Quvvat bloklari"
    if re.search(r"(кулер|cooler|pccooler|rt500|dx360|dv360|cr1400|aio\s*(?:240|360))", low):
        return "Sovitkichlar"
    if re.search(r"(клавиатур|keyboard|combo|mk\d{3}|gk\d{2,3})", low):
        return "Klaviaturalar"
    if re.search(r"(мышь|мышк|mouse)", low):
        return "Sichqonchalar"
    if re.search(r"(наушник|гарнитур|headset|hedaset|headphone)", low):
        return "Quloqchinlar"
    if re.search(r"(роутер|router|modem|модем|switch|коммутатор|gpon|wifi|wi-fi|ap\d{3})", low):
        return "Tarmoq qurilmalari"
    if re.search(r"(ups|ибп|marsriva)", low):
        return "UPS"
    if re.search(r"(телефон|phone|speakerphone|fanvil|broadsis)", low):
        return "IP telefonlar"
    if re.search(r"(монитор|monitor)", low):
        return "Monitorlar"
    if re.search(r"(ноутбук|laptop|zenbook|macbook)", low):
        return "Noutbuklar"
    if re.search(r"(ssd|nvme|hdd|enclosure)", low):
        return "SSD va HDD"
    if re.search(r"(hub|adapter|cable|кабель|удлинитель|ldnio|onten|webcam|вебкамер)", low):
        return "Aksessuarlar"
    return "Boshqa mahsulotlar"


def _extract_prices_from_caption(text: str) -> Tuple[Optional[float], Optional[float], Optional[int]]:
    ret_usd: Optional[float] = None
    wh_usd: Optional[float] = None
    ret_uzs: Optional[int] = None

    m_wh = re.search(r"(?:опт|opt|каробка|20x)[^0-9]{0,8}(\d+(?:[.,]\d+)?)", text, re.I) or re.search(
        r"\(\s*(\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$)?\s*опт", text, re.I
    )
    if m_wh:
        wh_usd = parse_number(m_wh.group(1))

    m_ret = re.search(
        r"(?:цена|narx|price)[:\-\s]*(\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$|usd)?", text, re.I
    ) or re.search(r"(\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$|usd)", text, re.I)
    if m_ret:
        val = parse_number(m_ret.group(1))
        if val > 0:
            ret_usd = val

    if not ret_usd:
        m_uzs = re.search(r"(\d[\d\s.,]{4,})\s*(?:сум|so'm|so‘m|uzs)", text, re.I)
        if m_uzs:
            val_u = int(round(parse_number(m_uzs.group(1))))
            if val_u >= 10000:
                ret_uzs = val_u

    return ret_usd, wh_usd, ret_uzs


def run_incremental_delcom_sync(
    data_dir: str = "data",
    excel_out_dir: Optional[str] = None,
    store: Optional[CatalogStore] = None,
    max_pages: int = 4,
    regenerate_excels: bool = True,
) -> Dict[str, Any]:
    """
    Incrementally check @delcomuz for new and edited posts only, update Delcom_Products.json,
    regenerate Excel price lists if changes occurred, and reload CatalogStore.
    """
    os.makedirs(data_dir, exist_ok=True)
    json_path = os.path.join(data_dir, "Delcom_Products.json")
    state_path = os.path.join(data_dir, "delcom_sync_state.json")

    # Load existing catalog JSON (falling back to bundled_data on fresh volumes)
    bundled_json = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bundled_data", "Delcom_Products.json")
    if os.path.exists(json_path):
        with open(json_path, "r", encoding="utf-8") as f:
            catalog = json.load(f)
    elif os.path.exists(bundled_json):
        with open(bundled_json, "r", encoding="utf-8") as f:
            catalog = json.load(f)
    else:
        catalog = {"meta": {"exchange_rate": {"rate": 12064.88, "date": "24.12.2026"}}, "categories": [], "products": [], "price_history": []}

    # Load incremental sync state
    if os.path.exists(state_path):
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
    else:
        existing_max_id = max((int(p.get("post_id") or 0) for p in catalog.get("products", [])), default=0)
        state = {"last_post_id": existing_max_id, "post_hashes": {}, "last_run_tashkent": ""}

    # 1. Refresh official CBU USD/UZS rate
    old_rate = float(catalog.get("meta", {}).get("exchange_rate", {}).get("rate", 12064.88))
    old_rate_date = str(catalog.get("meta", {}).get("exchange_rate", {}).get("date", "24.12.2026"))
    new_rate, new_rate_date = fetch_cbu_usd_rate(old_rate, old_rate_date)
    rate_changed = abs(new_rate - old_rate) >= 0.01

    # 2. Fetch recent pages from https://t.me/s/delcomuz until reaching last_post_id
    fetched_posts: List[Dict[str, Any]] = []
    before: Optional[int] = None
    last_post_id = int(state.get("last_post_id") or 0)

    for _ in range(max_pages):
        url = TG_CHANNEL_URL if before is None else f"{TG_CHANNEL_URL}?before={before}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                html = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            logger.error("Failed fetching %s: %s", url, exc)
            break

        page_posts, prev_before = _parse_web_posts(html)
        if not page_posts:
            break
        fetched_posts.extend(page_posts)
        min_pid = min(p["post_id"] for p in page_posts)
        if last_post_id > 0 and min_pid <= last_post_id - 20:
            break
        if prev_before is None or (before is not None and prev_before >= before):
            break
        before = prev_before
        time.sleep(0.2)

    # 3. Filter to ONLY new posts (pid > last_post_id) OR edited/changed posts
    post_hashes: Dict[str, str] = state.get("post_hashes") or {}
    new_cnt = 0
    edited_cnt = 0
    products: List[Dict[str, Any]] = catalog.get("products", [])
    history: List[Dict[str, Any]] = catalog.get("price_history", [])
    by_norm_name: Dict[str, int] = {normalize_key(p.get("name", ""))[:44]: i for i, p in enumerate(products)}
    by_post_id: Dict[int, int] = {int(p.get("post_id") or 0): i for i, p in enumerate(products)}

    max_seen_id = last_post_id
    for post in sorted(fetched_posts, key=lambda x: x["post_id"]):
        pid = int(post["post_id"])
        if pid > max_seen_id:
            max_seen_id = pid
        h = _post_hash(post)
        pid_key = str(pid)

        is_new = pid > last_post_id
        is_edited = (not is_new) and (pid_key in post_hashes and post_hashes[pid_key] != h)
        post_hashes[pid_key] = h

        if not (is_new or is_edited):
            continue

        txt = (post.get("text") or "").strip()
        if not txt or AD_SKIP_RE.search(txt):
            continue

        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
        if not lines:
            continue
        title = sanitize_title(re.sub(r"(?:цена|narx|price)[:\-].*$", "", lines[0], flags=re.I).strip())
        if len(title) < 3:
            continue

        ret_usd, wh_usd, ret_uzs = _extract_prices_from_caption(txt)
        ret_uzs_calc = ret_uzs if ret_uzs else (int(round(ret_usd * new_rate / 100.0) * 100) if ret_usd else None)
        wh_uzs_calc = int(round(wh_usd * new_rate / 100.0) * 100) if wh_usd else None
        has_price = bool(ret_uzs_calc or wh_uzs_calc)
        today_str = post.get("date_tashkent") or datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")
        nk = normalize_key(title)[:44]

        existing_idx = by_post_id.get(pid) if is_edited else by_norm_name.get(nk)
        if existing_idx is not None:
            old = products[existing_idx]
            # Archive old price into Price History if price actually changed
            if has_price and (old.get("retail_usd") != ret_usd or old.get("retail_uzs") != ret_uzs_calc):
                history.append(
                    {
                        "brand": old.get("brand", ""),
                        "model": old.get("model", ""),
                        "name": old.get("name", ""),
                        "category": old.get("category", ""),
                        "date": old.get("updated_date", today_str),
                        "post_id": old.get("post_id", pid),
                        "telegram_url": old.get("telegram_url", post["url"]),
                        "retail_usd": old.get("retail_usd"),
                        "wholesale_usd": old.get("wholesale_usd"),
                        "retail_uzs": old.get("retail_uzs"),
                        "wholesale_uzs": old.get("wholesale_uzs"),
                        "note": f"Avtomatik yangilanish ({today_str})",
                    }
                )
            old["retail_usd"] = ret_usd if ret_usd is not None else old.get("retail_usd")
            old["wholesale_usd"] = wh_usd if wh_usd is not None else old.get("wholesale_usd")
            old["retail_uzs"] = ret_uzs_calc if ret_uzs_calc is not None else old.get("retail_uzs")
            old["wholesale_uzs"] = wh_uzs_calc if wh_uzs_calc is not None else old.get("wholesale_uzs")
            old["has_price"] = bool(old.get("retail_uzs") or old.get("wholesale_uzs"))
            old["updated_date"] = today_str
            old["post_id"] = pid
            old["telegram_url"] = post["url"]
            old["is_outdated"] = False
            old["status"] = "Dolzarb" if old["has_price"] else "Narx so‘raladi"
            edited_cnt += 1
        else:
            brand = extract_brand(title) or "DELCOM"
            cat = _classify_uz_category(txt)
            new_item = {
                "id": f"delcom_{pid}_{nk[:20]}",
                "category": cat,
                "brand": brand,
                "model": title[:40],
                "name": title,
                "specs": " | ".join(lines[1:4])[:220],
                "dimensions": "Tasdiqlanmagan",
                "color": "Tasdiqlanmagan",
                "retail_usd": ret_usd,
                "wholesale_usd": wh_usd,
                "retail_uzs": ret_uzs_calc,
                "wholesale_uzs": wh_uzs_calc,
                "currency_original": "UZS" if ret_uzs else ("USD" if (ret_usd or wh_usd) else "NONE"),
                "has_price": has_price,
                "is_outdated": False,
                "stock": "Tekshirish kerak",
                "post_date": today_str,
                "updated_date": today_str,
                "post_id": pid,
                "telegram_url": post["url"],
                "status": "Dolzarb" if has_price else "Narx so‘raladi",
                "image_path": "",
                "priority_brand": brand.lower() in ("fp max", "pccooler"),
                "source": "Delcom",
                "price_history": [],
            }
            products.append(new_item)
            by_norm_name[nk] = len(products) - 1
            by_post_id[pid] = len(products) - 1
            new_cnt += 1

    # Recalculate UZS for USD items if CBU exchange rate changed
    if rate_changed:
        for p in products:
            if p.get("currency_original") == "USD":
                if p.get("retail_usd"):
                    p["retail_uzs"] = int(round((float(p["retail_usd"]) * new_rate) / 100.0) * 100)
                if p.get("wholesale_usd"):
                    p["wholesale_uzs"] = int(round((float(p["wholesale_usd"]) * new_rate) / 100.0) * 100)

    catalog.setdefault("meta", {})["exchange_rate"] = {
        "currency": "USD/UZS",
        "rate": new_rate,
        "date": new_rate_date,
        "source": "O'zbekiston Respublikasi Markaziy banki (cbu.uz)",
    }
    catalog["meta"]["last_incremental_sync_tashkent"] = datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S +05:00")
    catalog["products"] = products
    catalog["price_history"] = history

    changed = (new_cnt > 0) or (edited_cnt > 0) or rate_changed
    if changed or not os.path.exists(json_path):
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(catalog, f, ensure_ascii=False, indent=2)

    state["last_post_id"] = max_seen_id
    state["post_hashes"] = post_hashes
    state["last_run_tashkent"] = datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S +05:00")
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    # 4. Reload AIDelcom CatalogStore without disturbing Age / FortPro / R23
    if store is not None:
        json_prods = parse_delcom_products_json(catalog)
        existing_delcom = store.by_source.get("delcom", [])
        merged = merge_delcom_products(existing_delcom, json_prods)
        store.set_source_products("delcom", merged, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))

    # 5. Optionally regenerate Excel workbooks if data changed and generator is available
    excels_updated = False
    if regenerate_excels and changed:
        gen_script = "/home/antigravity/delcom_catalog/generate_excels.py"
        if os.path.exists(gen_script):
            try:
                import importlib.util

                spec = importlib.util.spec_from_file_location("delcom_gen_excels", gen_script)
                if spec and spec.loader:
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    thumbs = {p["id"]: mod.make_thumbnail(p.get("image_path", ""), p["id"]) for p in products if p.get("image_path")}
                    out_root = excel_out_dir or data_dir
                    mod.build_full_6m_workbook(catalog, thumbs, os.path.join(out_root, "Delcom_Price_6_Months.xlsx"))
                    mod.build_retail_workbook(catalog, thumbs, os.path.join(out_root, "Delcom_Retail.xlsx"))
                    mod.build_wholesale_workbook(catalog, thumbs, os.path.join(out_root, "Delcom_Wholesale.xlsx"))
                    excels_updated = True
            except Exception as exc:
                logger.warning("Excel auto-regeneration skipped: %s", exc)

    summary = {
        "ok": True,
        "run_tashkent": state["last_run_tashkent"],
        "last_post_id": max_seen_id,
        "new_products": new_cnt,
        "edited_products": edited_cnt,
        "rate_changed": rate_changed,
        "usd_rate": new_rate,
        "usd_rate_date": new_rate_date,
        "total_delcom_products": len(products),
        "excels_updated": excels_updated,
    }
    logger.info("Incremental Delcom sync complete: %s", summary)
    return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    res = run_incremental_delcom_sync(
        data_dir=os.environ.get("DATA_DIR", "data"),
        excel_out_dir=os.environ.get("EXCEL_OUT_DIR", "data"),
        regenerate_excels=True,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
