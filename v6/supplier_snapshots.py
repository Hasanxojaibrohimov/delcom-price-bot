"""Validated private supplier feeds. Never put wholesale costs into the repository."""
import base64
import gzip
import json
import logging
import math
import os
import re
from datetime import date, datetime
from functools import lru_cache

from catalog import Product, TASHKENT_TZ, parse_fortpro_csv

log = logging.getLogger(__name__)


def decode(encoded):
    return gzip.decompress(base64.b64decode(encoded, validate=True))


def load_darian(store, timestamp):
    payload = os.getenv("DARIAN_E153_GZ", "")
    if not payload:
        return
    try:
        data = json.loads(decode(payload))
        dt = date.fromisoformat(data["date"])
        confirmed = date.fromisoformat(data["confirmed"])
        today = datetime.now(TASHKENT_TZ).date()
        if not dt <= confirmed <= today:
            raise ValueError("dates")
        if (today - dt).days > store.stale_max_days:
            if store.by_source.get("darian"):
                store.set_source_products("darian", [], timestamp)
            return
        status = "Bor" if (today-confirmed).days <= 3 else "Aniqlashtiriladi"
        if (store.by_source.get("darian") and store.by_source["darian"][0].date == dt.isoformat()
                and store.by_source["darian"][0].stock == status):
            return
        products, seen = [], set()
        for sku, name, brand, model, usd in data["items"]:
            if (not sku.startswith("E153-") or sku in seen or not name.strip() or not model.strip()
                    or not math.isfinite(usd) or usd <= 0):
                raise ValueError("invalid monitor record")
            seen.add(sku)
            products.append(Product(sku, name, brand, model, "Monitor", usd, "USD",
                                    status,
                                    "Darian E153", "Opt", dt.isoformat(), ""))
        if len(products) != 74:
            raise ValueError("incomplete monitor feed")
        store.set_source_products("darian", products, timestamp)
        log.info("Darian E153 loaded %d monitors, price date %s, stock confirmation %s",
                 len(products), dt, confirmed)
    except (ValueError, KeyError, OSError, TypeError, EOFError) as exc:
        log.error("Darian feed rejected: %s", type(exc).__name__)


@lru_cache(maxsize=1)
def fortpro_private():
    if not os.getenv("FORTPRO_DEC30_0_0"):
        return ()
    blobs = []
    for i in range(2):
        blob = decode("".join(os.environ[f"FORTPRO_DEC30_{i}_{j}"] for j in range(3)))
        if not parse_fortpro_csv(blob) or b'2026-12-30' not in blob[:220]:
            raise ValueError("incomplete FortPro feed")
        blobs.append(blob)
    return tuple(blobs)


def newest_fortpro(blobs):
    """Choose the newest valid file for each warehouse group. Prefer disk on ties."""
    try:
        private = fortpro_private()
    except (KeyError, ValueError, OSError, EOFError):
        log.error("Invalid FortPro private feed, retaining disk sources")
        private = ()
    best = {}
    today = datetime.now(TASHKENT_TZ).date()
    for blob in (*private, *blobs):
        header = blob[:400].decode("cp1251", errors="replace")
        if "Наименование" not in header or "Цена" not in header:
            continue
        group = "retail" if re.search("Витрина|Янгиюль", header, re.I) else "trade"
        match = re.search(r"\d{4}-\d{2}-\d{2}", header)
        try:
            when = date.fromisoformat(match[0]) if match else date.min
        except ValueError:
            continue
        if when <= today and (group not in best or when >= best[group][0]) and parse_fortpro_csv(blob):
            best[group] = (when, blob)
    return [b for _, b in best.values()]
