"""
AIDelcom V5 — Zero Token Search Engine (RapidFuzz + Exact Model Index).

Single-product pipeline (0 AI tokens, <15ms typical latency):
  1. Normalize query text (Uzbek / Russian / English + filler removal)
  2. Identify model tokens, brand, color, modifiers, and intent
  3. Search local ProductCardsDB + CatalogStore (exact model -> token index)
  4. RapidFuzz typo correction (e.g. "Arher AX73" -> "TP-Link Archer AX73")
  5. Disambiguate when multiple similar models match (NEVER guess wrong model!)
  6. Fetch live UZS selling price & confirmed stock status (always in so'm!)
  7. Attach pre-generated verified card & cached Telegram file_id (or text-only if no verified photo)

Clean separation:
  - Single product -> Card (or text-only) + UZS caption + interactive buttons
  - Multiple products -> Price table (delegated to CatalogStore)
  - PC Kit / Budget build -> Configuration table + total (delegated to PC Builder)
  - Explicit kit album request -> Media album of verified cards for current session kit
  - Explicit priced-image request -> On-demand Pillow card with live UZS price inside image
"""

from __future__ import annotations

import os
import re
import time
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from rapidfuzz import fuzz, process as rf_process

from ai_router import FreeAIRouter
from catalog import (
    CHITCHAT_RE,
    FILLER_PHRASES,
    FILLER_WORDS,
    HARDWARE_SYNONYMS,
    CatalogStore,
    extract_quantity,
    format_int,
    is_hardware_keyword,
    is_router_product,
    normalize_hardware_query,
    normalize_key,
    parse_component_line,
    resolve_canonical_query_alias,
    split_config_lines,
)
from product_cards_db import ProductCardsDB
from specs_extractor import (
    EXTENDED_BRANDS,
    detect_brand,
    extract_color,
    extract_model_tokens,
    extract_modifiers,
)

# Explicit customer intents for V5 features
PRICED_CARD_RE = re.compile(
    r"(narx\w*\s+(?:bilan|yozilgan|ichida)\s*(?:rasm|kartochka|surat)|"
    r"(?:rasm|kartochka|surat)\w*\s+(?:ichida|ustida)\s*narx|"
    r"narxli\s*(?:rasm|kartochka|surat)|"
    r"картинк\w*\s+с\s+цен|карточк\w*\s+с\s+цен|цен\w*\s+на\s+(?:фото|картинк))",
    re.I,
)

KIT_ALBUM_RE = re.compile(
    r"(komplekt\w*\s+rasm|rasmlarini\s+(?:yubor|tashla|ko['’`]?rsat)|"
    r"barcha\s+rasm|qismlar\w*\s+rasm|albom|альбом|фото\s+комплект|фото\s+сборк|картинки\s+комплект)",
    re.I,
)

ACTION_ORDER_RE = re.compile(r"^(🛒\s*)?(buyurtma(\s+berish)?|zakaz|заказ|оформить|olaman|sotib\s+olish)$", re.I)
ACTION_SPECS_RE = re.compile(r"^(📋\s*)?(to['’`]?liq\s+parametr\w*|parametr\w*|xarakteristika|характеристик\w*|specs?)$", re.I)
ACTION_ANALOG_RE = re.compile(r"^(🔄\s*)?(analog\w*|muqobil\w*|o['’`]?xshash\w*|аналог\w*)$", re.I)
ACTION_SHARE_RE = re.compile(r"^(📤\s*)?(ulashish|ulash|поделиться|share)$", re.I)

# Inline full-specs request on a specific model (e.g. "Epson L15160 parametrlarini yubor")
INLINE_SPECS_RE = re.compile(
    r"\b(parametr\w*|xarakteristik\w*|характеристик\w*|specs?|specifications?|texnik\s+ma['’`]?lumot\w*|описани\w*)\b",
    re.I,
)
_SPECS_REQUEST_FILLER_RE = re.compile(
    r"\b(parametr\w*|xarakteristik\w*|характеристик\w*|specs?|specifications?|texnik|ma['’`]?lumot\w*|описани\w*|"
    r"yubor\w*|tashla\w*|ko['’`]?rsat\w*|korsat\w*|aytib|bering|ber|скинь\w*|отправ\w*|покаж\w*|send|show|give|tell|me)\b",
    re.I,
)

# Brand typo aliases for instant zero-token correction
BRAND_TYPO_MAP = {
    "tplink": "tp-link",
    "tp link": "tp-link",
    "тплинк": "tp-link",
    "тп линк": "tp-link",
    "дипкул": "deepcool",
    "depcool": "deepcool",
    "dipkul": "deepcool",
    "лоджитек": "logitech",
    "logitec": "logitech",
    "асус": "asus",
    "гигабайт": "gigabyte",
    "мси": "msi",
    "райзен": "ryzen",
    "rayzen": "ryzen",
    "интел": "intel",
    "дефендер": "defender",
    "а4тек": "a4tech",
    "a4tek": "a4tech",
    "хайперикс": "hyperx",
    "кингстон": "kingston",
    "самсунг": "samsung",
    "леново": "lenovo",
    "эйсер": "acer",
    "микротик": "mikrotik",
    "реддрагон": "redragon",
    "аула": "aula",
    "арчер": "archer",
    "arher": "archer",
    "arhcer": "archer",
}


@dataclass
class ZeroTokenResult:
    mode: str  # "single_card" | "disambiguate" | "priced_card" | "kit_album" | "action_reply" | "delegate_legacy" | "ignore"
    product: Optional[Dict[str, Any]] = None
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    album_products: List[Dict[str, Any]] = field(default_factory=list)
    caption: str = ""
    text_reply: str = ""
    include_price_in_image: bool = False
    has_verified_card: bool = False
    tokens_used: int = 0
    latency_ms: float = 0.0
    admin_reply: str = ""
    action_type: str = ""


def normalize_search_text(text: str) -> str:
    s = normalize_hardware_query(text)
    for phrase in FILLER_PHRASES:
        s = s.replace(phrase, " ")
    # Apply common Uzbek/Russian brand/model typo normalization
    for wrong, right in BRAND_TYPO_MAP.items():
        if wrong in s:
            s = re.sub(rf"(?:^|[^a-zа-яё0-9]){re.escape(wrong)}(?:$|[^a-zа-яё0-9])", f" {right} ", s)
    # Remove priced-card and specs-request trigger words so underlying product model remains clean
    s = PRICED_CARD_RE.sub(" ", s)
    s = _SPECS_REQUEST_FILLER_RE.sub(" ", s)
    words = [w for w in s.split() if w and w not in FILLER_WORDS]
    return re.sub(r"\s+", " ", " ".join(words)).strip()


def format_product_caption(
    product: Dict[str, Any],
    live_price_uzs: Optional[int] = None,
    qty: int = 1,
    include_full_specs: bool = False,
) -> str:
    """
    Exact customer response format:
      <Model Name>

      • Asosiy texnik parametrlar: ...
      • Narxi: ... so'm (or unit + qty total when qty > 1)
      • Mavjudligi: ...  (ONLY included when stock availability is confirmed or explicitly out of stock!)

      DELCOM
    Strictly UZS only, zero unconfirmed warranty/availability claims, zero supplier leaks!
    """
    name = product.get("display_name") or product.get("model") or "Mahsulot"
    specs = product.get("specs") or []
    specs_str = " • ".join(specs[:5]) if specs else (product.get("category_label") or "")
    price_uzs = int(live_price_uzs if live_price_uzs is not None else product.get("price_uzs") or 0)
    q = max(1, int(qty or 1))
    if price_uzs > 0:
        if q > 1:
            price_str = f"{format_int(price_uzs)} so'm ({q} dona = {format_int(price_uzs * q)} so'm)"
        else:
            price_str = f"{format_int(price_uzs)} so'm"
    else:
        price_str = "Aniqlashtiriladi"

    raw_stock = str(product.get("stock_status") or "").strip()
    in_stock_flag = bool(product.get("in_stock", True))
    if not in_stock_flag:
        stock_str = raw_stock or "Hozirda mavjud emas"
    else:
        # Only display availability when explicitly confirmed (e.g. numeric count from supplier)
        stock_str = raw_stock if raw_stock else ""

    if include_full_specs:
        full_specs = product.get("full_specs") or []
        spec_lines: List[str] = []
        if full_specs:
            for k, v in full_specs[:12]:
                spec_lines.append(f"  - {k}: {v}")
        elif specs:
            for sp in specs[:10]:
                spec_lines.append(f"  - {sp}")
        elif specs_str:
            spec_lines.append(f"  - {specs_str}")
        body = (
            f"📋 {name} — Parametrlar\n\n"
            + "\n".join(spec_lines)
            + f"\n\n• Narxi: {price_str}"
        )
        if stock_str:
            body += f"\n• Mavjudligi: {stock_str}"
        return body + "\n\nDELCOM"

    lines = [name, ""]
    if specs_str:
        lines.append(f"• Asosiy texnik parametrlar: {specs_str}")
    lines.append(f"• Narxi: {price_str}")
    if stock_str:
        lines.append(f"• Mavjudligi: {stock_str}")
    lines.append("")
    lines.append("DELCOM")
    return "\n".join(lines)


def format_full_specs_message(product: Dict[str, Any], live_price_uzs: Optional[int] = None) -> str:
    name = product.get("display_name") or "Mahsulot"
    price_uzs = int(live_price_uzs if live_price_uzs is not None else product.get("price_uzs") or 0)
    raw_stock = str(product.get("stock_status") or "").strip()
    in_stock_flag = bool(product.get("in_stock", True))
    stock_str = raw_stock if (raw_stock or in_stock_flag) else "Hozirda mavjud emas"
    lines = [f"📋 {name} — To'liq parametrlar\n"]
    full_specs = product.get("full_specs") or []
    if full_specs:
        for k, v in full_specs:
            lines.append(f"• {k}: {v}")
    else:
        for sp in product.get("specs") or []:
            lines.append(f"• {sp}")
    lines.append(f"\n💰 Amaldagi narxi: {format_int(price_uzs)} so'm")
    if stock_str:
        lines.append(f"📦 Mavjudligi: {stock_str}")
    lines.append("\nDELCOM")
    return "\n".join(lines)


def format_analogs_message(base: Dict[str, Any], analogs: List[Dict[str, Any]]) -> str:
    if not analogs:
        return f"🔄 {base.get('display_name')} uchun hozircha mos analoglar topilmadi.\n\nDELCOM"
    lines = [f"🔄 {base.get('display_name')} — O'xshash analoglar:\n"]
    for idx, a in enumerate(analogs, 1):
        lines.append(f"{idx}. {a['display_name']}")
        stk = str(a.get("stock_status") or "").strip()
        if stk:
            lines.append(f"   💰 {format_int(a['price_uzs'])} so'm  |  {stk}")
        else:
            lines.append(f"   💰 {format_int(a['price_uzs'])} so'm")
    lines.append("\nQaysi biri qiziqtirsa raqamini (1–" + str(len(analogs)) + ") yozing yoki tugmani bosing.\n\nDELCOM")
    return "\n".join(lines)


def format_share_message(product: Dict[str, Any], live_price_uzs: Optional[int] = None, public_base_url: str = "") -> str:
    caption = format_product_caption(product, live_price_uzs=live_price_uzs)
    link_line = f"\n🔗 Katalog: {public_base_url}" if public_base_url else ""
    return f"📤 Ulashish uchun tayyor ma'lumot:\n\n{caption}{link_line}"


def format_disambiguation_message(query: str, candidates: List[Dict[str, Any]]) -> str:
    lines = [f"🔍 «{query}» bo'yicha bir nechta mos model topildi. Qaysi biri kerak?\n"]
    for idx, c in enumerate(candidates, 1):
        lines.append(f"{idx}. {c['display_name']} — {format_int(c['price_uzs'])} so'm")
    lines.append("\nAniq model raqamini (1–" + str(len(candidates)) + ") yuboring — xato mahsulot yubormaslik uchun tanlovingizni kutaman.")
    return "\n".join(lines)


def format_dm_action_footer() -> str:
    return (
        "\n\n━━━━━━━━━━━━━━\n"
        "🛒 Buyurtma berish — «buyurtma» deb yozing\n"
        "📋 To'liq parametrlar — «parametr»\n"
        "🔄 Analoglari — «analog»\n"
        "📤 Ulashish — «ulashish»"
    )


class ZeroTokenSearchEngine:
    """
    Zero-AI-token search & state engine for single product cards,
    RapidFuzz typo matching, disambiguation, interactive actions,
    on-demand priced cards, and PC kit albums.
    """

    def __init__(
        self,
        store: CatalogStore,
        cards_db: ProductCardsDB,
        public_base_url: str = "",
    ) -> None:
        self.store = store
        self.cards_db = cards_db
        self.public_base_url = public_base_url.rstrip("/")
        # Per-chat lightweight state (no AI!)
        self.last_product: Dict[str, str] = {}            # session_id -> product_id
        self.pending_choices: Dict[str, List[str]] = {}   # session_id -> [product_id, ...]
        self._index_lock = threading.RLock()
        self._index_cache_ts: float = 0.0
        self._index_rows: List[Dict[str, Any]] = []
        self._search_hays: List[str] = []
        self._token_index: Dict[str, List[int]] = {}
        self._by_id: Dict[str, Dict[str, Any]] = {}
        self._router = getattr(store, "local_router", None) or FreeAIRouter()

    def invalidate_index(self) -> None:
        with self._index_lock:
            self._index_cache_ts = 0.0

    def warm_index(self):
        with self._index_lock:
            started = time.perf_counter()
            count = len(self._ensure_index())
            return count, (time.perf_counter()-started)*1000

    def _ensure_index(self) -> List[Dict[str, Any]]:
        now = time.time()
        if not self._index_rows or (now - self._index_cache_ts) > 3600.0:
            rows = self.cards_db.list_all_for_search(check_files=False)
            hays: List[str] = []
            tidx: Dict[str, List[int]] = {}
            for idx, r in enumerate(rows):
                disp = (r.get("display_name") or "").lower()
                brand = (r.get("brand") or "").lower()
                model = (r.get("model") or "").lower()
                base_hay = f"{brand} {disp} {model}".strip()
                is_rtr = (r.get("category") == "router") or is_router_product(base_hay)
                r["_is_router"] = is_rtr
                extras: List[str] = []
                if is_rtr:
                    extras.append("router роутер wifi")
                    for m_wr in re.finditer(r"\b(?:tl-?)?wr(\d{3,4})([a-z]{0,2})\b", base_hay):
                        num, suf = m_wr.group(1), m_wr.group(2)
                        extras.append(f"{num} wr{num} wr{num}{suf} tl-wr{num}{suf}")
                hay = f"{base_hay} {' '.join(extras)}".strip() if extras else base_hay
                r["_search_hay"] = hay
                r["_compact"] = re.sub(r"[^a-z0-9а-яё]", "", hay)
                toks = set(re.findall(r"[a-z0-9а-яё\-]+", hay))
                for tk in list(toks):
                    if "-" in tk:
                        for sub in tk.split("-"):
                            if len(sub) >= 2:
                                toks.add(sub)
                r["_tokens"] = toks
                r["_modifiers"] = set(extract_modifiers(disp))
                hays.append(hay)
                for tk in toks:
                    if len(tk) >= 2:
                        tidx.setdefault(tk, []).append(idx)
                for mt in r.get("model_tokens") or []:
                    ml = str(mt).lower()
                    mk = re.sub(r"[^a-z0-9]", "", ml)
                    if len(mk) >= 2:
                        tidx.setdefault(mk, []).append(idx)
                    if "-" in ml:
                        for sub in ml.split("-"):
                            sk = re.sub(r"[^a-z0-9]", "", sub)
                            if len(sk) >= 2:
                                tidx.setdefault(sk, []).append(idx)
            self._index_rows = rows
            self._search_hays = hays
            self._token_index = tidx
            self._by_id = {r["product_id"]: r for r in rows}
            self._index_cache_ts = now
        return self._index_rows

    def get_live_price_uzs(self, card_row: Dict[str, Any]) -> int:
        """Always return fresh live UZS price from DB (updated on every catalog sync)."""
        fresh = self.cards_db.get_by_id(card_row["product_id"])
        if fresh and int(fresh.get("price_uzs") or 0) > 0:
            return int(fresh["price_uzs"])
        return int(card_row.get("price_uzs") or 0)

    def _build_admin_pnl_note(self, prod: Dict[str, Any]) -> str:
        price_uzs = self.get_live_price_uzs(prod)
        verified_lbl = "✅ Tasdiqlangan rasm" if prod.get("is_ready_verified") else "📝 Rasmsiz (matnli)"
        cached_lbl = "⚡ File ID kesh" if (prod.get("telegram_file_id") or prod.get("telethon_file_id")) else "🆕 Yangi yuklash"
        return (
            f"🔐 V6 ZERO-TOKEN QIDIRUV\n"
            f"• Mahsulot: {prod['display_name']}\n"
            f"• Yetkazib beruvchi: {prod.get('supplier', '—')} ({', '.join(prod.get('suppliers') or [])})\n"
            f"• Sotuv narxi: {format_int(price_uzs)} so'm\n"
            f"• Ostatka: {prod.get('stock_qty') or prod.get('stock_status')}\n"
            f"• Kartochka: {verified_lbl} | {cached_lbl}\n"
            f"• AI token sarfi: 0"
        )

    def search_candidates(self, raw_query: str, limit: int = 6):
        with self._index_lock:
            return self._search_candidates(raw_query, limit)

    def _search_candidates(self, raw_query: str, limit: int = 6) -> List[Tuple[float, Dict[str, Any]]]:
        """
        Ultra-fast (<20ms on 4,000+ products) local deterministic + RapidFuzz search (0 AI tokens!).
        Returns list of (score_0_to_100, card_row) sorted descending (in-stock & cheapest prioritized).
        """
        rows = self._ensure_index()
        if not rows:
            return []

        alias_info = resolve_canonical_query_alias(raw_query)
        if alias_info.get("matched_alias"):
            cleaned = str(alias_info["canonical_query"])
        else:
            cleaned = normalize_search_text(raw_query)
        if not cleaned or len(cleaned) < 2:
            return []

        q_tokens = [w for w in cleaned.split() if len(w) >= 2]
        if not q_tokens:
            return []

        q_compact = re.sub(r"[^a-z0-9а-яё]", "", cleaned)
        q_brand = str(alias_info.get("brand") or detect_brand(cleaned)).lower()
        q_category = str(alias_info.get("category") or "")
        if not q_category and any(t in ("router", "роутер", "маршрутизатор") for t in normalize_search_text(raw_query).split()):
            q_category = "router"
        q_model_tokens = (
            [str(alias_info["model_code"])]
            if alias_info.get("matched_alias") and alias_info.get("model_code")
            else extract_model_tokens(cleaned, brand=q_brand)
        )
        q_num_tokens = [t for t in q_tokens if re.search(r"\d", t)]
        q_color = extract_color(cleaned)
        q_mods = set(extract_modifiers(cleaned))

        # Fast 2-stage shortlist: O(1) inverted token hits + C++ rapidfuzz.process.extract (top 65)
        cand_indices = set()
        for tok in q_tokens:
            for idx in self._token_index.get(tok, ())[:120]:
                cand_indices.add(idx)
            t_comp = re.sub(r"[^a-z0-9]", "", tok)
            if t_comp != tok:
                for idx in self._token_index.get(t_comp, ())[:120]:
                    cand_indices.add(idx)
        if alias_info.get("model_digits"):
            for idx in self._token_index.get(str(alias_info["model_digits"]), ())[:120]:
                cand_indices.add(idx)
        # Always add top 45 C++ RapidFuzz matches (handles typos like "Arher AX20" in ~4ms!)
        rf_hits = rf_process.extract(cleaned, self._search_hays, scorer=fuzz.token_set_ratio, limit=45, score_cutoff=52)
        for _match_str, _sc, idx in rf_hits:
            cand_indices.add(idx)

        shortlist = [rows[i] for i in cand_indices] if cand_indices else rows[:100]

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for r in shortlist:
            hay = r["_search_hay"]
            comp = r["_compact"]

            # Strict router category guard: never match an AIO PC, motherboard, HDD, or keystone for a router query!
            if q_category == "router" and not r.get("_is_router"):
                continue

            # 1. Exact compact / canonical match
            if len(q_compact) >= 5 and q_compact == comp:
                scored.append((100.0, r))
                continue

            # 2. Brand filter / boost
            r_brand = (r.get("brand") or "").lower()
            brand_penalty = 1.0
            if q_brand:
                q_brand_comp = re.sub(r"[^a-z0-9]", "", q_brand)
                if r_brand and r_brand != q_brand and q_brand not in hay and q_brand_comp not in comp:
                    brand_penalty = 0.45

            # 3. Exact token + synonym coverage
            matched_w = 0.0
            total_w = 0.0
            for tok in q_tokens:
                w = 3.0 if re.search(r"\d", tok) else (1.6 if len(tok) >= 4 else 1.0)
                total_w += w
                t_comp = re.sub(r"[^a-z0-9а-яё]", "", tok)
                if re.search(r"\d", tok):
                    # Strict numeric boundary match so AX73 doesn't match AX730 and 840 doesn't match 841
                    pre = r"(?:^|[^0-9])" if tok[0].isdigit() else r"(?:^|[^a-zа-яё0-9])"
                    suf = r"(?:$|[^0-9])" if tok[-1].isdigit() else r"(?:$|[^a-zа-яё0-9])"
                    if re.search(pre + re.escape(tok) + suf, hay):
                        matched_w += w
                    elif len(t_comp) >= 3 and re.search(r"(?:^|[^0-9])" + re.escape(t_comp) + r"(?:$|[^0-9])", comp):
                        matched_w += w * 0.96
                    else:
                        # RapidFuzz fallback ONLY when exact digits match (so WR840N never fuzzy-matches WR841N as exact!)
                        q_digs = re.sub(r"[^0-9]", "", t_comp)
                        best_tf = max(
                            (
                                fuzz.ratio(t_comp, re.sub(r"[^a-z0-9]", "", mt))
                                for mt in (r.get("model_tokens") or [])
                                if (not q_digs) or re.sub(r"[^0-9]", "", str(mt)) == q_digs
                            ),
                            default=0.0,
                        )
                        if best_tf >= 84.0:
                            matched_w += w * (best_tf / 100.0) * 0.88
                else:
                    if tok in hay:
                        matched_w += w
                    else:
                        syns = HARDWARE_SYNONYMS.get(tok)
                        if syns and any(s in hay for s in syns):
                            matched_w += w * 0.85
                        elif len(tok) >= 4:
                            # RapidFuzz typo tolerance for word tokens (e.g. "arher" -> "archer", "logitec" -> "logitech")
                            best_wf = max((fuzz.ratio(tok, wt) for wt in r["_tokens"] if len(wt) >= 3), default=0.0)
                            if best_wf >= 78.0:
                                matched_w += w * (best_wf / 100.0) * 0.90

            token_score = (matched_w / total_w) * 100.0 if total_w > 0 else 0.0

            # 4. RapidFuzz composite score (handles spelling errors & word reordering!)
            rf_set = fuzz.token_set_ratio(cleaned, hay)
            rf_w = fuzz.WRatio(cleaned, r.get("display_name", "").lower())
            rf_score = max(rf_set * 0.92, rf_w * 0.96)

            # Combine deterministic token coverage + RapidFuzz
            if token_score >= 55.0:
                score = max(token_score, token_score * 0.65 + rf_score * 0.35)
            else:
                score = token_score * 0.55 + rf_score * 0.45

            # Exact primary model token bonus (huge precision win!)
            if q_model_tokens:
                prim = re.sub(r"[^a-z0-9]", "", q_model_tokens[0].lower())
                r_mods_comp = set()
                for m in (r.get("model_tokens") or []):
                    ml = str(m).lower()
                    r_mods_comp.add(re.sub(r"[^a-z0-9]", "", ml))
                    if "-" in ml:
                        for sub in ml.split("-"):
                            if len(sub) >= 3:
                                r_mods_comp.add(re.sub(r"[^a-z0-9]", "", sub))
                if prim in r_mods_comp:
                    score = min(99.5, score + 10.0)
                elif q_num_tokens and not any(
                    re.search(r"(?:^|[^0-9])" + re.escape(nt.lower()) + r"(?:$|[^0-9])", hay)
                    or re.search(r"(?:^|[^0-9])" + re.escape(re.sub(r"[^a-z0-9]", "", nt)) + r"(?:$|[^0-9])", comp)
                    for nt in q_num_tokens
                ):
                    # User typed a specific number (e.g. AX73 / WR840N) that is NOT in this product -> penalize strongly!
                    score *= 0.42

            # Color match bonus / mismatch penalty
            r_color = (r.get("color") or "").lower()
            if q_color and r_color:
                if q_color == r_color:
                    score = min(99.8, score + 3.5)
                else:
                    score -= 12.0

            # Modifier check (e.g. "RTX 5060" vs "RTX 5060 Ti")
            r_mods = r["_modifiers"]
            for cm in ("ti", "super", "pro", "plus", "max", "mini", "ultra"):
                if (cm in q_mods) and (cm not in r_mods):
                    score -= 10.0
                elif (cm not in q_mods) and (cm in r_mods):
                    score -= 4.0

            # Substring compact bonus
            if len(q_compact) >= 5 and q_compact in comp:
                score = min(99.5, score + 6.0)

            score *= brand_penalty
            if r.get("in_stock"):
                score += 1.0
            if score >= 66.0:
                scored.append((round(min(100.0, score), 2), r))

        if not scored:
            return []

        # Strictly prefer in-stock products; within same score band prefer cheapest UZS across all suppliers!
        in_stock_scored = [item for item in scored if item[1].get("in_stock")]
        if in_stock_scored:
            scored = in_stock_scored

        scored.sort(
            key=lambda x: (
                0 if x[1].get("in_stock") else 1,
                -round(x[0] / 1.5),
                int(x[1].get("price_uzs") or 0),
                0 if x[1].get("is_ready_verified") else 1,
            )
        )
        return scored[:limit]

    def process_message(
        self,
        raw_text: str,
        session_id: str = "",
        include_admin: bool = False,
        is_bot_api: bool = False,
    ) -> ZeroTokenResult:
        """
        Main Zero-Token router entry point for every customer message.
        NEVER calls any paid or free LLM API!
        """
        t0 = time.perf_counter()
        text = str(raw_text or "").strip()
        sid = str(session_id or "")

        if len(text) < 1 or text.startswith("."):
            return ZeroTokenResult(mode="ignore", latency_ms=(time.perf_counter() - t0) * 1000.0)

        if re.fullmatch(r"(?:ra[hx]mat|ра[ҳх]мат)[.!\s🙏😊]*", text, re.IGNORECASE):
            return ZeroTokenResult(
                mode="action_reply",
                text_reply="Salomat bo‘ling",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        from catalog import match_holiday_greeting

        holiday_hit = match_holiday_greeting(text)
        if holiday_hit is not None:
            holiday_key, holiday_reply = holiday_hit
            return ZeroTokenResult(
                mode="action_reply",
                action_type=f"holiday_{holiday_key}",
                text_reply=holiday_reply,
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # 0. Handle numeric selection from a previous disambiguation / analog list (1..6)
        if sid and sid in self.pending_choices and re.fullmatch(r"[1-6]", text):
            idx = int(text) - 1
            choices = self.pending_choices.get(sid) or []
            if 0 <= idx < len(choices):
                chosen = self.cards_db.get_by_id(choices[idx])
                if chosen:
                    self.pending_choices.pop(sid, None)
                    return self._build_single_card_result(
                        chosen,
                        raw_query=text,
                        sid=sid,
                        t0=t0,
                        include_admin=include_admin,
                        is_bot_api=is_bot_api,
                        include_price_in_image=False,
                    )

        # 1. Handle interactive quick actions for last viewed product (DM text shortcuts)
        if sid and sid in self.last_product:
            last_pid = self.last_product[sid]
            last_prod = self.cards_db.get_by_id(last_pid)
            if last_prod:
                if ACTION_SPECS_RE.match(text):
                    lat = (time.perf_counter() - t0) * 1000.0
                    self.cards_db.record_search_event(text, "action_specs", last_pid, 0, lat)
                    return ZeroTokenResult(
                        mode="action_reply",
                        action_type="specs",
                        product=last_prod,
                        text_reply=format_full_specs_message(last_prod, self.get_live_price_uzs(last_prod)),
                        tokens_used=0,
                        latency_ms=lat,
                    )
                if ACTION_ANALOG_RE.match(text):
                    analogs = self.cards_db.get_analogs(last_pid, limit=5)
                    if analogs:
                        self.pending_choices[sid] = [a["product_id"] for a in analogs]
                    lat = (time.perf_counter() - t0) * 1000.0
                    self.cards_db.record_search_event(text, "action_analog", last_pid, 0, lat)
                    return ZeroTokenResult(
                        mode="action_reply",
                        action_type="analog",
                        product=last_prod,
                        candidates=analogs,
                        text_reply=format_analogs_message(last_prod, analogs),
                        tokens_used=0,
                        latency_ms=lat,
                    )
                if ACTION_SHARE_RE.match(text):
                    lat = (time.perf_counter() - t0) * 1000.0
                    self.cards_db.record_search_event(text, "action_share", last_pid, 0, lat)
                    return ZeroTokenResult(
                        mode="action_reply",
                        action_type="share",
                        product=last_prod,
                        text_reply=format_share_message(last_prod, self.get_live_price_uzs(last_prod), self.public_base_url),
                        tokens_used=0,
                        latency_ms=lat,
                    )
                if ACTION_ORDER_RE.match(text):
                    lat = (time.perf_counter() - t0) * 1000.0
                    self.cards_db.record_search_event(text, "action_order", last_pid, 0, lat)
                    price_uzs = self.get_live_price_uzs(last_prod)
                    return ZeroTokenResult(
                        mode="action_reply",
                        action_type="order",
                        product=last_prod,
                        text_reply=(
                            f"🛒 Buyurtma qabul qilindi!\n\n"
                            f"• Mahsulot: {last_prod['display_name']}\n"
                            f"• Narxi: {format_int(price_uzs)} so'm\n\n"
                            f"Menejerimiz tez orada bog'lanishi uchun telefon raqamingizni va yetkazish manzilini yuboring.\n\nDELCOM"
                        ),
                        admin_reply=(
                            f"🛒 YANGI BUYURTMA SO'ROVI (V5 Kartochka)\n"
                            f"• Mahsulot: {last_prod['display_name']}\n"
                            f"• Narxi: {format_int(price_uzs)} so'm\n"
                            f"• Yetkazib beruvchi: {last_prod.get('supplier', '—')}"
                        ),
                        tokens_used=0,
                        latency_ms=lat,
                    )

        # 2. Check chitchat
        clean_cc = re.sub(r"[!?.,\s]+", " ", text.lower()).strip()
        if CHITCHAT_RE.match(clean_cc):
            return ZeroTokenResult(mode="ignore", latency_ms=(time.perf_counter() - t0) * 1000.0)

        # 3. Explicit Kit Photo Album request ("komplekt rasmlari", "rasmlarini yubor", "albom")
        if KIT_ALBUM_RE.search(text) and sid and self.store.has_session(sid):
            prev = self.store.chat_sessions.get(sid)
            album_prods: List[Dict[str, Any]] = []
            seen_pids = set()
            if prev is not None:
                raw_prods = []
                if hasattr(prev, "parts"):
                    raw_prods = [part.product for _slot, part, _qty in prev.parts]
                elif isinstance(prev, list):
                    raw_prods = [p for _q, p in prev]
                for p in raw_prods:
                    card = self.cards_db.get_for_product(p)
                    if card and card.get("is_ready_verified") and card["product_id"] not in seen_pids:
                        seen_pids.add(card["product_id"])
                        album_prods.append(card)
            lat = (time.perf_counter() - t0) * 1000.0
            self.cards_db.record_search_event(text, "kit_album", "", 0, lat)
            if album_prods:
                return ZeroTokenResult(
                    mode="kit_album",
                    album_products=album_prods[:10],
                    caption=f"📸 Komplektdagi tasdiqlangan mahsulotlar ({len(album_prods[:10])} ta)\n\nDELCOM",
                    tokens_used=0,
                    latency_ms=lat,
                )
            return ZeroTokenResult(
                mode="action_reply",
                text_reply="Komplektdagi mahsulotlar uchun tasdiqlangan rasmlar hozircha tayyorlanmoqda. Konfiguratsiya ro'yxati yuqorida keltirilgan.\n\nDELCOM",
                tokens_used=0,
                latency_ms=lat,
            )

        # 4. Explicit Priced Card request ("narxi bilan rasm", "narxli kartochka")
        wants_priced_card = bool(PRICED_CARD_RE.search(text))
        if wants_priced_card:
            cleaned_after = re.sub(
                r"\b(tashla\w*|yubor\w*|ber\w*|chiqar\w*|qil\w*|ko['’`]?rsat\w*|tayyorla\w*|скинь\w*|отправ\w*|сделай\w*|покаж\w*|rasm\w*|kartochka\w*)\b",
                " ",
                normalize_search_text(text),
                flags=re.I,
            ).strip()
            if len(cleaned_after) < 3 and sid and sid in self.last_product:
                last_prod = self.cards_db.get_by_id(self.last_product[sid])
                if last_prod:
                    return self._build_single_card_result(
                        last_prod,
                        raw_query=text,
                        sid=sid,
                        t0=t0,
                        include_admin=include_admin,
                        is_bot_api=is_bot_api,
                        include_price_in_image=True,
                    )

        # 5. Separation check (Requirement #9):
        #    PC budget build / stateful PC build follow-up / compare / analog / export / tender / multi-item list -> delegate!
        has_pc_sess = self.store.has_session(sid)
        local_routed = self._router.route_local(text, self.store.usd_rate, has_session=has_pc_sess)
        if local_routed.intent in (
            "budget_build",
            "no_price",
            "adjust_budget",
            "modify_part",
            "alternative",
            "compare",
            "analog",
            "export_excel",
            "export_pdf",
            "tender",
        ):
            return ZeroTokenResult(mode="delegate_legacy", latency_ms=(time.perf_counter() - t0) * 1000.0)

        # Multi-item list (>=2 component lines) -> delegate to CatalogStore price table (no photo spam!)
        config_lines = split_config_lines(text)
        if 2 <= len(config_lines) <= 15:
            # Verify at least 2 lines look like hardware items
            hw_lines = 0
            for ln in config_lines:
                _q, ch, _dr, body = parse_component_line(ln)
                cl = normalize_search_text(body)
                toks = [w for w in cl.split() if len(w) >= 2]
                if ch or any(re.search(r"\d", t) or is_hardware_keyword(t) for t in toks):
                    hw_lines += 1
            if hw_lines >= 2:
                return ZeroTokenResult(mode="delegate_legacy", latency_ms=(time.perf_counter() - t0) * 1000.0)

        # 6. Single Product Zero-Token Search!
        wants_full_specs = bool(INLINE_SPECS_RE.search(text))
        qty, stripped_qty = extract_quantity(text)
        alias_info = resolve_canonical_query_alias(stripped_qty)
        cleaned = str(alias_info["canonical_query"]) if alias_info.get("matched_alias") else normalize_search_text(stripped_qty)
        tokens = [w for w in cleaned.split() if len(w) >= 2]
        if not tokens:
            return ZeroTokenResult(mode="delegate_legacy", latency_ms=(time.perf_counter() - t0) * 1000.0)

        has_hw = bool(alias_info.get("matched_alias")) or bool(detect_brand(cleaned)) or any(
            bool(re.search(r"\d", t)) or is_hardware_keyword(t) for t in tokens
        )
        if not has_hw and not wants_priced_card:
            return ZeroTokenResult(mode="delegate_legacy", latency_ms=(time.perf_counter() - t0) * 1000.0)

        matches = self.search_candidates(stripped_qty, limit=6)
        if not matches:
            return ZeroTokenResult(mode="delegate_legacy", latency_ms=(time.perf_counter() - t0) * 1000.0)

        top_score, top_prod = matches[0]

        # 7. Disambiguation guard (Requirement #8):
        #    If multiple distinct models match closely without a clear single winner -> ask user to pick!
        if len(matches) >= 2:
            second_score, second_prod = matches[1]
            # Clear winner condition: top >= 94 AND gap >= 4, OR gap >= 8
            is_clear_winner = (top_score >= 94.0 and (top_score - second_score) >= 3.5) or ((top_score - second_score) >= 8.0)
            # Also check if user typed an exact model code that ONLY matches top_prod
            q_mods = (
                [str(alias_info["model_code"])]
                if alias_info.get("matched_alias") and alias_info.get("model_code")
                else extract_model_tokens(cleaned, brand=detect_brand(cleaned))
            )
            if not is_clear_winner and q_mods:
                prim = re.sub(r"[^a-z0-9]", "", q_mods[0].lower())
                exact_hits = [
                    (sc, r) for sc, r in matches
                    if prim in [re.sub(r"[^a-z0-9]", "", m.lower()) for m in (r.get("model_tokens") or [])]
                ]
                if len(exact_hits) == 1:
                    is_clear_winner = True
                    top_score, top_prod = exact_hits[0]

            if not is_clear_winner:
                # Filter candidates within 12 points of top_score (max 5)
                ambig = [r for sc, r in matches if (top_score - sc) <= 12.0][:5]
                if len(ambig) >= 2:
                    if sid:
                        self.pending_choices[sid] = [r["product_id"] for r in ambig]
                    lat = (time.perf_counter() - t0) * 1000.0
                    self.cards_db.record_search_event(text, "disambiguate", "", 0, lat)
                    return ZeroTokenResult(
                        mode="disambiguate",
                        candidates=ambig,
                        text_reply=format_disambiguation_message(text, ambig),
                        tokens_used=0,
                        latency_ms=lat,
                    )

        return self._build_single_card_result(
            top_prod,
            raw_query=text,
            sid=sid,
            t0=t0,
            include_admin=include_admin,
            is_bot_api=is_bot_api,
            include_price_in_image=wants_priced_card,
            qty=qty,
            include_full_specs=wants_full_specs,
        )

    def _build_single_card_result(
        self,
        prod: Dict[str, Any],
        raw_query: str,
        sid: str,
        t0: float,
        include_admin: bool,
        is_bot_api: bool,
        include_price_in_image: bool,
        qty: int = 1,
        include_full_specs: bool = False,
    ) -> ZeroTokenResult:
        # Refresh latest record from SQLite (live price + latest file_id!)
        fresh = self.cards_db.get_by_id(prod["product_id"]) or prod
        live_uzs = self.get_live_price_uzs(fresh)
        if sid:
            self.last_product[sid] = fresh["product_id"]
            self.pending_choices.pop(sid, None)

        has_card = bool(fresh.get("is_ready_verified")) and bool(fresh.get("card_path")) and os.path.exists(fresh["card_path"])
        caption = format_product_caption(
            fresh,
            live_price_uzs=live_uzs,
            qty=qty,
            include_full_specs=include_full_specs,
        )
        if not is_bot_api:
            footer = format_dm_action_footer()
            caption_out = caption + footer
            # Keep Telegram photo caption within 1024-char API limit when sending image card
            if has_card and len(caption_out) > 1000:
                caption_out = caption[:990].rstrip() + "\n…"
        else:
            caption_out = caption[:1000] if has_card and len(caption) > 1000 else caption

        lat = (time.perf_counter() - t0) * 1000.0
        mode = "priced_card" if (include_price_in_image and has_card) else "single_card"
        self.cards_db.record_search_event(
            query=raw_query,
            mode=mode,
            product_id=fresh["product_id"],
            tokens_used=0,
            latency_ms=lat,
            file_id_hit=bool(has_card and not include_price_in_image and (fresh.get("telegram_file_id") or fresh.get("telethon_file_id"))),
        )

        return ZeroTokenResult(
            mode=mode,
            product=fresh,
            caption=caption_out,
            text_reply=caption_out,
            include_price_in_image=include_price_in_image,
            has_verified_card=has_card,
            tokens_used=0,
            latency_ms=lat,
            admin_reply=self._build_admin_pnl_note(fresh) if include_admin else "",
        )
