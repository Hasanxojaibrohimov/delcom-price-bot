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
    extract_quantity,
    format_int,
    parse_component_line,
    strip_supplier_artifacts,
)
from pc_builder import PCBuildResult, format_customer_build
from v6.crm import MiniCRM, extract_phone_if_provided
from v6.db import V6Database
from v6.price_monitor import SmartPriceMonitor, parse_r23_price_file
from v6.self_healing import SelfHealingManager
from v6.smart_demand import SmartDemandTracker
from v6.smart_document import extract_hardware_candidate_lines, extract_text_local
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
        self.voice = SmartVoiceEngine()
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

    def process_document_bytes(
        self,
        filename: str,
        raw_bytes: bytes,
        session_id: str = "",
        customer_name: str = "",
    ) -> Dict[str, Any]:
        """Process uploaded JPG/PNG/PDF/DOCX/XLS/XLSX/CSV/TXT locally -> Smart Tender quote in so'm."""
        t0 = time.perf_counter()
        ext_res = extract_text_local(filename, raw_bytes)
        if not ext_res.get("ok"):
            return {"ok": False, "error": ext_res.get("error", "Faylni o'qib bo'lmadi")}

        cand_lines = extract_hardware_candidate_lines(ext_res["lines"])
        if ext_res.get("ext") in {"jpg", "jpeg", "png"}:
            label = " ".join(ext_res["lines"]).strip()
            from .parts_photo import parts_reply
            parts = parts_reply(ext_res["lines"])
            if not cand_lines and not parts:
                return {"try_handwriting": True, "ok": False, "error": "Rasmdagi model nomini o‘qiy olmadim. Qutidagi yozuvni yaqinroq suratga oling yoki modelni yozing."}

            # A short packaging label may be repeated on several boxes.
            station = r"(?:станция|station|stansiya)\s*[-–]?\s*(?:миди|midi)\b"
            if len(label) < 160 and re.search(station, label, re.I) and not re.search(r"\b(?:мини|mini|макс|max|лайт|lite|дуо|duo)\b", label, re.I):
                title = "Yandex Station Midi (Яндекс Станция Миди)"
                for query in ("yandex station midi", "яндекс станция миди", "станция миди"):
                    hits = [row for row in self.store.search_public(query, limit=10)
                            if re.search(station, row["name"], re.I)
                            and not re.search(r"\b(?:чехол|подставка|крепление|кабель|case|stand|adapter|адаптер)\b", row["name"], re.I)]
                    if len(hits) == 1:
                        return {"ok": True, "reply": f"🔊 {hits[0]['name']}\nNarxi: {hits[0]['price_uzs']:,} so‘m".replace(",", " ")}
                    if hits:
                        return {"ok": True, "reply": f"🔊 {title}\nAniq variantni topish uchun qutidagi model kodini yuboring."}
                return {"ok": True, "reply": f"🔊 {title}\nKatalogda aniq mos narx topilmadi."}

            # Only route photos to tender analysis when multiple rows have explicit quantities.
            qty = re.compile(r"^\s*\d{1,3}\s*[xх×]\s+(?=\S)|\b\d{1,3}\s*(?:шт|dona|pcs|ta)\.?\s*$", re.I)
            rows = [line for line in cand_lines if qty.search(line) and re.search(r"[a-zа-я]{3,}", line, re.I)]
            if len(rows) >= 2:
                cand_lines = rows
            else:
                if parts:
                    return {"ok": True, "reply": parts, "try_handwriting": True}
                # Ignore keypad digits, dates and display captions. Never quote fuzzy matches.
                grandstream = bool(re.search(r"\bgrand\s*stream\b", label, re.I))
                codes = set(re.findall(r"\b(?:[A-Z]{2,6}-?|(?:GXP|GRP|GXV|DP|WP) )\d{3,6}[A-Z]{0,3}\b", label.upper()))
                if len(codes) == 1:
                    code = codes.pop()
                    prefix, suffix = re.fullmatch(r"([A-Z]+)[- ]?(\d+[A-Z]*)", code).groups()
                    pattern = re.compile(r"\b" + prefix + r"[- ]?" + suffix + r"\b", re.I)
                    hits = [row for row in self.store.search_public(prefix + suffix, limit=10)
                            if pattern.search(row["name"])
                            and (not grandstream or re.search(r"grand\s*stream", row["name"], re.I))
                            and not re.search(r"\b(?:adapter|адаптер|case|кабель|cable|stand|чехол|крепление)\b", row["name"], re.I)]
                    if len(hits) == 1 and hits[0].get("price_uzs", 0) > 0:
                        price = f"{hits[0]['price_uzs']:,}".replace(",", " ")
                        return {"ok": True, "reply": f"{hits[0]['name']}\nNarxi: {price} so‘m"}
                hint = "Grandstream qurilmasi. " if grandstream else ""
                return {"try_handwriting": True, "ok": True, "reply": hint + "Aniq modelni tasdiqlay olmadim. Model kodini yozing yoki qurilma tagidagi Model yozuvini yaqinroq suratga olib yuboring."}
        if not cand_lines:
            return {
                "ok": False,
                "error": "Hujjatdan mahsulot ro'yxati topilmadi. Iltimos, aniqroq fayl yoki matn yuboring.",
                "method": ext_res["method"],
            }

        tender_res = self.tender.analyze_spec(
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
            "product_name": "AIDelcom V6 — SMART SALES PRO",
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
