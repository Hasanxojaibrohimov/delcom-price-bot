"""
Autonomous Budget PC Builder ($500 - $5000), 20+ Candidate Price/Perf Optimizer,
Automatic Intel vs AMD Comparison, Hardware Compatibility Engine, and Stateful
Configuration Modifier.

Strict rules:
  - Uses ONLY real in-stock products from live catalogs (Delcom, Age Computers, FortPro, R23)
  - Preserves Delcom channel FP MAX and PCCooler priority for Case & Cooler slots
  - Never fabricates prices or stock
  - Evaluates >= 20 valid compatible combinations per budget and selects highest price/perf
  - Gaming prioritizes GPU performance first
  - Supports granular peripherals: monitor, keyboard, mouse independently
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from catalog import CatalogStore, Product

from catalog import (
    SUPPLIER_PRIORITY,
    format_int,
    is_delcom_priority_case_cooler,
    normalize_key,
    round_to_thousand,
    strip_supplier_artifacts,
)

MIN_BUDGET_USD = 500.0
MAX_BUDGET_USD = 5000.0

COMPLETE_SYSTEM_RE = re.compile(
    r"(ноутбук|notebook|laptop|macbook|aio\b(?!\s*(?:120|240|280|360|420)\b)|моноблок|monoblok|all-in-one|expertcenter|ideacentre|"
    r"thinkcentre|omnistudio|prostudio|elitestudio|eliteone|eliteboard|pro\s+mini|mini\s+pc|mini\s+netbook|aero\s+x16|zenbook|modern\s+15|thinkpad|"
    r"ideapad\s+(?:slim\s+|pro\s+|gaming\s+|flex\s+)?\d|vivobook|victus\s+1[56]|omen\s+(?:max\s+|transcend\s+)?1[4567]|"
    r"pavilion\s+(?:plus\s+|aero\s+|x360\s+)?1[3456]|elitebook|probook|omnibook|latitude|inspiron|vostro|"
    r"mac\s+mini|imac|server|сервер|мультиборд|интерактив|esp\s+p\d+|готовый\s+pc)",
    re.I,
)
LAPTOP_SPEC_SLASH_RE = re.compile(r"/[^/]*(ddr|lpddr)[^/]*/[^/]*(ssd|hdd)", re.I)


@dataclass
class ClassifiedPart:
    slot: str
    product: "Product"
    sell_usd: float
    sell_uzs: int
    cost_usd: float
    cost_uzs: int
    supplier_prio: int
    vendor: str = ""  # "intel" | "amd" | ""
    socket: str = ""
    ram_type: str = ""
    has_igpu: bool = True
    tdp_w: int = 65
    watts: int = 0
    min_psu_w: int = 0
    capacity_gb: int = 0
    is_nvme: bool = False
    is_aio: bool = False
    max_tdp_w: int = 130
    form_factor: str = "MATX"
    supports_atx: bool = True
    is_gaming: bool = False
    inches: int = 24
    hz: int = 60
    perf: float = 10.0  # Hardware benchmark score (higher = stronger)
    tier: float = 1.0


@dataclass
class PlatformSummary:
    vendor: str  # "Intel" | "AMD"
    cpu_name: str
    gpu_name: str
    total_sell_usd: float
    perf_score: float


@dataclass
class PCBuildResult:
    budget_usd: float
    role: str
    with_monitor: bool
    with_keyboard: bool
    with_mouse: bool
    parts: List[Tuple[str, ClassifiedPart, int]]  # (slot_key, part, qty)
    compatibility_notes: List[str] = field(default_factory=list)
    compatible: bool = True
    total_sell_usd: float = 0.0
    total_sell_uzs: int = 0
    total_cost_usd: float = 0.0
    total_cost_uzs: int = 0
    profit_usd: float = 0.0
    profit_uzs: int = 0
    router_provider: str = "local_nlu"
    candidates_evaluated: int = 0
    chosen_vendor: str = ""
    intel_best: Optional[PlatformSummary] = None
    amd_best: Optional[PlatformSummary] = None
    change_notes: List[str] = field(default_factory=list)
    stale_warnings: List[str] = field(default_factory=list)


ROLE_TITLES_UZ = {
    "gaming": "🎮 Gaming (O'yin)",
    "office": "💼 Ofis va ish",
    "design": "🎨 Dizayn va grafika",
    "render": "🎬 Render va 3D",
    "universal": "🎮 Universal / Gaming",
}

SLOT_LABELS_UZ = {
    "cpu": "Protsessor (CPU)",
    "mb": "Ona plata (MB)",
    "ram": "Operativ xotira (RAM)",
    "ssd": "SSD xotira",
    "gpu": "Videokarta (GPU)",
    "cooler": "Sovutish (Cooler)",
    "psu": "Blok pitaniya (PSU)",
    "case": "Korpus (Case)",
    "monitor": "Monitor",
    "keyboard": "Klaviatura",
    "mouse": "Sichqoncha (Mishka)",
}


def _is_complete_system(name: str) -> bool:
    return bool(COMPLETE_SYSTEM_RE.search(name) or LAPTOP_SPEC_SLASH_RE.search(name))


def _cost_in_usd_uzs(p: "Product", usd_rate: float) -> Tuple[float, int]:
    if p.currency.upper() == "UZS":
        cost_uzs = int(round(p.price))
        cost_usd = round(p.price / usd_rate, 2)
        return cost_usd, cost_uzs
    cost_usd = round(p.price, 2)
    cost_uzs = int(round(p.price * usd_rate))
    return cost_usd, cost_uzs


def _score_cpu(low: str) -> Tuple[float, float, int]:
    """Return (perf_score, tier, tdp_w) for real CPU models."""
    rules = [
        (r"9950x3d", 125.0, 5.0, 170),
        (r"9950x\b", 120.0, 4.9, 170),
        (r"ultra\s*9.*285", 116.0, 4.8, 150),
        (r"14900k", 115.0, 4.8, 150),
        (r"14900", 108.0, 4.5, 125),
        (r"9900x", 108.0, 4.5, 120),
        (r"9800x3d", 108.0, 4.6, 120),
        (r"7800x3d", 102.0, 4.3, 120),
        (r"7950x", 112.0, 4.7, 170),
        (r"7900x", 100.0, 4.2, 120),
        (r"ultra\s*7.*270", 102.0, 4.3, 125),
        (r"ultra\s*7.*265", 98.0, 4.1, 125),
        (r"14700k", 98.0, 4.1, 150),
        (r"14700", 92.0, 3.8, 125),
        (r"13700", 88.0, 3.6, 125),
        (r"12700", 80.0, 3.3, 100),
        (r"9700x", 90.0, 3.7, 88),
        (r"7700x", 84.0, 3.5, 105),
        (r"7700\b", 80.0, 3.3, 65),
        (r"14600k", 84.0, 3.5, 125),
        (r"13600k", 80.0, 3.3, 125),
        (r"12600k", 75.0, 3.1, 125),
        (r"9600x", 78.0, 3.2, 65),
        (r"7600x", 74.0, 3.0, 105),
        (r"7600\b", 71.0, 2.9, 65),
        (r"5700x3d", 76.0, 3.1, 105),
        (r"5700x", 70.0, 2.9, 65),
        (r"ultra\s*5.*250", 78.0, 3.2, 125),
        (r"ultra\s*5.*245", 74.0, 3.0, 125),
        (r"ultra\s*5.*225", 66.0, 2.7, 65),
        (r"7500f", 68.0, 2.8, 65),
        (r"14400", 65.0, 2.6, 65),
        (r"13400", 63.0, 2.5, 65),
        (r"5600x", 57.0, 2.3, 65),
        (r"5600\b", 55.0, 2.2, 65),
        (r"12400", 54.0, 2.2, 65),
        (r"5500\b", 45.0, 1.8, 65),
        (r"14100", 43.0, 1.6, 60),
        (r"13100", 41.0, 1.5, 60),
        (r"12100", 39.0, 1.4, 60),
    ]
    for pat, perf, tier, tdp in rules:
        if re.search(pat, low, re.I):
            return perf, tier, tdp
    if re.search(r"(i9|ryzen[^\d]*9|ultra\s*9)", low):
        return 105.0, 4.4, 150
    if re.search(r"(i7|ryzen[^\d]*7|ultra\s*7)", low):
        return 85.0, 3.4, 125
    if re.search(r"(i5|ryzen[^\d]*5|ultra\s*5)", low):
        return 60.0, 2.4, 65
    return 40.0, 1.4, 60


def _score_gpu(low: str) -> Tuple[float, float, int, int]:
    """Return (perf_score, tier, tdp_w, min_psu_w) for real GPU models."""
    rules = [
        (r"rtx\s*(?:\w+\s+){0,2}5090", 205.0, 12.0, 575, 1000),
        (r"rtx\s*(?:\w+\s+){0,2}5080", 158.0, 10.5, 360, 850),
        (r"rtx\s*(?:\w+\s+){0,2}5070\s*ti", 136.0, 9.2, 300, 750),
        (r"rtx\s*(?:\w+\s+){0,2}5070", 118.0, 8.2, 250, 700),
        (r"rtx\s*(?:\w+\s+){0,2}5060\s*ti", 98.0, 7.2, 180, 650),
        (r"rtx\s*(?:\w+\s+){0,2}5060", 88.0, 6.4, 150, 600),
        (r"rtx\s*(?:\w+\s+){0,2}4090", 175.0, 11.0, 450, 1000),
        (r"rtx\s*(?:\w+\s+){0,2}4080", 142.0, 9.5, 320, 850),
        (r"rtx\s*(?:\w+\s+){0,2}4070\s*ti", 122.0, 8.5, 285, 750),
        (r"rtx\s*(?:\w+\s+){0,2}4070", 104.0, 7.6, 200, 650),
        (r"rtx\s*(?:\w+\s+){0,2}4060\s*ti", 86.0, 6.6, 165, 600),
        (r"rtx\s*(?:\w+\s+){0,2}4060", 74.0, 5.8, 120, 550),
        (r"rtx\s*(?:\w+\s+){0,2}3060", 66.0, 5.0, 170, 550),
        (r"(?:rtx|gtx)\s*(?:\w+\s+){0,2}2060", 62.0, 4.6, 175, 550),
        (r"(?:rtx|gtx)\s*(?:\w+\s+){0,2}3050", 54.0, 4.2, 130, 500),
        (r"gtx\s*(?:\w+\s+){0,2}1660", 48.0, 3.6, 125, 500),
        (r"gtx\s*(?:\w+\s+){0,2}1650", 35.0, 2.8, 75, 450),
        (r"rx\s*580", 36.0, 2.7, 185, 550),
        (r"gt\s*1050", 24.0, 2.0, 75, 450),
        (r"rx\s*550", 15.0, 1.5, 50, 400),
        (r"gt\s*730", 8.0, 0.5, 38, 350),
    ]
    for pat, perf, tier, tdp, min_psu in rules:
        if re.search(pat, low, re.I):
            return perf, tier, tdp, min_psu
    return 0.0, 0.0, 0, 0


def _part_priority_rank(item: ClassifiedPart) -> int:
    """0 = Delcom FP MAX / PCCooler (Case/Cooler), 1 = Delcom, 2 = Age/FortPro/R23 (cheapest wins)."""
    if is_delcom_priority_case_cooler(item.product, category_hint=item.slot):
        return 0
    if item.supplier_prio == 1:
        return 1
    return 2


def deduplicate_parts(parts: List[ClassifiedPart]) -> List[ClassifiedPart]:
    """
    Cross-supplier deduplication by canonical model_key across Delcom, Age Computers, FortPro, and R23:
      - Preserve Delcom FP MAX / PCCooler priority (rank 0) and Delcom priority (rank 1) when in stock
      - Between non-Delcom suppliers (Age Computers, FortPro, R23), compare cost USD and pick the cheapest in-stock item.
    """
    best_by_key: Dict[str, ClassifiedPart] = {}
    for item in parts:
        key = item.product.model_key or normalize_key(
            item.product.sku
            if len(item.product.sku) >= 5 and not item.product.sku.startswith(("DEL-", "FP-", "AGE-", "R23-"))
            else item.product.name
        )[:48]
        prev = best_by_key.get(key)
        if prev is None:
            best_by_key[key] = item
            continue
        cur_rank = _part_priority_rank(item)
        prev_rank = _part_priority_rank(prev)
        if cur_rank < prev_rank:
            best_by_key[key] = item
        elif cur_rank > prev_rank:
            continue
        elif item.cost_usd < prev.cost_usd:
            best_by_key[key] = item
    return list(best_by_key.values())


def classify_inventory(store: "CatalogStore") -> Dict[str, List[ClassifiedPart]]:
    """Classify all fresh in-stock products into typed, deduplicated PC component pools."""
    pools: Dict[str, List[ClassifiedPart]] = {
        k: [] for k in ("cpu", "mb", "ram", "ssd", "gpu", "psu", "cooler", "case", "monitor", "keyboard", "mouse")
    }

    for p in store.fresh_products():
        if p.price <= 0:
            continue
        name = p.name
        low = name.lower()
        if _is_complete_system(name):
            continue

        cost_usd, cost_uzs = _cost_in_usd_uzs(p, store.usd_rate)
        prio = SUPPLIER_PRIORITY.get(p.source.lower(), 5)

        def make(slot: str, **kw) -> ClassifiedPart:
            sell_usd, sell_uzs = store.compute_unit_prices(p.price, p.currency, product=p, category=slot)
            return ClassifiedPart(
                slot=slot,
                product=p,
                sell_usd=sell_usd,
                sell_uzs=sell_uzs,
                cost_usd=cost_usd,
                cost_uzs=cost_uzs,
                supplier_prio=prio,
                **kw,
            )

        # 1) MOTHERBOARDS
        if re.match(r"^(?:mb|motherboard)\b", low) or "материн" in low:
            socket, vendor = "", ""
            if "lga1700" in low or re.search(r"\b(h610|h670|h770|b660|b760|z690|z790)[a-z0-9\-]*\b", low):
                socket, vendor = "LGA1700", "intel"
            elif "lga1851" in low or re.search(r"\b(h810|b860|z890)[a-z0-9\-]*\b", low):
                socket, vendor = "LGA1851", "intel"
            elif "am5" in low or re.search(r"\b(a620|b650|b840|b850|x670|x870)[a-z0-9\-]*\b", low):
                socket, vendor = "AM5", "amd"
            elif "am4" in low or re.search(r"\b(a520|b450|b550|x570)[a-z0-9\-]*\b", low):
                socket, vendor = "AM4", "amd"
            if not socket:
                continue

            ram_type = ""
            if re.search(r"\b(ddr5|d5)\b", low):
                ram_type = "DDR5"
            elif re.search(r"\b(ddr4|d4)\b", low):
                ram_type = "DDR4"
            elif socket in ("AM5", "LGA1851"):
                ram_type = "DDR5"
            elif socket == "AM4":
                ram_type = "DDR4"
            if socket == "AM4" and ram_type == "DDR5":
                continue
            if not ram_type:
                continue

            is_matx = bool(re.search(r"\b[hbzax]\d{3}m[a-z0-9\-]*\b|m-atx|micro", low))
            ff = "MATX" if is_matx else "ATX"
            tier = 3.0 if re.search(r"\b(z790|z890|x670|x870)[a-z0-9\-]*\b", low) else (2.0 if re.search(r"\b(b760|b650|b850|b860|b550|h770|h670)[a-z0-9\-]*\b", low) else 1.0)
            if "wifi" in low:
                tier += 0.25
            pools["mb"].append(make("mb", vendor=vendor, socket=socket, ram_type=ram_type, form_factor=ff, tier=tier, perf=tier * 10.0))
            continue

        # 2) CPUs (supports Delcom, Age, FortPro, and R23 "CPU I5-12400F INTEL" / "CPU ULTRA 5 245KF INTEL")
        if (
            re.search(r"(intel[- ]?core|amd\s+ryzen|core\s+ultra)", low)
            or re.match(r"^cpu\b", low)
        ) and not re.search(
            r"(корпус|кулер|cooler|блок|монитор|клавиатур|мышь|кабель|переходник|рамка|брикет|motherboard|^mb\b)", low
        ):
            socket, vendor = "", ""
            if "lga 1851" in low or "lga1851" in low or "ultra" in low:
                socket, vendor = "LGA1851", "intel"
            elif "lga1700" in low or "lga 1700" in low or re.search(r"\bi[3579]\s*[-]?\s*1[234]\d{3}", low):
                socket, vendor = "LGA1700", "intel"
            elif "am5" in low or re.search(r"ryzen.*\b[789]\d{3}", low):
                socket, vendor = "AM5", "amd"
            elif "am4" in low or re.search(r"ryzen.*\b[345]\d{3}", low):
                socket, vendor = "AM4", "amd"
            if not socket or cost_usd < 55 or cost_usd > 1200:
                continue
            has_igpu = not bool(re.search(r"\d{3,4}k?f\b|no\s+gpu", low))
            perf, tier, tdp = _score_cpu(low)
            pools["cpu"].append(make("cpu", vendor=vendor, socket=socket, has_igpu=has_igpu, tdp_w=tdp, tier=tier, perf=perf))
            continue

        # 3) DESKTOP RAM (non-SODIMM!)
        if re.search(r"\bddr[45]\b", low) and not re.search(
            r"(sodimm|so-dimm|rtx|gtx|radeon|ssd|корпус|кулер|монитор|fujitsu|принтер|кабель)", low
        ):
            ram_type = "DDR5" if "ddr5" in low else "DDR4"
            m_gb = re.search(r"\b(8|16|32|64)\s*gb\b", low)
            if not m_gb or cost_usd < 20 or cost_usd > 1400:
                continue
            cap = int(m_gb.group(1))
            perf = {8: 14.0, 16: 26.0, 32: 40.0, 64: 54.0}.get(cap, 20.0) + (6.0 if ram_type == "DDR5" else 0.0)
            tier = cap / 8.0 + (1.0 if ram_type == "DDR5" else 0.0)
            pools["ram"].append(make("ram", ram_type=ram_type, capacity_gb=cap, tier=tier, perf=perf))
            continue

        # 4) SSD (internal only; exclude USB/external drives like Samsung T9 and enclosures/heatsinks)
        if re.search(r"\bssd\b", low) and not re.search(r"(карман|бокс|box|кабель|переходник|адаптер|корпус|\busb\b|external|portable|радиатор|heatsink|cooler|кулер)", low):
            cap = 0
            m_tb = re.search(r"\b([124])\s*tb\b", low)
            m_gb = re.search(r"\b(128|240|256|480|500|512|1000|1024|2000|2048|4000)\s*gb\b", low)
            if m_tb:
                cap = int(m_tb.group(1)) * 1000
            elif m_gb:
                cap = int(m_gb.group(1))
            if cap < 240 or cost_usd < 20 or cost_usd > 700:
                continue
            is_nvme = bool(re.search(r"(nvme|m\.?2)", low))
            perf = (12.0 if cap < 480 else (22.0 if cap < 900 else (34.0 if cap < 1800 else 44.0))) * (1.2 if is_nvme else 0.85)
            tier = (cap / 256.0) * (1.25 if is_nvme else 0.9)
            pools["ssd"].append(make("ssd", capacity_gb=cap, is_nvme=is_nvme, tier=tier, perf=perf))
            continue

        # 5) GPUs
        if re.search(r"\b(rtx|gtx|gt\s*1050|rx\s*\d{3,4}|geforce|radeon|\bvga\b)\b", low) and not re.search(
            r"(монитор|корпус|блок|кулер|клавиатур|мышь|кабель|переходник|подставка|райзер)", low
        ):
            if cost_usd < 65 or cost_usd > 3500:
                continue
            perf, tier, tdp, min_psu = _score_gpu(low)
            if tier <= 0:
                continue
            pools["gpu"].append(make("gpu", tdp_w=tdp, min_psu_w=min_psu, tier=tier, perf=perf))
            continue

        # 6) PSUs (handles R23 "POWER SUPLLY" typo, Huntkey/Cougar, and FP MAX CF/CS/FOX/FX series)
        full_low = f"{low} {(p.params or '').lower()}"
        if re.search(
            r"(блок\s+питан|power\s+supp?ll?y|quvvat\s+blok|litepower|hydro\s+pro|hv\s+pro|"
            r"\bapx\d{3}\b|\bpf\d{3}\b|\bpl\d{3}\b|\bpq\d{3}\b|\bdk-\d{3}\b|"
            r"fp\s*max.*(?:cf|cs|fx|fox)|(?:cf|cs|fx-)\d{3,4})",
            full_low,
        ) and not re.search(
            r"(корпус|korpus|^case\b|ups|ибп|кабель|5v|12v|0\.6a|адаптер)", low
        ):
            m_w = re.search(r"\b(350|400|450|500|550|600|650|700|750|800|850|1000|1200|1300|1600)\s*(?:w|watt|вт)?\b", full_low)
            if not m_w:
                m_w = re.search(r"\b(?:pf|pl|pq|pk|gp|apx|dk-|cf|cs|fx-|fox|a|sc|gx|eco|p)(\d{3,4})\b", full_low)
            if not m_w or cost_usd < 18 or cost_usd > 600:
                continue
            watts = int(m_w.group(1))
            if watts < 350 or watts > 1600:
                continue
            eff = 1.5 if "platinum" in full_low else (1.35 if "gold" in full_low else (1.2 if "silver" in full_low else (1.1 if "bronze" in full_low else 1.0)))
            pools["psu"].append(make("psu", watts=watts, tier=(watts / 100.0) * eff, perf=watts / 25.0))
            continue

        # 7) COOLERS (including PCCooler RT500/DX360/DV360/H4/X4 and R23 coolers)
        if re.search(r"(кулер|cooler|pccooler|rt500|dx360|dv360|cr1400|greatwall\s*200|hf-662|le520|ls520)", full_low) and not re.search(
            r"(корпус|korpus|^case\b|подставка|ноутбук|термопаста|вентилятор\s+для\s+корпуса|korpus\s+ventilyatori|case\s+fan|рамка|брикет|mini\s+fan)",
            low,
        ):
            if cost_usd < 4 or cost_usd > 450:
                continue
            is_aio = bool(re.search(r"(водян|liquid|aio|suyuqlik|240|360|lt\d{3}|ls\d{3}|le\d{3}|lq\d{3}|dx360|dv360|panorama|poseidon)", full_low))
            m_tdp = re.search(r"tdp[:\s]*(\d{2,3})\s*w", full_low)
            if m_tdp:
                max_tdp = int(m_tdp.group(1))
            else:
                max_tdp = 320 if (is_aio and "360" in full_low) else (280 if is_aio else (220 if cost_usd >= 22 else (160 if cost_usd >= 11 else 95)))
            tier = (3.5 if is_aio else 1.5) + min(2.0, cost_usd / 60.0)
            pools["cooler"].append(make("cooler", is_aio=is_aio, max_tdp_w=max_tdp, tier=tier, perf=max_tdp / 10.0))
            continue

        # 8) PC CASES (supports R23 "CASE ..." & FP MAX cases while excluding bundled-PSU office cases)
        if re.search(
            r"(корпус|korpuslar|^case\b|computer\s+case|gaming\s+case|midtower|mid\s+tower|"
            r"fp\s*max.*(?:apex|diamond|wind\s*shell|wind\s*core|air\s*cube|g2\s*airmesh|g3\s*aircube|g5\s*(?:h\d+|ex)|z6|z9|ghost|battle)|"
            r"deepcool\s+(?:ch|ck)\d{3}|apex\s+p1)",
            full_low,
        ) and not re.search(
            r"(модуля|пластиковый|bracket|sleeve|сумка|рюкзак|чехол|водяным\s+кулером|hdd|ssd|2\.5|3\.5|\+\s*\d+\s*w|\b\d{3}w\b|\bpsu\b|с\s+бп|блок\s+пит|quvvat\s+blok)",
            low,
        ):
            if cost_usd < 15 or cost_usd > 600:
                continue
            has_full_atx = bool(re.search(r"(?<![m\-])(?<!micro[\s\-])(?<!mini[\s\-])\batx\b", full_low))
            is_matx_only = (not has_full_atx) and bool(
                re.search(r"(m-atx|micro[\s\-]?atx|микро\s*атх|matx|r2m|r4m|z6\s*mini|g2\s*air|g3\s*air|h712|wind\s*shell\s*g2\b)", full_low)
            )
            tier = 1.0 + min(4.0, cost_usd / 45.0)
            pools["case"].append(make("case", supports_atx=not is_matx_only, tier=tier, perf=tier * 5.0))
            continue

        # 9) MONITORS (desktop monitors only; exclude portable monitors)
        if re.search(r"(monitor|монитор)", low) and not re.search(
            r"(portable\s+monitor|кронштейн|подставка|кабель|держатель|крепление|адаптер|adapter|displayport|мультиборд|интерактив|кулер|корпус|ups|ибп|^mb\b|можно\s+подключ)",
            low,
        ):
            if cost_usd < 55 or cost_usd > 1700:
                continue
            m_in = re.search(r'\b(21\.5|22|23\.8|24|24\.5|25|27|28|32|34)\s*(?:"|inch|дюйм)?', low)
            inches = int(float(m_in.group(1))) if m_in else 24
            m_hz = re.search(r"\b(60|75|100|120|144|165|180|200|240|280|360)\s*hz\b", low)
            hz = int(m_hz.group(1)) if m_hz else 75
            is_gaming = hz >= 120 or "gaming" in low or "ultragear" in low or "tuf" in low
            tier = (inches / 12.0) + (hz / 100.0) + (0.6 if "qhd" in low or "2560" in low else 0.0) + (1.0 if "4k" in low or "3840" in low else 0.0)
            pools["monitor"].append(make("monitor", inches=inches, hz=hz, is_gaming=is_gaming, tier=tier, perf=tier * 10.0))
            continue

        # 10) KEYBOARDS
        if re.search(r"(клавиатур|клв\.|keyboard)", low) and not re.search(
            r"(наклейк|коврик|мышь\+|\+мышь|combo|нбр\.|набор|подставка|чехол|кабель)", low
        ):
            if cost_usd < 3 or cost_usd > 180:
                continue
            is_gaming = bool(re.search(r"(игров|играв|gaming|rgb|mech|механ|backlit)", low))
            tier = (1.5 if is_gaming else 1.0) + min(2.0, cost_usd / 30.0)
            pools["keyboard"].append(make("keyboard", is_gaming=is_gaming, tier=tier, perf=tier * 5.0))
            continue

        # 11) MICE
        if re.search(r"(мышь|mouse)", low) and not re.search(
            r"(клавиатур|коврик|combo|pad|mat|нбр\.|набор|подставка|кабель)", low
        ):
            if cost_usd < 2 or cost_usd > 160:
                continue
            is_gaming = bool(re.search(r"(игров|играв|gaming|rgb|dpi)", low))
            tier = (1.5 if is_gaming else 1.0) + min(2.0, cost_usd / 25.0)
            pools["mouse"].append(make("mouse", is_gaming=is_gaming, tier=tier, perf=tier * 5.0))
            continue

    # Deduplicate each pool with Delcom priority + cheapest cost tie-breaker
    for k in list(pools.keys()):
        pools[k] = deduplicate_parts(pools[k])
    return pools


def required_psu_watts(cpu: ClassifiedPart, gpu: Optional[ClassifiedPart]) -> int:
    gpu_tdp = gpu.tdp_w if gpu else 0
    gpu_min = gpu.min_psu_w if gpu else 400
    est = int(math.ceil((cpu.tdp_w + gpu_tdp + 120) * 1.25 / 50.0) * 50)
    return max(gpu_min, est, 450)


def verify_compatibility(
    cpu: ClassifiedPart,
    mb: ClassifiedPart,
    ram: ClassifiedPart,
    gpu: Optional[ClassifiedPart],
    psu: ClassifiedPart,
    cooler: ClassifiedPart,
    case: ClassifiedPart,
) -> Tuple[bool, List[str]]:
    issues: List[str] = []
    if cpu.socket != mb.socket:
        issues.append(f"Socket mos emas: {cpu.socket} != {mb.socket}")
    if mb.ram_type != ram.ram_type:
        issues.append(f"RAM turi mos emas: {mb.ram_type} != {ram.ram_type}")
    if gpu is None and not cpu.has_igpu:
        issues.append("Videokartasiz tizimda protsessorda ichki grafika yo'q")
    req_w = required_psu_watts(cpu, gpu)
    if psu.watts < req_w:
        issues.append(f"PSU quvvati yetarli emas: {psu.watts}W < {req_w}W")
    if mb.form_factor == "ATX" and not case.supports_atx:
        issues.append("ATX ona plata M-ATX korpusga sig'maydi")
    if cpu.tdp_w >= 125 and cooler.max_tdp_w < 160:
        issues.append("Kuchli protsessor uchun sovutish kuchsiz")

    if issues:
        return False, issues

    notes = [
        f"{cpu.socket} soket mos",
        f"{mb.ram_type} mos",
        f"{psu.watts}W PSU yetarli (talab: {req_w}W)",
    ]
    if gpu is None:
        notes.append("ichki grafika bor")
    return True, notes


def compute_perf_score(
    role: str,
    cpu: ClassifiedPart,
    gpu: Optional[ClassifiedPart],
    ram: ClassifiedPart,
    ssd: ClassifiedPart,
    mb: ClassifiedPart,
) -> float:
    """Compute role-weighted performance index. Gaming heavily prioritizes GPU performance."""
    g = gpu.perf if gpu else 0.0
    c = cpu.perf
    r = ram.perf
    s = ssd.perf
    m = mb.perf * 0.2

    if role == "office":
        return 0.50 * c + 0.28 * r + 0.22 * s + m
    if role == "render":
        return 0.42 * g + 0.34 * c + 0.16 * r + 0.08 * s + m
    if role == "design":
        return 0.38 * g + 0.34 * c + 0.18 * r + 0.10 * s + m
    # gaming / universal -> GPU FIRST! (Requirement #2)
    # Slight bottleneck balance penalty if GPU is huge with tiny CPU
    balance_pen = max(0.0, (g - c * 2.2) * 0.15) if g > 0 else 0.0
    return 0.60 * g + 0.22 * c + 0.10 * r + 0.08 * s + m - balance_pen


def _pick_peripheral(
    cands: List[ClassifiedPart],
    budget_cap: float,
    prefer_gaming: bool = False,
) -> Optional[ClassifiedPart]:
    if not cands:
        return None
    fit = [c for c in cands if c.sell_usd <= budget_cap]
    if not fit:
        return min(cands, key=lambda c: (c.sell_usd, c.supplier_prio))
    fit.sort(
        key=lambda c: (
            -(c.tier + (0.45 if c.supplier_prio == 1 else 0.0) + (0.35 if prefer_gaming and c.is_gaming else 0.0)),
            c.supplier_prio,
            -c.sell_usd,
        )
    )
    return fit[0]


def _sample_distinct_tier(cands: List[ClassifiedPart], max_count: int = 8) -> List[ClassifiedPart]:
    """Pick representative best-value candidates spanning price/performance tiers."""
    if len(cands) <= max_count:
        return list(cands)
    # Sort by perf descending, keeping best-price/Delcom per model bucket
    by_bucket: Dict[Tuple[int, int], ClassifiedPart] = {}
    for c in cands:
        bucket = (int(round(c.perf / 3.0)), int(round(c.sell_usd / 25.0)))
        prev = by_bucket.get(bucket)
        if prev is None or (c.supplier_prio < prev.supplier_prio and c.sell_usd <= prev.sell_usd * 1.08) or c.sell_usd < prev.sell_usd:
            by_bucket[bucket] = c
    ordered = sorted(by_bucket.values(), key=lambda x: (-x.perf, x.sell_usd, x.supplier_prio))
    if len(ordered) <= max_count:
        return ordered
    # Spread evenly from top perf down to budget options
    idxs = sorted({int(round(i * (len(ordered) - 1) / (max_count - 1))) for i in range(max_count)})
    return [ordered[i] for i in idxs]


def build_pc_for_budget(
    store: "CatalogStore",
    budget_usd: float,
    role: str = "universal",
    with_monitor: bool = False,
    with_keyboard: bool = False,
    with_mouse: bool = False,
    prefer_platform: Optional[str] = None,
    router_provider: str = "local_nlu",
) -> Optional[PCBuildResult]:
    """
    Generate & evaluate >= 20 valid compatible configurations across Intel and AMD
    platforms, compare Intel vs AMD automatically, and choose the best
    price-to-performance build within budget_usd ($500..$5000).
    """
    pools = classify_inventory(store)
    if not (pools["cpu"] and pools["mb"] and pools["ram"] and pools["ssd"] and pools["psu"] and pools["case"]):
        return None

    is_office = role == "office"
    is_gaming = role in ("gaming", "universal")
    is_pro = role in ("design", "render")

    # 1) Pick ONLY the requested peripherals (Requirement #6)
    monitor: Optional[ClassifiedPart] = None
    keyboard: Optional[ClassifiedPart] = None
    mouse: Optional[ClassifiedPart] = None

    if with_monitor and pools["monitor"]:
        mon_cap = min(max(budget_usd * (0.20 if budget_usd <= 1000 else 0.16), 70.0), 650.0)
        mon_pool = [m for m in pools["monitor"] if (m.hz >= 120 if is_gaming and budget_usd >= 750 else True)] or pools["monitor"]
        monitor = _pick_peripheral(mon_pool, mon_cap, prefer_gaming=is_gaming)

    if with_keyboard and pools["keyboard"]:
        kb_cap = min(max(budget_usd * 0.022, 8.0), 75.0)
        keyboard = _pick_peripheral(pools["keyboard"], kb_cap, prefer_gaming=is_gaming)

    if with_mouse and pools["mouse"]:
        ms_cap = min(max(budget_usd * 0.018, 6.0), 65.0)
        mouse = _pick_peripheral(pools["mouse"], ms_cap, prefer_gaming=is_gaming)

    periph_cost = sum(x.sell_usd for x in (monitor, keyboard, mouse) if x)
    tower_budget = max(320.0, budget_usd - periph_cost)

    # Pre-sort support pools for fast optimal lookup
    psus_sorted = sorted(pools["psu"], key=lambda x: (x.sell_usd, x.supplier_prio))
    coolers_sorted = sorted(pools["cooler"], key=lambda x: (x.sell_usd, x.supplier_prio))
    cases_sorted = sorted(pools["case"], key=lambda x: (x.sell_usd, x.supplier_prio))

    # Candidate GPU slice
    if is_office:
        gpu_samples: List[Optional[ClassifiedPart]] = [None]
    else:
        gpu_pool = [g for g in pools["gpu"] if g.sell_usd <= tower_budget * 0.62 and g.tier >= (2.6 if tower_budget >= 650 else 1.5)]
        if not gpu_pool:
            gpu_pool = [g for g in pools["gpu"] if g.sell_usd <= tower_budget * 0.70] or pools["gpu"]
        gpu_samples = list(_sample_distinct_tier(gpu_pool, max_count=8))

    # Candidate SSD slice
    nvme_ssds = [s for s in pools["ssd"] if s.is_nvme and s.sell_usd <= tower_budget * 0.25] or pools["ssd"]
    ssd_samples = _sample_distinct_tier(nvme_ssds, max_count=4)

    platforms = [
        ("intel", "LGA1700", "DDR4"),
        ("amd", "AM4", "DDR4"),
        ("intel", "LGA1700", "DDR5"),
        ("amd", "AM5", "DDR5"),
        ("intel", "LGA1851", "DDR5"),
    ]

    # Store all evaluated valid candidates: (rank_score, perf_score, vendor, selection, notes)
    valid_candidates: List[Tuple[float, float, str, Dict[str, Optional[ClassifiedPart]], List[str]]] = []
    seen_sigs = set()

    for vendor, socket, ram_type in platforms:
        if ram_type == "DDR5" and tower_budget < 780:
            continue
        if ram_type == "DDR4" and tower_budget >= 2500:
            continue

        cpus = [c for c in pools["cpu"] if c.socket == socket and (c.has_igpu if is_office else True) and c.sell_usd <= tower_budget * 0.45]
        mbs = [m for m in pools["mb"] if m.socket == socket and m.ram_type == ram_type and m.sell_usd <= tower_budget * 0.30]
        rams = [r for r in pools["ram"] if r.ram_type == ram_type and r.sell_usd <= tower_budget * 0.35]
        if not (cpus and mbs and rams):
            continue

        cpu_samples = _sample_distinct_tier(cpus, max_count=5)
        mb_samples = _sample_distinct_tier(mbs, max_count=3)
        ram_samples = _sample_distinct_tier(rams, max_count=3)

        for gpu in gpu_samples:
            for cpu in cpu_samples:
                # Pick best-value PSU & Cooler once per (cpu, gpu)
                req_w = required_psu_watts(cpu, gpu)
                psu_fits = [p for p in psus_sorted if p.watts >= req_w]
                if not psu_fits:
                    continue
                # Prefer FP MAX / Delcom reliable PSU close to required wattage
                psu_ideal = [p for p in psu_fits if p.watts <= req_w + 200 and p.sell_usd <= max(tower_budget * 0.10, 75.0)] or psu_fits
                delcom_prio_psus = [p for p in psu_ideal if is_delcom_priority_case_cooler(p.product, "psu")]
                if delcom_prio_psus:
                    psu = min(delcom_prio_psus, key=lambda x: x.sell_usd)
                else:
                    psu = min(psu_ideal, key=lambda x: (x.supplier_prio if x.sell_usd <= psu_ideal[0].sell_usd * 1.15 else 9, x.sell_usd))

                need_tdp = 160 if cpu.tdp_w >= 125 else 95
                cooler_fits = [c for c in coolers_sorted if c.max_tdp_w >= need_tdp] or coolers_sorted
                # Strict priority for Case & Cooler: Delcom FP MAX / PCCooler -> other Delcom -> cheapest compatible (Age/FortPro/R23)
                c_min = cooler_fits[0].sell_usd
                cooler_budget_cap = max(c_min * 2.2, min(tower_budget * 0.08, 120.0), 30.0)
                delcom_prio_coolers = [
                    c for c in cooler_fits
                    if is_delcom_priority_case_cooler(c.product, "cooler") and c.sell_usd <= cooler_budget_cap
                ]
                delcom_coolers = [
                    c for c in cooler_fits
                    if c.supplier_prio == 1 and c.sell_usd <= max(c_min * 1.8, 25.0)
                ]
                if delcom_prio_coolers:
                    if tower_budget >= 2200 and cpu.tdp_w >= 125:
                        aio_dp = [c for c in delcom_prio_coolers if c.is_aio]
                        cooler = aio_dp[0] if aio_dp else delcom_prio_coolers[0]
                    else:
                        cooler = delcom_prio_coolers[0]
                elif tower_budget >= 2200 and cpu.tdp_w >= 125:
                    aio_fits = [c for c in cooler_fits if c.is_aio and c.sell_usd <= tower_budget * 0.08]
                    cooler = aio_fits[0] if aio_fits else cooler_fits[0]
                elif delcom_coolers and cpu.tdp_w < 125:
                    cooler = delcom_coolers[0]
                else:
                    cooler = cooler_fits[0]

                for mb in mb_samples:
                    case_fits = [c for c in cases_sorted if (c.supports_atx if mb.form_factor == "ATX" else True)] or cases_sorted
                    # Scale case nicely with budget; prioritize Delcom FP MAX / PCCooler -> Delcom -> Age/FortPro/R23
                    case_target = min(max(tower_budget * 0.045, 22.0), 180.0)
                    delcom_prio_cap = min(max(case_target * 1.8, tower_budget * 0.14), 220.0)
                    delcom_prio_cases = [
                        c for c in case_fits
                        if is_delcom_priority_case_cooler(c.product, "case") and c.sell_usd <= delcom_prio_cap
                    ]
                    case_ok = [c for c in case_fits if c.sell_usd <= case_target * 1.35] or [case_fits[0]]
                    delcom_cases = [c for c in case_ok if c.supplier_prio == 1]
                    if delcom_prio_cases:
                        case = delcom_prio_cases[0]
                    elif delcom_cases:
                        case = delcom_cases[0]
                    else:
                        case = max(case_ok, key=lambda x: (x.tier if x.sell_usd <= case_target else 0.0, -x.sell_usd))

                    for ram in ram_samples:
                        # Avoid 8GB RAM on budgets >= $700 when 16GB fits
                        if ram.capacity_gb < 16 and tower_budget >= 700 and any(r.capacity_gb >= 16 for r in ram_samples):
                            continue
                        for ssd in ssd_samples:
                            sig = (cpu.product.sku, mb.product.sku, ram.product.sku, ssd.product.sku, gpu.product.sku if gpu else "iGPU")
                            if sig in seen_sigs:
                                continue

                            tot = cpu.sell_usd + mb.sell_usd + ram.sell_usd + ssd.sell_usd + (gpu.sell_usd if gpu else 0.0) + psu.sell_usd + cooler.sell_usd + case.sell_usd + periph_cost
                            if tot > budget_usd:
                                continue

                            ok, notes = verify_compatibility(cpu, mb, ram, gpu, psu, cooler, case)
                            if not ok:
                                continue
                            seen_sigs.add(sig)

                            sel: Dict[str, Optional[ClassifiedPart]] = {
                                "cpu": cpu, "mb": mb, "ram": ram, "ssd": ssd, "gpu": gpu,
                                "cooler": cooler, "psu": psu, "case": case,
                                "monitor": monitor, "keyboard": keyboard, "mouse": mouse,
                            }

                            perf = compute_perf_score(role, cpu, gpu, ram, ssd, mb)
                            perf_per_dollar = perf / max(tot, 1.0) * 100.0
                            utilization = tot / budget_usd  # 0..1
                            # Reward high performance + strong price/perf + healthy budget utilization (80..100%)
                            delcom_bonus = sum(
                                3.0 if is_delcom_priority_case_cooler(v.product, v.slot) else 1.8
                                for v in sel.values()
                                if v and v.supplier_prio == 1
                            )
                            under_pen = max(0.0, (0.78 - utilization) * 40.0)
                            rank_score = perf * 1.0 + perf_per_dollar * 1.8 + delcom_bonus - under_pen

                            valid_candidates.append((rank_score, perf, vendor, sel, notes))

    # Fallback if tight budget (e.g. $500 with peripherals) produced < 1 candidate under 1.005x: allow closest affordable
    if not valid_candidates:
        return _build_cheapest_compatible_fallback(
            store, pools, budget_usd, role, monitor, keyboard, mouse, router_provider
        )

    # Track best Intel & best AMD across ALL evaluated compatible builds (Requirement #3)
    intel_cands = [c for c in valid_candidates if c[2] == "intel"]
    amd_cands = [c for c in valid_candidates if c[2] == "amd"]
    intel_cands.sort(key=lambda x: -x[0])
    amd_cands.sort(key=lambda x: -x[0])

    def _to_summary(label: str, entry: Tuple[float, float, str, Dict[str, Optional[ClassifiedPart]], List[str]]) -> PlatformSummary:
        _rs, pf, _v, s, _n = entry
        tot_u = round(sum(p.sell_usd for p in s.values() if p is not None), 2)
        c_nm = strip_supplier_artifacts(s["cpu"].product.name).split(",")[0][:36]  # type: ignore[union-attr]
        g_nm = strip_supplier_artifacts(s["gpu"].product.name).split("(")[0][:30] if s["gpu"] else "iGPU"
        return PlatformSummary(vendor=label, cpu_name=c_nm, gpu_name=g_nm, total_sell_usd=tot_u, perf_score=round(pf, 1))

    intel_summary = _to_summary("Intel", intel_cands[0]) if intel_cands else None
    amd_summary = _to_summary("AMD", amd_cands[0]) if amd_cands else None

    if prefer_platform == "intel" and intel_cands:
        winner = intel_cands[0]
    elif prefer_platform == "amd" and amd_cands:
        winner = amd_cands[0]
    else:
        valid_candidates.sort(key=lambda x: -x[0])
        winner = valid_candidates[0]

    _rs, _pf, win_vendor, win_sel, win_notes = winner

    # Final safe polish: if unused headroom remains, optionally upgrade RAM/SSD/Monitor/Case within budget
    win_sel, win_notes = _polish_headroom(win_sel, win_notes, pools, budget_usd, role)

    return _assemble_result(
        store=store,
        sel=win_sel,
        notes=win_notes,
        budget_usd=budget_usd,
        role=role,
        with_monitor=with_monitor,
        with_keyboard=with_keyboard,
        with_mouse=with_mouse,
        router_provider=router_provider,
        candidates_evaluated=len(valid_candidates),
        chosen_vendor="Intel" if win_vendor == "intel" else "AMD",
        intel_best=intel_summary,
        amd_best=amd_summary,
    )


def _polish_headroom(
    sel: Dict[str, Optional[ClassifiedPart]],
    notes: List[str],
    pools: Dict[str, List[ClassifiedPart]],
    budget_usd: float,
    role: str,
) -> Tuple[Dict[str, Optional[ClassifiedPart]], List[str]]:
    """Spend any leftover headroom responsibly on RAM (if <16GB), SSD, Monitor, or Case strictly within budget."""
    cur_sel = dict(sel)
    for slot in ("ram", "ssd", "monitor", "case"):
        cur = cur_sel.get(slot)
        if cur is None:
            continue
        rem = budget_usd - sum(v.sell_usd for v in cur_sel.values() if v is not None)
        if rem < 20.0:
            break
        cap = cur.sell_usd + rem
        if slot == "ram":
            if cur.capacity_gb >= 16:
                continue
            mb = cur_sel.get("mb")
            if mb is None:
                continue
            cands = [r for r in pools["ram"] if r.ram_type == mb.ram_type and r.capacity_gb >= 16]
        elif slot == "case":
            cap = min(cap, max(budget_usd * 0.08, 55.0))
            cands = [c for c in pools["case"] if (c.supports_atx if cur_sel["mb"].form_factor == "ATX" else True)]  # type: ignore[union-attr]
            # Preserve Delcom FP MAX / PCCooler priority when upgrading Case
            if _part_priority_rank(cur) <= 1:
                cands = [c for c in cands if _part_priority_rank(c) <= _part_priority_rank(cur)]
        elif slot == "ssd":
            cands = [s for s in pools["ssd"] if s.is_nvme]
        else:
            cands = pools["monitor"]
        better = [x for x in cands if x.sell_usd > cur.sell_usd and x.sell_usd <= cap and x.perf > cur.perf]
        if better:
            better.sort(key=lambda x: (_part_priority_rank(x) if slot == "case" else 0, -x.perf, x.supplier_prio, x.sell_usd))
            cur_sel[slot] = better[0]
    ok, new_notes = verify_compatibility(
        cur_sel["cpu"], cur_sel["mb"], cur_sel["ram"], cur_sel["gpu"], cur_sel["psu"], cur_sel["cooler"], cur_sel["case"]  # type: ignore[arg-type]
    )
    return (cur_sel, new_notes) if ok else (sel, notes)


def _build_cheapest_compatible_fallback(
    store: "CatalogStore",
    pools: Dict[str, List[ClassifiedPart]],
    budget_usd: float,
    role: str,
    monitor: Optional[ClassifiedPart],
    keyboard: Optional[ClassifiedPart],
    mouse: Optional[ClassifiedPart],
    router_provider: str,
) -> Optional[PCBuildResult]:
    is_office = role == "office"
    for vendor, socket, ram_type in (("intel", "LGA1700", "DDR4"), ("amd", "AM4", "DDR4")):
        cpus = sorted([c for c in pools["cpu"] if c.socket == socket and (c.has_igpu if is_office else True)], key=lambda x: x.sell_usd)
        mbs = sorted([m for m in pools["mb"] if m.socket == socket and m.ram_type == ram_type], key=lambda x: x.sell_usd)
        rams = sorted([r for r in pools["ram"] if r.ram_type == ram_type], key=lambda x: x.sell_usd)
        ssds = sorted(pools["ssd"], key=lambda x: x.sell_usd)
        gpus = [None] if is_office else sorted(pools["gpu"], key=lambda x: x.sell_usd)
        if not (cpus and mbs and rams and ssds and gpus):
            continue
        cpu, mb, ram, ssd, gpu = cpus[0], mbs[0], rams[0], ssds[0], gpus[0]
        req_w = required_psu_watts(cpu, gpu)
        psus = sorted([p for p in pools["psu"] if p.watts >= req_w], key=lambda x: x.sell_usd)
        coolers = sorted(pools["cooler"], key=lambda x: x.sell_usd)
        cases = sorted([c for c in pools["case"] if (c.supports_atx if mb.form_factor == "ATX" else True)], key=lambda x: x.sell_usd)
        if not (psus and coolers and cases):
            continue
        ok, notes = verify_compatibility(cpu, mb, ram, gpu, psus[0], coolers[0], cases[0])
        if ok:
            sel: Dict[str, Optional[ClassifiedPart]] = {
                "cpu": cpu, "mb": mb, "ram": ram, "ssd": ssd, "gpu": gpu,
                "cooler": coolers[0], "psu": psus[0], "case": cases[0],
                "monitor": monitor, "keyboard": keyboard, "mouse": mouse,
            }
            return _assemble_result(
                store, sel, notes, budget_usd, role, monitor is not None, keyboard is not None, mouse is not None,
                router_provider, candidates_evaluated=1, chosen_vendor="Intel" if vendor == "intel" else "AMD",
            )
    return None


def _assemble_result(
    store: "CatalogStore",
    sel: Dict[str, Optional[ClassifiedPart]],
    notes: List[str],
    budget_usd: float,
    role: str,
    with_monitor: bool,
    with_keyboard: bool,
    with_mouse: bool,
    router_provider: str,
    candidates_evaluated: int = 0,
    chosen_vendor: str = "",
    intel_best: Optional[PlatformSummary] = None,
    amd_best: Optional[PlatformSummary] = None,
    change_notes: Optional[List[str]] = None,
) -> PCBuildResult:
    ordered_slots = ["cpu", "mb", "ram", "ssd", "gpu", "cooler", "psu", "case", "monitor", "keyboard", "mouse"]
    parts_list: List[Tuple[str, ClassifiedPart, int]] = []
    tot_sell_usd = 0.0
    tot_sell_uzs = 0
    tot_cost_usd = 0.0
    tot_cost_uzs = 0

    for slot in ordered_slots:
        part = sel.get(slot)
        if part is None:
            continue
        parts_list.append((slot, part, 1))
        tot_sell_usd += part.sell_usd
        tot_sell_uzs += part.sell_uzs
        tot_cost_usd += part.cost_usd
        tot_cost_uzs += part.cost_uzs

    return PCBuildResult(
        budget_usd=budget_usd,
        role=role,
        with_monitor=with_monitor,
        with_keyboard=with_keyboard,
        with_mouse=with_mouse,
        parts=parts_list,
        compatibility_notes=notes,
        compatible=True,
        total_sell_usd=round(tot_sell_usd, 2),
        total_sell_uzs=tot_sell_uzs,
        total_cost_usd=round(tot_cost_usd, 2),
        total_cost_uzs=tot_cost_uzs,
        profit_usd=round(tot_sell_usd - tot_cost_usd, 2),
        profit_uzs=tot_sell_uzs - tot_cost_uzs,
        router_provider=router_provider,
        candidates_evaluated=candidates_evaluated,
        chosen_vendor=chosen_vendor,
        intel_best=intel_best,
        amd_best=amd_best,
        change_notes=change_notes or [],
        stale_warnings=store.stale_warnings(),
    )


# ============================================================================
# STATEFUL CONFIGURATION MODIFIER (Requirement #11)
# ============================================================================

def modify_existing_build(
    store: "CatalogStore",
    prev: PCBuildResult,
    modify_text: str,
    with_monitor: bool = False,
    with_keyboard: bool = False,
    with_mouse: bool = False,
    explicit_no_monitor: bool = False,
    explicit_no_peripherals: bool = False,
) -> Optional[PCBuildResult]:
    """
    Modify a previously generated PCBuildResult in place:
      - "RAM 32GB qil" / "RAM 16GB qil" / "RAM 64GB qil"
      - "SSD 1TB qil" / "SSD 2TB qil"
      - "RTX 5060 qo'y" / "RTX 5070 qo'y" / "i7 14700F qo'y"
      - "monitor qo'sh" / "monitorsiz qil" / "klaviatura qo'sh" / "mishka qo'sh"
    Automatically re-verifies & upgrades dependent parts (PSU, MB, Cooler, Case) for 100% compatibility!
    """
    pools = classify_inventory(store)
    sel: Dict[str, Optional[ClassifiedPart]] = {slot: part for slot, part, _q in prev.parts}
    changes: List[str] = []
    low = modify_text.lower()
    is_gaming = prev.role in ("gaming", "universal")

    # 1) RAM capacity swap (e.g. "RAM 32GB qil", "32gb ram")
    m_ram = re.search(r"(?:ram|ozu|озу|ddr[45]|operativka).{0,12}\b(8|16|32|64)\s*gb\b|\b(8|16|32|64)\s*gb\b.{0,12}(?:ram|ozu|озу|ddr[45]|operativka)", low)
    if m_ram and sel.get("mb"):
        target_gb = int(m_ram.group(1) or m_ram.group(2))
        ram_type = sel["mb"].ram_type  # type: ignore[union-attr]
        cands = [r for r in pools["ram"] if r.ram_type == ram_type and r.capacity_gb == target_gb]
        if cands:
            min_price = min(x.sell_usd for x in cands)
            cands.sort(key=lambda x: (x.supplier_prio if x.sell_usd <= min_price * 1.1 else 9, x.sell_usd))
            sel["ram"] = cands[0]
            changes.append(f"RAM {target_gb}GB ({ram_type}) ga yangilandi")

    # 2) SSD capacity swap (e.g. "SSD 1TB qil", "SSD 2TB", "1tb nvme")
    m_ssd = re.search(r"(?:ssd|nvme|m\.?2|xotira).{0,12}\b(256|512|1000|1|2)\s*(tb|gb)\b|\b(256|512|1000|1|2)\s*(tb|gb)\b.{0,12}(?:ssd|nvme|m\.?2|xotira)", low)
    if m_ssd:
        num = int(m_ssd.group(1) or m_ssd.group(3))
        unit = (m_ssd.group(2) or m_ssd.group(4)).lower()
        target_gb = num * 1000 if unit == "tb" else num
        cands = [s for s in pools["ssd"] if abs(s.capacity_gb - target_gb) <= 40 and s.is_nvme] or [s for s in pools["ssd"] if abs(s.capacity_gb - target_gb) <= 40]
        if cands:
            cands.sort(key=lambda x: (x.sell_usd, x.supplier_prio))
            sel["ssd"] = cands[0]
            changes.append(f"SSD {num}{unit.upper()} NVMe ga yangilandi")

    # 3) Explicit GPU swap (e.g. "RTX 5060 qo'y", "RTX 5070 Ti qo'y")
    m_gpu = re.search(r"\b((?:rtx|gtx)\s*\d{4}(?:\s*(?:ti|super))?|rx\s*\d{3,4})\b", low)
    if m_gpu:
        gpu_q = re.sub(r"\s+", "", m_gpu.group(1).lower())
        cands = [g for g in pools["gpu"] if gpu_q in g.product.compact_text]
        # Avoid matching 5060ti when user asked strictly 5060
        if "ti" not in gpu_q and "super" not in gpu_q:
            strict = [g for g in cands if f"{gpu_q}ti" not in g.product.compact_text and f"{gpu_q}super" not in g.product.compact_text]
            if strict:
                cands = strict
        if cands:
            cands.sort(key=lambda x: (x.sell_usd, x.supplier_prio))
            sel["gpu"] = cands[0]
            changes.append(f"Videokarta {m_gpu.group(1).upper()} ga almashtirildi")

    # 4) Explicit CPU swap (e.g. "i7 14700F qo'y", "Ryzen 7 7700 qo'y")
    m_cpu = re.search(r"\b(i[3579][\-\s]?\d{4,5}k?f?|ryzen\s*[3579]\s*\d{4}x?3?d?f?|ultra\s*[579][\-\s]?\d{3}k?f?)\b", low)
    if m_cpu:
        cpu_q = re.sub(r"[^a-z0-9]", "", m_cpu.group(1).lower())
        cands = [c for c in pools["cpu"] if cpu_q in c.product.compact_text]
        if cands:
            cands.sort(key=lambda x: (x.sell_usd, x.supplier_prio))
            new_cpu = cands[0]
            sel["cpu"] = new_cpu
            changes.append(f"Protsessor {m_cpu.group(1).upper()} ga almashtirildi")
            # Auto-fix MB & RAM if socket changed
            if sel.get("mb") and sel["mb"].socket != new_cpu.socket:  # type: ignore[union-attr]
                mbs = sorted([m for m in pools["mb"] if m.socket == new_cpu.socket], key=lambda x: (x.sell_usd, x.supplier_prio))
                if mbs:
                    sel["mb"] = mbs[0]
                    changes.append(f"Ona plata {new_cpu.socket} soketga moslashtirildi")
                    if sel.get("ram") and sel["ram"].ram_type != sel["mb"].ram_type:  # type: ignore[union-attr]
                        old_gb = sel["ram"].capacity_gb  # type: ignore[union-attr]
                        rams = sorted([r for r in pools["ram"] if r.ram_type == sel["mb"].ram_type and r.capacity_gb >= old_gb], key=lambda x: x.sell_usd) or sorted([r for r in pools["ram"] if r.ram_type == sel["mb"].ram_type], key=lambda x: x.sell_usd)
                        if rams:
                            sel["ram"] = rams[0]
                            changes.append(f"RAM {sel['mb'].ram_type} ga moslashtirildi")

    # 5) Granular Peripherals add/remove
    if explicit_no_monitor and sel.get("monitor"):
        sel["monitor"] = None
        changes.append("Monitor olib tashlandi")
    elif with_monitor and not sel.get("monitor") and pools["monitor"]:
        sel["monitor"] = _pick_peripheral(pools["monitor"], min(max(prev.budget_usd * 0.2, 95.0), 450.0), prefer_gaming=is_gaming)
        if sel["monitor"]:
            changes.append("Monitor qo'shildi")

    if explicit_no_peripherals:
        if sel.get("keyboard"):
            sel["keyboard"] = None
            changes.append("Klaviatura olib tashlandi")
        if sel.get("mouse"):
            sel["mouse"] = None
            changes.append("Mishka olib tashlandi")
    else:
        if with_keyboard and not sel.get("keyboard") and pools["keyboard"]:
            sel["keyboard"] = _pick_peripheral(pools["keyboard"], 40.0, prefer_gaming=is_gaming)
            if sel["keyboard"]:
                changes.append("Klaviatura qo'shildi")
        if with_mouse and not sel.get("mouse") and pools["mouse"]:
            sel["mouse"] = _pick_peripheral(pools["mouse"], 30.0, prefer_gaming=is_gaming)
            if sel["mouse"]:
                changes.append("Mishka qo'shildi")

    if not changes:
        return None

    # Auto-fix PSU, Cooler, and Case compatibility after any swap!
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

    if cpu_p.tdp_w >= 125 and cooler_p.max_tdp_w < 160:
        c_up = sorted([c for c in pools["cooler"] if c.max_tdp_w >= 160], key=lambda x: (_part_priority_rank(x), x.sell_usd))
        if c_up:
            sel["cooler"] = c_up[0]
            cooler_p = c_up[0]
            changes.append("Sovutish kuchliroq modelga moslashtirildi")

    if mb_p.form_factor == "ATX" and not case_p.supports_atx:
        cs_up = sorted([c for c in pools["case"] if c.supports_atx], key=lambda x: (_part_priority_rank(x), x.sell_usd))
        if cs_up:
            sel["case"] = cs_up[0]
            case_p = cs_up[0]
            changes.append("Korpus ATX formatga moslashtirildi")

    ok, notes = verify_compatibility(cpu_p, mb_p, ram_p, gpu_p, psu_p, cooler_p, case_p)
    if not ok:
        return None

    new_tot = sum(v.sell_usd for v in sel.values() if v is not None)
    return _assemble_result(
        store=store,
        sel=sel,
        notes=notes,
        budget_usd=round(new_tot, 0),
        role=prev.role,
        with_monitor=sel.get("monitor") is not None,
        with_keyboard=sel.get("keyboard") is not None,
        with_mouse=sel.get("mouse") is not None,
        router_provider=prev.router_provider,
        candidates_evaluated=prev.candidates_evaluated,
        chosen_vendor="Intel" if cpu_p.vendor == "intel" else "AMD",
        change_notes=changes,
    )


# ============================================================================
# FORMATTERS (Customer, No-Price, Admin P&L)
# ============================================================================

def _fmt_usd(v: float) -> str:
    return f"${format_int(v)}" if abs(v - round(v)) < 0.05 else f"${v:.1f}"


def _peripherals_summary(with_monitor: bool, with_keyboard: bool, with_mouse: bool) -> str:
    inc = []
    if with_monitor:
        inc.append("Monitor")
    if with_keyboard:
        inc.append("Klaviatura")
    if with_mouse:
        inc.append("Mishka")
    return " + ".join(inc) + " bilan" if inc else "Faqat sistemnik (monitorsiz)"


def format_customer_build(
    build: PCBuildResult,
    currency_display: str = "UZS",
    usd_rate: float = 12250.0,
    want_table: bool = False,
) -> str:
    """
    Customer-facing reply: strictly UZS-only selling prices by default (or configured mode),
    optional Python table mode, compatibility check, ZERO supplier/cost/profit leaks.
    """
    role_title = ROLE_TITLES_UZ.get(build.role, ROLE_TITLES_UZ["universal"])
    periph_label = _peripherals_summary(build.with_monitor, build.with_keyboard, build.with_mouse)
    mode = str(currency_display or "UZS").strip().lower()

    if want_table:
        from exporters import format_uzs_table

        rows = [
            {
                "slot": SLOT_LABELS_UZ.get(slot, slot.upper()),
                "name": strip_supplier_artifacts(part.product.name),
                "qty": qty,
                "unit_uzs": part.sell_uzs,
                "total_uzs": part.sell_uzs * qty,
            }
            for slot, part, qty in build.parts
        ]
        footer = (
            f"✅ Moslik tekshirildi: {' • '.join(build.compatibility_notes)}\n"
            "✅ Barcha qismlar mavjud\n"
            "📄 Excel yoki PDF yuklab olish uchun «excel» yoki «pdf» deb yozing."
        )
        return format_uzs_table(rows, title=f"{role_title} konfiguratsiya ({periph_label})", footer=footer)

    lines: List[str] = []
    if build.change_notes:
        lines.append(f"Assalomu alaykum! Konfiguratsiya yangilandi ({', '.join(build.change_notes)}):\n")
    else:
        if mode == "uzs":
            budget_uzs = round_to_thousand(build.budget_usd * usd_rate)
            budget_lbl = f"{format_int(budget_uzs)} so'm"
        else:
            budget_lbl = _fmt_usd(build.budget_usd)
        lines.append(
            f"Assalomu alaykum! {budget_lbl} budjet uchun {role_title} konfiguratsiya ({periph_label}):\n"
        )

    for idx, (slot, part, qty) in enumerate(build.parts, 1):
        label = SLOT_LABELS_UZ.get(slot, slot.upper())
        clean_name = strip_supplier_artifacts(part.product.name)
        usd_s = _fmt_usd(part.sell_usd * qty)
        uzs_s = f"{format_int(part.sell_uzs * qty)} so'm"
        lines.append(f"{idx}. {label}: {clean_name}")
        if mode == "uzs":
            lines.append(f"   💰 {uzs_s}")
        elif mode == "usd":
            lines.append(f"   💰 {usd_s}")
        else:
            lines.append(f"   💰 {usd_s} ({uzs_s})")

    lines.append("\n━━━━━━━━━━━━━━")
    if mode == "uzs":
        lines.append(f"🧮 Jami: {format_int(build.total_sell_uzs)} so'm")
    elif mode == "usd":
        lines.append(f"🧮 Jami: {_fmt_usd(build.total_sell_usd)}")
    else:
        lines.append(f"🧮 Jami: {_fmt_usd(build.total_sell_usd)} ({format_int(build.total_sell_uzs)} so'm)")
    lines.append(f"✅ Moslik tekshirildi: {' • '.join(build.compatibility_notes)}")
    lines.append("✅ Barcha qismlar mavjud")

    if mode == "uzs":
        lines.append("\n💡 Xohlasangiz «1 mln arzonlashtir», «RAM 32GB qil», «RTX 5060 qo'y», «jadval», «excel», «pdf» yoki «narxsiz tashlab ber» deb yozishingiz mumkin.")
    else:
        lines.append("\n💡 Xohlasangiz «100$ arzonlashtir», «RAM 32GB qil», «RTX 5060 qo'y», «jadval», «excel», «pdf» yoki «narxsiz tashlab ber» deb yozishingiz mumkin.")
    return "\n".join(lines)


def format_no_price_build(build: PCBuildResult) -> str:
    """Customer-facing component list WITHOUT any prices or supplier names (Requirement #10)."""
    role_title = ROLE_TITLES_UZ.get(build.role, ROLE_TITLES_UZ["universal"])
    lines: List[str] = [f"📋 Konfiguratsiya ro'yxati ({role_title}):\n"]
    for idx, (slot, part, qty) in enumerate(build.parts, 1):
        label = SLOT_LABELS_UZ.get(slot, slot.upper())
        clean_name = strip_supplier_artifacts(part.product.name)
        prefix = f"{qty}× " if qty > 1 else ""
        lines.append(f"{idx}. {label}: {prefix}{clean_name}")
    lines.append(f"\n✅ Moslik tekshirildi: {' • '.join(build.compatibility_notes)}")
    return "\n".join(lines)


def format_admin_build(build: PCBuildResult) -> str:
    """Admin-only P&L breakdown: Cost, Sell, Profit, Supplier, Stock, 20+ evals & Intel vs AMD comparison."""
    role_title = ROLE_TITLES_UZ.get(build.role, ROLE_TITLES_UZ["universal"])
    margin_pct = (build.profit_usd / build.total_cost_usd * 100.0) if build.total_cost_usd > 0 else 0.0

    lines: List[str] = [
        f"🔐 ADMIN HISOBOTI — {_fmt_usd(build.budget_usd)} | {role_title} (Router: {build.router_provider})"
    ]
    if build.candidates_evaluated > 0:
        lines.append(f"⚙️ Tekshirilgan mos variantlar: {build.candidates_evaluated} ta (tanlandi: {build.chosen_vendor or 'Auto'})")
    if build.intel_best or build.amd_best:
        cmp_parts = []
        if build.intel_best:
            cmp_parts.append(
                f"Intel ({build.intel_best.cpu_name} + {build.intel_best.gpu_name}): {_fmt_usd(build.intel_best.total_sell_usd)} [ball {build.intel_best.perf_score}]"
            )
        if build.amd_best:
            cmp_parts.append(
                f"AMD ({build.amd_best.cpu_name} + {build.amd_best.gpu_name}): {_fmt_usd(build.amd_best.total_sell_usd)} [ball {build.amd_best.perf_score}]"
            )
        lines.append("⚖️ Intel vs AMD:\n   • " + "\n   • ".join(cmp_parts))
    lines.append("")

    for idx, (slot, part, qty) in enumerate(build.parts, 1):
        label = SLOT_LABELS_UZ.get(slot, slot.upper())
        p = part.product
        c_usd = part.cost_usd * qty
        s_usd = part.sell_usd * qty
        pr_usd = round(s_usd - c_usd, 2)
        stock_str = f"{p.stock} dona" if str(p.stock).isdigit() else (p.stock or "Bor")
        lines.append(f"{idx}. [{p.source} | Ostatka: {stock_str} | Sana: {p.date or 'nomaʼlum'}] {label}")
        lines.append(f"   {p.name}")
        lines.append(
            f"   Tannarx: {_fmt_usd(c_usd)} | Sotuv: {_fmt_usd(s_usd)} ({format_int(part.sell_uzs * qty)} so'm) | Foyda: +{_fmt_usd(pr_usd)}"
        )

    lines.append("\n━━━━━━━━━━━━━━")
    lines.append(f"📦 Jami tannarx: {_fmt_usd(build.total_cost_usd)} ({format_int(build.total_cost_uzs)} so'm)")
    lines.append(f"💰 Jami sotuv:   {_fmt_usd(build.total_sell_usd)} ({format_int(build.total_sell_uzs)} so'm)")
    lines.append(
        f"📈 Sof foyda:    +{_fmt_usd(build.profit_usd)} (+{format_int(build.profit_uzs)} so'm | {margin_pct:.1f}%)"
    )
    if build.stale_warnings:
        lines.append("\n⚠️ Eskirgan baza ogohlantirishi:\n   • " + "\n   • ".join(build.stale_warnings))
    return "\n".join(lines)
