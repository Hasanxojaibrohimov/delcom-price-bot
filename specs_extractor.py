"""
AIDelcom V5 — Deterministic Specs Extractor & Canonical Model Normalizer.

Zero AI tokens: parses hardware names, SKUs, brands, color/variant modifiers,
canonical deduplication keys (so identical products across Delcom, Age Computers,
FortPro, and R23 share ONE verified card), and 3-5 concise retail specs.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from catalog import KNOWN_BRANDS, normalize_key, strip_supplier_artifacts
from miniapp_db import classify_product, extract_specs

# Extended brand list covering networking, peripherals, office, and PC parts
EXTENDED_BRANDS: List[str] = list(
    dict.fromkeys(
        KNOWN_BRANDS
        + [
            "TP-Link", "D-Link", "Tenda", "Mercusys", "Ubiquiti", "Keenetic", "Ruijie", "Reyee",
            "ASRock", "Biostar", "Colorful", "Sapphire", "XFX", "PowerColor", "Gainward", "KFA2",
            "Corsair", "G.Skill", "Kingston", "Patriot", "TeamGroup", "ADATA", "XPG", "Netac",
            "Samsung", "SK Hynix", "SanDisk", "Transcend", "Apacer", "Silicon Power", "Kioxia",
            "Seasonic", "Be Quiet", "Super Flower", "Chieftec", "AeroCool", "Cougar", "Zalman",
            "1stPlayer", "GameMax", "DarkFlash", "NZXT", "Fractal Design", "Phanteks", "SilverStone",
            "Thermalright", "Noctua", "Arctic", "PCCooler", "Scythe", "Sven", "Microlab", "JBL",
            "Sony", "Razer", "SteelSeries", "Bloody", "Rapoo", "Havit", "Marvo", "2E Gaming",
            "Fantech", "VGN", "Attack Shark", "Keychron", "Akko", "Ajazz", "Motospeed", "Trust",
            "AOC", "ViewSonic", "Philips", "Xiaomi", "Redmi", "Gigabyte", "AORUS", "Zowie",
            "Titan Army", "Sanc", "Koorui", "Immer", "Artel", "Avalon", "Pantum", "Brother",
            "Kyocera", "Xerox", "Ricoh", "Zebra", "Honeywell", "Datalogic", "APC", "Powercom",
            "Ippon", "CyberPower", "SVC", "Hoco", "Baseus", "Ugreen", "Orico", "Vention",
            "Zidli", "Cortex", "APEX", "AndaSeat", "Thunderobot", "Machenike", "Chuwi", "Honor",
            "Infinix", "Tecno", "Gembird", "Canyon", "Crown", "Smartbuy", "Perfeo",
        ]
    )
)

# Category display labels (Uzbek, clean for cards)
CATEGORY_LABELS_UZ: Dict[str, str] = {
    "cpu": "Protsessor",
    "gpu": "Videokarta",
    "mb": "Ona plata",
    "ram": "Operativ xotira",
    "ssd": "SSD / Xotira",
    "psu": "Blok pitaniya",
    "case": "Korpus",
    "cooler": "Sovitgich",
    "monitor": "Monitor",
    "keyboard": "Klaviatura",
    "mouse": "Sichqoncha",
    "headset": "Quloqchin",
    "chair": "O'yin kreslosi",
    "laptop": "Noutbuk",
    "monoblok": "Monoblok (AIO)",
    "desktop": "Kompyuter (PC)",
    "router": "Wi-Fi Router",
    "network": "Tarmoq qurilmasi",
    "printer": "Printer / MFU",
    "ups": "UPS / IBP",
    "speaker": "Akustika",
    "webcam": "Veb-kamera",
    "accessory": "Aksessuar",
    "other": "Kompyuter jihozi",
}

COLOR_MAP: Dict[str, str] = {
    "black": "black",
    "blk": "black",
    "bk": "black",
    "черный": "black",
    "чёрный": "black",
    "черн": "black",
    "qora": "black",
    "white": "white",
    "wht": "white",
    "wh": "white",
    "белый": "white",
    "бел": "white",
    "oq": "white",
    "silver": "silver",
    "slv": "silver",
    "серебр": "silver",
    "серебристый": "silver",
    "grey": "gray",
    "gray": "gray",
    "gry": "gray",
    "gr": "gray",
    "серый": "gray",
    "pink": "pink",
    "розовый": "pink",
    "red": "red",
    "красный": "red",
    "blue": "blue",
    "синий": "blue",
    "green": "green",
    "зеленый": "green",
    "gold": "gold",
    "золотой": "gold",
    "yellow": "yellow",
    "orange": "orange",
    "purple": "purple",
    "violet": "purple",
}

MODIFIER_PATTERNS = [
    "ti", "super", "pro", "plus", "max", "ultra", "mini", "lite", "se", "air", "nano",
    "v2", "v3", "v4", "g2", "g3", "mk2", "oc", "evo", "rgb", "argb", "wifi", "bt",
    "wireless", "wired", "mesh", "tg", "dual", "trio", "aero", "gaming", "prime",
    "tuf", "rog", "strix", "aorus", "windforce", "eagle", "ventus", "suprim", "trio",
    "ddr4", "ddr5", "ddr3", "box", "oem", "tray", "curved", "oled", "ips", "va",
]

# Strip supplier pack/warehouse notes like "(к10)", "(к60)", "(на количестве)", leading Russian/UZ prefixes
_PACK_NOTE_RE = re.compile(r"\(\s*[кk]\s*\d+\s*\)", re.I)
_LEADING_GARBAGE_RE = re.compile(r"^[РрPp•·\-*!.\s]+(?=[A-ZА-ЯЁ0-9])")
_ROUTER_RE = re.compile(r"\b(router|роутер|маршрутизатор|archer\s+[a-z]{1,3}\d+|deco\s+[a-z]\d+|tl-wr\d+|mikrotik|hap\s+|rb\d+|wifi\s*6|wi-fi)\b", re.I)
_NETWORK_RE = re.compile(r"\b(switch|свитч|коммутатор|access\s*point|точка\s*доступа|tl-sg\d+|tl-sf\d+|tl-wn\d+|eap\d+|cpe\d+|модем|адаптер\s*wi-?fi|репитер|repeater)\b", re.I)
_PRINTER_RE = re.compile(r"\b(принтер|printer|мфу|mfu|сканер|scanner|laserjet|ecotank|pixma|xprinter|термопринтер)\b", re.I)
_UPS_RE = re.compile(r"\b(ups|ибп|источник\s+бесперебойного|стабилизатор)\b", re.I)
_SPEAKER_RE = re.compile(r"\b(колонк|акустич|speaker|сабвуфер|soundbar|edifier|fenda|sven|microlab)\b", re.I)
_WEBCAM_RE = re.compile(r"\b(веб-?камер|webcam|web\s*cam)\b", re.I)
_MONOBLOK_RE = re.compile(
    r"(моноблок|\bmonoblok\b|\baio\b(?!\s*(?:120|240|280|360|420)\b)|\ball[- ]in[- ]one\b|"
    r"\bideacentre\b|\bthinkcentre\s+neo\s+\d+a\b|\bproone\b|\beliteone\b|"
    r"\bomnistudio\b|\bprostudio\b|\belitestudio\b|\bimac\b|\byoga\s+(?:aio\s+)?(?:27|32)[a-z0-9]*\b|"
    r"\bhp\s+(?:22|24|27)-c[a-z]\d+|\bacer\s+aspire\s+c2\d|\blenovo\s+[av]10[05]\b)",
    re.I,
)
_DESKTOP_PC_RE = re.compile(
    r"(\bmini\s*pc\b|\bmini\s*tower\b|\bpro\s+mini\b|\bdesktop\b(?!\s+monitor\b)|готовый\s+pc|"
    r"\bexpertcenter\b|\boptiplex\b|\beliteboard\b|\bprodesk\b|\belitedesk\b|"
    r"\bthinkcentre\b|\bthinkstation\b|\bmac\s+mini\b|\bmac\s+studio\b|\bmac\s+pro\b)",
    re.I,
)
_ACCESSORY_RE = re.compile(
    r"(рюкзак\w*|сумк\w*|\bbackpack\b|\bbag\b|\bsleeve\b|коврик|\bmouse\s*pad\b|\bmousepad\b|"
    r"кронштейн|подставк|держател|креплени|\benclosure\b|бокс\s+для|карман\s+для|"
    r"термопаст|thermal\s+paste|кабел|переходник|адаптер|\bhub\b|хаб)",
    re.I,
)


@dataclass
class ProductSignature:
    canonical_id: str
    canonical_key: str
    brand: str
    model: str
    display_name: str
    category: str
    category_label: str
    color: str = ""
    model_tokens: List[str] = field(default_factory=list)
    modifiers: List[str] = field(default_factory=list)
    short_specs: List[str] = field(default_factory=list)
    full_specs: List[Tuple[str, str]] = field(default_factory=list)


def detect_brand(name: str, fallback: str = "") -> str:
    txt = str(name or "")
    low = txt.lower()
    best_pos = 10**9
    best_len = -1
    best_brand = ""
    for b in EXTENDED_BRANDS:
        pat = r"(?:^|[^a-z0-9])" + re.escape(b.lower()) + r"(?:$|[^a-z0-9])"
        m = re.search(pat, low)
        if m:
            pos = m.start()
            # Prefer earliest-occurring brand (e.g. ASUS in "ASUS ROG Strix (Intel Core i9)"), tie-break longer name
            if pos < best_pos or (pos == best_pos and len(b) > best_len):
                best_pos = pos
                best_len = len(b)
                best_brand = b
    if best_brand:
        return best_brand
    if fallback:
        return fallback.strip()
    return ""


def refine_category(name: str, params: str = "", brand: str = "") -> str:
    from catalog import is_router_product
    from miniapp_db import sanitize_supplier_category_params

    safe_params, _ = sanitize_supplier_category_params(name, params, brand)
    base = classify_product(name, safe_params, brand)
    if base != "other":
        return base
    # Prioritize product name over supplier params when refining secondary categories
    name_txt = str(name or "").strip()
    txt = f"{name_txt} {safe_params}".strip()
    for probe in (name_txt, txt):
        if not probe:
            continue
        if _MONOBLOK_RE.search(probe):
            return "monoblok"
        if _DESKTOP_PC_RE.search(probe):
            return "desktop"
        if is_router_product(probe):
            return "router"
        if _NETWORK_RE.search(probe):
            return "network"
        if _PRINTER_RE.search(probe):
            return "printer"
        if _UPS_RE.search(probe):
            return "ups"
        if _SPEAKER_RE.search(probe):
            return "speaker"
        if _WEBCAM_RE.search(probe):
            return "webcam"
        if _ACCESSORY_RE.search(probe):
            return "accessory"
    return "other"


def clean_display_name(raw_name: str) -> str:
    s = strip_supplier_artifacts(raw_name)
    s = _PACK_NOTE_RE.sub("", s)
    s = re.sub(r"\s*[-–—%+*]+\s*$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def extract_color(text: str) -> str:
    low = str(text or "").lower()
    # Check whole-word color names
    for token, norm in COLOR_MAP.items():
        if len(token) <= 2:
            # Short codes like bk/wh/gr only match as standalone tokens or inside parens
            if re.search(rf"(?:^|[\s(,/]){re.escape(token)}(?:$|[\s),/])", low):
                return norm
        else:
            if re.search(rf"(?:^|[^a-zа-яё]){re.escape(token)}(?:$|[^a-zа-яё])", low):
                return norm
    return ""


def extract_model_tokens(name: str, brand: str = "") -> List[str]:
    """
    Extract distinctive alphanumeric model codes from product name.
    Excludes generic standards/units (DDR4, DDR5, A4, PCIe4, USB3, 16GB, etc.)
    so unrelated products never collide on generic spec tokens.
    """
    cleaned = clean_display_name(name)
    cleaned = re.sub(
        r"\b(проводная|беспроводная|безпровадная|оптическая|игровая|офисная|механическая|"
        r"мышь|мышка|клавиатура|наушники|гарнитура|монитор|корпус|кулер|видеокарта|"
        r"материнская|плата|процессор|оперативная|память|блок|питания|роутер|маршрутизатор|"
        r"ноутбук|моноблок|кресло|принтер|колонки|акустическая|система|кабель|адаптер|"
        r"коммутатор|точка|доступа|ибп|свитч|накопитель|жесткий|диск|водяной|охлаждение)\b",
        " ",
        cleaned,
        flags=re.I,
    )
    raw_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/+_.]{1,24}", cleaned)
    brand_low = re.sub(r"[^a-z0-9]", "", brand.lower())
    # Ignore pure spec/standard/unit tokens that are NOT model identifiers
    unit_noise = re.compile(
        r"^(\d+(gb|tb|mb|mhz|ghz|hz|w|v|a|mm|cm|m|ms|mc|dpi|rpm|mah|va|kva|db|lm|kg|g|ml|pcs|шт|мбит|ггц|вт|мм)|"
        r"ddr[34567]|lpddr[45]x?|gddr[567]x?|pcie[345]\d*|gen[345]|sata[23]?|m2|nvme|dimm|sodimm|udimm|"
        r"usb[234]\d*|typec|hdmi\d*|vga|dvi|dp\d*|lan|wan|poe|wifi[567]?|bt[45]\d*|a[345]|"
        r"rgb|argb|led|lcd|ips|va|tn|oled|fhd|qhd|wqhd|wqxga|uhd|4k|2k|1080p|1440p|2160p|71|51|20|21|"
        r"24g|24ghz|5ghz|6ghz|80plus|atx3\d*|c\d{2}|cl\d{2}|"
        r"black|white|silver|gray|grey|red|blue|pink|green|gold|oem|box|tray|bulk|eu|us|ru|global|new)$",
        re.I,
    )
    out: List[str] = []
    seen = set()
    for tok in raw_tokens:
        t = tok.strip(".,-/+_")
        if len(t) < 2:
            continue
        t_low = t.lower()
        t_comp = re.sub(r"[^a-z0-9]", "", t_low)
        if not t_comp or t_comp == brand_low or len(t_comp) < 3:
            continue
        if unit_noise.match(t_comp):
            continue
        if re.search(r"\d", t_comp) and re.search(r"[a-z]", t_comp):
            if t_low not in seen:
                seen.add(t_low)
                out.append(t_low)
            m_wr = re.fullmatch(r"(?:tl-?)?wr(\d{3,4})([a-z]{0,2})", t_low)
            if m_wr:
                for extra in (f"wr{m_wr.group(1)}{m_wr.group(2)}", m_wr.group(1)):
                    if extra not in seen:
                        seen.add(extra)
                        out.append(extra)
        elif re.fullmatch(r"\d{3,5}", t_comp):
            if t_comp not in (
                "100", "200", "240", "280", "360", "420", "450", "500", "550", "600", "650", "700", "750", "800", "850",
                "1000", "1200", "1600", "1800", "2000", "2400", "2666", "3000", "3200", "3600", "4800", "5200", "5600",
                "6000", "6400", "1920", "1080", "2560", "1440", "3840", "2160",
            ):
                if t_low not in seen:
                    seen.add(t_low)
                    out.append(t_low)
    return out[:6]


def extract_modifiers(text: str) -> List[str]:
    low = str(text or "").lower()
    found: List[str] = []
    for mod in MODIFIER_PATTERNS:
        if re.search(rf"(?:^|[^a-z0-9]){re.escape(mod)}(?:$|[^a-z0-9])", low):
            found.append(mod)
    return found


def build_canonical_key(name: str, brand: str = "", category: str = "") -> Tuple[str, str]:
    """
    Create a stable canonical key & product_id so identical products from
    Delcom, Age Computers, FortPro, and R23 share ONE verified card.
    """
    cleaned = clean_display_name(name)
    low_clean = cleaned.lower()

    # Canonical router deduplication (e.g. "TP-Link TL-WR840N" == "Роутер TP-Link TL-WR840N 300Mbps")
    if category == "router" or re.search(r"\btl-?wr\d{3,4}[a-z]*\b", low_clean):
        m_wr = re.search(r"\b(?:tl-?)?wr(\d{3,4})([a-z]{0,2})\b", low_clean)
        if m_wr:
            suf = m_wr.group(2) or "n"
            ckey = f"tplink_tl_wr{m_wr.group(1)}{suf}"
            digest = hashlib.sha1(ckey.encode("utf-8")).hexdigest()[:12]
            return ckey, f"card_{digest}"

    # Remove Russian/Uzbek category words + supplier noise for deduplication
    norm = re.sub(
        r"\b(проводная|беспроводная|безпровадная|оптическая|игровая|офисная|мышь|мышка|"
        r"клавиатура|наушники|гарнитура|монитор|корпус|кулер|видеокарта|материнская|плата|"
        r"процессор|роутер|маршрутизатор|router|wi-?fi|ноутбук|принтер|блок|питания|ибп|свитч|коммутатор)\b",
        " ",
        low_clean,
        flags=re.I,
    )
    norm = re.sub(r"[^a-z0-9а-яё]+", " ", norm).strip()
    tokens = [t for t in norm.split() if t]
    # Keep brand first if missing from norm
    b_norm = re.sub(r"[^a-z0-9]", "", brand.lower())
    if b_norm and not any(re.sub(r"[^a-z0-9]", "", t) == b_norm for t in tokens):
        tokens.insert(0, b_norm)
    canonical_key = "_".join(tokens)[:96]
    if not canonical_key:
        canonical_key = normalize_key(cleaned)[:96] or "unknown"
    digest = hashlib.sha1(canonical_key.encode("utf-8")).hexdigest()[:12]
    return canonical_key, f"card_{digest}"


def extract_retail_specs(name: str, category: str, params: str = "", brand: str = "") -> Tuple[List[str], List[Tuple[str, str]]]:
    """
    Deterministically extract 3-5 clean, readable technical specs for the
    1080x1080 product card + full structured specs for 'To'liq parametrlar'.
    """
    txt = f"{name} {params}".strip()
    low = txt.lower()
    raw_specs = extract_specs(name, category, params)
    bullets: List[str] = []
    full: List[Tuple[str, str]] = []

    def add(bullet: str, key: str = "", val: str = "") -> None:
        b = bullet.strip()
        if b and b not in bullets:
            bullets.append(b)
        if key and val and not any(k == key for k, _ in full):
            full.append((key, val))

    if brand:
        full.append(("Brend", brand))
    cat_lbl = CATEGORY_LABELS_UZ.get(category, "Kompyuter jihozi")
    full.append(("Kategoriya", cat_lbl))

    # --- Known flagship networking / router patterns (e.g. TP-Link Archer AX73, AX55, AX20, etc.) ---
    if category in ("router", "network"):
        if re.search(r"ax5400|ax73", low):
            add("Wi-Fi 6 (AX5400)", "Standart", "Wi-Fi 6 (802.11ax) AX5400")
            add("5400 Mbit/s tezlik", "Maksimal tezlik", "5400 Mbit/s (4804 + 574 Mbit/s)")
            add("Dual-Band 2.4 / 5 GHz", "Diapazon", "2.4 GHz + 5 GHz (Dual-Band)")
            add("6 ta tashqi antenna", "Antennalar", "6 ta yuqori sezgirlikli antenna")
            add("1× Gigabit WAN + 4× Gigabit LAN", "Portlar", "1× 1000 Mbit/s WAN, 4× 1000 Mbit/s LAN, USB 3.0")
        elif re.search(r"ax3000|ax55|ax53|ax50", low):
            add("Wi-Fi 6 (AX3000)", "Standart", "Wi-Fi 6 (802.11ax) AX3000")
            add("3000 Mbit/s tezlik", "Maksimal tezlik", "3000 Mbit/s")
            add("Dual-Band 2.4 / 5 GHz", "Diapazon", "2.4 GHz + 5 GHz")
            add("Gigabit WAN / LAN", "Portlar", "Gigabit Ethernet portlar")
        elif re.search(r"ax1800|ax20|ax23", low):
            add("Wi-Fi 6 (AX1800)", "Standart", "Wi-Fi 6 (802.11ax) AX1800")
            add("1800 Mbit/s tezlik", "Maksimal tezlik", "1800 Mbit/s")
            add("Dual-Band 2.4 / 5 GHz", "Diapazon", "2.4 GHz + 5 GHz")
            add("4× Gigabit LAN", "Portlar", "Gigabit WAN + LAN")
        elif re.search(r"ax1500|ax10|ax12", low):
            add("Wi-Fi 6 (AX1500)", "Standart", "Wi-Fi 6 (802.11ax) AX1500")
            add("1500 Mbit/s tezlik", "Maksimal tezlik", "1500 Mbit/s")
            add("Dual-Band 2.4 / 5 GHz", "Diapazon", "2.4 GHz + 5 GHz")
        elif re.search(r"ac1900|a8\b|c80\b", low):
            add("Wi-Fi 5 (AC1900)", "Standart", "Wi-Fi 5 (802.11ac) AC1900")
            add("1900 Mbit/s tezlik", "Maksimal tezlik", "1900 Mbit/s")
            add("Dual-Band 2.4 / 5 GHz", "Diapazon", "2.4 GHz + 5 GHz")
        elif re.search(r"ac1200|a5\b|c50\b|c64\b|c6\b|c5\b", low):
            add("Wi-Fi 5 (AC1200)", "Standart", "Wi-Fi 5 (802.11ac) AC1200")
            add("1200 Mbit/s tezlik", "Maksimal tezlik", "1200 Mbit/s")
            add("Dual-Band 2.4 / 5 GHz", "Diapazon", "2.4 GHz + 5 GHz")
        elif "4g" in low or "lte" in low:
            add("4G LTE SIM qo'llab-quvvatlash", "Aloqa", "4G LTE + Wi-Fi")
        elif "wi-fi 7" in low or re.search(r"\bbe\d{3,4}\b", low):
            add("Wi-Fi 7 (802.11be)", "Standart", "Wi-Fi 7 (802.11be)")
            add("Dual-Band 2.4 / 5 GHz", "Diapazon", "2.4 GHz + 5 GHz")
            add("Gigabit / 2.5G LAN", "Portlar", "High-Speed Ethernet")
        elif "wifi 6" in low or "ax" in low:
            add("Wi-Fi 6 (802.11ax)", "Standart", "Wi-Fi 6")

        m_ports = re.search(r"(\d{1,2})\s*[-]?\s*(?:port|порт)", low)
        if m_ports:
            add(f"{m_ports.group(1)} ta Ethernet port", "Portlar soni", f"{m_ports.group(1)} port")
        if "poe" in low:
            add("PoE quvvat uzatish", "PoE", "Mavjud (Power over Ethernet)")
        if "gigabit" in low or "1000" in low or "sg" in low:
            add("Gigabit (1000 Mbit/s)", "Port tezligi", "10/100/1000 Mbit/s")
        if "mesh" in low or "deco" in low:
            add("Mesh tizimi", "Texnologiya", "Whole-Home Mesh")

    # --- CPU ---
    elif category == "cpu":
        if raw_specs.get("socket"):
            add(f"Soket: {raw_specs['socket']}", "Soket", raw_specs["socket"])
        m_cores = re.search(r"(\d{1,2})\s*(?:core|ядер|ядр|yadro|c/)", low)
        if m_cores:
            add(f"{m_cores.group(1)} yadro", "Yadrolar", f"{m_cores.group(1)} yadro")
        m_ghz = re.search(r"(\d\.\d{1,2})\s*ghz", low)
        if m_ghz:
            add(f"Chastota: {m_ghz.group(1)} GHz", "Chastota", f"{m_ghz.group(1)} GHz")
        if raw_specs.get("tdp_w"):
            add(f"TDP: ~{raw_specs['tdp_w']}W", "Issiqlik ajratish (TDP)", f"{raw_specs['tdp_w']} Vt")
        if "has_igpu" in raw_specs:
            igpu_lbl = "Ichki grafika bor" if raw_specs["has_igpu"] else "Diskret videokarta talab etiladi"
            add(igpu_lbl, "Grafik yadro", igpu_lbl)
        if "box" in low:
            add("BOX komplekt", "Komplektatsiya", "BOX (qadoqlangan)")
        elif "oem" in low or "tray" in low:
            add("OEM versiya", "Komplektatsiya", "OEM / Tray")

    # --- GPU ---
    elif category == "gpu":
        if raw_specs.get("vram_gb"):
            add(f"{raw_specs['vram_gb']} GB video xotira", "Video xotira", f"{raw_specs['vram_gb']} GB")
        m_gddr = re.search(r"\b(gddr[567]x?)\b", low)
        if m_gddr:
            add(m_gddr.group(1).upper(), "Xotira turi", m_gddr.group(1).upper())
        m_bit = re.search(r"\b(64|96|128|192|256|320|384|512)\s*[-]?\s*bit\b", low)
        if m_bit:
            add(f"{m_bit.group(1)}-bit shina", "Xotira shinasi", f"{m_bit.group(1)}-bit")
        if "oc" in low:
            add("Factory OC (tezlashtirilgan)", "Versiya", "OC Edition")
        if "dual" in low or "2x" in low:
            add("2 ventilyatorli sovitish", "Sovitish", "Dual Fan")
        elif "trio" in low or "3x" in low or "triple" in low or "windforce" in low:
            add("3 ventilyatorli sovitish", "Sovitish", "Triple Fan")
        if raw_specs.get("tdp_w"):
            add(f"Tavsiya etilgan BP: {max(450, int(raw_specs['tdp_w']) + 350)}W+", "Quvvat sarfi (TDP)", f"~{raw_specs['tdp_w']} Vt")

    # --- Motherboard ---
    elif category == "mb":
        if raw_specs.get("socket"):
            add(f"Soket: {raw_specs['socket']}", "Soket", raw_specs["socket"])
        if raw_specs.get("ram_type"):
            add(f"{raw_specs['ram_type']} xotira qo'llovi", "Xotira turi", raw_specs["ram_type"])
        m_chip = re.search(r"\b([hbzax]\d{3}[a-z]?)\b", low)
        if m_chip:
            # H610M is the motherboard series, Intel H610 is its chipset.
            chip = m_chip.group(1).upper()
            if chip == "H610M":
                chip = "H610"
            add(f"Chipset: {chip}", "Chipset", chip)
        if "wifi" in low or "wi-fi" in low:
            add("Ichki Wi-Fi + Bluetooth", "Simsiz aloqa", "Wi-Fi / Bluetooth")
        if re.search(r"m-?atx|micro-?atx", low):
            add("Micro-ATX form-faktor", "Form-faktor", "Micro-ATX")
        elif "itx" in low:
            add("Mini-ITX form-faktor", "Form-faktor", "Mini-ITX")
        elif "atx" in low:
            add("ATX form-faktor", "Form-faktor", "ATX")

    # --- RAM ---
    elif category == "ram":
        if raw_specs.get("capacity_gb"):
            add(f"Hajmi: {raw_specs['capacity_gb']} GB", "Hajmi", f"{raw_specs['capacity_gb']} GB")
        if raw_specs.get("ram_type"):
            add(f"Turi: {raw_specs['ram_type']}", "Xotira turi", raw_specs["ram_type"])
        if raw_specs.get("freq_mhz"):
            add(f"Chastota: {raw_specs['freq_mhz']} MHz", "Chastota", f"{raw_specs['freq_mhz']} MHz")
        if raw_specs.get("form_factor"):
            ff = "Noutbuk (SO-DIMM)" if raw_specs["form_factor"] == "SODIMM" else "Desktop (DIMM)"
            add(ff, "Form-faktor", ff)
        if "rgb" in low:
            add("RGB yoritish", "Yoritish", "RGB")

    # --- SSD / Storage ---
    elif category == "ssd":
        m_cap = re.search(r"(\d{1,4})\s*(tb|gb)", low)
        if m_cap:
            cap_str = f"{m_cap.group(1)} {m_cap.group(2).upper()}"
            add(f"Hajmi: {cap_str}", "Hajmi", cap_str)
        if "nvme" in low or "m.2" in low or "pcie" in low:
            gen = "PCIe 5.0 NVMe" if "gen5" in low or "5.0" in low else ("PCIe 4.0 NVMe" if "gen4" in low or "4.0" in low else "M.2 NVMe PCIe")
            add(gen, "Interfeys", gen)
        elif "sata" in low or "2.5" in low:
            add("SATA III (2.5\")", "Interfeys", "SATA III 6 Gb/s")
        elif "hdd" in low:
            add("HDD 3.5\" / 2.5\"", "Turi", "Qattiq disk (HDD)")
        m_spd = re.search(r"(\d{3,5})\s*mb/s", low)
        if m_spd:
            add(f"Tezlik: {m_spd.group(1)} MB/s gacha", "O'qish tezligi", f"{m_spd.group(1)} MB/s")

    # --- Monitor ---
    elif category == "monitor":
        m_inch = re.search(
            r"\b(13\.3|14|15\.6|16|17\.3|19|21\.5|22|23\.8|24|24\.5|25|27|28|29|31\.5|32|34|38|49)\s*(?:[\"”']|inch|дюйм)?\b",
            low,
        )
        if m_inch:
            inch_val = f"{m_inch.group(1)}”"
            add(inch_val, "Diagonal", inch_val)
        for panel in ("QD-OLED", "OLED", "Mini-LED", "Fast IPS", "IPS", "VA", "TN"):
            if re.search(rf"\b{re.escape(panel.lower())}\b", low):
                add(panel, "Matritsa turi", panel)
                break
        m_hz = re.search(r"\b(\d{2,3})\s*hz\b", low)
        if m_hz:
            hz_val = f"{m_hz.group(1)} Hz"
            add(hz_val, "Yangilanish chastotasi", hz_val)
        m_ms = re.search(r"\b(\d+(?:[.,]\d+)?)\s*(?:ms|mc|мс)\b", low)
        if m_ms:
            ms_val = f"{m_ms.group(1).replace(',', '.')} ms"
            add(ms_val, "Javob vaqti", ms_val)
        for res_pat, res_lbl in [
            (r"4k|uhd|3840\s*[x×]\s*2160", "4K UHD 3840×2160"),
            (r"uwqhd|3440\s*[x×]\s*1440", "UWQHD 3440×1440"),
            (r"wqhd", "WQHD 3440×1440" if "3440" in low else "QHD 2560×1440"),
            (r"qhd|2560\s*[x×]\s*1440|2k\b", "QHD 2560×1440"),
            (r"wqxga|2520\s*[x×]\s*1600", "WQXGA 2520×1600"),
            (r"fhd|1920\s*[x×]\s*1080|full\s*hd", "FHD 1920×1080"),
        ]:
            if re.search(res_pat, low):
                add(res_lbl, "Ruxsat (Resolution)", res_lbl)
                break
        if "curved" in low or "изогнут" in low:
            add("Curved", "Ekran shakli", "Curved")
        ports: List[str] = []
        if "hdmi" in low:
            ports.append("HDMI")
        if re.search(r"display\s*port|\bdp\b", low):
            ports.append("DisplayPort")
        if re.search(r"type-?c|usb-?c", low):
            ports.append("USB-C")
        if "usb hub" in low:
            ports.append("USB hub")
        if "audio" in low:
            ports.append("Audio")
        if re.search(r"\bvga\b", low):
            ports.append("VGA")
        if ports:
            full.append(("Portlar", ", ".join(ports)))
        syncs: List[str] = []
        if "g-sync" in low or "gsync" in low:
            syncs.append("NVIDIA G-SYNC")
        if "freesync" in low:
            syncs.append("AMD FreeSync")
        if syncs:
            full.append(("Sinxronizatsiya", ", ".join(syncs)))

    # --- PSU ---
    elif category == "psu":
        m_w = re.search(r"\b(\d{3,4})\s*w\b", low)
        if m_w:
            add(f"Quvvati: {m_w.group(1)} Vt", "Quvvat", f"{m_w.group(1)}W")
        for cert in ("80+ Titanium", "80+ Platinum", "80+ Gold", "80+ Silver", "80+ Bronze", "80+ White", "80+"):
            short_c = cert.split()[-1].lower()
            if (short_c in low and ("80" in low or short_c in ("gold", "bronze", "platinum", "titanium"))) or cert.lower() in low:
                add(f"Sertifikat: {cert}", "Samaradorlik", cert)
                break
        if "full modular" in low or "modular" in low:
            add("Modulli kabellar", "Kabellar", "Modular")
        if "atx 3.0" in low or "atx 3.1" in low or "pcie 5" in low:
            add("ATX 3.0 / PCIe 5.0", "Standart", "ATX 3.0 / 3.1")

    # --- Cooler ---
    elif category == "cooler":
        m_aio = re.search(r"\b(120|240|280|360|420)\b", low)
        if re.search(r"водян|liquid|aio|сво|le\d{3}|ls\d{3}|lt\d{3}|lq\d{3}|lm\d{3}|mystique|zoomflow|frostflow", low):
            add("Suyuq sovitish (AIO)", "Turi", "Suyuq sovitish tizimi (AIO)")
            if m_aio:
                add(f"Radiator: {m_aio.group(1)} mm", "Radiator o'lchami", f"{m_aio.group(1)} mm")
        else:
            add("Havo sovitgichi (Air)", "Turi", "Havo sovitgichi")
        if "argb" in low:
            add("ARGB yoritish", "Yoritish", "Addressable RGB (ARGB)")
        elif "rgb" in low:
            add("RGB yoritish", "Yoritish", "RGB")
        m_tdp = re.search(r"(\d{2,3})\s*w\b", low)
        if m_tdp:
            add(f"TDP: {m_tdp.group(1)} Vt gacha", "Maksimal TDP", f"{m_tdp.group(1)}W")

    # --- Case ---
    elif category == "case":
        if "full" in low:
            add("Full-Tower korpus", "Form-faktor", "Full-Tower")
        elif "mini" in low or "micro" in low or "m-atx" in low:
            add("Micro-ATX / Mini-Tower", "Form-faktor", "Mini-Tower / mATX")
        else:
            add("Mid-Tower ATX korpus", "Form-faktor", "Mid-Tower ATX")
        if "tg" in low or "glass" in low or "стекл" in low:
            add("Tempered Glass oyna", "Yon panel", "Tebranmas shisha (Tempered Glass)")
        if "mesh" in low:
            add("Mesh havo oqimi", "Ventilyatsiya", "Mesh old panel")
        if "argb" in low or "rgb" in low:
            add("ARGB/RGB ventilyatorlar", "Yoritish", "ARGB / RGB")

    # --- Mouse / Keyboard / Headset ---
    elif category == "mouse":
        conn = "Simsiz (Wireless 2.4GHz / BT)" if re.search(r"wireless|беспровод|безпровад|2\.4g|bt|bluetooth", low) else "Simli (USB)"
        add(conn, "Ulanish", conn)
        m_dpi = re.search(r"(\d{3,5})\s*dpi", low)
        if m_dpi:
            add(f"Sensor: {m_dpi.group(1)} DPI", "Sensor aniqligi", f"{m_dpi.group(1)} DPI")
        if "gaming" in low or "игров" in low or "rgb" in low:
            add("O'yin dizayni", "Maqsad", "Gaming")
        else:
            add("Optik sensor", "Sensor turi", "Optik")

    elif category == "keyboard":
        if re.search(r"mech|механ|switch|blue|red|brown", low):
            add("Mexanik klaviatura", "Turi", "Mexanik")
        else:
            add("Membranali / Ofis klaviatura", "Turi", "Membranali")
        conn = "Simsiz (Wireless / BT)" if re.search(r"wireless|беспровод|2\.4g|bluetooth|\bbt\b", low) else "Simli (USB)"
        add(conn, "Ulanish", conn)
        if "rgb" in low or "подсветк" in low or "backlit" in low:
            add("Yoritish (RGB / LED)", "Yoritish", "Mavjud")
        if "combo" in low or "+ mouse" in low or "комплект" in low:
            add("Klaviatura + Sichqoncha to'plami", "To'plam", "Combo (Klaviatura + Sichqoncha)")

    elif category == "headset":
        conn = "Simsiz (Bluetooth / 2.4GHz)" if re.search(r"wireless|беспровод|bluetooth|\bbt\b|tws", low) else "Simli (3.5mm / USB)"
        add(conn, "Ulanish", conn)
        if "7.1" in low:
            add("7.1 Surround ovoz", "Ovoz", "Virtual 7.1 Surround")
        if "mic" in low or "гарнитур" in low or "headset" in low or "gaming" in low:
            add("O'rnatilgan mikrofon", "Mikrofon", "Mavjud")
        if "rgb" in low:
            add("RGB yoritish", "Yoritish", "RGB")

    elif category in ("laptop", "monoblok", "desktop"):
        m_cpu = re.search(r"(core\s+ultra\s+\d|core\s+i[3579][-\s]\d{4,5}[a-z]*|core\s+[357][-\s]\d{3}[a-z]*|ryzen\s+(?:ai\s+)?[3579]\s*[-\s]?\d{3,4}[a-z]*|m[1234]\s*(?:pro|max)?|intel\s+n\d{3}|celeron|pentium)", low)
        if m_cpu:
            add(f"CPU: {m_cpu.group(1).upper()}", "Protsessor", m_cpu.group(1).upper())
        m_ram = re.search(r"\b(4|8|12|16|24|32|64)\s*gb\b", low)
        if m_ram:
            add(f"RAM: {m_ram.group(1)} GB", "Operativ xotira", f"{m_ram.group(1)} GB")
        m_ssd = re.search(r"\b(128|256|512|1000|1024)\s*gb|\b(1|2)\s*tb\b", low)
        if m_ssd:
            ssd_val = m_ssd.group(0).upper().replace(" ", "")
            add(f"SSD: {ssd_val}", "Xotira (SSD)", ssd_val)
        m_gpu = re.search(r"(rtx\s*\d{4}(?:\s*ti)?|gtx\s*\d{4}|radeon\s+rx\s*\d{4})", low)
        if m_gpu:
            add(f"GPU: {m_gpu.group(1).upper()}", "Videokarta", m_gpu.group(1).upper())
        m_scr = re.search(r"\b(13\.3|13\.6|14(?:\.0)?|15\.6|16(?:\.0)?|17\.3|18(?:\.0)?|21\.5|23[.,]8|24|27|31[.,]5|32)\s*[\"”']", low)
        if m_scr:
            scr = m_scr.group(1).replace(",", ".")
            add(f"Ekran: {scr}”", "Ekran", f"{scr}”")

    elif category == "printer":
        if "laser" in low or "лазер" in low:
            add("Lazerli chop etish", "Chop etish turi", "Lazerli")
        elif "ink" in low or "струйн" in low or "ecotank" in low or "pixma" in low:
            add("Siyohli (InkTank)", "Chop etish turi", "Siyohli")
        elif "термо" in low or "xprinter" in low:
            add("Termo chop etish", "Chop etish turi", "Termoprinter")
        if "wifi" in low or "wi-fi" in low:
            add("Wi-Fi orqali chop etish", "Ulanish", "Wi-Fi + USB")
        else:
            add("USB interfeys", "Ulanish", "USB")
        if "мфу" in low or "mfu" in low or "3-in-1" in low or "3 in 1" in low:
            add("3-in-1: Printer / Skaner / Kopir", "Funksiyalar", "Printer, Skaner, Kopir")

    elif category == "ups":
        m_va = re.search(r"(\d{3,4})\s*va", low)
        if m_va:
            add(f"Quvvati: {m_va.group(1)} VA", "To'liq quvvat", f"{m_va.group(1)} VA")
        m_w = re.search(r"(\d{3,4})\s*w\b", low)
        if m_w:
            add(f"Aktiv quvvat: {m_w.group(1)} Vt", "Aktiv quvvat", f"{m_w.group(1)}W")
        add("Avtomatik kuchlanish himoyasi (AVR)", "Himoya", "AVR + batareya zaxirasi")

    # Color attribute (only if room remains in 5 bullets and not already full)
    color = extract_color(txt)
    color_uz = {
        "black": "Qora rang (Black)",
        "white": "Oq rang (White)",
        "silver": "Kumushrang (Silver)",
        "gray": "Kulrang (Gray)",
        "pink": "Pushti rang (Pink)",
        "red": "Qizil rang (Red)",
        "blue": "Ko'k rang (Blue)",
        "green": "Yashil rang (Green)",
        "gold": "Oltin rang (Gold)",
    }.get(color, "")
    if color_uz and len(bullets) < 5:
        add(color_uz, "Rangi", color_uz)

    # Extract any leftover concise technical tokens from params if < 3 bullets
    if params and len(bullets) < 3:
        for chunk in re.split(r"[•|;,/\n]+", params):
            c = chunk.strip()
            if 4 <= len(c) <= 44 and not re.search(r"(narx|price|\$|so'm|delcom|age|fortpro|t\.me|@)", c, re.I):
                add(c)
                if len(bullets) >= 4:
                    break

    # NEVER fabricate unconfirmed warranty or availability claims!
    if not bullets:
        if brand:
            add(f"{brand} {cat_lbl}")
        else:
            add(cat_lbl)

    return bullets[:5], full


def build_product_signature(name: str, params: str = "", brand_hint: str = "") -> ProductSignature:
    from miniapp_db import sanitize_supplier_category_params

    display = clean_display_name(name)
    brand = detect_brand(display, fallback=brand_hint)
    safe_params, _ = sanitize_supplier_category_params(display, params, brand)
    category = refine_category(display, safe_params, brand)
    cat_label = CATEGORY_LABELS_UZ.get(category, "Kompyuter jihozi")
    canonical_key, canonical_id = build_canonical_key(display, brand=brand, category=category)
    model_tokens = extract_model_tokens(display, brand=brand)
    modifiers = extract_modifiers(display)
    color = extract_color(display)
    short_specs, full_specs = extract_retail_specs(display, category, params=safe_params, brand=brand)

    # Build concise model string (strip leading generic words if brand is present)
    model = display
    if brand and model.lower().startswith(brand.lower() + " "):
        model = model[len(brand):].strip()

    return ProductSignature(
        canonical_id=canonical_id,
        canonical_key=canonical_key,
        brand=brand,
        model=model or display,
        display_name=display,
        category=category,
        category_label=cat_label,
        color=color,
        model_tokens=model_tokens,
        modifiers=modifiers,
        short_specs=short_specs,
        full_specs=full_specs,
    )
