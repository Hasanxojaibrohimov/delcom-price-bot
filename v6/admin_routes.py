"""
DELCOM PRO — Complete Admin & Public V6 HTTP API Routes (aiohttp).

Registers all V6 endpoints cleanly onto the existing aiohttp application:
  - /api/v6/admin/dashboard           (All 15 Dashboard KPIs)
  - /api/v6/admin/price-monitor       (Arzonlashgan, qimmatlashgan, yangi, tugagan, best buys)
  - /api/v6/admin/upload-pricelist    (Upload Delcom/Age/FortPro/R23 with SHA-256 dedup)
  - /api/v6/admin/profit/config       (GET/PATCH Smart Profit global config)
  - /api/v6/admin/profit/rules        (GET/POST/DELETE category/brand/product/customer markups)
  - /api/v6/admin/crm/customers       (GET/PATCH/DELETE + purge expired)
  - /api/v6/admin/crm/orders          (GET/POST/PATCH 7-stage orders)
  - /api/v6/admin/demand              (GET Smart Demand + trigger restock match)
  - /api/v6/admin/sales/rules         (GET/POST Smart Sales cross-sell rules)
  - /api/v6/admin/tenders             (GET/POST analyze spec or uploaded doc)
  - /api/v6/admin/tenders/{id}/export/{fmt}  (Download xlsx / docx / pdf proposal)
  - /api/v6/admin/cards               (GET list / POST generate batch / GET image PNG)
  - /api/v6/admin/marketing/drafts    (GET/POST create / POST approve / POST reject / POST publish)
  - /api/v6/admin/marketing/export/{kind} (wholesale_xlsx / illustrated_xlsx)
  - /api/v6/admin/system/health       (Self-Healing health + AI limits + Voice status)
  - /api/v6/admin/system/ai-limits    (GET/PATCH Zero Token Engine daily/monthly limits)
  - /api/v6/admin/system/backups      (GET list / POST create / POST rollback)
  - /api/v6/admin/system/logs         (GET error/system logs)
  - /api/v1/document                  (Public Smart Document quote upload)
  - /api/v1/voice                     (Public Smart Voice quote upload)
"""

from __future__ import annotations

import base64
import os
import time
from datetime import datetime
from typing import Any, Callable, Dict, Optional

from aiohttp import web

from catalog import extract_iso_date, extract_xlsx_date, parse_age_xlsx, parse_fortpro_csv
from miniapp_routes import MiniAppContext
from v6.engine import AIDelcomV6Engine


def _safe_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


async def _safe_json(req: web.Request) -> Optional[Dict[str, Any]]:
    try:
        body = await req.json()
        return body if isinstance(body, dict) else None
    except Exception:
        return None


def register_v6_routes(
    app: web.Application,
    v6: AIDelcomV6Engine,
    miniapp_ctx: MiniAppContext,
    is_tg_connected: Callable[[], bool],
    publish_channel_cb: Optional[Any] = None,
    build_info_cb: Optional[Callable[[], dict]] = None,
    telegram_selftest_cb: Optional[Any] = None,
    health_extra_cb: Optional[Callable[[], dict]] = None,
) -> None:
    _last_selftest_ts = {"ts": 0.0}

    def _auth(req: web.Request) -> bool:
        return miniapp_ctx.check_admin_auth(req)

    # 1. Dashboard (All 15 KPIs)
    async def api_dashboard(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        data = v6.get_dashboard_overview(tg_connected=is_tg_connected())
        if build_info_cb is not None:
            data["build_info"] = build_info_cb()
        return web.json_response({"ok": True, **data})

    # 2. Smart Price Monitor & Suppliers
    async def api_price_monitor(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        limit = max(1, min(200, _safe_int(req.query.get("limit"), 40) or 40))
        return web.json_response({"ok": True, **v6.price_monitor.get_monitor_dashboard(limit=limit)})

    async def api_upload_pricelist(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await _safe_json(req)
        if body is None:
            return web.json_response({"ok": False, "error": "JSON formati noto'g'ri"}, status=400)
        supplier = str(body.get("supplier") or "R23").strip()
        filename = str(body.get("filename") or "pricelist.xlsx").strip()
        b64 = str(body.get("content_b64") or "").strip()
        if not b64:
            return web.json_response({"ok": False, "error": "Fayl tarkibi (content_b64) bo'sh"}, status=400)
        try:
            raw = base64.b64decode(b64)
        except Exception:
            return web.json_response({"ok": False, "error": "Base64 noto'g'ri"}, status=400)

        today = datetime.now().strftime("%Y-%m-%d")
        sup_low = supplier.lower()
        if sup_low == "r23":
            res = v6.ingest_r23_bytes(raw, filename=filename, file_date=today)
            miniapp_ctx.bump_version()
            return web.json_response(res)
        if "fortpro" in sup_low:
            dup = v6.price_monitor.is_duplicate_file("FortPro", raw)
            if dup:
                return web.json_response({"ok": True, "duplicate": True, "supplier": "FortPro", "previous_upload": dup})
            items = parse_fortpro_csv(raw, file_date=today)
            v6.store.set_source_products("fortpro", items, today)
            mon = v6.price_monitor.ingest_supplier_snapshot("FortPro", items, filename=filename, raw_bytes=raw)
            restock = v6.demand.check_restock_matches()
            miniapp_ctx.bump_version()
            return web.json_response({"ok": True, "parsed_count": len(items), "monitor": mon, "restock_matches": restock})
        if "age" in sup_low:
            dup = v6.price_monitor.is_duplicate_file("Age Computers", raw)
            if dup:
                return web.json_response({"ok": True, "duplicate": True, "supplier": "Age Computers", "previous_upload": dup})
            age_dt = extract_iso_date(filename) or extract_xlsx_date(raw) or today
            items = parse_age_xlsx(raw, file_date=age_dt)
            v6.store.set_source_products("age_xlsx", items, today)
            mon = v6.price_monitor.ingest_supplier_snapshot("Age Computers", items, filename=filename, raw_bytes=raw)
            restock = v6.demand.check_restock_matches()
            miniapp_ctx.bump_version()
            return web.json_response({"ok": True, "parsed_count": len(items), "detected_date": age_dt, "monitor": mon, "restock_matches": restock})

        # Generic Delcom / custom Excel/CSV via universal parser
        from v6.price_monitor import parse_r23_price_file

        dup = v6.price_monitor.is_duplicate_file(supplier, raw)
        if dup:
            return web.json_response({"ok": True, "duplicate": True, "supplier": supplier, "previous_upload": dup})
        items = parse_r23_price_file(raw, filename=filename, file_date=today)
        for it in items:
            it.source = supplier
        store_key = "delcom" if "delcom" in sup_low else "r23"
        v6.store.set_source_products(store_key, items, today)
        mon = v6.price_monitor.ingest_supplier_snapshot(supplier, items, filename=filename, raw_bytes=raw)
        restock = v6.demand.check_restock_matches()
        miniapp_ctx.bump_version()
        return web.json_response({"ok": True, "parsed_count": len(items), "monitor": mon, "restock_matches": restock})

    # 3. Smart Profit Rules & Config
    async def api_profit_get(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        return web.json_response(
            {
                "ok": True,
                "config": v6.profit.get_config(),
                "rules": v6.profit.list_rules(),
                "profit_today": v6.store.get_profit_summary(),
                "crm_kpis": v6.crm.dashboard_kpis(),
            }
        )

    async def api_profit_update_config(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await req.json()
        cfg = v6.profit.update_config(body)
        # Keep CatalogStore synced immediately
        if "usd_rate" in body and float(body["usd_rate"]) > 1000:
            v6.store.usd_rate = float(body["usd_rate"])
        if "retail_markup_pct" in body:
            v6.store.markup_percent = float(body["retail_markup_pct"])
        if "markup_mode" in body:
            v6.store.markup_mode = "fixed" if body["markup_mode"] == "fixed_usd" else "percent"
        v6.store.save_state()
        miniapp_ctx.bump_version()
        return web.json_response({"ok": True, "config": cfg})

    async def api_profit_upsert_rule(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await req.json()
        try:
            rule = v6.profit.upsert_rule(
                scope_type=str(body.get("scope_type") or ""),
                scope_key=str(body.get("scope_key") or ""),
                markup_mode=str(body.get("markup_mode") or "percent"),
                markup_value=float(body.get("markup_value") or 0),
                wholesale_value=body.get("wholesale_value"),
                min_profit_pct=body.get("min_profit_pct"),
                min_profit_uzs=body.get("min_profit_uzs"),
                max_discount_pct=body.get("max_discount_pct"),
            )
        except Exception as exc:
            return web.json_response({"ok": False, "error": str(exc)}, status=400)
        miniapp_ctx.bump_version()
        return web.json_response({"ok": True, "rule": rule}, status=201)

    async def api_profit_delete_rule(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        ok = v6.profit.delete_rule(int(req.match_info["id"]))
        miniapp_ctx.bump_version()
        return web.json_response({"ok": ok})

    # 4. Mini CRM (Customers & 7-Stage Orders)
    async def api_crm_customers(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        cat = (req.query.get("category") or "").strip() or None
        q = (req.query.get("q") or "").strip()
        return web.json_response({"ok": True, "customers": v6.crm.list_customers(category=cat, q=q)})

    async def api_crm_update_customer(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        tid = req.match_info["id"]
        body = await req.json()
        updated = v6.crm.update_customer(tid, body)
        if not updated:
            return web.json_response({"ok": False, "error": "Mijoz topilmadi"}, status=404)
        return web.json_response({"ok": True, "customer": updated})

    async def api_crm_delete_customer(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        res = v6.crm.delete_customer_data(req.match_info["id"])
        return web.json_response(res)

    async def api_crm_orders(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        st = (req.query.get("status") or "").strip() or None
        return web.json_response({"ok": True, "orders": v6.crm.list_orders(status=st)})

    async def api_crm_create_order(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await req.json()
        order = v6.crm.create_order(
            telegram_id=str(body.get("telegram_id") or ""),
            customer_name=str(body.get("customer_name") or "Mijoz"),
            items=body.get("items") or [],
            sell_uzs=int(body.get("sell_uzs") or 0),
            cost_uzs=int(body.get("cost_uzs") or 0),
            discount_uzs=int(body.get("discount_uzs") or 0),
            phone=str(body.get("phone") or ""),
            status=str(body.get("status") or "yangi"),
            customer_confirmed=bool(body.get("customer_confirmed", False)),
            source=str(body.get("source") or "admin"),
            note=str(body.get("note") or ""),
        )
        return web.json_response({"ok": True, "order": order}, status=201)

    async def api_crm_update_order(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        oid = int(req.match_info["id"])
        body = await req.json()
        updated = v6.crm.update_order_status(
            oid,
            str(body.get("status") or ""),
            customer_confirmed=body.get("customer_confirmed"),
        )
        if not updated:
            return web.json_response({"ok": False, "error": "Buyurtma yoki holat noto'g'ri"}, status=400)
        return web.json_response({"ok": True, "order": updated})

    # 5. Smart Demand & Smart Sales
    async def api_demand_get(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        return web.json_response({"ok": True, **v6.demand.get_summary(), "all": v6.demand.list_demands()})

    async def api_demand_check(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        matches = v6.demand.check_restock_matches()
        return web.json_response({"ok": True, "matched": matches})

    async def api_sales_rules(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if req.method == "POST":
            body = await req.json()
            rule = v6.sales.upsert_rule(
                source_category=str(body.get("source_category") or ""),
                target_keywords=list(body.get("target_keywords") or []),
                label_uz=str(body.get("label_uz") or ""),
                enabled=bool(body.get("enabled", True)),
            )
            return web.json_response({"ok": True, "rule": rule})
        return web.json_response({"ok": True, "rules": v6.sales.list_rules()})

    # 6. Smart Tender & Document Analysis + Exports
    async def api_tenders_list(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        return web.json_response({"ok": True, "tenders": v6.tender.list_tenders()})

    async def api_tender_analyze(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await _safe_json(req)
        if body is None:
            return web.json_response({"ok": False, "error": "JSON formati noto'g'ri"}, status=400)
        title = str(body.get("title") or "Tender texnik topshirig'i").strip()
        if body.get("content_b64") and body.get("filename"):
            try:
                raw = base64.b64decode(body["content_b64"])
            except Exception:
                return web.json_response({"ok": False, "error": "Base64 noto'g'ri"}, status=400)
            doc_res = v6.process_document_bytes(str(body["filename"]), raw)
            if not doc_res.get("ok"):
                return web.json_response(doc_res, status=400)
            return web.json_response({"ok": True, "tender": doc_res["tender"], "method": doc_res["method"]})
        raw_text = str(body.get("text") or "").strip()
        if not raw_text:
            return web.json_response({"ok": False, "error": "Texnik topshiriq matni bo'sh"}, status=400)
        res = v6.tender.analyze_spec(raw_text, title=title, save=True)
        return web.json_response({"ok": True, "tender": res})

    async def api_tender_detail(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        tid = _safe_int(req.match_info.get("id"))
        if tid is None:
            return web.json_response({"ok": False, "error": "Tender ID noto'g'ri"}, status=400)
        t = v6.tender.get_tender(tid)
        if not t:
            return web.json_response({"ok": False, "error": "Tender topilmadi"}, status=404)
        return web.json_response({"ok": True, "tender": t})

    async def api_tender_export(req: web.Request) -> web.StreamResponse:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        tid = _safe_int(req.match_info.get("id"))
        if tid is None:
            return web.json_response({"ok": False, "error": "Tender ID noto'g'ri"}, status=400)
        fmt = req.match_info["fmt"].lower()
        t = v6.tender.get_tender(tid)
        if not t:
            return web.json_response({"ok": False, "error": "Tender topilmadi"}, status=404)
        if fmt == "xlsx":
            data = v6.tender.export_excel(t)
            ctype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        elif fmt == "docx":
            data = v6.tender.export_docx(t)
            ctype = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        elif fmt == "pdf":
            data = v6.tender.export_pdf(t)
            ctype = "application/pdf"
        else:
            return web.json_response({"ok": False, "error": "Format xlsx/docx/pdf bo'lishi kerak"}, status=400)
        return web.Response(
            body=data,
            content_type=ctype,
            headers={"Content-Disposition": f'attachment; filename="delcom_tender_{tid}.{fmt}"'},
        )

    # 7. Product Cards & Smart Marketing
    async def api_cards_list(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        return web.json_response({"ok": True, "cards": v6.marketing.list_cards(limit=120)})

    async def api_cards_generate(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await req.json()
        lim = max(1, min(50, int(body.get("limit") or 12)))
        cards = v6.marketing.generate_batch_cards(limit=lim)
        return web.json_response({"ok": True, "generated": len(cards), "cards": cards})

    async def api_card_image(req: web.Request) -> web.StreamResponse:
        pid = req.match_info["id"]
        card = v6.marketing.get_card(pid)
        if not card or not os.path.exists(card["card_path"]):
            return web.json_response({"ok": False, "error": "Card topilmadi"}, status=404)
        return web.FileResponse(card["card_path"])

    async def api_marketing_drafts(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if req.method == "POST":
            body = await req.json()
            draft = v6.marketing.create_telegram_post_draft(
                kind=str(body.get("kind") or "new_arrivals"),
                title=str(body.get("title") or ""),
                promo_note=str(body.get("promo_note") or ""),
            )
            return web.json_response({"ok": True, "draft": draft}, status=201)
        return web.json_response({"ok": True, "drafts": v6.marketing.list_drafts()})

    async def api_marketing_approve(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        d = v6.marketing.approve_draft(int(req.match_info["id"]))
        if not d:
            return web.json_response({"ok": False, "error": "Draft topilmadi"}, status=404)
        return web.json_response({"ok": True, "draft": d})

    async def api_marketing_reject(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        d = v6.marketing.reject_draft(int(req.match_info["id"]))
        return web.json_response({"ok": bool(d), "draft": d})

    async def api_marketing_publish(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        res = await v6.marketing.publish_approved_draft(int(req.match_info["id"]), publish_callback=publish_channel_cb)
        return web.json_response(res, status=200 if res.get("ok") else 400)

    async def api_marketing_export(req: web.Request) -> web.StreamResponse:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        kind = req.match_info["kind"].lower()
        if kind == "wholesale_xlsx":
            data = v6.marketing.export_wholesale_excel()
            fname = "delcom_ulgurji_prays.xlsx"
        elif kind == "illustrated_xlsx":
            data = v6.marketing.export_illustrated_excel_catalog(limit=25)
            fname = "delcom_rasmli_katalog.xlsx"
        else:
            return web.json_response({"ok": False, "error": "Noto'g'ri export turi"}, status=400)
        return web.Response(
            body=data,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    # 8. Self-Healing, Backups, Rollback, Logs, Zero Token Engine Limits
    async def api_system_health(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        ai_stats = v6.zero_token.get_usage_stats()
        extra = health_extra_cb() if health_extra_cb is not None else {}
        return web.json_response(
            {
                "ok": True,
                "health": v6.healing.health_report(
                    tg_connected=is_tg_connected(),
                    catalog_counts=v6.store.counts(),
                    ai_status=ai_stats["limits"],
                ),
                "ai_stats": ai_stats,
                "voice": v6.voice.status(),
                **extra,
            }
        )

    async def api_ai_limits(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if req.method == "PATCH":
            body = await req.json()
            return web.json_response({"ok": True, "limits": v6.zero_token.update_limits(body)})
        return web.json_response({"ok": True, "limits": v6.zero_token.get_limits(), "stats": v6.zero_token.get_usage_stats()})

    async def api_backups(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if req.method == "POST":
            body = await req.json() if req.can_read_body else {}
            b = v6.healing.create_backup(note=str((body or {}).get("note") or "manual_admin"))
            return web.json_response({"ok": True, "backup": b}, status=201)
        return web.json_response({"ok": True, "backups": v6.healing.list_backups()})

    async def api_rollback(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        body = await req.json()
        res = v6.healing.rollback_backup(str(body.get("backup_id") or ""))
        return web.json_response(res, status=200 if res.get("ok") else 400)

    async def api_logs(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        lvl = (req.query.get("level") or "").strip() or None
        lim = int(req.query.get("limit") or 100)
        return web.json_response({"ok": True, "logs": v6.healing.get_logs(level=lvl, limit=lim)})

    async def api_telegram_selftest(req: web.Request) -> web.Response:
        if not _auth(req):
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=401)
        if telegram_selftest_cb is None:
            return web.json_response({"ok": False, "error": "Telegram selftest callback ulanmagan"}, status=503)
        try:
            body = await req.json() if req.can_read_body else {}
        except Exception:
            body = {}
        send_tg = bool((body or {}).get("send_telegram", True))
        test_card_q = str((body or {}).get("test_card_query") or "").strip()
        if send_tg:
            now = time.time()
            if now - _last_selftest_ts["ts"] < 30.0:
                return web.json_response(
                    {"ok": False, "error": "Tez-tez so'rov yuborildi (30 soniya kuting)"},
                    status=429,
                )
            _last_selftest_ts["ts"] = now
        res = await telegram_selftest_cb(send_telegram=send_tg, test_card_query=test_card_q)
        return web.json_response(res)

    # 9. Public V1 Smart Document & Smart Voice endpoints
    async def api_v1_document(req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except Exception:
            return web.json_response({"ok": False, "error": "JSON formati noto'g'ri"}, status=400)
        fname = str((body or {}).get("filename") or "request.txt").strip()
        b64 = str((body or {}).get("content_b64") or "").strip()
        sid = str((body or {}).get("session_id") or "").strip()
        if not b64:
            return web.json_response({"ok": False, "error": "content_b64 bo'sh"}, status=400)
        try:
            raw = base64.b64decode(b64)
        except Exception:
            return web.json_response({"ok": False, "error": "Base64 noto'g'ri"}, status=400)
        res = v6.process_document_bytes(fname, raw, session_id=sid)
        return web.json_response(res, status=200 if res.get("ok") else 400)

    async def api_v1_voice(req: web.Request) -> web.Response:
        fname = "voice.ogg"
        sid = ""
        raw = b""
        ctype = (req.content_type or "").lower()
        if "multipart/" in ctype:
            reader = await req.multipart()
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name == "session_id":
                    sid = (await part.text()).strip()
                elif part.name in ("file", "voice", "audio") or part.filename:
                    fname = part.filename or fname
                    raw = await part.read(decode=False)
        else:
            try:
                body = await req.json()
            except Exception:
                return web.json_response({"ok": False, "error": "JSON formati noto'g'ri"}, status=400)
            fname = str((body or {}).get("filename") or "voice.ogg").strip()
            b64 = str((body or {}).get("content_b64") or "").strip()
            sid = str((body or {}).get("session_id") or "").strip()
            if not b64:
                return web.json_response({"ok": False, "error": "content_b64 bo'sh"}, status=400)
            try:
                raw = base64.b64decode(b64)
            except Exception:
                return web.json_response({"ok": False, "error": "Base64 noto'g'ri"}, status=400)

        if not raw:
            return web.json_response({"ok": False, "error": "Audio fayl bo'sh"}, status=400)

        tr = await v6.voice.transcribe_bytes(raw, filename=fname)
        if not tr.get("ok"):
            return web.json_response(tr, status=200)

        transcript = str(tr["text"]).strip()
        card_info: Dict[str, Any] = {}
        q_res: Dict[str, Any] = {}

        # Route through unified Smart Search: Zero-Token single-product card first, then V6 Catalog/PC Builder
        zs = getattr(miniapp_ctx, "zero_search", None) if miniapp_ctx is not None else None
        if zs is not None:
            zt = zs.process_message(transcript, session_id=sid, include_admin=False, is_bot_api=True)
            if zt.mode in ("single_card", "priced_card") and zt.product:
                card_info = {
                    "mode": zt.mode,
                    "product_id": zt.product.get("product_id"),
                    "display_name": zt.product.get("display_name"),
                    "price_uzs": zs.get_live_price_uzs(zt.product),
                    "has_verified_card": bool(zt.has_verified_card),
                }
                q_res = {
                    "should_reply": True,
                    "matches_count": 1,
                    "router_level": 0,
                    "router_provider": "zero_token_cards",
                    "reply": zt.caption,
                }
            elif zt.mode == "disambiguate" and zt.text_reply:
                card_info = {"mode": "disambiguate", "candidates_count": len(zt.candidates)}
                q_res = {
                    "should_reply": True,
                    "matches_count": len(zt.candidates),
                    "router_level": 0,
                    "router_provider": "zero_token_cards",
                    "reply": zt.text_reply,
                }

        if not q_res:
            q_res = v6.process_message(transcript, session_id=sid, include_admin=False, uzs_only=True)
            if not q_res.get("should_reply"):
                q_res = v6.store.handle_query(
                    transcript,
                    include_admin=False,
                    session_id=sid or None,
                    record_profit=False,
                    reply_on_no_match=True,
                )

        return web.json_response(
            {
                "ok": True,
                "transcript": transcript,
                "raw_transcript": tr.get("raw_text", transcript),
                "language": tr.get("language", ""),
                "backend": tr.get("backend", ""),
                "fallback_used": bool(tr.get("fallback_used", False)),
                "latency_ms": tr.get("latency_ms", 0.0),
                "card": card_info,
                "quote": q_res,
            }
        )

    # Register all routes
    app.router.add_get("/api/v6/admin/dashboard", api_dashboard)
    app.router.add_get("/api/v6/admin/price-monitor", api_price_monitor)
    app.router.add_post("/api/v6/admin/upload-pricelist", api_upload_pricelist)
    app.router.add_get("/api/v6/admin/profit", api_profit_get)
    app.router.add_patch("/api/v6/admin/profit/config", api_profit_update_config)
    app.router.add_post("/api/v6/admin/profit/rules", api_profit_upsert_rule)
    app.router.add_delete("/api/v6/admin/profit/rules/{id}", api_profit_delete_rule)
    app.router.add_get("/api/v6/admin/crm/customers", api_crm_customers)
    app.router.add_patch("/api/v6/admin/crm/customers/{id}", api_crm_update_customer)
    app.router.add_delete("/api/v6/admin/crm/customers/{id}", api_crm_delete_customer)
    app.router.add_get("/api/v6/admin/crm/orders", api_crm_orders)
    app.router.add_post("/api/v6/admin/crm/orders", api_crm_create_order)
    app.router.add_patch("/api/v6/admin/crm/orders/{id}", api_crm_update_order)
    app.router.add_get("/api/v6/admin/demand", api_demand_get)
    app.router.add_post("/api/v6/admin/demand/check", api_demand_check)
    app.router.add_get("/api/v6/admin/sales/rules", api_sales_rules)
    app.router.add_post("/api/v6/admin/sales/rules", api_sales_rules)
    app.router.add_get("/api/v6/admin/tenders", api_tenders_list)
    app.router.add_post("/api/v6/admin/tenders", api_tender_analyze)
    app.router.add_get("/api/v6/admin/tenders/{id}", api_tender_detail)
    app.router.add_get("/api/v6/admin/tenders/{id}/export/{fmt}", api_tender_export)
    app.router.add_get("/api/v6/admin/cards", api_cards_list)
    app.router.add_post("/api/v6/admin/cards/generate", api_cards_generate)
    app.router.add_get("/api/v6/cards/{id}.png", api_card_image)
    app.router.add_get("/api/v6/admin/marketing/drafts", api_marketing_drafts)
    app.router.add_post("/api/v6/admin/marketing/drafts", api_marketing_drafts)
    app.router.add_post("/api/v6/admin/marketing/drafts/{id}/approve", api_marketing_approve)
    app.router.add_post("/api/v6/admin/marketing/drafts/{id}/reject", api_marketing_reject)
    app.router.add_post("/api/v6/admin/marketing/drafts/{id}/publish", api_marketing_publish)
    app.router.add_get("/api/v6/admin/marketing/export/{kind}", api_marketing_export)
    app.router.add_get("/api/v6/admin/system/health", api_system_health)
    app.router.add_get("/api/v6/admin/system/ai-limits", api_ai_limits)
    app.router.add_patch("/api/v6/admin/system/ai-limits", api_ai_limits)
    app.router.add_get("/api/v6/admin/system/backups", api_backups)
    app.router.add_post("/api/v6/admin/system/backups", api_backups)
    app.router.add_post("/api/v6/admin/system/rollback", api_rollback)
    app.router.add_get("/api/v6/admin/system/logs", api_logs)
    app.router.add_post("/api/v6/admin/system/telegram-selftest", api_telegram_selftest)
    app.router.add_post("/api/v1/document", api_v1_document)
    app.router.add_post("/api/v1/voice", api_v1_voice)
