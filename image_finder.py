"""
AIDelcom V5 — Real Product Image Discovery & Strict 5-Layer Model Verification.

Priority Sources:
  1. Delcom Telegram channel (https://t.me/s/delcomuz + Telethon @delcomuz)
     & supplier Telegram channels (@agecomputer).
  2. Official manufacturer domains (tp-link.com, asus.com, msi.com, gigabyte.com,
     deepcool.com, a4tech.com, defender-global.com, logitech.com, etc.).
  3. Clean white-background supplier / hardware studio catalogs.
  4. Trusted product pages.

Strict Safety Invariants:
  - ZERO generative AI images.
  - Exact model code & modification match required (never send AX55 for AX73 or 5060 Ti for 5060).
  - Color compatibility enforced (never send White photo for Black product or vice versa).
  - Promotional store banners / watermarks rejected.
  - If no candidate passes strict verification -> mark 'missing' (bot sends text-only!).
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import os
import re
import urllib.parse
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from card_renderer import analyze_image_cleanliness, analyze_monitor_front_view, render_product_card
from product_cards_db import ProductCardsDB
from specs_extractor import (
    EXTENDED_BRANDS,
    detect_brand,
    extract_color,
    extract_model_tokens,
    extract_modifiers,
)

logger = logging.getLogger("delcom-image-finder")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

# Official manufacturer domains (highest web trust)
MANUFACTURER_DOMAINS = {
    "tp-link.com", "static.tp-link.com", "asus.com", "dlcdnwebimgs.asus.com", "rog.asus.com",
    "msi.com", "asset.msi.com", "gigabyte.com", "static.gigabyte.com", "aorus.com",
    "deepcool.com", "cdn.deepcool.com", "a4tech.com", "bloody.com", "defender-global.com",
    "logitech.com", "logitechg.com", "resource.logitech.com", "hyperx.com", "hp.com",
    "lenovo.com", "p1-ofp.static.pub", "p2-ofp.static.pub", "p3-ofp.static.pub",
    "acer.com", "dell.com", "i.dell.com", "samsung.com", "images.samsung.com",
    "lg.com", "benq.com", "kingston.com", "media.kingston.com", "lexar.com",
    "crucial.com", "westerndigital.com", "seagate.com", "toshiba.com", "intel.com",
    "amd.com", "nvidia.com", "palit.com", "zotac.com", "inno3d.com", "pny.com",
    "lian-li.com", "redragonzone.com", "redragonshop.com", "idcooling.com", "jonsbo.com",
    "edifier.com", "mikrotik.com", "epson.com", "canon.com", "hikvision.com", "hiksemi.com",
    "montechpc.com", "thermaltake.com", "coolermaster.com", "fsp-group.com", "audio-technica.com",
    "koss.com", "dxracer.com", "cougargaming.com", "aula.com", "aulagear.com", "asrock.com",
    "corsair.com", "razer.com", "steelseries.com", "aoc.com", "viewsonic.com", "philips.com",
    "mercusys.com", "tendacn.com", "keenetic.com", "ui.com", "apple.com", "huawei.com",
}

# Clean studio product catalog domains (white background, no heavy store ad text)
TRUSTED_STUDIO_DOMAINS = {
    "avatars.mds.yandex.net",  # Yandex Market MPIC clean studio product images
    "static.onlinetrade.ru",
    "onlinetrade.ru",
    "nix.ru",
    "www.nix.ru",
    "citilink.ru",
    "cdn.citilink.ru",
    "c.dns-shop.ru",
    "dns-shop.ru",
    "regard.ru",
    "www.regard.ru",
    "tp-russia.ru",
    "elmir.ua",
    "m.media-amazon.com",
    "images-na.ssl-images-amazon.com",
    "c1.neweggimages.com",
    "img.mvideo.ru",
    "ir.ozone.ru",
    "items.s1.citilink.ru",
    "cdn1.ozone.ru",
    "object.pscloud.io",
    "static.eldorado.ru",
    "cdn.comfy.ua",
    "content.rozetka.com.ua",
    "content1.rozetka.com.ua",
    "content2.rozetka.com.ua",
    "i-teh.com",
    "texnostar.uz",
    "neocomputer.md",
}

# Domains to strictly reject (stock watermarks, social/memes, heavy store ad overlays)
BLOCKED_DOMAINS = {
    "shutterstock.com", "istockphoto.com", "alamy.com", "123rf.com", "depositphotos.com",
    "dreamstime.com", "gettyimages.com", "pinterest.com", "pinimg.com", "youtube.com",
    "ytimg.com", "tiktok.com", "instagram.com", "facebook.com", "fbcdn.net", "twitter.com",
    "twimg.com", "reddit.com", "redd.it", "avito.ru", "olx.uz", "olx.kz", "olx.ua",
    "aliexpress.com", "alicdn.com", "ae01.alicdn.com", "wildberries.ru", "wbstatic.net",
    "basket-01.wbbasket.ru", "wbbasket.ru", "susercontent.com", "shopee.com", "ebayimg.com",
}

# Critical variant modifiers that MUST NOT mismatch between product and candidate
CRITICAL_MODIFIERS = {"ti", "super", "pro", "plus", "max", "ultra", "mini", "lite", "se", "v2", "v3", "g2", "g3", "air"}

# Text patterns inside candidate title/URL indicating a store banner / promotional graphic
PROMO_TITLE_RE = re.compile(
    r"(скидк|акци[яи]|распродаж|бесплатн\w*\s+доставк|рассрочк|кэшбэк|cashback|banner|promo|wallpaper|review\s+thumbnail|unboxing)",
    re.I,
)

# URL/filename cues for monitor non-front views (side profile, rear ports, tilted/pivot)
_MONITOR_BAD_ANGLE_URL_RE = re.compile(
    r"(?:^|[\W_])(side|sideview|profile|back|backview|rear|rearview|ports?|pivot|vertical|left[-_]?view|right[-_]?view)(?:$|[\W_])",
    re.I,
)
_MONITOR_FRONT_URL_RE = re.compile(
    r"(?:^|[\W_])(front|frontview|center|straight|_1\.(?:jpg|jpeg|png|webp)|-1\.(?:jpg|jpeg|png|webp))(?:$|[\W_])",
    re.I,
)


@dataclass
class ImageCandidate:
    url: str
    title: str
    domain: str
    source_type: str  # delcom_tg | age_tg | manufacturer | supplier_catalog | trusted_page
    width: int = 0
    height: int = 0
    tg_channel: str = ""
    tg_msg_id: Optional[int] = None
    match_score: float = 0.0
    notes: str = ""


def _extract_domain(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _domain_matches(domain: str, domain_set: set) -> bool:
    if not domain:
        return False
    if domain in domain_set:
        return True
    for d in domain_set:
        if domain.endswith("." + d):
            return True
    return False


def _token_in_text(token: str, text_low: str, compact_text: str) -> bool:
    """Whole-token check so AX73 does NOT match AX730 or AX732."""
    t_low = token.lower().strip()
    if not t_low:
        return False
    esc = re.escape(t_low)
    pre = r"(?:^|[^a-z0-9])"
    suf = r"(?:$|[^a-z0-9])"
    if re.search(pre + esc + suf, text_low):
        return True
    # Also check dash-removed variant like OP-330 -> op330 with strict digit boundaries
    comp = re.sub(r"[^a-z0-9]", "", t_low)
    if len(comp) >= 3:
        esc_c = re.escape(comp)
        pre_c = r"(?:^|[^0-9])" if comp[0].isdigit() else r"(?:^|[^a-z0-9])"
        suf_c = r"(?:$|[^0-9])" if comp[-1].isdigit() else r"(?:$|[^a-z0-9])"
        if re.search(pre_c + esc_c + suf_c, text_low):
            return True
        if len(comp) >= 4 and re.search(r"(?:^|[^0-9])" + esc_c + r"(?:$|[^0-9])", compact_text):
            return True
    return False


def verify_candidate_matches_product(
    product: Dict[str, Any],
    cand: ImageCandidate,
) -> Tuple[bool, float, str]:
    """
    Strict Layer-2 Model, Brand, Color, and Modification Verification.
    Returns (is_valid, score, explanation).
    If anything conflicts or model code is missing -> returns (False, 0.0, reason).
    """
    dom = cand.domain.lower()
    if _domain_matches(dom, BLOCKED_DOMAINS):
        return False, 0.0, f"blocked_domain:{dom}"

    # Check Yandex Market MPIC vs generic web
    if "avatars.mds.yandex.net" in dom and "/get-mpic/" not in cand.url:
        return False, 0.0, "non_mpic_yandex"

    cand_text = f"{cand.title} {urllib.parse.unquote(cand.url)}".lower()
    cand_compact = re.sub(r"[^a-z0-9]", "", cand_text)

    if PROMO_TITLE_RE.search(cand.title or ""):
        return False, 0.0, "promo_title_rejected"

    # Reject multi-product Telegram list posts (a single photo cannot represent 5 different products!)
    if cand.source_type in ("delcom_tg", "age_tg") and len(cand.title or "") > 340:
        return False, 0.0, "multi_product_tg_post"

    brand = (product.get("brand") or "").strip()
    display_name = (product.get("display_name") or "").strip()
    model_tokens: List[str] = list(product.get("model_tokens") or [])
    if not model_tokens:
        model_tokens = extract_model_tokens(display_name, brand=brand)

    # Without any model code token, only trust direct @delcomuz exact match
    if not model_tokens:
        if cand.source_type != "delcom_tg":
            return False, 0.0, "no_distinctive_model_token"

    # 1. Brand check
    brand_low = brand.lower()
    if brand_low:
        b_comp = re.sub(r"[^a-z0-9]", "", brand_low)
        brand_hit = (brand_low in cand_text) or (len(b_comp) >= 3 and b_comp in cand_compact)
        cand_brand = detect_brand(cand.title or "")
        if cand_brand and cand_brand.lower() != brand_low:
            chip_makers = {"nvidia", "intel", "amd", "geforce", "radeon"}
            if cand_brand.lower() not in chip_makers and brand_low not in chip_makers:
                return False, 0.0, f"conflicting_brand:{cand_brand}!={brand}"
        if not brand_hit and cand.source_type != "delcom_tg":
            return False, 0.0, f"brand_missing:{brand}"

    # 2. Exact Model Token Verification (core model codes must match!)
    # Pick the strongest 1-3 model tokens (alphanumeric codes containing digits)
    strong_tokens = [t for t in model_tokens if re.search(r"\d", t)]
    if not strong_tokens:
        strong_tokens = model_tokens[:2]

    matched_tokens = 0
    for tok in strong_tokens[:3]:
        if _token_in_text(tok, cand_text, cand_compact):
            matched_tokens += 1

    if strong_tokens:
        primary_hit = _token_in_text(strong_tokens[0], cand_text, cand_compact)
        # Check if secondary token is a parenthetical regional SKU like (AW3V0AA) or (68EFGAC6EU)
        paren_skus = {
            re.sub(r"[^a-z0-9]", "", m.lower())
            for m in re.findall(r"\(([A-Za-z0-9\-/]{5,20})\)", display_name)
        }
        sec_is_paren_sku = (
            len(strong_tokens) >= 2
            and re.sub(r"[^a-z0-9]", "", strong_tokens[1].lower()) in paren_skus
        )
        sku_hit = any(
            len(s) >= 6 and _token_in_text(s, cand_text, cand_compact)
            for s in paren_skus
        )
        required = 1 if (len(strong_tokens) == 1 or sec_is_paren_sku) else min(2, len(strong_tokens))
        if not primary_hit and not sku_hit:
            return False, 0.0, f"primary_model_missing:{strong_tokens[0]}"
        if matched_tokens < required and not sku_hit:
            return False, 0.0, f"model_tokens_matched_{matched_tokens}_of_{required}"

    # 3. Conflicting model suffix/series check (e.g., requesting RTX 5060 vs RTX 5060 Ti, or OMEN 27qs G2 vs G1)
    prod_mods = set(extract_modifiers(display_name))
    cand_mods = set(extract_modifiers(cand.title or "")) | set(extract_modifiers(urllib.parse.unquote(cand.url)))
    for cmod in CRITICAL_MODIFIERS:
        in_prod = cmod in prod_mods
        in_cand = cmod in cand_mods
        if in_prod != in_cand:
            # Allow missing 'pro'/'plus' only if it's part of a brand name (e.g. FortPro)
            if cmod in ("ti", "super", "mini", "lite", "max", "ultra", "v2", "v3", "g2", "g3", "air"):
                return False, 0.0, f"modifier_mismatch:{cmod}"
            if in_prod and not in_cand and cmod in ("pro", "plus", "se"):
                return False, 0.0, f"missing_required_modifier:{cmod}"
            if in_cand and not in_prod and cmod in ("pro", "plus"):
                return False, 0.0, f"extra_conflicting_modifier:{cmod}"

    # 4. Color verification (never show Black photo for White product or vice versa!)
    prod_color = (product.get("color") or extract_color(display_name) or "").lower()
    cand_color = extract_color(cand.title or "")
    if prod_color and cand_color and prod_color != cand_color:
        return False, 0.0, f"color_mismatch:{prod_color}!={cand_color}"

    # 4b. Monitor front-view preference (reject explicit side/rear/ports URLs for monitors)
    prod_cat = (product.get("category") or "").lower()
    if prod_cat == "monitor" and _MONITOR_BAD_ANGLE_URL_RE.search(urllib.parse.unquote(cand.url)):
        return False, 0.0, "monitor_non_front_url"

    # 5. Score candidate by source priority & studio quality
    score = 0.72
    if cand.source_type == "delcom_tg":
        score += 0.25
    elif cand.source_type == "manufacturer" or _domain_matches(dom, MANUFACTURER_DOMAINS):
        score += 0.22
    elif cand.source_type == "age_tg":
        score += 0.18
    elif _domain_matches(dom, TRUSTED_STUDIO_DOMAINS):
        score += 0.14
    else:
        # Unknown generic domain requires brand + primary token (or exact SKU)
        if not brand_low or matched_tokens < 1:
            return False, 0.0, f"untrusted_domain_low_confidence:{dom}"
        score += 0.06

    if prod_cat == "monitor":
        if _MONITOR_FRONT_URL_RE.search(urllib.parse.unquote(cand.url)):
            score += 0.05
        if cand.width > 0 and cand.height > 0 and cand.width >= cand.height:
            score += 0.03
    if prod_color and cand_color == prod_color:
        score += 0.04
    if cand.width >= 800 and cand.height >= 800:
        score += 0.04
    if cand.url.lower().endswith(".png"):
        score += 0.03

    return True, min(1.0, round(score, 3)), f"verified:{cand.source_type}:{dom}"


# ---------------------------------------------------------------------------
# Source 1: Telegram Channel Web & Telethon Photo Indexers (@delcomuz, @agecomputer)
# ---------------------------------------------------------------------------

async def scrape_telegram_web_photos(
    session: aiohttp.ClientSession,
    channel: str,
    max_pages: int = 8,
) -> List[Dict[str, Any]]:
    """Scrape public https://t.me/s/<channel> posts with photos (no auth needed)."""
    ch = channel.lstrip("@").lower()
    results: List[Dict[str, Any]] = []
    seen_ids = set()
    before_id: Optional[int] = None

    for _ in range(max_pages):
        url = f"https://t.me/s/{ch}" + (f"?before={before_id}" if before_id else "")
        try:
            async with session.get(
                url,
                headers={"User-Agent": USER_AGENT},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    break
                body = await resp.text(errors="ignore")
        except Exception as exc:
            logger.debug("Telegram web scrape error @%s: %s", ch, exc)
            break

        blocks = re.split(r'<div class="tgme_widget_message_wrap', body)[1:]
        if not blocks:
            break
        page_ids: List[int] = []
        for b in blocks:
            m_id = re.search(rf'data-post="{re.escape(ch)}/(\d+)"', b, re.I)
            if not m_id:
                continue
            mid = int(m_id.group(1))
            page_ids.append(mid)
            if mid in seen_ids:
                continue
            seen_ids.add(mid)
            imgs = re.findall(r"background-image:url\('(https://cdn[^']+)'\)", b)
            if not imgs:
                continue
            m_txt = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', b, re.S)
            caption = html.unescape(re.sub(r"<[^>]+>", " ", m_txt.group(1))).strip() if m_txt else ""
            caption = re.sub(r"\s+", " ", caption).strip()
            if not caption:
                continue
            m_dt = re.search(r'datetime="(\d{4}-\d{2}-\d{2})', b)
            post_date = m_dt.group(1) if m_dt else ""
            brand = detect_brand(caption)
            tokens = extract_model_tokens(caption, brand=brand)
            color = extract_color(caption)
            results.append(
                {
                    "channel": ch,
                    "msg_id": mid,
                    "caption": caption[:400],
                    "image_url": imgs[0],
                    "brand": brand,
                    "model_tokens": tokens,
                    "color": color,
                    "post_date": post_date,
                }
            )

        if not page_ids:
            break
        new_before = min(page_ids)
        if before_id is not None and new_before >= before_id:
            break
        before_id = new_before
        await asyncio.sleep(0.25)

    return results


async def index_telegram_photos_via_telethon(
    tg_client: Any,
    cards_db: ProductCardsDB,
    channel: str,
    limit: int = 300,
) -> int:
    """Index photo posts from @delcomuz / @agecomputer using active Telethon session."""
    ch = channel.lstrip("@").lower()
    count = 0
    try:
        async for msg in tg_client.iter_messages(ch, limit=limit):
            if not getattr(msg, "photo", None):
                continue
            caption = (getattr(msg, "message", "") or "").strip()
            if not caption:
                continue
            post_date = msg.date.strftime("%Y-%m-%d") if getattr(msg, "date", None) else ""
            brand = detect_brand(caption)
            tokens = extract_model_tokens(caption, brand=brand)
            color = extract_color(caption)
            cards_db.upsert_channel_photo(
                channel=ch,
                msg_id=int(msg.id),
                caption=caption[:400],
                image_url="",
                brand=brand,
                model_tokens=tokens,
                color=color,
                post_date=post_date,
            )
            count += 1
    except Exception as exc:
        logger.warning("Telethon photo index failed for @%s: %s", ch, exc)
    return count


# ---------------------------------------------------------------------------
# Source 2, 3, 4: Structured Web Search (Manufacturer -> Clean Studio Catalog -> Trusted Page)
# ---------------------------------------------------------------------------

async def search_web_image_candidates(
    session: aiohttp.ClientSession,
    query: str,
    max_candidates: int = 16,
) -> List[ImageCandidate]:
    """
    Search Yandex Images structured JSON entities for real product photos.
    Prioritizes official manufacturer domains & clean white-bg studio catalogs
    (e.g. Yandex Market MPIC, Nix, Onlinetrade) and filters blocked/watermark domains.
    """
    url = f"https://yandex.com/images/search?text={urllib.parse.quote(query)}"
    try:
        async with session.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9,ru;q=0.8"},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                return []
            body = await resp.text(errors="ignore")
    except Exception as exc:
        logger.debug("Web image search failed for '%s': %s", query, exc)
        return []

    out: List[ImageCandidate] = []
    seen_urls = set()
    for raw_state in re.findall(r'data-state="([^"]+)"', body):
        if "serpList" not in raw_state:
            continue
        try:
            obj = json.loads(html.unescape(raw_state))
        except Exception:
            continue
        entities = (
            obj.get("initialState", {})
            .get("serpList", {})
            .get("items", {})
            .get("entities", {})
        )
        if not isinstance(entities, dict):
            continue
        for item in entities.values():
            if not isinstance(item, dict):
                continue
            orig_url = str(item.get("origUrl") or "").strip()
            if not orig_url.startswith("http") or orig_url in seen_urls:
                continue
            seen_urls.add(orig_url)
            snippet = item.get("snippet") or {}
            title = str(snippet.get("title") or "").strip()
            dom = _extract_domain(orig_url) or str(snippet.get("domain") or "").lower()
            w = int(item.get("origWidth") or 0)
            h = int(item.get("origHeight") or 0)

            if _domain_matches(dom, BLOCKED_DOMAINS):
                continue
            if _domain_matches(dom, MANUFACTURER_DOMAINS):
                stype = "manufacturer"
            elif _domain_matches(dom, TRUSTED_STUDIO_DOMAINS):
                stype = "supplier_catalog"
            else:
                stype = "trusted_page"

            out.append(
                ImageCandidate(
                    url=orig_url,
                    title=title,
                    domain=dom,
                    source_type=stype,
                    width=w,
                    height=h,
                )
            )
            if len(out) >= max_candidates:
                break
        if out:
            break

    # Sort: manufacturer first -> clean studio catalogs -> larger resolution
    prio_map = {"manufacturer": 0, "supplier_catalog": 1, "trusted_page": 2}
    out.sort(key=lambda c: (prio_map.get(c.source_type, 9), -(c.width * c.height)))
    return out


async def download_image_bytes(
    session: aiohttp.ClientSession,
    url: str,
    max_bytes: int = 8 * 1024 * 1024,
) -> Optional[bytes]:
    try:
        async with session.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "image/png,image/jpeg,image/webp,*/*"},
            timeout=aiohttp.ClientTimeout(total=10),
            allow_redirects=True,
        ) as resp:
            if resp.status != 200:
                return None
            ctype = (resp.headers.get("Content-Type") or "").lower()
            if ctype and not any(t in ctype for t in ("image/", "octet-stream")):
                return None
            chunks: List[bytes] = []
            total = 0
            async for chunk in resp.content.iter_chunked(65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    return None
                chunks.append(chunk)
            data = b"".join(chunks)
            if len(data) < 2500:
                return None
            return data
    except Exception:
        return None


def _build_search_query(product: Dict[str, Any]) -> str:
    brand = (product.get("brand") or "").strip()
    display = (product.get("display_name") or "").strip()
    category = (product.get("category") or "").strip().lower()
    # Clean Russian prefixes so international manufacturer/studio search finds exact model
    q = re.sub(
        r"\b(проводная|беспроводная|безпровадная|оптическая|игровая|офисная|мышь|мышка|"
        r"клавиатура|наушники|гарнитура|монитор|корпус|кулер|видеокарта|материнская|плата|"
        r"процессор|роутер|маршрутизатор|ноутбук|принтер|блок|питания|ибп|свитч|коммутатор)\b",
        " ",
        display,
        flags=re.I,
    )
    if category == "monitor":
        # Strip verbose port/spec clutter after comma so search targets the exact monitor model + front view
        q = re.sub(r"\[[^\]]+\]", " ", q)
        q = re.sub(r",.*?(?=\([A-Za-z0-9\-/]{5,20}\)|$)", " ", q)
        q = re.sub(r"\([^)]{14,}\)", " ", q)
        q = re.sub(r"[\"'”]+", " ", q)
        q = re.sub(r"\s+", " ", q).strip(" -,")
        if brand and brand.lower() not in q.lower():
            q = f"{brand} {q}"
        if "monitor" not in q.lower():
            q = f"{q} monitor"
        return f"{q} front"[:90]

    q = re.sub(r"\([^)]{12,}\)", " ", q)  # drop very long parenthetical specs
    q = re.sub(r"\s+", " ", q).strip()
    if brand and brand.lower() not in q.lower():
        q = f"{brand} {q}"
    return q[:90]


def build_channel_photo_index(channel_photos: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    """O(1) inverted index mapping normalized model tokens -> Telegram channel photo posts."""
    idx: Dict[str, List[Dict[str, Any]]] = {}
    for post in channel_photos:
        toks = post.get("model_tokens") or []
        for t in toks:
            key = re.sub(r"[^a-z0-9]", "", str(t).lower())
            if len(key) >= 3:
                idx.setdefault(key, []).append(post)
    return idx


async def find_and_build_card_for_product(
    product: Dict[str, Any],
    cards_db: ProductCardsDB,
    session: aiohttp.ClientSession,
    channel_photos: Optional[List[Dict[str, Any]]] = None,
    channel_photo_index: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    tg_client: Any = None,
    allow_web_search: bool = True,
) -> Dict[str, Any]:
    """
    Execute the 5-layer verified real-image discovery & 1080x1080 card build for ONE product.
    Returns status dict: {ok, status, product_id, source, score, reason}.
    """
    pid = product["product_id"]
    if product.get("mismatch_warning") or product.get("image_verified") == "flagged_mismatch":
        return {"ok": False, "status": "flagged", "product_id": pid}
    is_monitor = (product.get("category") or "").lower() == "monitor"
    candidates: List[ImageCandidate] = []

    # 0. Fast re-render path: if an existing card had its specs/category label updated and already has a
    #    known source image, verify it (including strict front-view check for monitors) before doing web search.
    prev_url = str(product.get("original_image_url") or "").strip()
    prev_src = str(product.get("image_source") or "verified_cache").strip() or "verified_cache"
    prev_tg_ch = str(product.get("tg_source_channel") or "").strip()
    prev_tg_mid = product.get("tg_source_msg_id")
    if product.get("image_verified") != "missing" and (prev_url or (prev_tg_ch and prev_tg_mid)):
        raw_prev: Optional[bytes] = None
        if prev_tg_ch and prev_tg_mid and tg_client is not None:
            try:
                msg = await tg_client.get_messages(prev_tg_ch, ids=int(prev_tg_mid))
                if msg and getattr(msg, "photo", None):
                    raw_prev = await msg.download_media(bytes)
            except Exception:
                raw_prev = None
        if raw_prev is None and prev_url.startswith("http"):
            if not (is_monitor and _MONITOR_BAD_ANGLE_URL_RE.search(urllib.parse.unquote(prev_url))):
                raw_prev = await download_image_bytes(session, prev_url)
        if raw_prev:
            an_prev = await asyncio.to_thread(analyze_image_cleanliness, raw_prev)
            prev_ok = bool(an_prev.get("ok"))
            if prev_ok and is_monitor:
                fv_prev = await asyncio.to_thread(analyze_monitor_front_view, raw_prev)
                prev_ok = bool(fv_prev.get("ok") and fv_prev.get("is_front_likely"))
            if prev_ok:
                card_path = os.path.join(cards_db.cards_dir, f"{pid}.jpg")
                raw_sha = hashlib.sha256(raw_prev).hexdigest()
                card_bytes, card_sha = await asyncio.to_thread(
                    render_product_card,
                    raw_prev,
                    product.get("brand") or "",
                    product.get("display_name") or "",
                    product.get("category_label") or "",
                    product.get("specs") or [],
                    card_path,
                    None,
                )
                res = cards_db.save_verified_card(
                    product_id=pid,
                    original_image_url=prev_url,
                    image_source=prev_src,
                    image_sha256=raw_sha,
                    card_path=card_path,
                    card_sha256=card_sha,
                    card_size_bytes=len(card_bytes),
                    verification_score=float(product.get("verification_score") or 0.9),
                    verification_notes=str(product.get("verification_notes") or "rerendered_verified_source"),
                    verified_state="verified",
                    tg_source_channel=prev_tg_ch,
                    tg_source_msg_id=int(prev_tg_mid) if prev_tg_mid else None,
                )
                return {
                    "ok": True,
                    "status": "verified",
                    "product_id": pid,
                    "source": prev_src,
                    "score": float(product.get("verification_score") or 0.9),
                    "warning": res.get("warning", ""),
                    "size_bytes": len(card_bytes),
                }

    # 1. Priority #1: Match against indexed @delcomuz and @agecomputer Telegram channel photos (O(1) lookup!)
    matched_posts: List[Dict[str, Any]] = []
    if channel_photo_index is not None:
        seen_post_ids = set()
        for t in (product.get("model_tokens") or [])[:4]:
            key = re.sub(r"[^a-z0-9]", "", str(t).lower())
            for post in channel_photo_index.get(key, ()):
                pk = (post["channel"], post["msg_id"])
                if pk not in seen_post_ids:
                    seen_post_ids.add(pk)
                    matched_posts.append(post)
    elif channel_photos:
        matched_posts = channel_photos

    for ch_post in matched_posts:
        stype = "delcom_tg" if ch_post["channel"] == "delcomuz" else "age_tg"
        cand = ImageCandidate(
            url=ch_post.get("image_url") or f"tg://{ch_post['channel']}/{ch_post['msg_id']}",
            title=ch_post.get("caption") or "",
            domain="t.me",
            source_type=stype,
            tg_channel=ch_post["channel"],
            tg_msg_id=int(ch_post["msg_id"]),
        )
        ok, sc, note = verify_candidate_matches_product(product, cand)
        if ok and sc >= 0.80:
            cand.match_score = sc
            cand.notes = note
            candidates.append(cand)

    # 2. Priorities #2, #3, #4: Manufacturer official sites -> Studio catalogs -> Trusted pages
    if not candidates and allow_web_search:
        query = _build_search_query(product)
        if len(query) >= 4:
            web_cands = await search_web_image_candidates(session, query, max_candidates=16)
            for cand in web_cands:
                ok, sc, note = verify_candidate_matches_product(product, cand)
                if ok and sc >= 0.78:
                    cand.match_score = sc
                    cand.notes = note
                    candidates.append(cand)

    if not candidates:
        if allow_web_search:
            cards_db.mark_missing_image(pid, "no_strict_model_match")
        return {"ok": False, "status": "missing", "product_id": pid, "reason": "no_strict_model_match"}

    # Sort best verified candidates first
    candidates.sort(key=lambda c: c.match_score, reverse=True)

    best_raw: Optional[bytes] = None
    best_cand: Optional[ImageCandidate] = None
    best_rank: Tuple[int, float, int] = (-1, -1.0, -1)

    # Evaluate up to top 8 verified candidates (for monitors, strictly prefer front-facing clean white-bg studio shots!)
    for cand in candidates[: (8 if is_monitor else 5)]:
        raw: Optional[bytes] = None
        if cand.tg_channel and cand.tg_msg_id and tg_client is not None:
            try:
                msg = await tg_client.get_messages(cand.tg_channel, ids=cand.tg_msg_id)
                if msg and getattr(msg, "photo", None):
                    raw = await msg.download_media(bytes)
            except Exception:
                raw = None
        if raw is None and cand.url.startswith("http"):
            raw = await download_image_bytes(session, cand.url)
        if not raw:
            continue

        analysis = await asyncio.to_thread(analyze_image_cleanliness, raw)
        if not analysis.get("ok"):
            continue

        clean_rank = 2 if analysis.get("white_bg") else (1 if analysis.get("light_uniform_bg") else 0)
        if is_monitor:
            fv = await asyncio.to_thread(analyze_monitor_front_view, raw)
            if not fv.get("ok"):
                # Reject side-profile monitor shots completely!
                continue
            front_flag = 1 if fv.get("is_front_likely") else 0
            rank_tuple = (front_flag, float(fv.get("front_score") or 0.0), clean_rank)
            if rank_tuple > best_rank:
                best_rank = rank_tuple
                best_raw = raw
                best_cand = cand
                if front_flag == 1 and clean_rank == 2 and float(fv.get("front_score") or 0.0) >= 0.90:
                    break
        else:
            rank_tuple = (clean_rank, cand.match_score, 0)
            if rank_tuple > best_rank:
                best_rank = rank_tuple
                best_raw = raw
                best_cand = cand
                if clean_rank == 2:
                    break  # Found verified exact model + clean white background!

    if best_raw is None or best_cand is None:
        cards_db.mark_missing_image(pid, "candidates_failed_quality_or_promo_check")
        return {"ok": False, "status": "missing", "product_id": pid, "reason": "quality_or_promo_rejected"}

    # Render unified 1080x1080 DELCOM card (pure Pillow, NO price on base card)
    card_path = os.path.join(cards_db.cards_dir, f"{pid}.jpg")
    raw_sha = hashlib.sha256(best_raw).hexdigest()
    card_bytes, card_sha = await asyncio.to_thread(
        render_product_card,
        best_raw,
        product.get("brand") or "",
        product.get("display_name") or "",
        product.get("category_label") or "",
        product.get("specs") or [],
        card_path,
        None,  # NO baked price!
    )

    res = cards_db.save_verified_card(
        product_id=pid,
        original_image_url=best_cand.url,
        image_source=best_cand.source_type,
        image_sha256=raw_sha,
        card_path=card_path,
        card_sha256=card_sha,
        card_size_bytes=len(card_bytes),
        verification_score=best_cand.match_score,
        verification_notes=best_cand.notes,
        verified_state="verified",
        tg_source_channel=best_cand.tg_channel,
        tg_source_msg_id=best_cand.tg_msg_id,
    )
    return {
        "ok": True,
        "status": "verified",
        "product_id": pid,
        "source": best_cand.source_type,
        "score": best_cand.match_score,
        "warning": res.get("warning", ""),
        "size_bytes": len(card_bytes),
    }


# ---------------------------------------------------------------------------
# Non-Blocking Background Card Queue Worker (Railway-safe)
# ---------------------------------------------------------------------------

class CardQueueWorker:
    """
    Processes pending products gently in the background without ever blocking
    live Telegram customer auto-replies or Mini App HTTP traffic.
    """

    def __init__(
        self,
        cards_db: ProductCardsDB,
        tg_client: Any = None,
        seed_manifest_path: Optional[str] = None,
        batch_size: int = 20,
        per_item_delay: float = 0.6,
    ) -> None:
        self.cards_db = cards_db
        self.tg_client = tg_client
        self.seed_manifest_path = seed_manifest_path
        self.batch_size = batch_size
        self.per_item_delay = per_item_delay
        self._task: Optional[asyncio.Task] = None
        self._wakeup = asyncio.Event()
        self.running = False
        self.processed_session = 0
        self.verified_session = 0
        self.missing_session = 0
        self.last_error = ""

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop())

    def trigger_now(self) -> None:
        self._wakeup.set()

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()

    def status_dict(self) -> Dict[str, Any]:
        return {
            "running": self.running,
            "processed_session": self.processed_session,
            "verified_session": self.verified_session,
            "missing_session": self.missing_session,
            "last_error": self.last_error,
        }

    async def hydrate_from_seed_manifest(
        self, session: aiohttp.ClientSession, *, manufacturer_only: bool = False
    ) -> int:
        """
        Hydrate pre-verified cards from bundled verified_images_seed.json
        so cards exist quickly on fresh Railway volumes without repeating web searches.
        """
        if not self.seed_manifest_path or not os.path.exists(self.seed_manifest_path):
            return 0
        try:
            with open(self.seed_manifest_path, "r", encoding="utf-8") as f:
                seed_map: Dict[str, Dict[str, Any]] = json.load(f)
        except Exception as exc:
            logger.warning("Failed reading seed manifest: %s", exc)
            return 0

        hydrated = 0
        for ckey, entry in seed_map.items():
            official = entry.get("image_source") == "manufacturer"
            if manufacturer_only and not official:
                continue
            prod = self.cards_db.get_by_canonical_key(ckey)
            if not prod or prod.get("is_ready_verified") or prod.get("mismatch_warning"):
                continue
            if prod.get("image_verified") == "flagged_mismatch":
                continue
            # Canonical keys can drop attributes such as Wi-Fi. Check the full
            # variant before attaching a manufacturer photo to a catalog row.
            if official:
                url = entry.get("image_url") or ""
                if (prod["product_id"] != entry.get("product_id")
                        or prod["display_name"].casefold() != entry["display_name"].casefold()
                        or not url.startswith("https://")
                        or not _domain_matches(_extract_domain(url), MANUFACTURER_DOMAINS)):
                    logger.warning("Manufacturer photo identity mismatch product=%s", prod["product_id"])
                    continue
            raw: Optional[bytes] = None
            tg_ch = entry.get("tg_channel") or ""
            tg_mid = entry.get("tg_msg_id")
            if tg_ch and tg_mid and self.tg_client is not None:
                try:
                    msg = await self.tg_client.get_messages(tg_ch, ids=int(tg_mid))
                    if msg and getattr(msg, "photo", None):
                        raw = await msg.download_media(bytes)
                except Exception:
                    raw = None
            img_url = entry.get("image_url") or ""
            if raw is None and img_url.startswith("http"):
                raw = await download_image_bytes(session, img_url)
            if not raw:
                if official:
                    logger.warning("Manufacturer photo download unavailable product=%s", prod["product_id"])
                continue
            analysis = await asyncio.to_thread(analyze_image_cleanliness, raw)
            if not analysis.get("ok"):
                if official:
                    logger.warning("Manufacturer photo rejected product=%s", prod["product_id"])
                continue
            if (prod.get("category") or "").lower() == "monitor":
                fv = await asyncio.to_thread(analyze_monitor_front_view, raw)
                if not fv.get("ok"):
                    continue
            pid = prod["product_id"]
            card_path = os.path.join(self.cards_db.cards_dir, f"{pid}.jpg")
            raw_sha = hashlib.sha256(raw).hexdigest()
            card_bytes, card_sha = await asyncio.to_thread(
                render_product_card,
                raw,
                prod.get("brand") or "",
                prod.get("display_name") or "",
                prod.get("category_label") or "",
                prod.get("specs") or [],
                card_path,
                None,
            )
            result = self.cards_db.save_verified_card(
                product_id=pid,
                original_image_url=img_url,
                image_source=entry.get("image_source") or "verified_seed",
                image_sha256=raw_sha,
                card_path=card_path,
                card_sha256=card_sha,
                card_size_bytes=len(card_bytes),
                verification_score=float(entry.get("score") or 0.9),
                verification_notes=entry.get("notes") or "hydrated_from_verified_seed",
                verified_state="verified",
                tg_source_channel=tg_ch,
                tg_source_msg_id=int(tg_mid) if tg_mid else None,
            )
            if not result.get("ok") or result.get("warning"):
                logger.warning("Seed photo not ready product=%s", pid)
                continue
            if official:
                logger.info("Verified manufacturer card ready product=%s bytes=%d", pid, len(card_bytes))
            hydrated += 1
            self.processed_session += 1
            self.verified_session += 1
            await asyncio.sleep(0.05)  # Yield to event loop so bot replies stay <50ms
        if hydrated:
            logger.info("Hydrated %d verified DELCOM product cards from seed manifest", hydrated)
        return hydrated

    async def _run_loop(self) -> None:
        self.running = True
        try:
            async with aiohttp.ClientSession() as session:
                # Restore verified cards, including previously missing rows,
                # before waiting for the channel history scan.
                await self.hydrate_from_seed_manifest(session, manufacturer_only=True)
                await self._refresh_channel_photos(session)
                await self.hydrate_from_seed_manifest(session)

                last_refresh = time.monotonic()
                next_retry = 0.0
                while True:
                    if self._wakeup.is_set():
                        self._wakeup.clear()
                        await self.hydrate_from_seed_manifest(session)
                    pending = self.cards_db.list_pending(limit=self.batch_size, include_missing=False)
                    if time.monotonic() >= next_retry:
                        next_retry = time.monotonic() + 120
                        retry = await asyncio.to_thread(self.cards_db.retry_missing)
                        if retry:
                            logger.info("Retrying verified photo lookup for %d missing cards", len(retry))
                            pending.extend(retry)
                    if not pending:
                        try:
                            await asyncio.wait_for(self._wakeup.wait(), timeout=120)
                        except asyncio.TimeoutError:
                            if time.monotonic() - last_refresh > 3600:
                                await self.hydrate_from_seed_manifest(session, manufacturer_only=True)
                                await self._refresh_channel_photos(session)
                                last_refresh = time.monotonic()
                        continue

                    ch_photos = self.cards_db.get_channel_photos()
                    ch_index = build_channel_photo_index(ch_photos)
                    for prod in pending:
                        try:
                            res = await find_and_build_card_for_product(
                                prod,
                                self.cards_db,
                                session,
                                channel_photo_index=ch_index,
                                tg_client=self.tg_client,
                                allow_web_search=True,
                            )
                            self.processed_session += 1
                            if res.get("ok") and not res.get("warning"):
                                logger.info("Verified product image restored via %s", res.get("source"))
                            if res.get("ok"):
                                self.verified_session += 1
                            else:
                                self.missing_session += 1
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            self.last_error = str(exc)[:180]
                            logger.debug("Card queue error for %s: %s", prod.get("product_id"), exc)
                        await asyncio.sleep(self.per_item_delay)
        except asyncio.CancelledError:
            pass
        finally:
            self.running = False

    async def _refresh_channel_photos(self, session: aiohttp.ClientSession) -> None:
        if self.tg_client is not None:
            try:
                if self.tg_client.is_connected():
                    await index_telegram_photos_via_telethon(self.tg_client, self.cards_db, "delcomuz", limit=300)
                    await index_telegram_photos_via_telethon(self.tg_client, self.cards_db, "agecomputer", limit=500)
                    return
            except Exception:
                pass
        # Web fallback when Telethon is not attached
        for ch, pages in (("delcomuz", 8), ("agecomputer", 12)):
            posts = await scrape_telegram_web_photos(session, ch, max_pages=pages)
            for p in posts:
                self.cards_db.upsert_channel_photo(
                    channel=p["channel"],
                    msg_id=p["msg_id"],
                    caption=p["caption"],
                    image_url=p["image_url"],
                    brand=p["brand"],
                    model_tokens=p["model_tokens"],
                    color=p["color"],
                    post_date=p["post_date"],
                )
