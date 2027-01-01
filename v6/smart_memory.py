"""
Smart Memory — Isolated Per-Customer Structured Session Memory (SQLite).

Section 2 requirements:
  - Stores each customer's current configuration & history isolated by session_id / telegram_id.
  - Supports natural Uzbek / Russian follow-up modifications locally (0 AI tokens):
      * "RAMni 32 GB qil"
      * "Monitorni almashtir"
      * "Arzonroq variant ber"
      * "Videokartani kuchliroq qil"
      * "Klaviaturani olib tashla"
      * "Yana 5 dona qo'sh" / "5 ta qil"
      * "Oldingi kompyuterni qayta hisobla"
      * "Narxsiz ro'yxat yubor"
  - Never dumps full chat history to AI — only compact structured JSON state.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from catalog import CatalogStore, Product, format_int, strip_supplier_artifacts
from pc_builder import (
    PCBuildResult,
    classify_inventory,
    required_psu_watts,
    verify_compatibility,
    _assemble_result,
)
from v6.db import V6Database, utc_now_iso
from v6.memory_optimizer import BoundedLRUDict


# Follow-up regexes covering all Section 2 scenarios locally (0 AI tokens)
SWAP_MONITOR_RE = re.compile(r"(monitor\w*|manitor\w*|монитор\w*).*(almashtir|o['’`]?zgartir|boshqa|замен|друг)", re.I)
UPGRADE_GPU_RE = re.compile(
    r"(videokart\w*|vidyokart\w*|gpu|видеокарт\w*).*(kuchliroq|zo['’`]?rroq|yaxshiroq|мощнее|лучше|помощнее)",
    re.I,
)
DOWNGRADE_GPU_RE = re.compile(
    r"(videokart\w*|vidyokart\w*|gpu|видеокарт\w*).*(arzonroq|oddiyroq|дешевле|проще)",
    re.I,
)
REMOVE_KB_RE = re.compile(
    r"(klaviatur\w*|klava\w*|клавиатур\w*|keyboard\w*).*(olib\s+tashla|kerak\s*emas|o['’`]?chir|убер|удал|не\s+нуж)",
    re.I,
)
REMOVE_MOUSE_RE = re.compile(
    r"(mishk\w*|sichqon\w*|мышь|мышк\w*|mouse\w*).*(olib\s+tashla|kerak\s*emas|o['’`]?chir|убер|удал|не\s+нуж)",
    re.I,
)
REMOVE_MONITOR_RE = re.compile(
    r"(monitor\w*|manitor\w*|монитор\w*).*(olib\s+tashla|kerak\s*emas|o['’`]?chir|убер|удал|не\s+нуж)",
    re.I,
)
ADD_QTY_RE = re.compile(
    r"(?:yana\s+|ещ[её]\s+)?(\d{1,3})\s*(?:dona|ta|шт\.?|pcs|komplekt|комплект)\s*(?:qo['’`]?sh|qosh|добав|qil|kerak|сделай)?",
    re.I,
)
RECALC_PREV_RE = re.compile(
    r"(oldingi|avvalgi|oxirgi|предыдущ|прошл).*(qayta\s+hisobla|qayta\s+xisopla|hisobla|пересчита|посчита)",
    re.I,
)
DISCOUNT_ASK_RE = re.compile(
    r"(chegirma|skidka|скидк|arzonroq\s+qil\w*\s+bo['’`]?ladimi|tushirib\s+ber|kelishib|уступ\w*)",
    re.I,
)


def serialize_build(build: PCBuildResult, qty_multiplier: int = 1) -> Dict[str, Any]:
    return {
        "kind": "pc_build",
        "budget_usd": build.budget_usd,
        "role": build.role,
        "with_monitor": build.with_monitor,
        "with_keyboard": build.with_keyboard,
        "with_mouse": build.with_mouse,
        "chosen_vendor": build.chosen_vendor,
        "qty_multiplier": qty_multiplier,
        "total_sell_uzs": build.total_sell_uzs * qty_multiplier,
        "total_cost_uzs": build.total_cost_uzs * qty_multiplier,
        "parts": [
            {
                "slot": slot,
                "sku": part.product.sku,
                "name": part.product.name,
                "source": part.product.source,
                "qty": qty,
                "sell_uzs": part.sell_uzs,
                "cost_uzs": part.cost_uzs,
            }
            for slot, part, qty in build.parts
        ],
    }


def serialize_custom_list(rows: List[Tuple[int, Product]], qty_multiplier: int = 1) -> Dict[str, Any]:
    return {
        "kind": "custom_list",
        "qty_multiplier": qty_multiplier,
        "items": [
            {
                "qty": q,
                "sku": p.sku,
                "name": p.name,
                "source": p.source,
                "price": p.price,
                "currency": p.currency,
            }
            for q, p in rows
        ],
    }


class SmartMemoryManager:
    """Isolated per-customer persistent session memory & targeted diff recalculation."""

    def __init__(self, db: V6Database) -> None:
        self.db = db
        # Bounded LRU in-memory live object cache keyed by isolated session_id (full state persisted in SQLite)
        self._live_builds: Dict[str, PCBuildResult] = BoundedLRUDict(maxsize=256)
        self._live_multipliers: Dict[str, int] = BoundedLRUDict(maxsize=256)

    def save_session(
        self,
        session_id: str,
        state_obj: Dict[str, Any],
        last_intent: str = "",
        live_build: Optional[PCBuildResult] = None,
        qty_multiplier: int = 1,
    ) -> None:
        sid = str(session_id or "").strip()
        if not sid:
            return
        if live_build is not None:
            self._live_builds[sid] = live_build
        self._live_multipliers[sid] = max(1, int(qty_multiplier))

        with self.db.conn() as c:
            row = c.execute(
                "SELECT current_state_json, history_stack_json FROM customer_sessions WHERE session_id=?",
                (sid,),
            ).fetchone()
            history: List[Dict[str, Any]] = []
            if row:
                try:
                    history = json.loads(row["history_stack_json"] or "[]")
                    prev_cur = json.loads(row["current_state_json"] or "{}")
                    if prev_cur:
                        history.append(prev_cur)
                        history = history[-5:]
                except Exception:
                    history = []

            c.execute(
                """
                INSERT INTO customer_sessions
                  (session_id, customer_id, current_state_json, history_stack_json, last_intent, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                  current_state_json=excluded.current_state_json,
                  history_stack_json=excluded.history_stack_json,
                  last_intent=excluded.last_intent,
                  updated_at=excluded.updated_at
                """,
                (
                    sid,
                    sid,
                    json.dumps(state_obj, ensure_ascii=False),
                    json.dumps(history, ensure_ascii=False),
                    last_intent[:48],
                    utc_now_iso(),
                ),
            )

    def get_session(self, session_id: str) -> Optional[Dict[str, Any]]:
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self.db.conn() as c:
            row = c.execute("SELECT * FROM customer_sessions WHERE session_id=?", (sid,)).fetchone()
        if not row:
            return None
        try:
            cur = json.loads(row["current_state_json"] or "{}")
            hist = json.loads(row["history_stack_json"] or "[]")
        except Exception:
            return None
        return {
            "session_id": sid,
            "current": cur,
            "history": hist,
            "last_intent": row["last_intent"],
            "updated_at": row["updated_at"],
        }

    def clear_session(self, session_id: str) -> None:
        sid = str(session_id or "").strip()
        self._live_builds.pop(sid, None)
        self._live_multipliers.pop(sid, None)
        with self.db.conn() as c:
            c.execute("DELETE FROM customer_sessions WHERE session_id=?", (sid,))

    def get_live_build(self, session_id: str) -> Optional[PCBuildResult]:
        return self._live_builds.get(str(session_id or "").strip())

    def get_qty_multiplier(self, session_id: str) -> int:
        return self._live_multipliers.get(str(session_id or "").strip(), 1)

    def handle_advanced_followup(
        self,
        store: CatalogStore,
        session_id: str,
        text: str,
    ) -> Optional[Dict[str, Any]]:
        """
        Handle rich V6 stateful follow-ups locally (0 tokens):
          - "Monitorni almashtir"
          - "Videokartani kuchliroq qil" / "Videokartani arzonroq qil"
          - "Klaviaturani olib tashla" / "Mishkani olib tashla" / "Monitorni olib tashla"
          - "Yana 5 dona qo'sh" / "5 ta qil"
          - "Oldingi kompyuterni qayta hisobla"
        Returns updated result dict or None if not an advanced follow-up.
        """
        sid = str(session_id or "").strip()
        if not sid:
            return None

        sess = self.get_session(sid)
        live = self._live_builds.get(sid) or (
            store.chat_sessions.get(sid) if isinstance(store.chat_sessions.get(sid), PCBuildResult) else None
        )
        if not sess and not live:
            return None

        # 1) "Oldingi kompyuterni qayta hisobla" — recalculate using live current prices & USD rate
        if RECALC_PREV_RE.search(text):
            return self._recalculate_saved_session(store, sid, sess, live)

        # 2) "Yana 5 dona qo'sh" / "5 ta qil" — ONLY when message has NO new product/brand/model!
        m_qty = ADD_QTY_RE.search(text)
        if m_qty and not re.search(r"\b(gb|tb|mhz|hz|w|watt|\$|mln|million)\b", text, re.I):
            remainder = (text[:m_qty.start()] + " " + text[m_qty.end():]).lower()
            remainder = re.sub(r"[^a-zа-яё0-9]+", " ", remainder).strip()
            _followup_ok = {
                "yana", "qosh", "qo", "sh", "qil", "qilib", "ber", "bering", "kerak",
                "bolsin", "bo", "lsin", "komplekt", "shu", "shundan", "bunday", "menga",
                "manga", "bizga", "dan", "dona", "ta", "tadan", "jami", "iltimos",
                "еще", "ещё", "добавь", "добавьте", "сделай", "сделайте", "нужно", "надо",
                "комплект", "комплекта", "комплектов", "штук", "шт", "мне", "нам", "пожалуйста",
                "more", "add", "pcs", "please",
            }
            rem_tokens = [w for w in remainder.split() if w and w not in _followup_ok]
            is_pure_qty_followup = len(rem_tokens) == 0
            delta_or_set = int(m_qty.group(1))
            if is_pure_qty_followup and 1 <= delta_or_set <= 200:
                cur_mult = self.get_qty_multiplier(sid)
                is_add = bool(re.search(r"(yana|qo['’`]?sh|qosh|ещ[её]|добав)", text, re.I))
                new_mult = cur_mult + delta_or_set if is_add else delta_or_set
                if live is not None:
                    self._live_multipliers[sid] = new_mult
                    self.save_session(sid, serialize_build(live, new_mult), "qty_update", live, new_mult)
                    return self._format_build_response(store, live, new_mult, f"Miqdor {new_mult} dona komplektga yangilandi")
                if sess and sess["current"].get("kind") == "custom_list":
                    return self._recalculate_custom_list_with_mult(store, sid, sess["current"], new_mult)

        if live is None:
            return None

        # 3) Targeted part mutations on live PCBuildResult (recalculate ONLY changed parts!)
        pools = classify_inventory(store)
        sel = {slot: part for slot, part, _q in live.parts}
        changes: List[str] = []

        if SWAP_MONITOR_RE.search(text) and pools["monitor"]:
            cur_mon = sel.get("monitor")
            cands = sorted(pools["monitor"], key=lambda m: (m.sell_usd, m.supplier_prio))
            if cur_mon:
                alt = [m for m in cands if m.product.sku != cur_mon.product.sku and m.sell_usd >= cur_mon.sell_usd * 0.85]
                picked = alt[0] if alt else (cands[0] if cands[0].product.sku != cur_mon.product.sku else cands[-1])
            else:
                picked = cands[len(cands) // 3]
            sel["monitor"] = picked
            changes.append(f"Monitor almashtirildi ({strip_supplier_artifacts(picked.product.name)[:42]})")

        elif UPGRADE_GPU_RE.search(text) and pools["gpu"]:
            cur_gpu = sel.get("gpu")
            cur_perf = cur_gpu.perf if cur_gpu else 0.0
            stronger = sorted(
                [g for g in pools["gpu"] if g.perf > cur_perf + 1.0],
                key=lambda g: (g.perf, g.sell_usd),
            )
            if stronger:
                sel["gpu"] = stronger[0]
                changes.append(f"Videokarta kuchliroq modelga oshirildi ({strip_supplier_artifacts(stronger[0].product.name)[:42]})")

        elif DOWNGRADE_GPU_RE.search(text) and pools["gpu"] and sel.get("gpu"):
            cur_gpu = sel["gpu"]
            cheaper = sorted(
                [g for g in pools["gpu"] if g.sell_usd < cur_gpu.sell_usd - 10.0],  # type: ignore[union-attr]
                key=lambda g: (-g.perf, g.sell_usd),
            )
            if cheaper:
                sel["gpu"] = cheaper[0]
                changes.append(f"Videokarta arzonroq modelga almashtirildi ({strip_supplier_artifacts(cheaper[0].product.name)[:42]})")

        elif REMOVE_KB_RE.search(text) and sel.get("keyboard"):
            sel["keyboard"] = None
            changes.append("Klaviatura olib tashlandi")

        elif REMOVE_MOUSE_RE.search(text) and sel.get("mouse"):
            sel["mouse"] = None
            changes.append("Sichqoncha olib tashlandi")

        elif REMOVE_MONITOR_RE.search(text) and sel.get("monitor"):
            sel["monitor"] = None
            changes.append("Monitor olib tashlandi")

        if not changes:
            return None

        # Auto-reverify PSU / compatibility after targeted edit
        cpu_p = sel.get("cpu")
        mb_p = sel.get("mb")
        ram_p = sel.get("ram")
        psu_p = sel.get("psu")
        cooler_p = sel.get("cooler")
        case_p = sel.get("case")
        gpu_p = sel.get("gpu")
        if not (cpu_p and mb_p and ram_p and psu_p and cooler_p and case_p):
            return None

        req_w = required_psu_watts(cpu_p, gpu_p)
        if psu_p.watts < req_w:
            p_up = sorted([p for p in pools["psu"] if p.watts >= req_w], key=lambda x: (x.sell_usd, x.supplier_prio))
            if p_up:
                sel["psu"] = p_up[0]
                psu_p = p_up[0]
                changes.append(f"PSU {psu_p.watts}W ga moslashtirildi")

        ok, notes = verify_compatibility(cpu_p, mb_p, ram_p, gpu_p, psu_p, cooler_p, case_p)
        if not ok:
            return None

        new_tot = sum(v.sell_usd for v in sel.values() if v is not None)
        new_build = _assemble_result(
            store=store,
            sel=sel,
            notes=notes,
            budget_usd=round(new_tot, 0),
            role=live.role,
            with_monitor=sel.get("monitor") is not None,
            with_keyboard=sel.get("keyboard") is not None,
            with_mouse=sel.get("mouse") is not None,
            router_provider="zero_token_memory",
            candidates_evaluated=live.candidates_evaluated,
            chosen_vendor=live.chosen_vendor,
            change_notes=changes,
        )
        mult = self.get_qty_multiplier(sid)
        store.chat_sessions[sid] = new_build
        self.save_session(sid, serialize_build(new_build, mult), "targeted_modify", new_build, mult)
        return self._format_build_response(store, new_build, mult, ", ".join(changes))

    def _recalculate_saved_session(
        self,
        store: CatalogStore,
        sid: str,
        sess: Optional[Dict[str, Any]],
        live: Optional[PCBuildResult],
    ) -> Optional[Dict[str, Any]]:
        if live is not None:
            # Refresh every part's current live price from CatalogStore!
            pools = classify_inventory(store)
            all_by_sku = {p.product.sku: p for lst in pools.values() for p in lst}
            sel = {}
            for slot, old_part, _q in live.parts:
                fresh = all_by_sku.get(old_part.product.sku) or old_part
                sel[slot] = fresh
            cpu_p, mb_p, ram_p, psu_p, cooler_p, case_p = (
                sel.get("cpu"), sel.get("mb"), sel.get("ram"), sel.get("psu"), sel.get("cooler"), sel.get("case")
            )
            if cpu_p and mb_p and ram_p and psu_p and cooler_p and case_p:
                ok, notes = verify_compatibility(cpu_p, mb_p, ram_p, sel.get("gpu"), psu_p, cooler_p, case_p)
                new_tot = sum(v.sell_usd for v in sel.values() if v is not None)
                refreshed = _assemble_result(
                    store=store,
                    sel=sel,
                    notes=notes,
                    budget_usd=round(new_tot, 0),
                    role=live.role,
                    with_monitor=sel.get("monitor") is not None,
                    with_keyboard=sel.get("keyboard") is not None,
                    with_mouse=sel.get("mouse") is not None,
                    router_provider="zero_token_recalc",
                    candidates_evaluated=live.candidates_evaluated,
                    chosen_vendor=live.chosen_vendor,
                    change_notes=["Joriy narxlar va kurs bo'yicha qayta hisoblandi"],
                )
                mult = self.get_qty_multiplier(sid)
                store.chat_sessions[sid] = refreshed
                self.save_session(sid, serialize_build(refreshed, mult), "recalc", refreshed, mult)
                return self._format_build_response(store, refreshed, mult, "Oldingi konfiguratsiya joriy narxlarda qayta hisoblandi")

        if sess and sess["current"].get("kind") == "custom_list":
            mult = int(sess["current"].get("qty_multiplier") or 1)
            return self._recalculate_custom_list_with_mult(store, sid, sess["current"], mult)
        return None

    def _recalculate_custom_list_with_mult(
        self,
        store: CatalogStore,
        sid: str,
        state_cur: Dict[str, Any],
        mult: int,
    ) -> Dict[str, Any]:
        items = state_cur.get("items") or []
        lines = [f"Assalomu alaykum! Konfiguratsiya qayta hisoblandi ({mult} ta komplekt):\n"]
        total_uzs = 0
        for idx, it in enumerate(items, 1):
            q = int(it.get("qty") or 1) * mult
            matches = store._search(
                store._extract_query(it["name"]),
                [w for w in store._extract_query(it["name"]).split() if len(w) >= 2],
                limit=1,
            )
            if matches:
                p = matches[0]
                _u, unit_uzs = store.compute_unit_prices(p.price, p.currency, product=p)
                clean_name = strip_supplier_artifacts(p.name)
            else:
                _u, unit_uzs = store.compute_unit_prices(float(it.get("price") or 0), str(it.get("currency") or "USD"))
                clean_name = strip_supplier_artifacts(it["name"])
            line_uzs = unit_uzs * q
            total_uzs += line_uzs
            lines.append(f"{idx}. {q}× {clean_name} — {format_int(line_uzs)} so'm")
        lines.append("\n━━━━━━━━━━━━━━")
        lines.append(f"🧮 Jami ({mult} dona): {format_int(total_uzs)} so'm")
        state_cur["qty_multiplier"] = mult
        self.save_session(sid, state_cur, "recalc_custom", None, mult)
        return {
            "should_reply": True,
            "is_config": True,
            "matches_count": len(items),
            "total_sell_uzs": total_uzs,
            "qty_multiplier": mult,
            "router_provider": "zero_token_memory",
            "reply": "\n".join(lines),
        }

    def _format_build_response(
        self,
        store: CatalogStore,
        build: PCBuildResult,
        mult: int,
        note: str,
    ) -> Dict[str, Any]:
        from pc_builder import SLOT_LABELS_UZ, format_admin_build, format_customer_build

        if mult <= 1:
            reply_txt = format_customer_build(build, currency_display=store.currency_display, usd_rate=store.usd_rate)
        else:
            lines = [f"Assalomu alaykum! Konfiguratsiya yangilandi ({note}):\n"]
            for idx, (slot, part, qty) in enumerate(build.parts, 1):
                lbl = SLOT_LABELS_UZ.get(slot, slot.upper())
                clean_name = strip_supplier_artifacts(part.product.name)
                unit_uzs = part.sell_uzs * qty
                lines.append(f"{idx}. {lbl}: {clean_name}")
                lines.append(f"   💰 {format_int(unit_uzs)} so'm × {mult} = {format_int(unit_uzs * mult)} so'm")
            lines.append("\n━━━━━━━━━━━━━━")
            lines.append(f"🧮 1 dona narxi: {format_int(build.total_sell_uzs)} so'm")
            lines.append(f"🧮 Jami ({mult} dona): {format_int(build.total_sell_uzs * mult)} so'm")
            lines.append(f"✅ Moslik tekshirildi: {' • '.join(build.compatibility_notes)}")
            reply_txt = "\n".join(lines)

        return {
            "should_reply": True,
            "is_budget_build": True,
            "matches_count": len(build.parts),
            "role": build.role,
            "budget_usd": build.budget_usd,
            "total_sell_usd": round(build.total_sell_usd * mult, 2),
            "total_sell_uzs": build.total_sell_uzs * mult,
            "qty_multiplier": mult,
            "compatible": build.compatible,
            "candidates_evaluated": build.candidates_evaluated,
            "chosen_vendor": build.chosen_vendor,
            "router_provider": "zero_token_memory",
            "reply": reply_txt,
            "admin_reply": format_admin_build(build),
        }
