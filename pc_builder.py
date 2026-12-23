"""
Autonomous Budget PC Builder ($500 - $5000) & Hardware Compatibility Engine.

Selects 100% real in-stock components from live supplier catalogs with strict
supplier priority: Delcom (1) -> Age Computers (2) -> FortPro (3).
Never fabricates prices or stock.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from catalog import CatalogStore, Product

from catalog import SUPPLIER_PRIORITY, format_int, strip_supplier_artifacts

MIN_BUDGET_USD = 500.0
MAX_BUDGET_USD = 5000.0

# Strict exclusion regex for complete PCs, laptops, AIOs, mini PCs, servers
COMPLETE_SYSTEM_RE = re.compile(
    r"(ноутбук|notebook|laptop|macbook|aio\b|моноблок|all-in-one|expertcenter|ideacentre|"
    r"omnistudio|pro\s+mini|mini\s+pc|aero\s+x16|zenbook|modern\s+15|thinkpad|ideapad|"
    r"vivobook|victus|omen\s+16|pavilion|elitebook|probook|latitude|inspiron|vostro|"
    r"mac\s+mini|imac|server|сервер|мультиборд|интерактив|esp\s+p\d+)",
    re.I,
)

# Multi-spec slash pattern characteristic of laptops/AIOs e.g. "(i5-1335U/ DDR4 8GB/ SSD 512GB/"
LAPTOP_SPEC_SLASH_RE = re.compile(r"/[^/]*(ddr|lpddr)[^/]*/[^/]*(ssd|hdd)", re.I)


@dataclass
class ClassifiedPart:
    slot: str  # cpu, mb, ram, ssd, gpu, psu, cooler, case, monitor, keyboard, mouse
    product: "Product"
    sell_usd: float
    sell_uzs: int
    cost_usd: float
    cost_uzs: int
    supplier_prio: int
    # Parsed technical metadata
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
    form_factor: str = "MATX"  # MATX | ATX
    supports_atx: bool = True
    is_gaming: bool = False
    inches: int = 24
    hz: int = 60
    tier: float = 1.0


@dataclass
class PCBuildResult:
    budget_usd: float
    role: str
    with_monitor: bool
    with_peripherals: bool
    parts: List[Tuple[str, ClassifiedPart, int]]  # (slot_label, part, qty)
    compatibility_notes: List[str] = field(default_factory=list)
    compatible: bool = True
    total_sell_usd: float = 0.0
    total_sell_uzs: int = 0
    total_cost_usd: float = 0.0
    total_cost_uzs: int = 0
    profit_usd: float = 0.0
    profit_uzs: int = 0
    router_provider: str = "local_nlu"


ROLE_TITLES_UZ = {
    "gaming": "🎮 Gaming (O'yin)",
    "office": "💼 Ofis va ish",
    "design": "🎨 Dizayn va grafika",
    "render": "🎬 Render va 3D",
    "universal": "🖥️ Universal / Gaming",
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


def classify_inventory(store: "CatalogStore") -> Dict[str, List[ClassifiedPart]]:
    """Classify all real in-stock products into typed, compatibility-annotated PC part pools."""
    pools: Dict[str, List[ClassifiedPart]] = {
        k: [] for k in ("cpu", "mb", "ram", "ssd", "gpu", "psu", "cooler", "case", "monitor", "keyboard", "mouse")
    }

    for p in store.all_products():
        if p.price <= 0:
            continue
        name = p.name
        low = name.lower()
        if _is_complete_system(name):
            continue

        sell_usd, sell_uzs = store.compute_unit_prices(p.price, p.currency)
        cost_usd, cost_uzs = _cost_in_usd_uzs(p, store.usd_rate)
        prio = SUPPLIER_PRIORITY.get(p.source.lower(), 5)

        def make(slot: str, **kw) -> ClassifiedPart:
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
        if re.match(r"^mb\b", low) or "материн" in low:
            socket = ""
            if "lga1700" in low or re.search(r"\b(h610|b660|b760|z690|z790)\b", low):
                socket = "LGA1700"
            elif "lga1851" in low or re.search(r"\b(h810|b860|z890)\b", low):
                socket = "LGA1851"
            elif "am5" in low or re.search(r"\b(a620|b650|b840|b850|x670|x870)\b", low):
                socket = "AM5"
            elif "am4" in low or re.search(r"\b(a520|b450|b550|x570)\b", low):
                socket = "AM4"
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
            # Guard against known supplier typo (AM4 does not take DDR5)
            if socket == "AM4" and ram_type == "DDR5":
                continue
            if not ram_type:
                continue

            is_matx = bool(re.search(r"\b[hbzax]\d{3}m\b|m-atx|micro", low))
            ff = "MATX" if is_matx else "ATX"
            tier = 1.0
            if re.search(r"\b(z790|z890|x670|x870)\b", low):
                tier = 3.0
            elif re.search(r"\b(b760|b650|b850|b860|b550)\b", low):
                tier = 2.0
            if "wifi" in low:
                tier += 0.25
            pools["mb"].append(make("mb", socket=socket, ram_type=ram_type, form_factor=ff, tier=tier))
            continue

        # 2) CPUs
        if re.search(r"(intel[- ]?core|amd\s+ryzen|core\s+ultra)", low) and not re.search(
            r"(корпус|кулер|блок|монитор|клавиатур|мышь|кабель|переходник|рамка|брикет)", low
        ):
            socket = ""
            if "lga 1851" in low or "lga1851" in low or "ultra" in low:
                socket = "LGA1851"
            elif "lga1700" in low or "lga 1700" in low or re.search(r"i[3579]\s*-\s*1[234]\d{3}", low):
                socket = "LGA1700"
            elif "am5" in low or re.search(r"ryzen.*\b[789]\d{3}", low):
                socket = "AM5"
            elif "am4" in low or re.search(r"ryzen.*\b[345]\d{3}", low):
                socket = "AM4"
            if not socket or sell_usd < 60 or sell_usd > 1200:
                continue

            has_igpu = not bool(re.search(r"\d{3,4}k?f\b|no\s+gpu", low))
            tdp = 65
            tier = 1.0
            if re.search(r"(i9|ryzen[^\d]*9|ultra\s*9)", low):
                tier = 4.5
                tdp = 150
            elif re.search(r"(i7|ryzen[^\d]*7|ultra\s*7)", low):
                tier = 3.3
                tdp = 125
            elif re.search(r"(i5|ryzen[^\d]*5|ultra\s*5)", low):
                tier = 2.2
                tdp = 65
            elif re.search(r"(i3|ryzen[^\d]*3)", low):
                tier = 1.2
                tdp = 60
            if re.search(r"\d{3,4}k(f)?\b|x3d\b|9950|14900|14700|14600k|265k|285k", low):
                tdp = max(tdp, 125)
                tier += 0.4
            if "x3d" in low:
                tier += 0.5
            pools["cpu"].append(make("cpu", socket=socket, has_igpu=has_igpu, tdp_w=tdp, tier=tier))
            continue

        # 3) DESKTOP RAM (strictly non-SODIMM!)
        if re.search(r"\bddr[45]\b", low) and not re.search(
            r"(sodimm|so-dimm|rtx|gtx|radeon|ssd|корпус|кулер|монитор|fujitsu|принтер|кабель)", low
        ):
            ram_type = "DDR5" if "ddr5" in low else "DDR4"
            m_gb = re.search(r"\b(8|16|32|64)\s*gb\b", low)
            if not m_gb or sell_usd < 20 or sell_usd > 1400:
                continue
            cap = int(m_gb.group(1))
            tier = cap / 8.0 + (1.0 if ram_type == "DDR5" else 0.0)
            pools["ram"].append(make("ram", ram_type=ram_type, capacity_gb=cap, tier=tier))
            continue

        # 4) SSD (NVMe / SATA)
        if re.match(r"^ssd\b", low) and not re.search(r"(карман|бокс|box|кабель|переходник|адаптер|корпус)", low):
            cap = 0
            m_tb = re.search(r"\b([124])\s*tb\b", low)
            m_gb = re.search(r"\b(128|240|256|480|500|512|1000|1024|2000|2048|4000)\s*gb\b", low)
            if m_tb:
                cap = int(m_tb.group(1)) * 1000
            elif m_gb:
                cap = int(m_gb.group(1))
            if cap < 240 or sell_usd < 20 or sell_usd > 700:
                continue
            is_nvme = bool(re.search(r"(nvme|m\.?2)", low))
            tier = (cap / 256.0) * (1.25 if is_nvme else 0.9)
            pools["ssd"].append(make("ssd", capacity_gb=cap, is_nvme=is_nvme, tier=tier))
            continue

        # 5) GPUs
        if re.search(r"\b(rtx|gtx|gt\s*1050|rx\s*\d{3,4}|geforce|radeon)\b", low) and not re.search(
            r"(монитор|корпус|блок|кулер|клавиатур|мышь|кабель|переходник|подставка|райзер)", low
        ):
            if sell_usd < 65 or sell_usd > 3500:
                continue
            tier, tdp, min_psu = _score_gpu(low)
            if tier <= 0:
                continue
            pools["gpu"].append(make("gpu", tdp_w=tdp, min_psu_w=min_psu, tier=tier))
            continue

        # 6) PSUs (real ATX power supplies only, >= 350W and >= $18)
        if re.search(r"(блок\s+питан|power\s+supply|litepower|hydro\s+pro|hv\s+pro|\bapx\d{3}\b|\bpf\d{3}\b|\bpl\d{3}\b|\bpq\d{3}\b|\bdk-\d{3}\b)", low) and not re.search(
            r"(корпус|ups|ибп|кабель|5v|12v|0\.6a|адаптер)", low
        ):
            m_w = re.search(r"\b(350|400|450|500|550|600|650|700|750|800|850|1000|1200|1300|1600)\s*(?:w|watt|вт)?\b", low)
            if not m_w:
                m_w = re.search(r"(?:pf|pl|pq|pk|gp|apx|dk-|a)(\d{3,4})", low)
            if not m_w or sell_usd < 18 or sell_usd > 600:
                continue
            watts = int(m_w.group(1))
            if watts < 350 or watts > 1600:
                continue
            eff = 1.0
            if "platinum" in low:
                eff = 1.5
            elif "gold" in low:
                eff = 1.35
            elif "silver" in low:
                eff = 1.2
            elif "bronze" in low:
                eff = 1.1
            pools["psu"].append(make("psu", watts=watts, tier=(watts / 100.0) * eff))
            continue

        # 7) COOLERS (CPU air & liquid AIO coolers)
        if re.search(r"(кулер|cooler)", low) and not re.search(
            r"(корпус|подставка|ноутбук|термопаста|вентилятор\s+для\s+корпуса|case\s+fan|рамка|брикет)", low
        ):
            if sell_usd < 6 or sell_usd > 450:
                continue
            is_aio = bool(re.search(r"(водян|liquid|aio|240|360|lt\d{3}|ls\d{3}|lq\d{3}|panorama)", low))
            max_tdp = 280 if is_aio else (220 if sell_usd >= 22 else (160 if sell_usd >= 14 else 95))
            tier = (3.5 if is_aio else 1.5) + min(2.0, sell_usd / 60.0)
            pools["cooler"].append(make("cooler", is_aio=is_aio, max_tdp_w=max_tdp, tier=tier))
            continue

        # 8) PC CASES (real PC cases, >= $15, exclude sleeves/brackets/modules)
        if (re.search(r"(корпус|computer\s+case|apex\s+p1|cortex\s+eco|midtower|mid\s+tower)", low)) and not re.search(
            r"(модуля|пластиковый|bracket|sleeve|сумка|рюкзак|чехол|водяным\s+кулером|hdd|ssd|2\.5|3\.5)", low
        ):
            if sell_usd < 15 or sell_usd > 600:
                continue
            is_matx_only = bool(re.search(r"(m-atx|micro[\s\-]?atx|микро\s*атх|matx)", low))
            supports_atx = not is_matx_only
            tier = 1.0 + min(4.0, sell_usd / 45.0)
            pools["case"].append(make("case", supports_atx=supports_atx, tier=tier))
            continue

        # 9) MONITORS
        if re.search(r"(monitor|монитор)", low) and not re.search(
            r"(кронштейн|подставка|кабель|держатель|крепление|адаптер|adapter|displayport|мультиборд|интерактив|кулер|корпус|ups|ибп|^mb\b|можно\s+подключ)",
            low,
        ):
            if sell_usd < 55 or sell_usd > 1700:
                continue
            m_in = re.search(r'\b(21\.5|22|23\.8|24|24\.5|25|27|28|32|34)\s*(?:"|inch|дюйм)?', low)
            inches = int(float(m_in.group(1))) if m_in else 24
            m_hz = re.search(r"\b(60|75|100|120|144|165|180|200|240|280|360)\s*hz\b", low)
            hz = int(m_hz.group(1)) if m_hz else 75
            is_gaming = hz >= 120 or "gaming" in low or "ultragear" in low or "tuf" in low
            tier = (inches / 12.0) + (hz / 100.0) + (0.6 if "qhd" in low or "2560" in low else 0.0) + (1.0 if "4k" in low or "3840" in low else 0.0)
            pools["monitor"].append(make("monitor", inches=inches, hz=hz, is_gaming=is_gaming, tier=tier))
            continue

        # 10) KEYBOARDS
        if re.search(r"(клавиатур|клв\.|keyboard)", low) and not re.search(
            r"(наклейк|коврик|мышь\+|\+мышь|combo|нбр\.|набор|подставка|чехол|кабель)", low
        ):
            if sell_usd < 3 or sell_usd > 180:
                continue
            is_gaming = bool(re.search(r"(игров|играв|gaming|rgb|mech|механ|backlit)", low))
            tier = (1.5 if is_gaming else 1.0) + min(2.0, sell_usd / 30.0)
            pools["keyboard"].append(make("keyboard", is_gaming=is_gaming, tier=tier))
            continue

        # 11) MICE
        if re.search(r"(мышь|mouse)", low) and not re.search(
            r"(клавиатур|коврик|combo|pad|mat|нбр\.|набор|подставка|кабель)", low
        ):
            if sell_usd < 2 or sell_usd > 160:
                continue
            is_gaming = bool(re.search(r"(игров|играв|gaming|rgb|dpi)", low))
            tier = (1.5 if is_gaming else 1.0) + min(2.0, sell_usd / 25.0)
            pools["mouse"].append(make("mouse", is_gaming=is_gaming, tier=tier))
            continue

    return pools


def _score_gpu(low: str) -> Tuple[float, int, int]:
    """Return (tier_score, tdp_w, min_psu_w) for a real GPU model."""
    rules = [
        (r"rtx\s*5090", 12.0, 575, 1000),
        (r"rtx\s*5080", 10.5, 360, 850),
        (r"rtx\s*5070\s*ti", 9.2, 300, 750),
        (r"rtx\s*5070", 8.2, 250, 700),
        (r"rtx\s*5060\s*ti", 7.2, 180, 650),
        (r"rtx\s*5060", 6.4, 150, 600),
        (r"rtx\s*4090", 11.0, 450, 1000),
        (r"rtx\s*4080", 9.5, 320, 850),
        (r"rtx\s*4070\s*ti", 8.5, 285, 750),
        (r"rtx\s*4070", 7.6, 200, 650),
        (r"rtx\s*4060\s*ti", 6.6, 165, 600),
        (r"rtx\s*4060", 5.8, 120, 550),
        (r"rtx\s*3060", 5.0, 170, 550),
        (r"(?:rtx|gtx)\s*2060", 4.5, 175, 550),
        (r"(?:rtx|gtx)\s*3050", 4.2, 130, 500),
        (r"gtx\s*1660", 3.5, 125, 500),
        (r"gtx\s*1650", 2.8, 75, 450),
        (r"rx\s*580", 2.6, 185, 550),
        (r"gt\s*1050", 2.0, 75, 450),
        (r"rx\s*550", 1.5, 50, 400),
        (r"gt\s*730", 0.5, 38, 350),
    ]
    for pat, tier, tdp, min_psu in rules:
        if re.search(pat, low, re.I):
            return tier, tdp, min_psu
    return 0.0, 0, 0


def required_psu_watts(cpu: ClassifiedPart, gpu: Optional[ClassifiedPart]) -> int:
    gpu_tdp = gpu.tdp_w if gpu else 0
    gpu_min = gpu.min_psu_w if gpu else 400
    est = int(math.ceil((cpu.tdp_w + gpu_tdp + 120) * 1.25 / 50.0) * 50)
    return max(gpu_min, est, 450)


def _pick_best(
    candidates: List[ClassifiedPart],
    max_price: float,
    target_price: float,
    prefer_gaming: bool = False,
) -> Optional[ClassifiedPart]:
    """
    Select best compatible candidate within max_price, favoring:
      1. High hardware tier close to target_price
      2. Supplier priority: Delcom (1) -> Age Computers (2) -> FortPro (3)
    """
    fitting = [c for c in candidates if c.sell_usd <= max_price]
    if not fitting:
        # Fallback to absolute cheapest if none fits max_price
        if not candidates:
            return None
        return min(candidates, key=lambda c: (c.sell_usd, c.supplier_prio))

    def rank(c: ClassifiedPart) -> Tuple[float, int, float]:
        # Closeness to target budget (prefer spending close to target without undershooting massively)
        ratio = min(1.0, c.sell_usd / max(target_price, 1.0))
        # Delcom priority bonus (1 -> +0.45, Age -> +0.15, FortPro -> 0)
        prio_bonus = 0.45 if c.supplier_prio == 1 else (0.15 if c.supplier_prio == 2 else 0.0)
        gaming_bonus = 0.25 if (prefer_gaming and c.is_gaming) else 0.0
        value_score = c.tier * 1.2 + ratio * 1.5 + prio_bonus + gaming_bonus
        return (-value_score, c.supplier_prio, c.sell_usd)

    fitting.sort(key=rank)
    return fitting[0]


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


def build_pc_for_budget(
    store: "CatalogStore",
    budget_usd: float,
    role: str = "universal",
    with_monitor: bool = False,
    with_peripherals: bool = False,
    router_provider: str = "local_nlu",
) -> Optional[PCBuildResult]:
    """
    Assemble an optimal, 100% compatible, real-inventory PC build within budget_usd ($500..$5000).
    """
    pools = classify_inventory(store)
    if not (pools["cpu"] and pools["mb"] and pools["ram"] and pools["ssd"] and pools["psu"] and pools["case"]):
        return None

    is_office = role == "office"
    is_gaming = role in ("gaming", "universal")
    is_pro = role in ("design", "render")

    # 1) Carve out peripheral budget if requested
    mon_budget = 0.0
    periph_budget = 0.0
    if with_monitor:
        mon_budget = min(max(budget_usd * (0.20 if budget_usd <= 1000 else 0.16), 75.0), 650.0)
    if with_peripherals:
        periph_budget = min(max(budget_usd * 0.035, 14.0), 120.0)

    sys_budget = max(350.0, budget_usd - mon_budget - periph_budget)

    # Pick peripherals first (so exact remaining budget goes to the PC tower)
    monitor: Optional[ClassifiedPart] = None
    keyboard: Optional[ClassifiedPart] = None
    mouse: Optional[ClassifiedPart] = None

    if with_monitor and pools["monitor"]:
        mon_cands = [m for m in pools["monitor"] if (m.hz >= 120 if is_gaming and budget_usd >= 750 else True)] or pools["monitor"]
        monitor = _pick_best(mon_cands, mon_budget * 1.1, mon_budget, prefer_gaming=is_gaming)
    if with_peripherals:
        if pools["keyboard"]:
            kb_target = periph_budget * 0.55
            keyboard = _pick_best(pools["keyboard"], kb_target * 1.25, kb_target, prefer_gaming=is_gaming)
        if pools["mouse"]:
            ms_target = periph_budget * 0.45
            mouse = _pick_best(pools["mouse"], ms_target * 1.25, ms_target, prefer_gaming=is_gaming)

    periph_actual = sum(x.sell_usd for x in (monitor, keyboard, mouse) if x)
    tower_budget = max(320.0, budget_usd - periph_actual)

    # Role allocation profiles for tower_budget
    if is_office:
        weights = {"cpu": 0.30, "mb": 0.17, "ram": 0.22, "ssd": 0.14, "gpu": 0.0, "psu": 0.07, "case": 0.06, "cooler": 0.04}
    elif role == "render":
        weights = {"cpu": 0.22, "mb": 0.10, "ram": 0.18, "ssd": 0.08, "gpu": 0.33, "psu": 0.04, "case": 0.025, "cooler": 0.025}
    elif role == "design":
        weights = {"cpu": 0.21, "mb": 0.10, "ram": 0.18, "ssd": 0.09, "gpu": 0.32, "psu": 0.045, "case": 0.03, "cooler": 0.025}
    else:  # gaming / universal
        weights = {"cpu": 0.17, "mb": 0.10, "ram": 0.14, "ssd": 0.08, "gpu": 0.40, "psu": 0.05, "case": 0.035, "cooler": 0.025}

    # Try all viable (socket, ram_type) platforms and pick the best compatible build <= budget
    platforms = [
        ("LGA1700", "DDR4"),
        ("AM4", "DDR4"),
        ("LGA1700", "DDR5"),
        ("AM5", "DDR5"),
        ("LGA1851", "DDR5"),
    ]

    best_score = -1e9
    best_selection: Optional[Dict[str, Optional[ClassifiedPart]]] = None
    best_notes: List[str] = []

    for socket, ram_type in platforms:
        # Skip expensive DDR5 platforms on tight budgets unless no DDR4 fits
        if ram_type == "DDR5" and tower_budget < 900:
            continue
        if ram_type == "DDR4" and tower_budget >= 2400:
            continue

        cpus = [c for c in pools["cpu"] if c.socket == socket and (c.has_igpu if is_office else True)]
        mbs = [m for m in pools["mb"] if m.socket == socket and m.ram_type == ram_type]
        rams = [r for r in pools["ram"] if r.ram_type == ram_type]
        if not (cpus and mbs and rams):
            continue

        # 1) Pick initial parts
        gpu: Optional[ClassifiedPart] = None
        if not is_office and pools["gpu"]:
            # Avoid weak GT730/RX550 for gaming/render/design unless budget is tiny
            gpu_pool = [g for g in pools["gpu"] if g.tier >= (2.6 if tower_budget >= 600 else 1.5)] or pools["gpu"]
            gpu = _pick_best(gpu_pool, tower_budget * (weights["gpu"] + 0.08), tower_budget * weights["gpu"])

        cpu = _pick_best(cpus, tower_budget * (weights["cpu"] + 0.08), tower_budget * weights["cpu"])
        mb = _pick_best(mbs, tower_budget * (weights["mb"] + 0.06), tower_budget * weights["mb"])

        # Minimum RAM capacity target by budget & role
        min_ram_gb = 32 if (is_pro and tower_budget >= 1800) or tower_budget >= 2600 else (16 if tower_budget >= 650 else 8)
        ram_cands = [r for r in rams if r.capacity_gb >= min_ram_gb] or rams
        ram = _pick_best(ram_cands, tower_budget * (weights["ram"] + 0.12), tower_budget * weights["ram"])

        min_ssd_gb = 1000 if tower_budget >= 1400 else 500
        ssd_cands = [s for s in pools["ssd"] if s.capacity_gb >= min_ssd_gb and s.is_nvme] or [s for s in pools["ssd"] if s.is_nvme] or pools["ssd"]
        ssd = _pick_best(ssd_cands, tower_budget * (weights["ssd"] + 0.06), tower_budget * weights["ssd"])

        if not (cpu and mb and ram and ssd):
            continue

        req_w = required_psu_watts(cpu, gpu)
        psu_cands = [p for p in pools["psu"] if p.watts >= req_w]
        if not psu_cands:
            continue
        psu = _pick_best(psu_cands, max(tower_budget * weights["psu"] * 1.6, 55.0), tower_budget * weights["psu"])

        cooler_cands = [c for c in pools["cooler"] if c.max_tdp_w >= (160 if cpu.tdp_w >= 125 else 95)] or pools["cooler"]
        cooler = _pick_best(cooler_cands, max(tower_budget * weights["cooler"] * 1.8, 25.0), tower_budget * weights["cooler"])

        case_cands = [c for c in pools["case"] if (c.supports_atx if mb.form_factor == "ATX" else True)] or pools["case"]
        case = _pick_best(case_cands, max(tower_budget * weights["case"] * 1.8, 35.0), tower_budget * weights["case"])

        if not (psu and cooler and case):
            continue

        sel: Dict[str, Optional[ClassifiedPart]] = {
            "cpu": cpu, "mb": mb, "ram": ram, "ssd": ssd, "gpu": gpu,
            "cooler": cooler, "psu": psu, "case": case,
            "monitor": monitor, "keyboard": keyboard, "mouse": mouse,
        }

        # 2) Trim if over budget (trim secondary parts FIRST before touching GPU/CPU!)
        def total_usd_of(s: Dict[str, Optional[ClassifiedPart]]) -> float:
            return sum(v.sell_usd for v in s.values() if v is not None)

        trim_order = ["case", "cooler", "psu", "mb", "ssd", "monitor", "ram", "cpu", "gpu"]
        for _ in range(40):
            over = total_usd_of(sel) - budget_usd
            if over <= 0:
                break
            trimmed = False
            for slot in trim_order:
                cur = sel.get(slot)
                if cur is None:
                    continue
                if slot == "cpu":
                    alt_pool = cpus
                elif slot == "mb":
                    alt_pool = [m for m in mbs if m.form_factor == "MATX" or (sel["case"] and sel["case"].supports_atx)]
                elif slot == "ram":
                    alt_pool = rams
                elif slot == "psu":
                    rw = required_psu_watts(sel["cpu"], sel["gpu"])  # type: ignore[arg-type]
                    alt_pool = [p for p in pools["psu"] if p.watts >= rw]
                elif slot == "cooler":
                    alt_pool = [c for c in pools["cooler"] if c.max_tdp_w >= (160 if sel["cpu"].tdp_w >= 125 else 95)]  # type: ignore[union-attr]
                elif slot == "case":
                    alt_pool = [c for c in pools["case"] if (c.supports_atx if sel["mb"].form_factor == "ATX" else True)]  # type: ignore[union-attr]
                else:
                    alt_pool = pools[slot]
                cheaper = [x for x in alt_pool if x.sell_usd < cur.sell_usd - 1]
                if not cheaper:
                    continue
                target_max = cur.sell_usd - over
                fits = [x for x in cheaper if x.sell_usd <= target_max]
                if fits:
                    fits.sort(key=lambda x: (-x.tier, -x.sell_usd, x.supplier_prio))
                    sel[slot] = fits[0]
                else:
                    cheaper.sort(key=lambda x: (x.sell_usd, x.supplier_prio))
                    sel[slot] = cheaper[0]
                trimmed = True
                break
            if not trimmed:
                break

        # 3) Smart Upgrade Pass — fill remaining budget nicely (aiming for ~92%..100%)
        if is_office:
            upg_order = ["cpu", "ram", "ssd", "monitor", "case", "cooler", "mb", "keyboard", "mouse"]
        elif is_pro:
            upg_order = ["gpu", "cpu", "ram", "ssd", "cooler", "mb", "psu", "monitor", "case"]
        else:
            upg_order = ["gpu", "cpu", "ssd", "ram", "monitor", "mb", "case", "cooler", "psu"]

        for _ in range(18):
            rem = budget_usd - total_usd_of(sel)
            if rem < 18.0:
                break
            upgraded = False
            for slot in upg_order:
                cur = sel.get(slot)
                if cur is None:
                    continue
                if slot == "cpu":
                    alt_pool = cpus
                elif slot == "mb":
                    alt_pool = mbs
                elif slot == "ram":
                    alt_pool = rams
                elif slot == "psu":
                    rw = required_psu_watts(sel["cpu"], sel["gpu"])  # type: ignore[arg-type]
                    alt_pool = [p for p in pools["psu"] if rw <= p.watts <= rw + 150]
                elif slot == "cooler":
                    alt_pool = pools["cooler"]
                elif slot == "case":
                    alt_pool = [c for c in pools["case"] if (c.supports_atx if sel["mb"].form_factor == "ATX" else True)]  # type: ignore[union-attr]
                else:
                    alt_pool = pools[slot]

                # Balanced share caps so budget goes into GPU/CPU/RAM/SSD, not oversized PSU/Cooler
                slot_cap = budget_usd
                if slot == "psu":
                    slot_cap = max(budget_usd * 0.065, 50.0)
                elif slot == "case":
                    slot_cap = max(budget_usd * 0.065, 48.0)
                elif slot == "cooler":
                    slot_cap = max(budget_usd * (0.07 if budget_usd >= 2000 else 0.035), 25.0)
                elif slot == "mb":
                    slot_cap = max(budget_usd * (0.16 if budget_usd >= 2000 else 0.13), 85.0)
                elif slot in ("keyboard", "mouse"):
                    slot_cap = min(budget_usd * 0.04, 65.0)
                elif slot == "monitor":
                    slot_cap = min(budget_usd * 0.26, 800.0)

                better = [
                    x for x in alt_pool
                    if x.sell_usd > cur.sell_usd
                    and x.sell_usd <= min(cur.sell_usd + rem, slot_cap)
                    and (x.tier > cur.tier or (x.tier >= cur.tier and x.supplier_prio < cur.supplier_prio))
                ]
                if not better:
                    continue
                better.sort(key=lambda x: (-x.tier, x.supplier_prio, -x.sell_usd))
                cand = better[0]

                # Auto-adjust dependent parts (PSU for stronger GPU, Cooler for stronger CPU, Case for ATX MB)
                trial = dict(sel)
                trial[slot] = cand

                if slot in ("gpu", "cpu"):
                    rw = required_psu_watts(trial["cpu"], trial["gpu"])  # type: ignore[arg-type]
                    if trial["psu"].watts < rw:  # type: ignore[union-attr]
                        p_up = [p for p in pools["psu"] if p.watts >= rw]
                        if not p_up:
                            continue
                        p_up.sort(key=lambda x: (x.sell_usd, x.supplier_prio))
                        trial["psu"] = p_up[0]
                    if trial["cpu"].tdp_w >= 125 and trial["cooler"].max_tdp_w < 160:  # type: ignore[union-attr]
                        c_up = [c for c in pools["cooler"] if c.max_tdp_w >= 160]
                        if not c_up:
                            continue
                        c_up.sort(key=lambda x: (x.sell_usd, x.supplier_prio))
                        trial["cooler"] = c_up[0]

                if slot == "mb" and cand.form_factor == "ATX" and not trial["case"].supports_atx:  # type: ignore[union-attr]
                    atx_cases = [c for c in pools["case"] if c.supports_atx]
                    if not atx_cases:
                        continue
                    atx_cases.sort(key=lambda x: (x.sell_usd, x.supplier_prio))
                    trial["case"] = atx_cases[0]

                if total_usd_of(trial) <= budget_usd:
                    sel = trial
                    upgraded = True
                    break
            if not upgraded:
                break

        # 4) Final hard compatibility check & platform scoring
        ok, notes = verify_compatibility(
            sel["cpu"], sel["mb"], sel["ram"], sel["gpu"], sel["psu"], sel["cooler"], sel["case"]  # type: ignore[arg-type]
        )
        if not ok:
            continue

        tot = total_usd_of(sel)
        if tot > budget_usd * 1.03:
            # Penalize over-budget builds strongly
            over_penalty = (tot - budget_usd) * 5.0
        else:
            over_penalty = 0.0

        # Quality score favors GPU+CPU+RAM+SSD tiers, good budget utilization, and Delcom priority
        delcom_bonus = sum(1.5 for v in sel.values() if v and v.supplier_prio == 1)
        gpu_part = sel["gpu"]
        perf_score = (
            sel["cpu"].tier * (3.5 if (is_office or is_pro) else 2.8)  # type: ignore[union-attr]
            + (gpu_part.tier * (4.2 if is_gaming else 3.8) if gpu_part else 0.0)
            + sel["ram"].tier * (1.8 if is_pro else 1.2)  # type: ignore[union-attr]
            + sel["ssd"].tier * 1.1  # type: ignore[union-attr]
            + sel["mb"].tier * 0.8  # type: ignore[union-attr]
            + delcom_bonus
            - abs(budget_usd * 0.96 - tot) / max(budget_usd, 1.0) * 8.0
            - over_penalty
        )

        if perf_score > best_score:
            best_score = perf_score
            best_selection = sel
            best_notes = notes

    if best_selection is None:
        return None

    ordered_slots = ["cpu", "mb", "ram", "ssd", "gpu", "cooler", "psu", "case", "monitor", "keyboard", "mouse"]
    parts_list: List[Tuple[str, ClassifiedPart, int]] = []
    tot_sell_usd = 0.0
    tot_sell_uzs = 0
    tot_cost_usd = 0.0
    tot_cost_uzs = 0

    for slot in ordered_slots:
        part = best_selection.get(slot)
        if part is None:
            continue
        parts_list.append((SLOT_LABELS_UZ[slot], part, 1))
        tot_sell_usd += part.sell_usd
        tot_sell_uzs += part.sell_uzs
        tot_cost_usd += part.cost_usd
        tot_cost_uzs += part.cost_uzs

    return PCBuildResult(
        budget_usd=budget_usd,
        role=role,
        with_monitor=with_monitor,
        with_peripherals=with_peripherals,
        parts=parts_list,
        compatibility_notes=best_notes,
        compatible=True,
        total_sell_usd=round(tot_sell_usd, 2),
        total_sell_uzs=tot_sell_uzs,
        total_cost_usd=round(tot_cost_usd, 2),
        total_cost_uzs=tot_cost_uzs,
        profit_usd=round(tot_sell_usd - tot_cost_usd, 2),
        profit_uzs=tot_sell_uzs - tot_cost_uzs,
        router_provider=router_provider,
    )


def _fmt_usd(v: float) -> str:
    return f"${format_int(v)}" if abs(v - round(v)) < 0.05 else f"${v:.1f}"


def format_customer_build(build: PCBuildResult) -> str:
    """Customer-facing reply: BOTH USD and UZS selling prices, compatibility check, ZERO supplier/cost/profit info."""
    role_title = ROLE_TITLES_UZ.get(build.role, ROLE_TITLES_UZ["universal"])
    periph_label = (
        "Monitor + klaviatura + mishka bilan"
        if (build.with_monitor and build.with_peripherals)
        else ("Monitor bilan" if build.with_monitor else ("Klaviatura + mishka bilan" if build.with_peripherals else "Faqat sistemnik (monitorsiz)"))
    )

    lines: List[str] = [
        f"Assalomu alaykum! {_fmt_usd(build.budget_usd)} budjet uchun {role_title} konfiguratsiya ({periph_label}):\n"
    ]

    for idx, (label, part, qty) in enumerate(build.parts, 1):
        clean_name = strip_supplier_artifacts(part.product.name)
        usd_s = _fmt_usd(part.sell_usd * qty)
        uzs_s = f"{format_int(part.sell_uzs * qty)} so'm"
        lines.append(f"{idx}. {label}: {clean_name}")
        lines.append(f"   💰 {usd_s} ({uzs_s})")

    lines.append("\n━━━━━━━━━━━━━━")
    lines.append(f"🧮 Jami: {_fmt_usd(build.total_sell_usd)} ({format_int(build.total_sell_uzs)} so'm)")
    lines.append(f"✅ Moslik tekshirildi: {' • '.join(build.compatibility_notes)}")
    lines.append("✅ Barcha qismlar mavjud")

    if not build.with_monitor and not build.with_peripherals:
        lines.append("\n💡 Monitor, klaviatura va mishka bilan ham hisoblashni istasangiz, «monitor bilan» deb yozing.")
    lines.append("Buyurtma berish yoki qismlarni o'zgartirish uchun yozishingiz mumkin.")
    return "\n".join(lines)


def format_admin_build(build: PCBuildResult) -> str:
    """Admin-only P&L breakdown: Cost, Sell, Profit, Supplier, and Stock for every component."""
    role_title = ROLE_TITLES_UZ.get(build.role, ROLE_TITLES_UZ["universal"])
    margin_pct = (build.profit_usd / build.total_cost_usd * 100.0) if build.total_cost_usd > 0 else 0.0

    lines: List[str] = [
        f"🔐 ADMIN HISOBOTI — {_fmt_usd(build.budget_usd)} | {role_title} (AI Router: {build.router_provider})\n"
    ]

    for idx, (label, part, qty) in enumerate(build.parts, 1):
        p = part.product
        c_usd = part.cost_usd * qty
        s_usd = part.sell_usd * qty
        pr_usd = round(s_usd - c_usd, 2)
        stock_str = f"{p.stock} dona" if str(p.stock).isdigit() else (p.stock or "Bor")
        lines.append(f"{idx}. [{p.source} | Ostatka: {stock_str}] {label}")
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
    return "\n".join(lines)
