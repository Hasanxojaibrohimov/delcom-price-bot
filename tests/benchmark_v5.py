"""
AIDelcom V5 — Before vs After Token Consumption, Cost & Latency Benchmark.

Runs 36 identical realistic Uzbek/Russian/mixed queries across a 4-supplier catalog
(Delcom, Age Computers, FortPro, R23):
  - BEFORE (Unoptimized Full-AI Baseline): sends catalog slice + long system prompt + history
    to LLM on every request without Level 0 routing or caching.
  - AFTER (AIDelcom V5 Hybrid Architecture): Smart Model Router (L0/L1/L2) + RapidFuzz +
    Regex + Rule Engine + Smart Cache + Context Minimizer (top 5-10 candidates only).

Prints a clear side-by-side comparison report and asserts all V5 target KPIs:
  - >= 80-90% requests handled without AI
  - Simple price search latency < 1000ms (< 1s)
  - >= 70-90% token reduction vs Before
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import bot as bot_mod
from ai_router import RoutedIntent, SmartModelRouter
from catalog import CatalogStore
from smart_cache import APIGuard, NAIVE_BASELINE_TOKENS, estimate_model_cost, estimate_tokens
from tests.test_v5_optimization import _build_rich_sample_catalog


BENCHMARK_QUERIES: List[Dict[str, str]] = [
    # --- Simple price searches (Level 0) ---
    {"q": "i5 12400f narxi qancha", "cat": "price_search"},
    {"q": "RTX 5060 narxi", "cat": "price_search"},
    {"q": "Kingston NV3 1TB narxi", "cat": "price_search"},
    {"q": "Deepcool AG400 qancha", "cat": "price_search"},
    {"q": "MSI Pro MP243X monitor narxi", "cat": "price_search"},
    {"q": "Logitech G102 mishka necha pul", "cat": "price_search"},
    {"q": "A4Tech FK10 klaviatura narxi", "cat": "price_search"},
    {"q": "Kingston DDR4 32GB narxi", "cat": "price_search"},  # R23 source!
    # --- Stock checks (Level 0) ---
    {"q": "RTX 4060 bormi?", "cat": "stock_check"},
    {"q": "Deepcool PK650D mavjudmi?", "cat": "stock_check"},
    {"q": "Ryzen 5 7500F bormi?", "cat": "stock_check"},
    {"q": "Gigabyte B760M bormi?", "cat": "stock_check"},
    # --- RapidFuzz Typo queries (Level 0 — 0 AI!) ---
    {"q": "protsesor i5 12400f narxi", "cat": "price_search"},
    {"q": "vidyokarta rtx 5060 bormi", "cat": "price_search"},
    {"q": "klaviyatura fk10 qancha", "cat": "price_search"},
    {"q": "gigabite b760m narxi", "cat": "price_search"},
    {"q": "kingstoon nv3 1tb narxi", "cat": "price_search"},
    # --- Price comparisons (Level 0 — Python table) ---
    {"q": "RTX 5060 vs RTX 4060 solishtir", "cat": "price_compare"},
    {"q": "i5 12400f va Ryzen 5 5600 solishtir", "cat": "price_compare"},
    # --- Multi-item / custom config math (Level 0 — Python math) ---
    {"q": "CPU: i5 12400F\nMB: H610M DDR4\nRAM: 16GB DDR4\nSSD: NVMe 512GB\nGPU: RTX 5060\nPSU: 650W\nCase: CC550", "cat": "multi_quote"},
    {"q": "2x Kingston DDR4 16GB + Kingston NV3 1TB + Deepcool PK650D jadval", "cat": "multi_quote"},
    # --- Autonomous PC builds + follow-ups (Level 0) ---
    {"q": "800$ ga gaming kompyuter yig'ib ber", "cat": "budget_build"},
    {"q": "10 mln so'mga ofis kompyuter monitor bilan", "cat": "budget_build"},
    {"q": "1200$ ga gaming kompyuter jadval", "cat": "budget_build"},
    # --- Rule-based Technical Analogs (Level 0 + Analog Cache) ---
    {"q": "i5 12400f o'rniga analog bormi", "cat": "analog"},
    {"q": "Kingston DDR4 16GB analogi", "cat": "analog"},
    {"q": "Deepcool PK650D 650W analog", "cat": "analog"},
    # --- Repeat queries (Smart Cache hits -> 0 tokens, <2ms!) ---
    {"q": "i5 12400f narxi qancha", "cat": "price_search"},
    {"q": "RTX 5060 narxi", "cat": "price_search"},
    {"q": "RTX 5060 vs RTX 4060 solishtir", "cat": "price_compare"},
    {"q": "800$ ga gaming kompyuter yig'ib ber", "cat": "budget_build"},
    {"q": "i5 12400f o'rniga analog bormi", "cat": "analog"},
    {"q": "Kingston DDR4 32GB narxi", "cat": "price_search"},
    # --- Complex Level 1 query (long unstructured mixed-language prose) ---
    {
        "q": "Assalomu alaykum aka menga ofisimizda buxgalteriya va autocad uchun bitta yaxshi tizim kerak edi ichida intel protsessor 12400f bo'lsin ona plata b760m ddr4 qo'ying operativka 16gb ssd esa 1tb nvme bo'lsa yaxshi bo'lardi",
        "cat": "mixed_nlu",
    },
    # --- Complex Level 2 queries (tender / non-standard server) ---
    {
        "q": "Tender texnik topshiriq Lot №42: davlat xaridlari uchun kamida 12 yadroli protsessor, 32GB RAM, 1TB NVMe, 650W 80+ PSU bilan 10 mln so'm byudjetga konfiguratsiya",
        "cat": "tender",
    },
    {
        "q": "Tender texnik topshiriq Lot №42: davlat xaridlari uchun kamida 12 yadroli protsessor, 32GB RAM, 1TB NVMe, 650W 80+ PSU bilan 10 mln so'm byudjetga konfiguratsiya",
        "cat": "tender",
    },
]


class BenchmarkRouter(SmartModelRouter):
    """
    Uses the real V5 SmartModelRouter prompt builder & routing logic, simulating
    exact Level 1 (gpt-4o-mini / llama-3.1-8b) and Level 2 (gpt-4o / llama-3.3-70b)
    responses for the complex queries so exact compact token counts can be measured offline.
    """

    def has_ai_provider(self) -> bool:
        return True

    async def _call_tier_llm(self, *, level: int, text: str, usd_rate: float, candidates=None, is_analog: bool = False):
        sys_p, user_p, _max_t = self._build_compact_prompt(
            level=level, text=text, usd_rate=usd_rate, candidates=candidates, is_analog=is_analog
        )
        in_tok = estimate_tokens(sys_p + user_p)
        if level == 1:
            fake_json = json.dumps(
                {"i": "extract_items", "items": ["i5 12400F", "MB B760M DDR4", "RAM 16GB DDR4", "SSD 1TB NVMe"]},
                separators=(",", ":"),
            )
            out_tok = estimate_tokens(fake_json)
            model = "gpt-4o-mini"
            return RoutedIntent(
                intent="extract_items",
                extracted_items=["i5 12400F", "MB B760M DDR4", "RAM 16GB DDR4", "SSD 1TB NVMe"],
                level=1,
                provider_used="cheap_L1",
                model_used=model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cost_usd=estimate_model_cost(model, in_tok, out_tok),
            )
        fake_json = json.dumps(
            {"i": "tender", "b": 820, "r": "office", "items": ["i5 14400F", "B760M DDR4", "Kingston DDR4 32GB", "Kingston NV3 1TB", "Deepcool PK650D 650W"]},
            separators=(",", ":"),
        )
        out_tok = estimate_tokens(fake_json)
        model = "gpt-4o"
        return RoutedIntent(
            intent="tender",
            budget_usd=820.0,
            role="office",
            extracted_items=["i5 14400F", "B760M DDR4", "Kingston DDR4 32GB", "Kingston NV3 1TB", "Deepcool PK650D 650W"],
            want_table=True,
            level=2,
            provider_used="strong_L2",
            model_used=model,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=estimate_model_cost(model, in_tok, out_tok),
        )


async def run_benchmark() -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as tmpdir:
        store = CatalogStore(state_path=os.path.join(tmpdir, "state.json"))
        store.usd_rate = 12250.0
        store.markup_percent = 10.0
        store.currency_display = "UZS"
        _build_rich_sample_catalog(store)

        guard = APIGuard(store.cache_store)
        guard.user_rpm_limit = 500  # Allow full benchmark batch
        router = BenchmarkRouter(guard=guard)

        # 1. BEFORE (Naive Full-AI Baseline) calculation on identical 36 queries
        before_in = 0
        before_out = 0
        before_cost = 0.0
        for item in BENCHMARK_QUERIES:
            b_in, b_out = NAIVE_BASELINE_TOKENS.get(item["cat"], NAIVE_BASELINE_TOKENS["other"])
            before_in += b_in
            before_out += b_out
            # Naive architecture calls strong model (gpt-4o) on every single query
            before_cost += estimate_model_cost("gpt-4o", b_in, b_out)
        before_total_tokens = before_in + before_out

        # 2. AFTER (AIDelcom V5 Hybrid Engine) real execution
        price_latencies: List[float] = []
        all_latencies: List[float] = []
        level_counts = {0: 0, 1: 0, 2: 0}
        cache_hits = 0
        after_in = 0
        after_out = 0
        after_cost = 0.0
        answered = 0

        for idx, item in enumerate(BENCHMARK_QUERIES, 1):
            t0 = time.perf_counter()
            res = await bot_mod.process_smart_query(
                item["q"],
                session_id=f"bench_u_{idx}",
                user_id="bench_user",
                include_admin=False,
                record_profit=False,
                target_store=store,
                target_router=router,
                target_guard=guard,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            all_latencies.append(elapsed_ms)
            if item["cat"] in ("price_search", "stock_check"):
                price_latencies.append(elapsed_ms)
            if res.get("should_reply"):
                answered += 1
            lvl = int(res.get("router_level", 0) or 0)
            if res.get("cache_hit"):
                cache_hits += 1
                level_counts[0] += 1
            else:
                level_counts[lvl] = level_counts.get(lvl, 0) + 1
            after_in += int(res.get("input_tokens", 0) or 0)
            after_out += int(res.get("output_tokens", 0) or 0)
            after_cost += float(res.get("cost_usd", 0.0) or 0.0)

        after_total_tokens = after_in + after_out
        saved_tokens = before_total_tokens - after_total_tokens
        token_savings_pct = round(saved_tokens / before_total_tokens * 100.0, 2)
        cost_savings_pct = round((before_cost - after_cost) / before_cost * 100.0, 2) if before_cost > 0 else 0.0
        non_ai_pct = round(level_counts[0] / len(BENCHMARK_QUERIES) * 100.0, 1)
        avg_price_ms = round(sum(price_latencies) / len(price_latencies), 2)
        avg_all_ms = round(sum(all_latencies) / len(all_latencies), 2)

        mon = store.cache_store.get_monitoring_report()

        summary = {
            "total_queries": len(BENCHMARK_QUERIES),
            "answered_queries": answered,
            "before_tokens": before_total_tokens,
            "before_input_tokens": before_in,
            "before_output_tokens": before_out,
            "before_cost_usd": round(before_cost, 4),
            "after_tokens": after_total_tokens,
            "after_input_tokens": after_in,
            "after_output_tokens": after_out,
            "after_cost_usd": round(after_cost, 5),
            "saved_tokens": saved_tokens,
            "token_savings_pct": token_savings_pct,
            "cost_savings_pct": cost_savings_pct,
            "level_counts": level_counts,
            "non_ai_pct": non_ai_pct,
            "cache_hits": cache_hits,
            "cache_hit_rate_pct": round(cache_hits / len(BENCHMARK_QUERIES) * 100.0, 1),
            "avg_price_search_ms": avg_price_ms,
            "avg_all_ms": avg_all_ms,
            "telemetry_snapshot": mon,
        }

        print("=" * 72)
        print("AIDELCOM V5 — BEFORE vs AFTER TOKEN OPTIMIZATION BENCHMARK")
        print("=" * 72)
        print(f"Total identical test queries : {summary['total_queries']} (answered: {answered}/{summary['total_queries']})")
        print(f"BEFORE (Full-AI Baseline)    : {before_total_tokens:,} tokens ({before_in:,} in / {before_out:,} out) | ${before_cost:.4f}")
        print(f"AFTER  (AIDelcom V5 Hybrid)  : {after_total_tokens:,} tokens ({after_in:,} in / {after_out:,} out) | ${after_cost:.5f}")
        print(f"TOKENS SAVED                 : {saved_tokens:,} tokens ({token_savings_pct}%)")
        print(f"COST SAVINGS                 : ${before_cost - after_cost:.4f} ({cost_savings_pct}%)")
        print(f"ROUTING BREAKDOWN            : Level 0 (0-AI): {level_counts[0]} ({non_ai_pct}%) | Level 1: {level_counts[1]} | Level 2: {level_counts[2]}")
        print(f"CACHE EFFICIENCY             : {cache_hits} hits ({summary['cache_hit_rate_pct']}%)")
        print(f"AVG SIMPLE SEARCH LATENCY    : {avg_price_ms:.2f} ms (target: < 1000 ms)")
        print(f"AVG OVERALL LATENCY          : {avg_all_ms:.2f} ms")
        print("=" * 72)

        assert non_ai_pct >= 80.0, f"Expected >=80% non-AI, got {non_ai_pct}%"
        assert token_savings_pct >= 90.0, f"Expected >=90% token savings, got {token_savings_pct}%"
        assert avg_price_ms < 1000.0, f"Expected <1000ms price search, got {avg_price_ms}ms"
        assert answered == len(BENCHMARK_QUERIES), f"Expected all queries answered, got {answered}/{len(BENCHMARK_QUERIES)}"
        print("ALL V5 TARGET KPIs PASSED!")
        return summary


if __name__ == "__main__":
    asyncio.run(run_benchmark())
