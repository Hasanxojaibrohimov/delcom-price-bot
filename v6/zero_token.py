"""
ZERO TOKEN ENGINE — High-Speed Local Search, Typo Tolerance (RapidFuzz),
Response Caching, and AI Token / Cost Budget Enforcement.

Goal (Section 15):
  - 0 AI tokens on all standard product lookups, typo queries, price checks,
    stock checks, PC builds, config edits, discounts, CRM, tenders, exports.
  - 90–95%+ of all real queries handled 100% locally in < 10–30ms.
  - Admin-configurable daily & monthly token and USD cost caps.
  - Cache checked BEFORE any AI call.
"""

from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from rapidfuzz import fuzz, process  # type: ignore
    HAS_RAPIDFUZZ = True
except ImportError:
    HAS_RAPIDFUZZ = False

from catalog import (
    HARDWARE_SYNONYMS,
    KNOWN_BRANDS,
    SUPPLIER_PRIORITY,
    CatalogStore,
    Product,
    normalize_key,
)
from v6.db import V6Database, tashkent_month, tashkent_today, utc_now_iso

DEFAULT_AI_LIMITS: Dict[str, Any] = {
    "daily_token_limit": 50000,
    "monthly_token_limit": 1000000,
    "daily_cost_limit_usd": 1.0,
    "monthly_cost_limit_usd": 15.0,
    "cache_ttl_seconds": 3600,
    "ai_enabled": True,
}

# Common Uzbek / Russian hardware typos -> normalized canonical token
TYPO_MAP: Dict[str, str] = {
    "protsesor": "protsessor",
    "pratsesor": "protsessor",
    "prosesor": "protsessor",
    "protsesr": "protsessor",
    "videkarta": "videokarta",
    "vidyokarta": "videokarta",
    "vidiokarta": "videokarta",
    "vidyukarta": "videokarta",
    "klaviyatura": "klaviatura",
    "klavatura": "klaviatura",
    "klavyatura": "klaviatura",
    "manitor": "monitor",
    "monitr": "monitor",
    "monetor": "monitor",
    "operatifka": "operativka",
    "oprativka": "operativka",
    "aprativka": "operativka",
    "noutbok": "noutbuk",
    "notbuk": "noutbuk",
    "novtbuk": "noutbuk",
    "sichqon": "sichqoncha",
    "myshka": "mishka",
    "mysh": "mishka",
    "blokpitaniya": "psu",
    "pitanya": "pitaniya",
    "kuller": "kuler",
    "kuuler": "kuler",
    "korps": "korpus",
    "matirinka": "materinka",
    "matrinka": "materinka",
    "printr": "printer",
    "prnter": "printer",
    "rotuer": "router",
    "ruter": "router",
    "svich": "switch",
    "svitch": "switch",
    "kommutator": "switch",
    "kartridj": "kartrij",
    "kartrij": "kartrij",
    "akkumlyator": "akkumulyator",
    "akumulyator": "akkumulyator",
    "xisoplab": "hisoblab",
    "xisopla": "hisobla",
    "konfugratsiya": "konfiguratsiya",
    "konfigratsiya": "konfiguratsiya",
}

# Case / Cooler preferred DELCOM brands (Section 16)
PREFERRED_CASE_COOLER_BRANDS_RE = re.compile(r"\b(fp\s*max|pccooler|pc\s*cooler)\b", re.I)


_TYPO_VOCAB: Tuple[str, ...] = tuple(
    dict.fromkeys(
        list(TYPO_MAP.keys())
        + list(HARDWARE_SYNONYMS.keys())
        + [b.lower() for b in KNOWN_BRANDS]
    )
)


@lru_cache(maxsize=512)
def _fix_single_hardware_word(clean: str) -> Optional[str]:
    if clean in TYPO_MAP:
        return TYPO_MAP[clean]
    if HAS_RAPIDFUZZ and len(clean) >= 5 and not re.search(r"\d", clean):
        best = process.extractOne(clean, _TYPO_VOCAB, scorer=fuzz.ratio, score_cutoff=84)
        if best:
            matched_word = best[0]
            return TYPO_MAP.get(matched_word, matched_word)
    return None


def fix_hardware_typos(text: str) -> str:
    """Fast local typo correction for Uzbek/Russian/English hardware queries (0 tokens)."""
    words = text.split()
    fixed: List[str] = []
    for w in words:
        clean = re.sub(r"[^a-z0-9а-яё'-]", "", w.lower())
        corr = _fix_single_hardware_word(clean) if clean else None
        fixed.append(corr if corr is not None else w)
    return " ".join(fixed)


class ZeroTokenEngine:
    """
    Indexed local search + RapidFuzz fuzzy rescue + SQLite response cache +
    token/cost budget guard & telemetry.
    """

    def __init__(self, db: V6Database, store: CatalogStore) -> None:
        self.db = db
        self.store = store
        self._index_ver: Tuple[int, int] = (-1, -1)
        self._indexed_products: List[Product] = []
        self._search_corpus: List[str] = []
        self._token_index: Dict[str, List[int]] = {}
        self._ensure_limits()

    def _ensure_limits(self) -> None:
        now = utc_now_iso()
        with self.db.conn() as c:
            for k, v in DEFAULT_AI_LIMITS.items():
                c.execute(
                    "INSERT OR IGNORE INTO profit_config (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (f"ai_{k}", json.dumps(v), now),
                )

    def get_limits(self) -> Dict[str, Any]:
        out = dict(DEFAULT_AI_LIMITS)
        with self.db.conn() as c:
            rows = c.execute("SELECT key, value_json FROM profit_config WHERE key LIKE 'ai_%'").fetchall()
        for r in rows:
            short = r["key"][3:]
            if short in out:
                try:
                    out[short] = json.loads(r["value_json"])
                except Exception:
                    pass
        return out

    def update_limits(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        with self.db.conn() as c:
            for k, v in updates.items():
                if k not in DEFAULT_AI_LIMITS or v is None:
                    continue
                val: Any = bool(v) if k == "ai_enabled" else (
                    int(float(v)) if "token" in k or "ttl" in k else float(v)
                )
                c.execute(
                    """
                    INSERT INTO profit_config (key, value_json, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at
                    """,
                    (f"ai_{k}", json.dumps(val), now),
                )
        return self.get_limits()

    def _rebuild_index_if_needed(self) -> None:
        prods = self.store.fresh_products()
        ver = (len(prods), sum(len(v) for v in self.store.by_source.values()))
        if ver == self._index_ver and self._indexed_products:
            return
        self._indexed_products = prods
        self._search_corpus = [p.search_text for p in prods]
        inv: Dict[str, List[int]] = {}
        for idx, p in enumerate(prods):
            toks = set(re.findall(r"[a-z0-9а-яё]{2,}", p.search_text))
            for t in toks:
                inv.setdefault(t, []).append(idx)
        self._token_index = inv
        self._index_ver = ver

    def fuzzy_search(
        self,
        query: str,
        limit: int = 5,
        category_hint: Optional[str] = None,
        min_fuzzy_score: int = 72,
    ) -> List[Product]:
        """
        Typo-tolerant local product search using inverted index + RapidFuzz.
        Prioritizes DELCOM (and FP MAX / PCCooler for case/cooler).
        Uses ZERO AI tokens.
        """
        from catalog import resolve_canonical_query_alias

        self._rebuild_index_if_needed()
        if not self._indexed_products:
            return []

        alias_info = resolve_canonical_query_alias(query)
        eff_cat = category_hint or (str(alias_info["category"]) if alias_info.get("category") else None)
        fixed_q = str(alias_info["canonical_query"]) if alias_info.get("matched_alias") else fix_hardware_typos(query)
        cleaned = self.store._extract_query(fixed_q)
        tokens = list(alias_info["search_tokens"]) if alias_info.get("matched_alias") else [w for w in cleaned.split() if len(w) >= 2]
        if not tokens:
            return []

        # 1) Fast exact/token search via CatalogStore first
        exact = self.store._search(cleaned, tokens, category_hint=eff_cat, limit=limit * 2)
        if exact:
            return self._apply_delcom_brand_priority(exact, eff_cat)[:limit]

        # For exact canonical router aliases (e.g. TL-WR840N), do not return wrong-model fuzzy guesses!
        if alias_info.get("matched_alias"):
            return []

        # 2) RapidFuzz rescue for misspelled model numbers / names (e.g. "rt5060", "kingstn", "deepcol")
        if not HAS_RAPIDFUZZ:
            return []

        # Narrow candidates via inverted index prefix/token overlap if large catalog
        cand_indices = set()
        for t in tokens:
            if t in self._token_index:
                cand_indices.update(self._token_index[t])
            elif len(t) >= 3:
                pref = t[:3]
                for k, idxs in self._token_index.items():
                    if k.startswith(pref):
                        cand_indices.update(idxs)
        if len(cand_indices) < 20:
            # Score across full corpus (still <10ms for 4,000 items in C++ RapidFuzz!)
            choices = self._search_corpus
            raw_hits = process.extract(
                cleaned,
                choices,
                scorer=fuzz.token_set_ratio,
                limit=limit * 5,
                score_cutoff=min_fuzzy_score,
            )
            scored_prods: List[Tuple[float, Product]] = [
                (score, self._indexed_products[idx]) for _txt, score, idx in raw_hits
            ]
        else:
            sub_map = {idx: self._search_corpus[idx] for idx in cand_indices}
            raw_hits = process.extract(
                cleaned,
                sub_map,
                scorer=fuzz.token_set_ratio,
                limit=limit * 5,
                score_cutoff=min_fuzzy_score,
            )
            scored_prods = [(score, self._indexed_products[idx]) for _txt, score, idx in raw_hits]

        if not scored_prods:
            return []

        # Filter numeric tokens loosely (allow 1-char typo in model digits like 1240f -> 12400f)
        num_tokens = [t for t in tokens if re.search(r"\d", t)]
        filtered: List[Tuple[float, int, float, Product]] = []
        for sc, p in scored_prods:
            if num_tokens:
                best_num = max(
                    (fuzz.partial_ratio(nt, p.compact_text) for nt in num_tokens),
                    default=0,
                )
                if best_num < 75:
                    continue
            prio = SUPPLIER_PRIORITY.get(p.source.lower(), 5)
            norm_price = p.price / self.store.usd_rate if p.currency == "UZS" else p.price
            filtered.append((sc, prio, norm_price, p))

        if not filtered:
            return []

        filtered.sort(key=lambda x: (-round(x[0] / 4.0), 0 if x[1] == 1 else 1, x[2]))
        unique: List[Product] = []
        seen = set()
        for _sc, _pr, _np, p in filtered:
            dk = normalize_key(p.name)[:40]
            if dk in seen:
                continue
            seen.add(dk)
            unique.append(p)
            if len(unique) >= limit * 2:
                break
        return self._apply_delcom_brand_priority(unique, category_hint)[:limit]

    @staticmethod
    def _apply_delcom_brand_priority(items: List[Product], category_hint: Optional[str]) -> List[Product]:
        """Section 16: For Case & Cooler, prioritize DELCOM's FP MAX and PCCooler."""
        if category_hint not in ("case", "cooler"):
            return items

        def _key(p: Product) -> Tuple[int, int]:
            is_delcom = 0 if p.source.lower() == "delcom" else 1
            is_pref_brand = 0 if PREFERRED_CASE_COOLER_BRANDS_RE.search(p.search_text) else 1
            return (0 if (is_delcom == 0 and is_pref_brand == 0) else (1 if is_pref_brand == 0 else (2 if is_delcom == 0 else 3)), SUPPLIER_PRIORITY.get(p.source.lower(), 5))

        return sorted(items, key=_key)

    # --- Response Cache (checked BEFORE any AI call) ---
    @staticmethod
    def make_cache_key(namespace: str, text: str) -> str:
        norm = re.sub(r"\s+", " ", str(text or "").strip().lower())
        return hashlib.sha256(f"{namespace}:{norm}".encode("utf-8")).hexdigest()[:32]

    def cache_get(self, namespace: str, text: str) -> Optional[Dict[str, Any]]:
        ck = self.make_cache_key(namespace, text)
        now = utc_now_iso()
        with self.db.conn() as c:
            row = c.execute(
                "SELECT response_json, expires_at FROM ai_response_cache WHERE cache_key=?",
                (ck,),
            ).fetchone()
            if not row:
                return None
            if row["expires_at"] < now:
                c.execute("DELETE FROM ai_response_cache WHERE cache_key=?", (ck,))
                return None
            c.execute("UPDATE ai_response_cache SET hits = hits + 1 WHERE cache_key=?", (ck,))
        try:
            return json.loads(row["response_json"])
        except Exception:
            return None

    def cache_set(self, namespace: str, text: str, payload: Dict[str, Any], provider: str = "local") -> None:
        ck = self.make_cache_key(namespace, text)
        ttl = int(self.get_limits().get("cache_ttl_seconds") or 3600)
        now = datetime.now(timezone.utc)
        exp = (now + timedelta(seconds=ttl)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.db.conn() as c:
            c.execute(
                """
                INSERT INTO ai_response_cache (cache_key, response_json, provider, hits, created_at, expires_at)
                VALUES (?, ?, ?, 0, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                  response_json=excluded.response_json, provider=excluded.provider, expires_at=excluded.expires_at
                """,
                (ck, json.dumps(payload, ensure_ascii=False), provider, now.strftime("%Y-%m-%dT%H:%M:%SZ"), exp),
            )

    # --- Token & Cost Budget Guard + Telemetry ---
    def can_use_ai(self) -> Tuple[bool, str]:
        lim = self.get_limits()
        if not lim.get("ai_enabled", True):
            return False, "ai_disabled_by_admin"
        stats = self.get_usage_stats()
        if stats["today_tokens"] >= int(lim["daily_token_limit"]):
            return False, "daily_token_limit_reached"
        if stats["month_tokens"] >= int(lim["monthly_token_limit"]):
            return False, "monthly_token_limit_reached"
        if stats["today_cost_usd"] >= float(lim["daily_cost_limit_usd"]):
            return False, "daily_cost_limit_reached"
        if stats["month_cost_usd"] >= float(lim["monthly_cost_limit_usd"]):
            return False, "monthly_cost_limit_reached"
        return True, "ok"

    def log_query(
        self,
        query_type: str,
        used_ai: bool = False,
        cache_hit: bool = False,
        provider: str = "zero_token",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float = 0.0,
        latency_ms: float = 0.0,
        session_id: str = "",
    ) -> None:
        with self.db.conn() as c:
            c.execute(
                """
                INSERT INTO ai_usage_log
                  (day, month, session_id, query_type, used_ai, cache_hit, provider,
                   input_tokens, output_tokens, cost_usd, latency_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tashkent_today(),
                    tashkent_month(),
                    str(session_id or "")[:64],
                    str(query_type or "search")[:48],
                    1 if used_ai else 0,
                    1 if cache_hit else 0,
                    str(provider or "zero_token")[:48],
                    int(input_tokens),
                    int(output_tokens),
                    float(cost_usd),
                    round(float(latency_ms), 2),
                    utc_now_iso(),
                ),
            )

    def get_usage_stats(self) -> Dict[str, Any]:
        today = tashkent_today()
        month = tashkent_month()
        with self.db.conn() as c:
            r_day = c.execute(
                """
                SELECT COUNT(*) AS cnt,
                       SUM(CASE WHEN used_ai=0 THEN 1 ELSE 0 END) AS zero_cnt,
                       SUM(CASE WHEN cache_hit=1 THEN 1 ELSE 0 END) AS cache_cnt,
                       COALESCE(SUM(input_tokens + output_tokens), 0) AS toks,
                       COALESCE(SUM(cost_usd), 0.0) AS cost,
                       COALESCE(AVG(latency_ms), 0.0) AS avg_ms
                FROM ai_usage_log WHERE day=?
                """,
                (today,),
            ).fetchone()
            r_mon = c.execute(
                """
                SELECT COUNT(*) AS cnt,
                       SUM(CASE WHEN used_ai=0 THEN 1 ELSE 0 END) AS zero_cnt,
                       COALESCE(SUM(input_tokens + output_tokens), 0) AS toks,
                       COALESCE(SUM(cost_usd), 0.0) AS cost
                FROM ai_usage_log WHERE month=?
                """,
                (month,),
            ).fetchone()
            r_all = c.execute(
                """
                SELECT COUNT(*) AS cnt,
                       SUM(CASE WHEN used_ai=0 THEN 1 ELSE 0 END) AS zero_cnt,
                       COALESCE(SUM(input_tokens + output_tokens), 0) AS toks,
                       COALESCE(SUM(cost_usd), 0.0) AS cost,
                       COALESCE(AVG(latency_ms), 0.0) AS avg_ms
                FROM ai_usage_log
                """
            ).fetchone()

        day_total = int(r_day["cnt"] or 0)
        day_zero = int(r_day["zero_cnt"] or 0)
        all_total = int(r_all["cnt"] or 0)
        all_zero = int(r_all["zero_cnt"] or 0)
        return {
            "today_requests": day_total,
            "today_zero_token": day_zero,
            "today_zero_token_pct": round((day_zero / day_total * 100.0), 1) if day_total else 100.0,
            "today_cache_hits": int(r_day["cache_cnt"] or 0),
            "today_tokens": int(r_day["toks"] or 0),
            "today_cost_usd": round(float(r_day["cost"] or 0.0), 6),
            "today_avg_latency_ms": round(float(r_day["avg_ms"] or 0.0), 2),
            "month_requests": int(r_mon["cnt"] or 0),
            "month_zero_token": int(r_mon["zero_cnt"] or 0),
            "month_tokens": int(r_mon["toks"] or 0),
            "month_cost_usd": round(float(r_mon["cost"] or 0.0), 6),
            "all_requests": all_total,
            "all_zero_token": all_zero,
            "all_zero_token_pct": round((all_zero / all_total * 100.0), 1) if all_total else 100.0,
            "all_tokens": int(r_all["toks"] or 0),
            "all_cost_usd": round(float(r_all["cost"] or 0.0), 6),
            "all_avg_latency_ms": round(float(r_all["avg_ms"] or 0.0), 2),
            "rapidfuzz_enabled": HAS_RAPIDFUZZ,
            "limits": self.get_limits(),
        }
