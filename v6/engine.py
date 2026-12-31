"""
AIDelcom V6 — SMART SALES PRO Unified Orchestrator Engine.

Connects all 16 subsystems around the existing live CatalogStore & FreeAIRouter:
  1. Zero Token Engine (RapidFuzz typo search, cache, daily/monthly token limits, telemetry)
  2. Smart Memory (isolated persistent SQLite session memory + targeted diff follow-ups)
  3. Smart Profit (dynamic retail/wholesale/category/brand/customer rules + discount floor guard)
  4. Smart Stock (requested quantity verification, multi-supplier split, stale guard)
  5. Smart Price Monitor (4 suppliers incl. R23, SHA-256 dedup, incremental diffs)
  6. Mini CRM (5 customer tiers, 7-stage orders, privacy retention & delete)
  7. Smart Sales (local optional cross-sell accessories)
  8. Smart Demand (missing product tracking + restock alert triggers)
  9. Smart Tender (strict compliance matrix + Excel/Word/PDF proposals)
 10. Smart Document (safe local JPG/PNG/PDF/DOCX/XLS/XLSX/CSV/TXT extractor)
 11. Smart Voice (RAM-safe UZ/RU/mixed voice transcription)
 12. Smart Marketing (white-background Pillow product cards + approval-gated campaigns)
 13. Self-Healing (health checks, rotating backups, rollback, circuit breakers, error logs)
"""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from catalog import (
    CatalogStore,
    Product,
    _holiday_reply_for_key,
    extract_quantity,
    format_int,
    match_holiday_greeting,
    match_holiday_sticker_or_media,
    parse_component_line,
    strip_supplier_artifacts,
)
from pc_builder import PCBuildResult, format_customer_build
from v6 import __product_name__
from v6.ai_switch import AISwitch
from v6.crm import MiniCRM, extract_phone_if_provided
from v6.db import V6Database
from v6.google_vision_search import analyze_image_google_vision
from v6.price_monitor import SmartPriceMonitor, parse_r23_price_file
from v6.self_healing import SelfHealingManager
from v6.smart_demand import SmartDemandTracker
from v6.smart_document import (
    analyze_product_image_groq,
    classify_hardware_category,
    extract_hardware_candidate_lines,
    extract_holiday_ocr_text,
    extract_model_codes_from_text,
    extract_photo_signals_local,
    extract_text_local,
    is_photo_vision_override_active,
    validate_document_security,
)
from v6.smart_marketing import SmartMarketingEngine
from v6.smart_memory import DISCOUNT_ASK_RE, SmartMemoryManager, serialize_build, serialize_custom_list
from v6.smart_profit import SmartProfitEngine
from v6.smart_sales import SmartSalesEngine
from v6.smart_stock import SmartStockEngine
from v6.smart_tender import SmartTenderEngine
from v6.smart_voice import SmartVoiceEngine
from v6.zero_token import ZeroTokenEngine, fix_hardware_typos

logger = logging.getLogger("aidelcom-v6")


class AIDelcomV6Engine:
    def __init__(
        self,
        store: CatalogStore,
        data_dir: str = "data",
        alert_callback: Optional[Callable[[str], Awaitable[None]]] = None,
        ai_switch: Optional[AISwitch] = None,
    ) -> None:
        self.store = store
        self.data_dir = data_dir
        self.db = V6Database(db_path=os.path.join(data_dir, "aidelcom_v6.db"))
        self.healing = SelfHealingManager(self.db, data_dir=data_dir, alert_callback=alert_callback)
        self.profit = SmartProfitEngine(self.db)
        self.stock = SmartStockEngine(store)
        self.zero_token = ZeroTokenEngine(self.db, store)
        self.memory = SmartMemoryManager(self.db)
        self.price_monitor = SmartPriceMonitor(self.db, store)
        self.crm = MiniCRM(self.db)
        self.sales = SmartSalesEngine(self.db, store)
        self.demand = SmartDemandTracker(self.db, store)
        self.tender = SmartTenderEngine(self.db, store, self.zero_token, self.stock)
        self.ai_switch = ai_switch or AISwitch({})
        self.voice = SmartVoiceEngine(ai_switch=self.ai_switch)
        self.marketing = SmartMarketingEngine(self.db, store, self.profit, data_dir=data_dir)

        # Keep SmartProfit USD rate & retail markup synchronized with CatalogStore
        self._sync_profit_config_from_store()

    def _sync_profit_config_from_store(self) -> None:
        cfg = self.profit.get_config()
        if abs(float(cfg.get("usd_rate", 0)) - float(self.store.usd_rate)) > 1:
            self.profit.update_config({"usd_rate": self.store.usd_rate})

    def on_catalog_synced(self) -> Dict[str, Any]:
        """Called after any supplier sync: updates Unified DB, Price Monitor diffs, and Smart Demand restock checks."""
        monitor_res = self.price_monitor.sync_from_catalog_store()
        restock_matches = self.demand.check_restock_matches()
        return {"price_monitor": monitor_res, "restock_matches": restock_matches}

    def process_message(
        self,
        text: str,
        session_id: str = "",
        customer_name: str = "",
        username: str = "",
        include_admin: bool = False,
        routed_intent: Optional[Any] = None,
        record_profit: bool = True,
        uzs_only: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Main Zero-Token-First message pipeline for Telegram, Website, and Unified API.
        Guarantees:
          - Customer-facing replies NEVER leak cost, profit, or supplier names.
          - All prices in V6 mode are shown strictly in UZS (so'm).
          - Logs telemetry to Zero Token Engine (0 AI tokens for local paths).
          - Updates Mini CRM, Smart Memory, Smart Stock, Smart Sales, and Smart Demand.
        """
        t0 = time.perf_counter()
        raw = str(text or "").strip()
        if not raw or raw.startswith("."):
            return {"should_reply": False, "reason": "admin_command_blocked" if raw.startswith(".") else "empty", "matches_count": 0, "reply": ""}

        sid = str(session_id or "").strip()
        phone = extract_phone_if_provided(raw)
        if sid:
            self.crm.touch_customer(sid, name=customer_name, username=username, phone=phone)

        cust = self.crm.get_customer(sid) if sid else None
        cust_tier = (cust or {}).get("category", "yangi")
        strict_uzs = (self.store.currency_display.lower() == "uzs") if uzs_only is None else bool(uzs_only)

        # 1) Discount Negotiation Guard (Smart Profit minimal profit floor!)
        if sid and DISCOUNT_ASK_RE.search(raw):
            disc_res = self._handle_discount_request(raw, sid, cust_tier)
            if disc_res is not None:
                ms = (time.perf_counter() - t0) * 1000.0
                self.zero_token.log_query("discount_negotiation", used_ai=False, provider="zero_token_profit", latency_ms=ms, session_id=sid)
                return disc_res

        # 2) Smart Memory Advanced Follow-ups (monitor swap, GPU upgrade, remove KB, +5 qty, recalc prev)
        if sid:
            mem_res = self.memory.handle_advanced_followup(self.store, sid, raw)
            if mem_res is not None:
                ms = (time.perf_counter() - t0) * 1000.0
                self.zero_token.log_query("smart_memory", used_ai=False, provider="zero_token_memory", latency_ms=ms, session_id=sid)
                return mem_res

        # 3) Standard CatalogStore pipeline (Budget PC builder, follow-ups, multi-line config, single-item)
        fixed_text = fix_hardware_typos(raw)
        res = self.store.handle_query(
            fixed_text,
            include_admin=include_admin,
            routed_intent=routed_intent,
            session_id=sid or None,
            record_profit=record_profit,
        )

        # 4) If exact CatalogStore search missed due to typos/abbreviations -> RapidFuzz Zero-Token Rescue!
        if not res.get("should_reply") and res.get("reason") == "no_match":
            qty, stripped_q = extract_quantity(fixed_text)
            _, cat_hint, _, body = parse_component_line(stripped_q)
            fuzzy_hits = self.zero_token.fuzzy_search(body, limit=5, category_hint=cat_hint)
            if fuzzy_hits:
                res = self._build_single_item_v6_response(
                    fuzzy_hits,
                    qty=qty,
                    category=cat_hint or "",
                    customer_id=sid,
                    customer_tier=cust_tier,
                    include_admin=include_admin,
                    uzs_only=strict_uzs,
                )
            else:
                # 5) Smart Demand — log genuine hardware request that wasn't found!
                self.demand.record_missing_product(
                    query=raw,
                    telegram_id=sid,
                    customer_name=customer_name,
                    notify_consent=bool((cust or {}).get("notify_consent", False)),
                )
                ms = (time.perf_counter() - t0) * 1000.0
                self.zero_token.log_query("unfound_demand", used_ai=False, provider="zero_token_demand", latency_ms=ms, session_id=sid)
                return res

        # 6) Enrich successful responses with Smart Stock, Smart Sales (optional upsell), Smart Memory, and CRM!
        if res.get("should_reply"):
            # Persist structured session memory
            if sid:
                live_sess = self.store.chat_sessions.get(sid)
                if isinstance(live_sess, PCBuildResult):
                    self.memory.save_session(sid, serialize_build(live_sess), "pc_build", live_sess, 1)
                    self.crm.touch_customer(
                        sid,
                        name=customer_name,
                        requested_product=raw[:120],
                        config_summary={"role": live_sess.role, "total_uzs": live_sess.total_sell_uzs},
                    )
                    if strict_uzs and not res.get("is_no_price"):
                        res["reply"] = format_customer_build(live_sess, currency_display="UZS", usd_rate=self.store.usd_rate)
                    if not res.get("is_no_price"):
                        excl = []
                        if live_sess.with_monitor:
                            excl.append("монитор")
                        if live_sess.with_keyboard:
                            excl.append("клавиатура")
                        if live_sess.with_mouse:
                            excl.append("мышь")
                        upsell = self.sales.format_optional_upsell_text("kompyuter", category_override="pc", exclude_categories=excl)
                        if upsell:
                            res["reply"] = str(res["reply"]) + "\n" + upsell
                elif isinstance(live_sess, list) and live_sess:
                    self.memory.save_session(sid, serialize_custom_list(live_sess), "custom_config")
                    self.crm.touch_customer(sid, name=customer_name, requested_product=raw[:120])
                else:
                    self.crm.touch_customer(sid, name=customer_name, requested_product=raw[:120])

            # Single-item Smart Stock (when qty > 1) + Smart Sales optional cross-sell
            if not res.get("is_budget_build") and not res.get("is_config") and not res.get("is_no_price"):
                qty, stripped_q = extract_quantity(fixed_text)
                _, cat_hint, _, body = parse_component_line(stripped_q)
                hits = self.zero_token.fuzzy_search(body, limit=1, category_hint=cat_hint)
                if hits:
                    top_p = hits[0]
                    if qty > 1:
                        stk = self.stock.check_stock(top_p, requested_qty=qty)
                        res["stock_check"] = stk.customer_summary()
                        res["reply"] = str(res["reply"]).replace("   ✅ Mavjud", f"   {stk.customer_status_uz}", 1)
                        if include_admin and res.get("admin_reply"):
                            res["admin_reply"] = str(res["admin_reply"]) + "\n\n" + self.stock.format_admin_allocation(stk)
                    upsell = self.sales.format_optional_upsell_text(top_p.name)
                    if upsell and "Qo'shimcha taklif" not in str(res["reply"]):
                        res["reply"] = str(res["reply"]) + "\n" + upsell

            used_ai = str(res.get("router_provider", "local_nlu")) not in ("local_nlu", "zero_token", "zero_token_memory", "api_v1")
            ms = (time.perf_counter() - t0) * 1000.0
            self.zero_token.log_query(
                query_type="budget_build" if res.get("is_budget_build") else ("config" if res.get("is_config") else "search"),
                used_ai=used_ai,
                provider=str(res.get("router_provider", "zero_token")),
                latency_ms=ms,
                session_id=sid,
            )

        return res

    def _build_single_item_v6_response(
        self,
        matches: List[Product],
        qty: int,
        category: str,
        customer_id: str,
        customer_tier: str,
        include_admin: bool,
        uzs_only: bool,
    ) -> Dict[str, Any]:
        lines = ["Assalomu alaykum! Mana mos variantlar va narxlar (so'mda):\n"]
        for idx, p in enumerate(matches, 1):
            clean = strip_supplier_artifacts(p.name)
            pb = self.profit.calculate_price(
                p.price, p.currency, product=p, category=category, brand=p.brand,
                qty=qty, customer_id=customer_id, customer_tier=customer_tier,
                usd_rate_override=self.store.usd_rate,
            )
            stk = self.stock.check_stock(p, requested_qty=qty)
            prefix = f"{idx}. " if len(matches) > 1 else "• "
            lines.append(f"{prefix}{clean}")
            if qty > 1:
                lines.append(f"   💰 Narxi: {format_int(pb.applied_price_uzs)} so'm ({qty} dona = {format_int(pb.applied_price_uzs * qty)} so'm)")
            else:
                lines.append(f"   💰 Narxi: {format_int(pb.applied_price_uzs)} so'm")
            lines.append(f"   {stk.customer_status_uz}")
        lines.append("\nBuyurtma berish yoki qo'shimcha ma'lumot uchun yozishingiz mumkin.")
        out: Dict[str, Any] = {
            "should_reply": True,
            "matches_count": len(matches),
            "router_provider": "zero_token_rapidfuzz",
            "reply": "\n".join(lines),
        }
        if include_admin:
            out["admin_reply"] = self.store._format_admin_items([(qty, m) for m in matches], title="RapidFuzz Qidiruv", category=category)
        return out

    def _handle_discount_request(self, text: str, session_id: str, customer_tier: str) -> Optional[Dict[str, Any]]:
        sess = self.memory.get_session(session_id)
        if not sess:
            return None
        cur = sess.get("current") or {}
        tot_sell = int(cur.get("total_sell_uzs") or 0)
        tot_cost = int(cur.get("total_cost_uzs") or 0)
        if tot_sell <= 0 or tot_cost <= 0:
            return None

        m_pct = re.search(r"(\d+(?:[.,]\d+)?)\s*%", text)
        m_uzs = re.search(r"(\d{2,3}(?:[\s.,]\d{3})+)\s*(?:so'?m|сум)?", text, re.I)
        req_pct = float(m_pct.group(1).replace(",", ".")) if m_pct else None
        req_uzs = int(re.sub(r"[^\d]", "", m_uzs.group(1))) if m_uzs else None

        neg = self.profit.negotiate_discount(
            total_cost_uzs=tot_cost,
            total_sell_uzs=tot_sell,
            requested_discount_pct=req_pct,
            requested_discount_uzs=req_uzs,
            customer_tier=customer_tier,
        )
        if neg["approved"]:
            reply = (
                f"Assalomu alaykum! Siz uchun maxsus chegirma hisoblandi:\n\n"
                f"• Oldingi jami: {format_int(neg['original_uzs'])} so'm\n"
                f"• Chegirma ({neg['discount_pct']}%): −{format_int(neg['discount_uzs'])} so'm\n"
                f"💰 Yangi jami narx: {format_int(neg['final_uzs'])} so'm\n\n"
                f"Buyurtmani tasdiqlash uchun «Tasdiqlayman» deb yozing yoki telefon raqamingizni qoldiring."
            )
        else:
            reply = (
                f"Assalomu alaykum! Ushbu konfiguratsiya uchun eng minimal va hamyonbop narx taqdim etilgan: "
                f"{format_int(neg['original_uzs'])} so'm.\n"
                f"Xohlasangiz arzonroq muqobil variant yig'ib berishim mumkin («arzonroq variant ber» deb yozing)."
            )

        return {
            "should_reply": True,
            "is_discount": True,
            "matches_count": 1,
            "discount_uzs": neg["discount_uzs"],
            "final_uzs": neg["final_uzs"],
            "router_provider": "zero_token_profit",
            "reply": reply,
        }

    def _lookup_station_midi(self) -> Dict[str, Any]:
        station = r"(?:станция|station|stansiya)\s*[-–]?\s*(?:миди|midi)\b"
        title = "Yandex Station Midi (Яндекс Станция Миди)"
        for query in ("yandex station midi", "яндекс станция миди", "станция миди"):
            hits = [
                row
                for row in self.store.search_public(query, limit=10)
                if re.search(station, str(row.get("name") or ""), re.I)
                and not re.search(
                    r"\b(?:чехол|подставка|крепление|кабель|case|stand|adapter|адаптер)\b",
                    str(row.get("name") or ""),
                    re.I,
                )
            ]
            if len(hits) == 1 and int(hits[0].get("price_uzs") or 0) > 0:
                price = f"{int(hits[0]['price_uzs']):,}".replace(",", " ")
                return {"ok": True, "reply": f"🔊 {hits[0]['name']}\nNarxi: {price} so‘m"}
            if hits:
                return {"ok": True, "reply": f"🔊 {title}\nAniq variantni topish uchun qutidagi model kodini yuboring."}
        return {"ok": True, "reply": f"🔊 {title}\nKatalogda aniq mos narx topilmadi."}

    def _match_photo_product_in_catalog(
        self,
        *,
        brand: str,
        category: str,
        model_codes: List[str],
        submodel_tokens: Optional[List[str]] = None,
        ram_type: str = "",
        capacity_gb: Optional[int] = None,
        raw_query: str = "",
    ) -> List[Dict[str, Any]]:
        """
        Strictly match an identified product photo against the live catalog.
        Never returns products from a different hardware category, different brand,
        or conflicting model/DDR/sub-model variant.
        """
        codes = [c.strip() for c in (model_codes or []) if c and c.strip()]
        if not codes:
            return []

        submodels = [s.strip().upper() for s in (submodel_tokens or []) if s and s.strip()]
        cat_norm = (category or "").strip().lower()
        brand_norm = (brand or "").strip().lower()
        ram_norm = (ram_type or "").strip().upper()

        accessory_re = re.compile(
            r"\b(?:adapter|адаптер|case|чехол|cable|кабель|stand|подставка|крепление|bracket|bag|сумка|стекло|пленка|коврик)\b",
            re.I,
        )
        strict_pc_cats = {
            "mb", "cpu", "gpu", "ram", "ssd", "psu", "case", "cooler",
            "monitor", "laptop", "keyboard", "mouse", "headset", "chair",
        }

        # Collect candidates from both live store products and search_public (supports tests that stub search_public)
        candidates: List[Dict[str, Any]] = []
        seen_keys = set()

        for p in self.store.fresh_products():
            clean_name = strip_supplier_artifacts(p.name)
            _, sell_uzs = self.store.compute_unit_prices(p.price, p.currency, product=p, category=cat_norm)
            if sell_uzs <= 0:
                continue
            key = (clean_name.lower(), int(sell_uzs))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            candidates.append(
                {
                    "name": clean_name,
                    "params": p.params or "",
                    "brand": p.brand or "",
                    "price_uzs": int(sell_uzs),
                    "product": p,
                }
            )

        search_queries: List[str] = []
        if brand and codes:
            search_queries.append(f"{brand} {codes[0]}")
        for c in codes[:2]:
            search_queries.append(c)
            compact = re.sub(r"[^A-Za-z0-9]", "", c)
            if compact and compact != c:
                search_queries.append(compact)
        if raw_query:
            search_queries.append(raw_query)

        seen_q = set()
        for q in search_queries:
            qn = q.strip().lower()
            if not qn or qn in seen_q:
                continue
            seen_q.add(qn)
            try:
                rows = self.store.search_public(q, limit=25)
            except Exception:
                rows = []
            for row in rows:
                rname = str(row.get("name") or "").strip()
                rprice = int(row.get("price_uzs") or 0)
                if not rname or rprice <= 0:
                    continue
                key = (rname.lower(), rprice)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                candidates.append(
                    {
                        "name": rname,
                        "params": "",
                        "brand": "",
                        "price_uzs": rprice,
                        "product": None,
                    }
                )

        # Build flexible token-boundary regex for each core model code
        code_patterns: List[re.Pattern[str]] = []
        for c in codes:
            runs = re.findall(r"[A-Za-z]+|\d+", c.upper())
            if not runs:
                continue
            pat_str = r"(?<![A-Z0-9])" + r"[- ]?".join(re.escape(r) for r in runs) + r"(?![A-Z0-9])"
            code_patterns.append(re.compile(pat_str, re.I))
        if not code_patterns:
            return []

        def _brand_matches(cand_name: str, cand_brand: str) -> bool:
            if not brand_norm:
                return True
            hay = f"{cand_name} {cand_brand}".lower()
            if brand_norm == "grandstream":
                return bool(re.search(r"\bgrand\s*stream\b", hay))
            if brand_norm == "tp-link":
                return bool(re.search(r"\btp[- ]?link\b", hay))
            if brand_norm == "d-link":
                return bool(re.search(r"\bd[- ]?link\b", hay))
            if brand_norm == "yandex":
                return bool(re.search(r"\b(?:yandex|яндекс)\b", hay))
            if brand_norm == "gigabyte":
                return bool(re.search(r"\b(?:gigabyte|aorus)\b", hay))
            return bool(re.search(r"(?<![a-zа-я0-9])" + re.escape(brand_norm) + r"(?![a-zа-я0-9])", hay))

        # Distinguishing sub-model tokens (must match if present in photo, e.g. "K" in "H610M K", "S2H", "DS3H", "TI", "SUPER")
        strict_submodels = [
            t for t in submodels
            if t in {"K", "H", "S", "F", "E", "A", "P", "G", "C", "R", "V", "D", "X", "S2H", "DS3H", "VDH", "TI", "SUPER", "WIFI"}
        ]
        soft_submodels = [t for t in submodels if t not in strict_submodels]

        verified: List[Tuple[int, int, Dict[str, Any]]] = []
        for cand in candidates:
            cname = cand["name"]
            cparams = cand["params"]
            cbrand = cand["brand"]
            full_up = f"{cname} {cparams}".upper()

            if cat_norm != "accessory" and accessory_re.search(cname):
                continue

            # 1) Strict Category Guard
            cand_cat = classify_hardware_category(cname, cparams, cbrand)
            if cat_norm and cat_norm != "other":
                if cand_cat != "other" and cand_cat != cat_norm:
                    continue
                if cand_cat == "other" and cat_norm in strict_pc_cats:
                    continue

            # 2) Strict Brand Guard
            if not _brand_matches(cname, cbrand):
                continue

            # 3) Strict Core Model Code Match
            matched_codes = sum(1 for pat in code_patterns if pat.search(full_up))
            if matched_codes == 0:
                continue

            # 4) Strict DDR RAM Type Guard
            if ram_norm:
                cand_ddr = (
                    "DDR5"
                    if re.search(r"\b(?:DDR5|D5)\b", full_up)
                    else ("DDR4" if re.search(r"\b(?:DDR4|D4)\b", full_up) else ("DDR3" if re.search(r"\b(?:DDR3|D3)\b", full_up) else ""))
                )
                if cand_ddr and cand_ddr != ram_norm:
                    continue

            # 5) Strict Capacity GB Guard (for GPU/RAM/SSD/Laptop)
            if capacity_gb and cat_norm in {"gpu", "ram", "ssd", "laptop"}:
                cand_gbs = [int(x) for x in re.findall(r"\b(\d{1,4})\s*GB\b", full_up)]
                if cand_gbs and capacity_gb not in cand_gbs:
                    continue

            # 6) Distinguishing Sub-Model Check (e.g. H610M K must not match H610M S2H or H610M H)
            if strict_submodels:
                all_strict_ok = True
                for st in strict_submodels:
                    # Match standalone token (e.g. "H610M K", "H610M-K") or attached after M (e.g. "H610MK")
                    st_pat = re.compile(
                        r"(?:(?<![A-Z0-9])" + re.escape(st) + r"(?![A-Z0-9])|[HBZAX]\d{2,3}M[-]?" + re.escape(st) + r"(?![A-Z0-9]))",
                        re.I,
                    )
                    if not st_pat.search(full_up):
                        all_strict_ok = False
                        break
                if not all_strict_ok:
                    continue

            soft_score = sum(
                1 for t in soft_submodels if re.search(r"(?<![A-Z0-9])" + re.escape(t) + r"(?![A-Z0-9])", full_up)
            )
            ddr_bonus = 1 if (ram_norm and re.search(r"\b(?:" + ram_norm + r"|D" + ram_norm[-1] + r")\b", full_up)) else 0
            score = matched_codes * 10 + soft_score * 3 + ddr_bonus * 2
            verified.append((score, cand["price_uzs"], cand))

        if not verified:
            return []

        max_score = max(v[0] for v in verified)
        # Keep top-scoring exact tier
        top_tier = [v[2] for v in sorted(verified, key=lambda x: (-x[0], x[1])) if v[0] >= max_score - 2]

        # Deduplicate by clean name keeping cheapest/latest
        deduped: List[Dict[str, Any]] = []
        seen_names = set()
        for item in top_tier:
            k = item["name"].lower()
            if k not in seen_names:
                seen_names.add(k)
                deduped.append(item)
        return deduped[:5]

    def _format_photo_matches_reply(
        self,
        matches: List[Dict[str, Any]],
        qty: int = 1,
        detected_label: str = "",
    ) -> str:
        """Format verified product photo matches cleanly in UZS (never leaks cost/supplier)."""
        q = max(1, int(qty or 1))
        if len(matches) == 1:
            m = matches[0]
            price_uzs = int(m["price_uzs"])
            price_fmt = f"{price_uzs:,}".replace(",", " ")
            lines = [f"📦 {m['name']}"]
            if q > 1:
                tot_fmt = f"{price_uzs * q:,}".replace(",", " ")
                lines.append(f"💰 Narxi: {price_fmt} so‘m ({q} dona = {tot_fmt} so‘m)")
            else:
                lines.append(f"💰 Narxi: {price_fmt} so‘m")
            if m.get("product") is not None:
                stk = self.stock.check_stock(m["product"], requested_qty=q)
                if stk.status in ("confirmed", "multi_supplier", "insufficient"):
                    lines.append(stk.customer_status_uz)
            return "\n".join(lines)

        header = f"📦 Rasmdagi mahsulot bo‘yicha mos variantlar ({detected_label}):\n" if detected_label else "📦 Rasmdagi mahsulot bo‘yicha mos variantlar:\n"
        lines = [header]
        for idx, m in enumerate(matches[:4], 1):
            price_uzs = int(m["price_uzs"])
            price_fmt = f"{price_uzs:,}".replace(",", " ")
            if q > 1:
                tot_fmt = f"{price_uzs * q:,}".replace(",", " ")
                lines.append(f"{idx}. {m['name']}\n   💰 {price_fmt} so‘m ({q} dona = {tot_fmt} so‘m)")
            else:
                lines.append(f"{idx}. {m['name']}\n   💰 {price_fmt} so‘m")
        return "\n".join(lines)

    def _process_photo_bytes(
        self,
        filename: str,
        raw_bytes: bytes,
        ext_res: Dict[str, Any],
        t0: float,
        session_id: str = "",
        customer_name: str = "",
        caption: str = "",
    ) -> Dict[str, Any]:
        """
        Process an uploaded JPG/PNG photo:
          1. Route to Smart Tender ONLY when image clearly contains a multi-item list (2+ explicit qty rows or Vision product_list).
          2. Otherwise treat as a product photo:
             a) Fast 0-token local match for clean unambiguous labels (Station Midi, crisp model stickers).
             b) Groq Vision (qwen/qwen3.8-27b) when available & local OCR didn't yield an exact match.
             c) Local OCR-repaired fallback (e.g. HBIOM -> H610M) strictly verified against catalog brand+category+model.
             d) Never quote wrong-category products or dump OCR box noise into Smart Tender.
        """
        ocr_lines = ext_res.get("lines") or []
        ocr_full_text = str(ext_res.get("text") or "").strip()
        req_qty, _ = extract_quantity(caption) if caption else (1, "")

        # 0) Holiday greeting photo with caption (0 AI tokens — never treat holiday card as hardware!)
        if caption:
            cap_hol = match_holiday_greeting(caption)
            if cap_hol is not None:
                h_key, h_reply = cap_hol
                ms = (time.perf_counter() - t0) * 1000.0
                self.zero_token.log_query("smart_document_holiday", used_ai=False, provider="holiday_caption", latency_ms=ms, session_id=session_id)
                return {
                    "ok": True,
                    "is_holiday": True,
                    "method": "holiday_caption",
                    "reason": f"holiday_{h_key}",
                    "reply": h_reply,
                }

        # 1) Explicit multi-row quantity list from local OCR -> Smart Tender (0 AI tokens)
        qty_row_re = re.compile(r"^\s*\d{1,3}\s*[xх×]\s+(?=\S)|\b\d{1,3}\s*(?:шт|dona|pcs|ta)\.?\s*$", re.I)
        qty_rows = [ln for ln in ocr_lines if qty_row_re.search(ln) and re.search(r"[a-zа-я]{3,}", ln, re.I)]
        if len(qty_rows) >= 2:
            tender_res = self.ai_switch.run_local("tender", self.tender.analyze_spec,
                "\n".join(qty_rows),
                title=f"Hujjat hisob-kitobi: {filename}",
                source_filename=filename,
                save=True,
            )
            if session_id:
                self.crm.record_proposal(session_id, f"Hujjat: {filename}", tender_res["total_uzs"], tender_res["items_count"])
            ms = (time.perf_counter() - t0) * 1000.0
            self.zero_token.log_query("smart_document", used_ai=False, provider=ext_res.get("method", "local_ocr"), latency_ms=ms, session_id=session_id)
            return {
                "ok": True,
                "method": ext_res.get("method", "local_ocr"),
                "extracted_lines": len(qty_rows),
                "tender": tender_res,
                "reply": self.tender.format_telegram_table(tender_res),
            }

        local_sig = extract_photo_signals_local(ocr_lines, caption=caption)

        # 1b) Holiday greeting postcard photo (OCR text on image, 0 AI tokens) — only when no hardware signals found
        has_hw_signal = bool(
            local_sig["is_station_midi"]
            or local_sig["brand"]
            or local_sig["category"]
            or local_sig["clean_codes"]
            or local_sig["repaired_codes"]
        )
        if not has_hw_signal:
            hol_hit = match_holiday_sticker_or_media(caption=caption, ocr_text=ocr_full_text)
            if hol_hit is None and raw_bytes:
                card_ocr = self.ai_switch.run_local("local_document", extract_holiday_ocr_text, raw_bytes, filename)
                if card_ocr:
                    hol_hit = match_holiday_sticker_or_media(caption=caption, ocr_text=card_ocr)
                    if not hol_hit:
                        # Dark labels and package photos often only work after inversion.
                        second = extract_photo_signals_local(card_ocr.splitlines(), caption=caption)
                        if second["clean_codes"] or second["is_station_midi"]:
                            local_sig = second
            if hol_hit is not None:
                h_key, h_reply = hol_hit
                ms = (time.perf_counter() - t0) * 1000.0
                self.zero_token.log_query("smart_document_holiday", used_ai=False, provider=ext_res.get("method", "local_ocr"), latency_ms=ms, session_id=session_id)
                return {
                    "ok": True,
                    "is_holiday": True,
                    "method": ext_res.get("method", "local_ocr"),
                    "reason": f"holiday_{h_key}",
                    "reply": h_reply,
                }

        # 2) Clean Station Midi shortcut (0 AI tokens)
        if local_sig["is_station_midi"]:
            ms = (time.perf_counter() - t0) * 1000.0
            self.zero_token.log_query("smart_document_photo", used_ai=False, provider="local_ocr_station", latency_ms=ms, session_id=session_id)
            return self._lookup_station_midi()

        # 3) Fast 0-token local match ONLY when local OCR extracted clean, un-repaired model code(s)
        if local_sig["clean_codes"]:
            clean_hits = self._match_photo_product_in_catalog(
                brand=local_sig["brand"],
                category=local_sig["category"],
                model_codes=local_sig["clean_codes"],
                submodel_tokens=local_sig["submodel_tokens"],
                ram_type=local_sig["ram_type"],
                capacity_gb=local_sig["capacity_gb"],
                raw_query=f"{local_sig['brand']} {' '.join(local_sig['clean_codes'])}".strip(),
            )
            if len(clean_hits) == 1:
                ms = (time.perf_counter() - t0) * 1000.0
                self.zero_token.log_query("smart_document_photo", used_ai=False, provider=ext_res.get("method", "local_ocr"), latency_ms=ms, session_id=session_id)
                return {
                    "ok": True,
                    "method": ext_res.get("method", "local_ocr"),
                    "reply": self._format_photo_matches_reply(clean_hits, qty=req_qty),
                }

        # 3b) Google Cloud Vision Web Detection + OCR (active on configured dates, e.g. Dec 31 - Jan 1)
        gv_summary = ""
        gv = analyze_image_google_vision(raw_bytes, caption=caption)
        if gv and gv.get("ok"):
            ms_gv = (time.perf_counter() - t0) * 1000.0
            gv_provider = str(gv.get("provider") or "google_cloud_vision")
            gv_kind = gv.get("kind")
            if gv_kind == "holiday" and gv.get("reply"):
                self.zero_token.log_query("smart_document_google_vision", used_ai=False, provider=gv_provider, latency_ms=ms_gv, session_id=session_id)
                return {
                    "ok": True,
                    "is_holiday": True,
                    "method": gv_provider,
                    "reason": f"holiday_{gv.get('holiday_key', 'general')}",
                    "google_best_guess": str(gv.get("best_guess") or ""),
                    "reply": str(gv["reply"]),
                }
            if gv_kind == "hardware":
                gv_sig = gv.get("signals") or {}
                if gv_sig.get("is_station_midi"):
                    self.zero_token.log_query("smart_document_google_vision", used_ai=False, provider=gv_provider, latency_ms=ms_gv, session_id=session_id)
                    return self._lookup_station_midi()
                gv_codes = list(gv_sig.get("clean_codes") or []) + [
                    c for c in (gv_sig.get("repaired_codes") or []) if c not in (gv_sig.get("clean_codes") or [])
                ]
                gv_brand = str(gv_sig.get("brand") or "").strip()
                gv_cat = str(gv_sig.get("category") or "").strip()
                if gv_codes or (gv_brand and gv_cat):
                    gv_hits = self._match_photo_product_in_catalog(
                        brand=gv_brand,
                        category=gv_cat,
                        model_codes=gv_codes,
                        submodel_tokens=list(gv_sig.get("submodel_tokens") or []),
                        ram_type=str(gv_sig.get("ram_type") or ""),
                        capacity_gb=int(gv_sig.get("capacity_gb") or 0),
                        raw_query=f"{gv_brand} {' '.join(gv_codes)} {gv.get('best_guess', '')}".strip(),
                    )
                    detected_gv = f"{gv_brand} {gv_codes[0]}".strip() if gv_codes else str(gv.get("best_guess") or gv_brand).strip()
                    if gv_hits:
                        self.zero_token.log_query("smart_document_google_vision", used_ai=False, provider=gv_provider, latency_ms=ms_gv, session_id=session_id)
                        return {
                            "ok": True,
                            "method": gv_provider,
                            "detected_product": detected_gv,
                            "google_best_guess": str(gv.get("best_guess") or ""),
                            "reply": self._format_photo_matches_reply(gv_hits, qty=req_qty, detected_label=detected_gv),
                        }
                    if gv_codes and gv_brand:
                        if session_id and detected_gv:
                            self.demand.record_missing_product(
                                query=detected_gv,
                                telegram_id=session_id,
                                customer_name=customer_name,
                                notify_consent=False,
                            )
                        return {
                            "ok": True,
                            "method": gv_provider,
                            "detected_product": detected_gv,
                            "google_best_guess": str(gv.get("best_guess") or ""),
                            "reply": f"📦 Rasmda aniqlandi: {detected_gv}\nKatalogda ushbu aniq model topilmadi. Boshqa o‘xshash variant kerak bo‘lsa yozing.",
                        }
            gv_summary = str(gv.get("summary") or gv.get("best_guess") or "").strip()

        # 4) Multimodal Groq Vision analysis (when GROQ_API_KEY is configured and AI budget or photo override allows)
        vis: Optional[Dict[str, Any]] = None
        photo_override = is_photo_vision_override_active()
        can_ai, _ = self.zero_token.can_use_ai()
        if can_ai or photo_override:
            vis = self.ai_switch.vision(analyze_product_image_groq, raw_bytes, caption=caption)
            if vis and vis.get("ok"):
                logger.info(
                    "Groq Vision photo result: type=%s holiday=%s lang=%s brand=%s model=%s cached=%s",
                    vis.get("image_type"),
                    vis.get("holiday_type"),
                    vis.get("language"),
                    vis.get("brand"),
                    vis.get("model"),
                    bool(vis.get("cached")),
                )
                ms_v = (time.perf_counter() - t0) * 1000.0
                in_t = int(vis.get("input_tokens") or 0)
                out_t = int(vis.get("output_tokens") or 0)
                est_cost = (in_t * 0.80 + out_t * 4.00) / 1_000_000.0
                self.zero_token.log_query(
                    "smart_document_vision",
                    used_ai=True,
                    provider=str(vis.get("provider") or "groq_vision"),
                    input_tokens=in_t,
                    output_tokens=out_t,
                    cost_usd=est_cost,
                    latency_ms=ms_v,
                    session_id=session_id,
                )

                img_type = vis.get("image_type")
                if img_type == "product_list" and len(vis.get("items") or []) >= 2:
                    items = list(vis["items"])
                    tender_res = self.ai_switch.run_local("tender", self.tender.analyze_spec,
                        "\n".join(items),
                        title=f"Hujjat hisob-kitobi: {filename}",
                        source_filename=filename,
                        save=True,
                    )
                    if session_id:
                        self.crm.record_proposal(session_id, f"Hujjat: {filename}", tender_res["total_uzs"], tender_res["items_count"])
                    return {
                        "ok": True,
                        "method": vis["provider"],
                        "extracted_lines": len(items),
                        "tender": tender_res,
                        "reply": self.tender.format_telegram_table(tender_res),
                    }

                if img_type == "holiday_greeting":
                    vis_text_hol = str(vis.get("visible_text") or "").strip()
                    vis_hol = match_holiday_sticker_or_media(caption=caption, ocr_text=vis_text_hol)
                    if vis_hol is not None:
                        h_key, h_reply = vis_hol
                    else:
                        h_key = str(vis.get("holiday_type") or "new_year").strip() or "new_year"
                        h_lang = str(vis.get("language") or "uz").strip() or "uz"
                        is_long_hol = len(vis_text_hol) >= 160 or len([ln for ln in vis_text_hol.splitlines() if ln.strip()]) >= 4
                        h_reply = _holiday_reply_for_key(h_key, h_lang, is_long=is_long_hol)
                    return {
                        "ok": True,
                        "is_holiday": True,
                        "method": vis["provider"],
                        "reason": f"holiday_{h_key}",
                        "reply": h_reply,
                    }

                if img_type == "not_hardware":
                    vis_hol = match_holiday_sticker_or_media(
                        caption=caption,
                        ocr_text=str(vis.get("visible_text") or ""),
                    )
                    if vis_hol is not None:
                        h_key, h_reply = vis_hol
                        return {
                            "ok": True,
                            "is_holiday": True,
                            "method": vis["provider"],
                            "reason": f"holiday_{h_key}",
                            "reply": h_reply,
                        }
                    scene = str(vis.get("scene_summary") or "").strip()
                    reason_str = "Rasmda kompyuter texnikasi yoki bayram tabrigi aniqlanmadi"
                    if scene:
                        reason_str += f" | Vision: {scene}"
                    return {
                        "ok": True,
                        "unrecognized_photo": True,
                        "needs_admin_review": True,
                        "notify_admin_reason": reason_str,
                        "method": vis["provider"],
                        "reply": "Rasmda kompyuter texnikasi yoki mahsulot modeli aniqlanmadi. Mahsulot qutisi yoki model yozuvini yuboring.",
                    }

                vis_brand = str(vis.get("brand") or "").strip() or local_sig["brand"]
                vis_cat = str(vis.get("category") or "").strip() or local_sig["category"]
                vis_model = str(vis.get("model") or "").strip()
                vis_variant = str(vis.get("variant") or "").strip()
                vis_full = str(vis.get("full_name") or "").strip()
                vis_text = str(vis.get("visible_text") or "").strip()
                vis_conf = str(vis.get("confidence") or "medium")

                # Station Midi via Vision
                station_re = r"(?:станция|station|stansiya)\s*[-–]?\s*(?:миди|midi)\b"
                if re.search(station_re, f"{vis_model} {vis_full} {vis_text}", re.I) and not re.search(
                    r"\b(?:мини|mini|макс|max|лайт|lite|дуо|duo)\b",
                    f"{vis_model} {vis_full}",
                    re.I,
                ):
                    return self._lookup_station_midi()

                if vis_conf == "low" or not vis_model:
                    hint = f"{vis_brand} qurilmasi. " if vis_brand else ""
                    return {
                        "ok": True,
                        "unrecognized_photo": not bool(vis_brand),
                        "needs_admin_review": True,
                        "notify_admin_reason": f"{vis_brand} aniq modeli tasdiqlanmadi" if vis_brand else "Rasmdagi mahsulot yoki model aniqlanmadi",
                        "method": vis["provider"],
                        "reply": hint + "Aniq modelni tasdiqlay olmadim. Model kodini yozing yoki quti/qurilmadagi model yozuvini yaqinroq suratga olib yuboring.",
                    }

                vis_signals = extract_photo_signals_local([vis_brand, vis_model, vis_variant, vis_full], caption=caption)
                vis_codes = extract_model_codes_from_text(f"{vis_model} {vis_full}") or vis_signals["clean_codes"] or vis_signals["repaired_codes"]
                vis_submodels = vis_signals["submodel_tokens"]
                vis_ram = vis_signals["ram_type"]
                vis_gb = vis_signals["capacity_gb"]

                hits = self._match_photo_product_in_catalog(
                    brand=vis_brand,
                    category=vis_cat,
                    model_codes=vis_codes,
                    submodel_tokens=vis_submodels,
                    ram_type=vis_ram,
                    capacity_gb=vis_gb,
                    raw_query=f"{vis_brand} {vis_model} {vis_variant}".strip(),
                )
                detected_display = vis_full or f"{vis_brand} {vis_model}".strip()
                if hits:
                    return {
                        "ok": True,
                        "method": vis["provider"],
                        "detected_product": detected_display,
                        "reply": self._format_photo_matches_reply(hits, qty=req_qty, detected_label=detected_display),
                    }

                # Product clearly read from photo, but exact model is not in catalog (never quote wrong products!)
                if session_id and detected_display:
                    self.demand.record_missing_product(
                        query=detected_display,
                        telegram_id=session_id,
                        customer_name=customer_name,
                        notify_consent=False,
                    )
                return {
                    "ok": True,
                    "method": vis["provider"],
                    "detected_product": detected_display,
                    "reply": f"📦 Rasmda aniqlandi: {detected_display}\nKatalogda ushbu aniq model topilmadi. Boshqa o‘xshash variant kerak bo‘lsa yozing.",
                }

        # 5) Offline / Vision-unavailable fallback: try local OCR signals including repaired motherboard chipsets (strict catalog verification!)
        all_local_codes = list(local_sig["clean_codes"]) + [c for c in local_sig["repaired_codes"] if c not in local_sig["clean_codes"]]
        if all_local_codes:
            local_hits = self._match_photo_product_in_catalog(
                brand=local_sig["brand"],
                category=local_sig["category"],
                model_codes=all_local_codes,
                submodel_tokens=local_sig["submodel_tokens"],
                ram_type=local_sig["ram_type"],
                capacity_gb=local_sig["capacity_gb"],
                raw_query=f"{local_sig['brand']} {' '.join(all_local_codes)}".strip(),
            )
            if local_hits:
                ms = (time.perf_counter() - t0) * 1000.0
                self.zero_token.log_query("smart_document_photo", used_ai=False, provider=ext_res.get("method", "local_ocr"), latency_ms=ms, session_id=session_id)
                detected_lbl = f"{local_sig['brand']} {all_local_codes[0]}".strip()
                return {
                    "ok": True,
                    "method": ext_res.get("method", "local_ocr"),
                    "reply": self._format_photo_matches_reply(local_hits, qty=req_qty, detected_label=detected_lbl),
                }

        gv_note = f" | Google taxmini: {gv_summary}" if gv_summary else ""
        if not ocr_lines:
            return {
                "ok": False,
                "unrecognized_photo": True,
                "needs_admin_review": True,
                "notify_admin_reason": "Rasmda tushunarli yozuv yoki mahsulot topilmadi" + gv_note,
                "error": "Rasmdagi model nomini o‘qiy olmadim. Qutidagi yozuvni yaqinroq suratga oling yoki modelni yozing.",
            }

        cat_noun = "ona platasi" if local_sig["category"] == "mb" else "qurilmasi"
        hint = f"{local_sig['brand']} {cat_noun}. " if local_sig["brand"] else ""
        has_brand_or_cat = bool(local_sig["brand"] or local_sig["category"])
        return {
            "ok": True,
            "unrecognized_photo": not has_brand_or_cat,
            "needs_admin_review": True,
            "notify_admin_reason": (
                (f"{local_sig['brand']} aniq modeli tasdiqlanmadi" if local_sig["brand"] else "Rasmda texnika modeli yoki bayram tabrigi aniqlanmadi")
                + gv_note
            ),
            "method": ext_res.get("method", "local_ocr"),
            "reply": hint + "Aniq modelni tasdiqlay olmadim. Model kodini yozing yoki quti/qurilmadagi model yozuvini yaqinroq suratga olib yuboring.",
        }

    def process_document_bytes(
        self,
        filename: str,
        raw_bytes: bytes,
        session_id: str = "",
        customer_name: str = "",
        caption: str = "",
    ) -> Dict[str, Any]:
        """Process uploaded JPG/PNG/PDF/DOCX/XLS/XLSX/CSV/TXT -> Product Photo match or Smart Tender quote in so'm."""
        t0 = time.perf_counter()
        sec_ok, sec_ext, sec_err = validate_document_security(filename, raw_bytes)
        if not sec_ok:
            return {"ok": False, "error": sec_err}

        if sec_ext in {"jpg", "jpeg", "png"}:
            from v6.daily_sales import claim_photo
            if not claim_photo(self.db):
                return {"ok": False, "unrecognized_photo": True,
                        "error": "Kunlik rasm limiti tugadi. Modelni matn orqali yuboring."}
            db = getattr(self, "photo_cards", None)
            if db and not caption:
                from zero_token_search import format_product_caption
                import hashlib
                hit = db.by_verified_digest(hashlib.sha256(raw_bytes).hexdigest())
                if hit:
                    return {"ok": True, "method": "local_verified_image",
                            "reply": format_product_caption(hit)}
        ext_res = self.ai_switch.run_local("local_document", extract_text_local, filename, raw_bytes)
        if sec_ext in {"jpg", "jpeg", "png"}:
            # Even if local OCR fails (e.g. Tesseract missing/timeout), still allow Groq Vision to inspect the photo!
            if not ext_res.get("ok"):
                ext_res = {"ok": True, "ext": sec_ext, "method": "ocr_unavailable", "text": "", "lines": []}
            return self._process_photo_bytes(
                filename=filename,
                raw_bytes=raw_bytes,
                ext_res=ext_res,
                t0=t0,
                session_id=session_id,
                customer_name=customer_name,
                caption=caption,
            )

        if not ext_res.get("ok"):
            return {"ok": False, "error": ext_res.get("error", "Faylni o'qib bo'lmadi")}

        cand_lines = extract_hardware_candidate_lines(ext_res["lines"])
        if not cand_lines:
            return {
                "ok": False,
                "error": "Hujjatdan mahsulot ro'yxati topilmadi. Iltimos, aniqroq fayl yoki matn yuboring.",
                "method": ext_res["method"],
            }

        tender_res = self.ai_switch.run_local("tender", self.tender.analyze_spec,
            "\n".join(cand_lines),
            title=f"Hujjat hisob-kitobi: {filename}",
            source_filename=filename,
            save=True,
        )
        if session_id:
            self.crm.record_proposal(session_id, f"Hujjat: {filename}", tender_res["total_uzs"], tender_res["items_count"])
        ms = (time.perf_counter() - t0) * 1000.0
        self.zero_token.log_query("smart_document", used_ai=False, provider=ext_res["method"], latency_ms=ms, session_id=session_id)
        return {
            "ok": True,
            "method": ext_res["method"],
            "extracted_lines": len(cand_lines),
            "tender": tender_res,
            "reply": self.tender.format_telegram_table(tender_res),
        }

    def ingest_r23_bytes(self, raw_bytes: bytes, filename: str = "r23.xlsx", file_date: str = "") -> Dict[str, Any]:
        """Parse & ingest an R23 supplier price list with SHA-256 duplicate protection."""
        dup = self.price_monitor.is_duplicate_file("R23", raw_bytes)
        if dup is not None:
            return {"ok": True, "duplicate": True, "supplier": "R23", "previous_upload": dup}
        items = parse_r23_price_file(raw_bytes, filename=filename, file_date=file_date)
        if not items:
            return {"ok": False, "error": "R23 faylidan narxli mahsulotlar topilmadi"}
        self.store.set_source_products("r23", items, time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()))
        mon = self.price_monitor.ingest_supplier_snapshot("R23", items, filename=filename, raw_bytes=raw_bytes)
        restock = self.demand.check_restock_matches()
        return {"ok": True, "parsed_count": len(items), "monitor": mon, "restock_matches": restock}

    def get_dashboard_overview(self, tg_connected: bool = False) -> Dict[str, Any]:
        """Complete 15-KPI dashboard payload for DELCOM PRO Admin Panel."""
        crm_kpis = self.crm.dashboard_kpis()
        ai_stats = self.zero_token.get_usage_stats()
        prof_today = self.store.get_profit_summary()
        health = self.healing.health_report(
            tg_connected=tg_connected,
            catalog_counts=self.store.counts(),
            ai_status=ai_stats["limits"],
        )
        demand_sum = self.demand.get_summary()
        cards_count = len(self.marketing.list_cards(limit=300))
        mon = self.price_monitor.get_monitor_dashboard(limit=10)

        # Most requested products across CRM customers
        req_counts: Dict[str, int] = {}
        for c in self.crm.list_customers(limit=300):
            for rp in c.get("requested_products") or []:
                key = str(rp).strip()[:60]
                if key:
                    req_counts[key] = req_counts.get(key, 0) + 1
        top_requested = sorted(
            [{"query": k, "count": v} for k, v in req_counts.items()],
            key=lambda x: -x["count"],
        )[:10]

        return {
            "product_name": __product_name__,
            "today_customers": crm_kpis["today_customers"],
            "total_customers": crm_kpis["total_customers"],
            "today_requests": ai_stats["today_requests"],
            "calculated_builds_today": prof_today.get("quotes_count", 0),
            "confirmed_orders_count": crm_kpis["confirmed_orders_count"],
            "potential_orders_count": crm_kpis["potential_orders_count"],
            "confirmed_sales_uzs": crm_kpis["confirmed_sales_uzs"],
            "potential_sales_uzs": max(crm_kpis["potential_sales_uzs"], int(prof_today.get("sell_uzs", 0))),
            "real_profit_uzs": crm_kpis["real_profit_uzs"],
            "potential_profit_uzs": int(prof_today.get("profit_uzs", 0)),
            "top_requested_products": top_requested,
            "top_sold_products": crm_kpis["top_sold_products"],
            "updated_pricelists": mon["recent_uploads"][:5],
            "ready_cards_count": cards_count,
            "zero_token_requests_today": ai_stats["today_zero_token"],
            "zero_token_pct_today": ai_stats["today_zero_token_pct"],
            "ai_tokens_today": ai_stats["today_tokens"],
            "ai_tokens_month": ai_stats["month_tokens"],
            "ai_cost_today_usd": ai_stats["today_cost_usd"],
            "ai_cost_month_usd": ai_stats["month_cost_usd"],
            "avg_latency_ms": ai_stats["today_avg_latency_ms"],
            "open_demand_count": demand_sum["open_count"],
            "total_catalog_products": self.store.counts().get("total", 0),
            "unified_products_count": mon["total_unified_products"],
            "server_health": health,
            "voice_status": self.voice.status(),
            "freshness": self.store.freshness_report(),
        }
