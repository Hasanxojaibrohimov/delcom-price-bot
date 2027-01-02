"""
Catalog parsing, indexing, search, PC configuration quote calculator, and
customer-facing markup pricing engine.
Supports:
  1. Telegram @delcomuz channel posts
  2. Age Computers Excel ("Price of Age Computers.xlsx") + @agecomputer posts
  3. FortPro Gmail stock CSVs (both USD and UZS, cp1251, semicolon-delimited)
  4. R23 legacy BIFF Excel price lists ("price *.xls")

Supplier names and internal warehouse labels are strictly hidden from all
customer-facing replies.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

try:
    from rapidfuzz import fuzz as rf_fuzz
    from rapidfuzz import process as rf_process
    HAS_RAPIDFUZZ = True
except ImportError:
    rf_fuzz = None
    rf_process = None
    HAS_RAPIDFUZZ = False


@dataclass
class Product:
    sku: str
    name: str
    brand: str
    model: str
    params: str
    price: float
    currency: str  # "USD" or "UZS"
    stock: str
    source: str    # "Delcom", "Age Computers", "FortPro", "R23"
    price_type: str
    date: str
    source_url: str
    search_text: str = ""
    compact_text: str = ""
    compact_model: str = ""
    model_key: str = ""

    def __post_init__(self) -> None:
        combined = " ".join([self.sku, self.name, self.brand, self.model, self.params]).lower()
        extras: List[str] = []
        if is_router_product(combined):
            extras.append("router роутер wifi")
            for m_wr in re.finditer(r"\b(?:tl-?)?wr(\d{3,4})([a-z]{0,2})\b", combined):
                num = m_wr.group(1)
                suf = m_wr.group(2)
                extras.append(f"{num} wr{num} wr{num}{suf} tl-wr{num}{suf}")
            for m_ar in re.finditer(r"\barcher\s+([a-z]{1,2})(\d{1,4})\b", combined):
                extras.append(f"{m_ar.group(1)}{m_ar.group(2)} {m_ar.group(2)}")
        if extras:
            combined_idx = f"{combined} {' '.join(extras)}"
        else:
            combined_idx = combined
        self.search_text = combined_idx
        self.compact_text = re.sub(r"[^a-z0-9а-яё]", "", combined_idx, flags=re.I)
        self.compact_model = re.sub(r"[^a-z0-9а-яё]", "", (self.sku or self.model).lower(), flags=re.I)
        if not self.model_key:
            self.model_key = compute_model_key(self.name, self.model, self.brand, self.params)


SUPPLIER_PRIORITY = {
    "delcom": 1,
    "age computers": 2,
    "unidis": 3,
    "fortpro": 4,
    "r23": 5,
    "darian e153": 6,
}

# Delcom channel priority brands for Case & Cooler slots
DELCOM_CASE_COOLER_PRIORITY_RE = re.compile(r"\b(fp\s*max|pc\s*cooler|pccooler)\b", re.I)

KNOWN_BRANDS = [
    "ASUS", "MSI", "Gigabyte", "Intel", "AMD", "NVIDIA", "Zotac", "Palit", "Deepcool",
    "Lian Li", "Edifier", "Audio-Technica", "Koss", "Fenda", "Apple", "Lenovo", "HP",
    "HyperX", "Logitech", "A4Tech", "Redragon", "Aula", "Defender", "Genius", "Gembird",
    "Thermaltake", "CoolerMaster", "Montech", "FSP", "Jonsbo", "DXRacer", "Sharkoon",
    "Gamdias", "TRYX", "ID Cooling", "Maxsun", "Acer", "Dell", "Samsung", "LG", "BenQ",
    "Huawei", "Fujitsu", "TP-Link", "MikroTik", "Cortex", "APEX", "Premier", "Kingston",
    "Crucial", "WD", "Seagate", "Toshiba", "Epson", "Canon", "Xprinter", "Meetion",
    "Manli", "Inno3D", "PNY", "HKC", "Lexar", "Hiksemi", "Hikvision",
    "Huntkey", "AVTech", "Cougar", "Biostar", "Teamgroup", "T-Force", "Addlink",
    "Oscoo", "Txrui", "Bambu Lab", "Byintek", "Fifine", "Maono", "PXN", "Arzopa",
    "Redmi", "Alienware", "Netis", "Tenda", "PCCooler", "Peladn", "Axle", "Puluz",
    "LDNIO", "Artel", "Vesta", "FP MAX", "ADATA",
    "Onten", "Huawei eKit", "Mercusys", "Dark Project", "Formula V Line", "Ajazz", "Marsriva",
    "Brateck", "Bloody", "ZTE", "Zonch", "IEASUN", "Zidli", "Moradi", "Broadsis", "Fanvil",
    "Coteci", "GreatWall", "Marshall", "SteelSeries", "Plantronics", "SHIP", "Tomtoc", "Hello",
]

HARDWARE_SYNONYMS: Dict[str, List[str]] = {
    "klaviatura": ["клв", "клавиатур", "keyboard", "key"],
    "klava": ["клв", "клавиатур", "keyboard", "key"],
    "клавиатура": ["клв", "клавиатур", "keyboard", "key"],
    "mishka": ["мышь", "мышк", "mouse"],
    "mish": ["мышь", "мышк", "mouse"],
    "sichqoncha": ["мышь", "мышк", "mouse"],
    "мышка": ["мышь", "мышк", "mouse"],
    "мышь": ["mouse", "мышь"],
    "naushnik": ["наушник", "headset", "headphone"],
    "наушник": ["наушник", "headset", "headphone"],
    "наушники": ["наушник", "headset", "headphone"],
    "korpus": ["корпус", "case", "кейс"],
    "keys": ["корпус", "case", "кейс"],
    "корпус": ["корпус", "case", "кейс"],
    "monitor": ["монитор", "display", "monitor"],
    "manitor": ["монитор", "display", "monitor"],
    "ekran": ["монитор", "display", "monitor", "экран"],
    "монитор": ["монитор", "display", "monitor"],
    "monoblok": ["aio", "моноблок", "all-in-one"],
    "моноблок": ["aio", "моноблок", "all-in-one"],
    "noutbuk": ["ноутбук", "notebook", "laptop", "macbook"],
    "nout": ["ноутбук", "notebook", "laptop", "macbook"],
    "ноутбук": ["ноутбук", "notebook", "laptop", "macbook"],
    "kuler": ["кулер", "cooler", "fan"],
    "кулер": ["кулер", "cooler", "fan"],
    "blok": ["блок", "psu", "power"],
    "pitaniya": ["блок", "psu", "power"],
    "блок": ["блок", "psu", "power"],
    "бп": ["блок", "psu", "power"],
    "psu": ["блок", "psu", "power"],
    "plata": ["mb ", "motherboard", "плата", "материн"],
    "materinka": ["mb ", "motherboard", "плата", "материн"],
    "материнка": ["mb ", "motherboard", "плата"],
    "mb": ["mb ", "motherboard", "плата"],
    "videokarta": ["rtx", "gtx", "radeon", "gpu", "geforce"],
    "vidyokarta": ["rtx", "gtx", "radeon", "gpu", "geforce"],
    "видеокарта": ["rtx", "gtx", "radeon", "gpu", "geforce"],
    "gpu": ["rtx", "gtx", "radeon", "gpu", "geforce"],
    "protsessor": ["intel", "ryzen", "core", "cpu"],
    "prosessor": ["intel", "ryzen", "core", "cpu"],
    "pratsessor": ["intel", "ryzen", "core", "cpu"],
    "процессор": ["intel", "ryzen", "core", "cpu"],
    "cpu": ["intel", "ryzen", "core", "cpu"],
    "operativka": ["ddr4", "ddr5", "ddr3", "ram", "dimm"],
    "озу": ["ddr4", "ddr5", "ddr3", "ram", "dimm"],
    "ram": ["ddr4", "ddr5", "ddr3", "ram", "dimm"],
    "printer": ["принтер", "printer", "mfu"],
    "принтер": ["принтер", "printer", "mfu"],
    "kreslo": ["кресл", "chair"],
    "кресло": ["кресл", "chair"],
    "kalonka": ["акустич", "speaker", "edifier", "fenda"],
    "колонка": ["акустич", "speaker", "edifier", "fenda"],
    "router": ["роутер", "router", "wifi", "tl-wr", "archer", "маршрутизатор"],
    "роутер": ["роутер", "router", "wifi", "tl-wr", "archer", "маршрутизатор"],
    "wifi": ["wifi", "wi-fi", "router", "роутер", "tl-wr", "archer"],
    "маршрутизатор": ["роутер", "router", "wifi", "tl-wr", "archer", "маршрутизатор"],
    "ups": ["ups", "ибп"],
    "ибп": ["ups", "ибп"],
    "kovrik": ["коврик", "mousepad", "mat"],
    "kamera": ["камера", "camera", "webcam"],
    "vebkamera": ["камера", "camera", "webcam"],
    "sumka": ["сумка", "рюкзак", "bag", "backpack"],
}

# Prefix labels commonly used in PC configuration lists -> normalized category hint
COMPONENT_LABEL_MAP: Dict[str, str] = {
    "cpu": "cpu",
    "protsessor": "cpu",
    "prosessor": "cpu",
    "pratsessor": "cpu",
    "процессор": "cpu",
    "проц": "cpu",
    "mb": "mb",
    "motherboard": "mb",
    "plata": "mb",
    "materinka": "mb",
    "материнка": "mb",
    "материнская плата": "mb",
    "плата": "mb",
    "ram": "ram",
    "ozu": "ram",
    "озу": "ram",
    "operativka": "ram",
    "оперативка": "ram",
    "память": "ram",
    "ssd": "ssd",
    "nvme": "ssd",
    "hdd": "hdd",
    "xotira": "ssd",
    "накопитель": "ssd",
    "gpu": "gpu",
    "vga": "gpu",
    "videokarta": "gpu",
    "vidyokarta": "gpu",
    "видеокарта": "gpu",
    "psu": "psu",
    "bp": "psu",
    "бп": "psu",
    "blok": "psu",
    "blok pitaniya": "psu",
    "блок питания": "psu",
    "case": "case",
    "korpus": "case",
    "keys": "case",
    "корпус": "case",
    "cooler": "cooler",
    "kuler": "cooler",
    "кулер": "cooler",
    "охлаждение": "cooler",
    "monitor": "monitor",
    "manitor": "monitor",
    "монитор": "monitor",
    "keyboard": "klaviatura",
    "klaviatura": "klaviatura",
    "клавиатура": "klaviatura",
    "mouse": "mishka",
    "mishka": "mishka",
    "мышь": "mishka",
    "мышка": "mishka",
    "router": "router",
    "роутер": "router",
    "wifi router": "router",
    "wi-fi router": "router",
    "маршрутизатор": "router",
}

_ROUTER_PRODUCT_POSITIVE_RE = re.compile(
    r"\b("
    r"router|роутер|маршрутизатор|"
    r"tl-?wr\d{3,4}[a-z]*|"
    r"archer\s+(?:a|c|ax|be)\d{1,4}[a-z]*|"
    r"deco\s+[a-z]\d+[a-z]*|"
    r"td-?w\d{4}[a-z]*|"
    r"mercusys\s+m[rw]\d+[a-z]*|"
    r"tenda\s+(?:f|n|ac|ax|rx|tx)\d+[a-z]*|"
    r"mikrotik\s+(?:hap|rb|hex)|"
    r"keenetic\s+[a-z]+|"
    r"gpon\s+(?:router|modem)|4g\s+router"
    r")\b",
    re.I,
)

_ROUTER_PRODUCT_EXCLUDE_RE = re.compile(
    r"\b("
    r"кулер|cooler|gamma\s+archer|"
    r"tl-?ant\d+|tl-?wn\d+|tl-?sg\d+|tl-?sf\d+|tl-?ue\d+|tl-?sc\d+|"
    r"archer\s+t(?:x)?\d+u\w*|archer\s+t(?:x)?\d+e\w*|archer\s+t\d+u|"
    r"tapo\s+|vigi\s+|keystone|модуль|камера|camera|"
    r"монитор|monitor|ноутбук|laptop|motherboard|\bmb\b|материн|процессор|видеокарта|hdd|ssd"
    r")\b",
    re.I,
)

# Canonical TP-Link WR-series router map (zero-token exact model equivalence)
_TPLINK_WR_SERIES: Dict[str, str] = {
    "820": "TP-Link TL-WR820N",
    "840": "TP-Link TL-WR840N",
    "841": "TP-Link TL-WR841N",
    "842": "TP-Link TL-WR842N",
    "844": "TP-Link TL-WR844N",
    "845": "TP-Link TL-WR845N",
    "850": "TP-Link TL-WR850N",
    "940": "TP-Link TL-WR940N",
}

_GLUED_BRAND_NUM_RE = re.compile(
    r"\b(tp-?link|tplink|тп-?линк|тплинк|d-?link|dlink|tenda|mercusys|mikrotik|keenetic|"
    r"router|роутер|рутер|wifi|archer|deco|"
    r"asus|msi|gigabyte|deepcool|kingston|samsung|logitech|edifier|lenovo|acer|dell|hp|xiaomi|huawei|netis)"
    r"(\d{2,5}[a-z]{0,3})\b",
    re.I,
)

_QUERY_ALIAS_SUBS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:tp[\s\-]*link|tplink|tp[\s\-]*lnk|tplnk|tp[\s\-]*lik|tplik|tipi[\s\-]*link|тп[\s\-]*линк|тплинк|тплик|типи[\s\-]*линк)(?=$|[^a-zа-яё0-9])", re.I), "tp-link"),
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:d[\s\-]*link|dlink|д[\s\-]*линк|длинк)(?=$|[^a-zа-яё0-9])", re.I), "d-link"),
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:wi[\s\-]*fi\w*|waifi|way[\s\-]*fay|vay[\s\-]*fay|vayfay|вай[\s\-]*фай|вайфай)(?=$|[^a-zа-яё0-9])", re.I), "wifi"),
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:роутер\w*|роутор\w*|роутир\w*|раутер\w*|раутир\w*|рутер\w*|ройтер\w*|router\w*|rotuer\w*|rouetr\w*|roueter\w*|routor\w*|routr\w*|roter\w*|ruter\w*|rutir\w*|rauter\w*|ravter\w*|rawter\w*|royter\w*|roytir\w*|маршрутизатор\w*|marshrutizator\w*)(?=$|[^a-zа-яё0-9])", re.I), "router"),
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:арчер|арчр|arher|arhcer|arcer|archr|archre)(?=$|[^a-zа-яё0-9])", re.I), "archer"),
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:меркусис|меркусус|mercusis|merkusys|merkusis)(?=$|[^a-zа-яё0-9])", re.I), "mercusys"),
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:тенда|tendo)(?=$|[^a-zа-яё0-9])", re.I), "tenda"),
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:микротик|mikrotek)(?=$|[^a-zа-яё0-9])", re.I), "mikrotik"),
    (re.compile(r"(?:^|(?<=[^a-zа-яё0-9]))(?:кинетик|kenetic|kinetik)(?=$|[^a-zа-яё0-9])", re.I), "keenetic"),
]


def is_router_product(text: str) -> bool:
    """True if text describes an actual Wi-Fi/network router (excluding adapters, antennas, motherboards, PCs)."""
    s = str(text or "")
    if not s:
        return False
    if _ROUTER_PRODUCT_EXCLUDE_RE.search(s):
        return False
    return bool(_ROUTER_PRODUCT_POSITIVE_RE.search(s))


def normalize_hardware_query(text: str) -> str:
    """
    Zero-token deterministic query normalizer:
      - Splits glued brand/category + number tokens (e.g. 'tplink840' -> 'tp-link 840', 'router840' -> 'router 840')
      - Normalizes UZ/RU/EN brand & category aliases ('тплинк' -> 'tp-link', 'роутер' -> 'router', 'wi-fi' -> 'wifi')
      - Keeps hyphens inside model codes like 'tp-link' and 'tl-wr840n'.
    """
    s = str(text or "").strip().lower()
    s = re.sub(r"[?!,;:\"'()\[\]{}«»]+", " ", s)
    s = _GLUED_BRAND_NUM_RE.sub(r"\1 \2", s)
    for pat, repl in _QUERY_ALIAS_SUBS:
        s = pat.sub(repl, s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def resolve_canonical_query_alias(text: str) -> Dict[str, Any]:
    """
    Resolve equivalent customer phrasings to ONE canonical product target (0 AI tokens).
    Example:
      '840 tplink', 'Router tplink 840', 'TP-Link TL-WR840N', 'tplink840', 'роутер 840', 'wifi router 840'
      -> ALL resolve to canonical_label='TP-Link TL-WR840N', canonical_query='tp-link tl-wr840n',
         brand='tp-link', category='router', model_digits='840'.
    """
    norm = normalize_hardware_query(text)
    toks = norm.split()
    has_non_router_hw = bool(_ROUTER_PRODUCT_EXCLUDE_RE.search(norm)) or bool(
        re.search(
            r"\b([hbz]\d{3}m?|a\d{3}m?|x\d{3}e?|lga\s*\d+|am[45]|ddr[345]|"
            r"rtx|gtx|ryzen|i[3579][-\s]?\d{4,5}|epson|canon|hp\s+laser|printer|принтер|мфу)\b",
            norm,
            re.I,
        )
    )
    has_router_ctx = (not has_non_router_hw) and (
        any(t in ("router", "wifi", "archer", "deco") for t in toks)
        or bool(re.search(r"\b(?:tl-?wr|wr\d{3,4}|td-?w\d{4})\b", norm))
    )
    has_tplink = "tp-link" in norm or bool(re.search(r"\b(?:tl-?wr|archer|deco)\b", norm))

    # Detect TP-Link TL-WRxxxN canonical series (e.g. 840, 841, 845, 820, 850, 940)
    m_wr = re.search(r"\b(?:tl-?)?wr(\d{3})([a-z]?)\b", norm)
    if m_wr and m_wr.group(1) in _TPLINK_WR_SERIES:
        code = m_wr.group(1)
        label = _TPLINK_WR_SERIES[code]
        return {
            "matched_alias": True,
            "normalized": norm,
            "canonical_label": label,
            "canonical_query": label.lower(),
            "brand": "tp-link",
            "category": "router",
            "model_digits": code,
            "model_code": f"tl-wr{code}n",
            "search_tokens": ["tp-link", f"tl-wr{code}n"],
        }

    # Bare 3-digit router series number + (tp-link OR router/wifi context), e.g.:
    # "840 tplink", "Router tplink 840", "tplink840", "роутер 840", "wifi router 840"
    if has_tplink or has_router_ctx:
        m_num = re.search(r"(?:^|[^0-9])(820|840|841|842|844|845|850|940)(?:n)?(?:$|[^0-9a-z])", norm)
        # Ensure user didn't explicitly ask for a different brand (e.g. "Tenda router 840" or "MSI B840")
        other_brand = re.search(r"\b(asus|msi|gigabyte|hp|lenovo|acer|dell|samsung|toshiba|tenda|mercusys|mikrotik|keenetic|d-link|huawei|xiaomi|netis)\b", norm)
        if m_num and not other_brand:
            code = m_num.group(1)
            label = _TPLINK_WR_SERIES[code]
            return {
                "matched_alias": True,
                "normalized": norm,
                "canonical_label": label,
                "canonical_query": label.lower(),
                "brand": "tp-link",
                "category": "router",
                "model_digits": code,
                "model_code": f"tl-wr{code}n",
                "search_tokens": ["tp-link", f"tl-wr{code}n"],
            }

    return {
        "matched_alias": False,
        "normalized": norm,
        "canonical_label": "",
        "canonical_query": norm,
        "brand": "tp-link" if has_tplink else "",
        "category": "router" if has_router_ctx else "",
        "model_digits": "",
        "model_code": "",
        "search_tokens": [],
    }

SYSTEM_KEYWORDS_RE = re.compile(
    r"\b(ноутбук|notebook|laptop|macbook|aio|моноблок|all-in-one|server|сервер)\b",
    re.I,
)

ACCESSORY_CASE_RE = re.compile(
    r"\b(sleeve|bag|backpack|сумка|рюкзак|чехол|поверхность|powerbank)\b",
    re.I,
)

FILLER_PHRASES = [
    "assalomu alaykum", "necha pul", "bor mi", "kerak edi", "olmoqchi edim",
    "aytib yuboring", "yozib yuboring", "bilmoqchi edim", "сколько стоит",
    "есть ли", "в наличии", "qancha bo'ladi", "qancha boladi", "hisoblab bering",
    "xisoplab bering", "hisoblab ber", "xisoplab ber", "sborka qancha",
    "konfiguratsiya", "konfugratsiya", "сборка сколько", "посчитайте",
    "kirib kelayotgan yangi yilingiz bilan", "kirib kelayotgan yangi yil bilan",
    "yangi yilingiz bilan", "yangi yil bilan", "yangi yil muborak",
    "bayramingiz bilan", "bayramingiz muborak", "bayram muborak",
    "hayit muborak", "juma muborak", "navroz muborak",
    "с наступающим новым годом", "с новым годом", "с наступающим", "с праздником",
    "happy new year", "happy holidays",
]

FILLER_WORDS = {
    "assalom", "salom", "aka", "uka", "opa", "brat", "do'st", "iltimos",
    "menga", "manga", "bizga", "narxi", "narxini", "narx", "qancha", "qanchadan", "nechpul",
    "turadi", "turadimi", "ekan",
    "pul", "bormi", "mavjudmi", "kerak", "ayting", "сколько", "стоит", "цена",
    "цену", "подскажите", "нужен", "нужна", "нужно", "привет", "здравствуйте",
    "пожалуйста", "прайс", "va", "yoki", "bilan", "uchun", "и", "или", "на",
    "по", "от", "до", "для", "the", "for", "with", "and", "shu", "shuni",
    "sborka", "сборка", "kompyuter", "компьютер", "pc", "пк", "hisobla",
    "xisopla", "bo'ladi", "boladi", "jami", "итого",
}

CHITCHAT_RE = re.compile(
    r"^(salom|assalom|assalomu alaykum|vaalaykum|alaykum|rahmat|raxmat|ok|okay|"
    r"xo'p|xop|hop|mayli|ha|yo'q|yoq|qalesiz|qalaysiz|yaxshimisiz|tinchmisiz|"
    r"привет|здравствуйте|спасибо|ок|да|нет|хорошо|понятно|ладно|hi|hello|thanks|thx)$",
    re.I,
)

PRICE_INTENT_RE = re.compile(
    r"(narx|necha|qancha|pul|bormi|bor\s*mi|kerak|olmoqchi|sborka|konfig|hisobla|xisopla|"
    r"цена|сколько|стоит|прайс|сборка|посчита|есть\s*ли|наличи|price|cost|buy|stock)",
    re.I,
)

HOLIDAY_HARDWARE_GUARD_RE = re.compile(
    r"(\b(?:rtx|gtx|rx|ssd|hdd|nvme|ddr[345]|ram|cpu|gpu|psu|ups|lga\s*\d{3,4}|am[45]|"
    r"ryzen|intel|core|asus|msi|gigabyte|zotac|palit|deepcool|kingston|logitech|a4tech|edifier|"
    r"tp-?link|mikrotik|macbook|iphone|ipad|printer|monitor|noutbuk|kompyuter|klaviatura|mishka|"
    r"videokarta|protsessor|operativka|kuler|korpus|router|modem|pc|laptop|keyboard|mouse)\b|"
    r"\bi[3579][-\s]?\d{4,5}[a-z]*\b|\b[bhz]\d{3}m?\b|"
    r"(?:процессор|видеокарт|ноутбук|монитор|клавиатур|мышк|роутер|компьютер|принтер|корпус|кулер|блок\s+питан))",
    re.I,
)

HOLIDAY_NEW_YEAR_RE = re.compile(
    r"(yangi\s*(?:20\d{2}\s*[-\u2013]?\s*)?yil|янги\s*(?:20\d{2}\s*[-\u2013]?\s*)?йил|"
    r"20\d{2}\s*[-\u2013]?\s*yil\w*\s*(?:bilan|muborak)|20\d{2}\s*[-\u2013]?\s*йил\w*\s*(?:билан|муборак)|"
    r"kirib\s+kelayotgan\s+(?:20\d{2}|yangi)|кириб\s+келаётган\s+(?:20\d{2}|янги)|"
    r"с\s+наступающим(?:\s+новым\s+годом)?|с\s+(?:новым\s+)?20\d{2}\s+годом|с\s+новым\s+годом|"
    r"новогодн\w*\s+праздник|happy\s+new\s+year|merry\s+christmas|с\s+рождеством)",
    re.I,
)

HOLIDAY_EID_RE = re.compile(
    r"((?:ramazon|qurbon|рамазон|қурбон|курбан|ураза)[-\s]*(?:hayit\w*|ҳайит\w*|байрам\w*|muborak|муборак)|"
    r"\bhayit\w*\s+(?:muborak|bilan|ayyom)|\bҳайит\w*\s+(?:муборак|билан|айём)|"
    r"\beid\s+mubarak\b|\bramadan\s+mubarak\b)",
    re.I,
)

HOLIDAY_JUMA_RE = re.compile(
    r"(\bjum['’`]?a\w*[\s,!-]+(?:mubor[ae]k|mubarak|ayyom\w*|kuni\s*(?:mubor[ae]k|bilan)?|bilan|tabrik\w*)|"
    r"\bжума\w*[\s,!-]+(?:муборак|айём\w*|куни\s*(?:муборак|билан)?|билан|табрик\w*)|"
    r"с\s+(?:благословенной\s+)?пятницей)",
    re.I,
)

HOLIDAY_NAVROZ_RE = re.compile(
    r"(navro['’`]?z\w*\s*(?:muborak|bilan|ayyom|bayram)|наврўз\w*\s*(?:муборак|билан|айём|байрам)|"
    r"с\s+праздником\s+навруз|навруз\s+муборак|happy\s+navruz)",
    re.I,
)

HOLIDAY_MARCH8_RE = re.compile(
    r"(8\s*[-\s]?\s*mart\w*\s*(?:bilan|muborak|bayram)|8\s*[-\s]?\s*март\w*\s*(?:билан|муборак|байрам)|"
    r"с\s+(?:праздником\s+)?8\s+марта|happy\s+women'?s\s+day)",
    re.I,
)

HOLIDAY_GENERAL_RE = re.compile(
    r"(bayram\w*\s*(?:bilan|muborak)|байрам\w*\s*(?:билан|муборак)|"
    r"mustaqillik\s+(?:kuni|bayram)|мустақиллик\s+(?:куни|байрам)|"
    r"vatan\s+himoyachilar\w*\s+(?:kuni|bayram|bilan)|14\s*[-\s]?\s*yanvar\w*\s*(?:bilan|muborak)|"
    r"ayyom\w*\s*(?:muborak|bilan)|айём\w*\s*(?:муборак|билан)|"
    r"с\s+праздником|поздравляю\s+с\s+(?:праздником|дн[её]м)|"
    r"happy\s+holidays|season'?s\s+greetings)",
    re.I,
)

_UZ_CYR_HINT_RE = re.compile(r"([ўқғҳ]|янги\s+йил|байрам|муборак|табрик|жума|ҳайит|наврўз|билан|тилайман|соғлик|бахт|барака)", re.I)
_RU_HINT_RE = re.compile(r"(с\s+новым|с\s+наступающим|с\s+праздником|поздравля|с\s+8\s+марта|с\s+дн[её]м|с\s+рождеством|с\s+(?:благословенной\s+)?пятницей|благополуч|счастья|здоровья|желаю|пусть)", re.I)
_EN_HINT_RE = re.compile(r"(happy\s+new\s+year|merry\s+christmas|happy\s+holidays|season'?s\s+greetings|happy\s+women'?s\s+day|happy\s+navruz|wishing\s+you)", re.I)

_WISH_OPEN_RE = re.compile(
    r"(tabriklay\w*|tilayman|tilaymiz|табриклай\w*|тилайман|тилаймиз|"
    r"поздравля\w*|желаю|желаем|пусть\s+в\s+вашем|wishing\s+you|may\s+this\s+year)",
    re.I,
)
_WISH_THEME_RE = re.compile(
    r"(sog['’`]?lik|salomatlik|baxt|saodat|baraka|tinchlik|xotirjamlik|omad|quvonch|farovonlik|oilaviy|orzu|niyat|xonadon|"
    r"соғлик|саломатлик|бахт|саодат|барака|тинчлик|хотиржамлик|омад|қувонч|фаровонлик|оилавий|орзу|ният|хонадон|"
    r"здоровь\w*|счасть\w*|благополуч\w*|удач\w*|мир\w*|радост\w*|достатк\w*|успех\w*|любв\w*|гармони\w*|"
    r"health|happiness|prosperity|peace|joy|success|blessings)",
    re.I,
)


def _detect_holiday_lang(text: str) -> str:
    if _EN_HINT_RE.search(text):
        return "en"
    if _RU_HINT_RE.search(text) and not _UZ_CYR_HINT_RE.search(text):
        return "ru"
    return "uz"


def _is_long_heartfelt_wish(text: str) -> bool:
    """True when the greeting is a longer multi-line wish, poem, or detailed blessing."""
    non_empty_lines = [ln for ln in text.splitlines() if ln.strip()]
    return len(text) >= 160 or len(non_empty_lines) >= 4


def _is_heartfelt_blessing_message(text: str) -> bool:
    """True for rich heartfelt wishes/blessings even without an explicit holiday keyword."""
    if not _WISH_OPEN_RE.search(text):
        return False
    return len(_WISH_THEME_RE.findall(text)) >= 2


_HOLIDAY_NEW_YEAR_EMOJIS = ("🎄", "🎅", "🤶", "☃", "⛄", "🎆", "🎇", "🥂", "🍾")
# A mosque alone cannot distinguish Juma from Hayit.
_HOLIDAY_ISLAMIC_EMOJIS = ("🕌", "☪", "🕋")
_HOLIDAY_PARTY_EMOJIS = ("🎉", "🎊", "🥳")
_HOLIDAY_EXTRA_FESTIVE_EMOJIS = ("✨", "🎁", "❄", "🌟", "⭐", "🌸", "💐", "🌷", "🌙")
_ALL_FESTIVE_EMOJIS = (
    _HOLIDAY_NEW_YEAR_EMOJIS
    + _HOLIDAY_ISLAMIC_EMOJIS
    + _HOLIDAY_PARTY_EMOJIS
    + _HOLIDAY_EXTRA_FESTIVE_EMOJIS
)

_MEDIA_NEW_YEAR_RE = re.compile(
    r"\b(new\s*year|yangi\s*yil|nov[yi]+(?:m|y|j)?\s*god\w*|s\s*novym|s\s*nastup\w*|"
    r"xmas|christmas|santa|ded\s*moroz|qor\s*bobo|yolka|elka|rozhdestv\w*|"
    r"новый\s*год|новым\s*годом|наступающим|рождеств\w*|дед\s*мороз|ёлка|елка|янги\s*йил)\b",
    re.I,
)
_MEDIA_EID_RE = re.compile(
    r"\b(hayit|ramazon|ramadan|qurbon|kurban|eid|uraza|ҳайит|рамазон|қурбон|курбан|ураза)\b",
    re.I,
)
_MEDIA_JUMA_RE = re.compile(r"\b(jum['’`]?a\w*|jumma|жума\w*)\b", re.I)
_MEDIA_NAVROZ_RE = re.compile(r"\b(navro['’`]?z|navruz|nowruz|наврўз|навруз)\b", re.I)
_MEDIA_MARCH8_RE = re.compile(
    r"\b(8\s*mart\w*|march\s*8|8\s*march|womens?\s*day|8\s*март\w*)\b",
    re.I,
)
_MEDIA_GENERAL_RE = re.compile(
    r"\b(bayram\w*|tabrik\w*|muborak|ayyom\w*|prazdnik\w*|pozdrav\w*|holiday\w*|greeting\w*|congrat\w*|"
    r"байрам\w*|табрик\w*|муборак|праздник\w*|поздрав\w*)\b",
    re.I,
)
_MEDIA_RU_HINT_RE = re.compile(
    r"(nov[yi]+|nastup|moroz|yolka|elka|rozhdestv|prazdnik|pozdrav|mart[ae]|"
    r"нов|наступ|праздник|поздрав|рождеств|март)",
    re.I,
)
_MEDIA_EN_HINT_RE = re.compile(
    r"\b(new\s*year|xmas|christmas|santa|eid|navruz|womens?\s*day|holiday\w*|greeting\w*|congrat\w*)\b",
    re.I,
)


def _normalize_media_token(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    s = re.sub(r"\.(?:webp|tgs|webm|gif|mp4|mov|jpg|jpeg|png)$", "", s, flags=re.I)
    s = re.sub(r"([a-zа-яё])([A-ZА-ЯЁ])", r"\1 \2", s)
    s = re.sub(r"([a-zA-Zа-яА-ЯёЁ])(\d)", r"\1 \2", s)
    s = re.sub(r"(\d)([a-zA-Zа-яА-ЯёЁ])", r"\1 \2", s)
    s = re.sub(r"[_\-./]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _holiday_reply_for_key(key: str, lang: str = "uz", is_long: bool = False) -> str:
    """Return the localized short or long reply for a canonical holiday key."""
    if lang not in ("uz", "ru", "en"):
        lang = "uz"
    if key == "new_year":
        if is_long:
            return {
                "uz": (
                    "Chiroyli va samimiy tilaklaringiz uchun katta rahmat! 🎄✨\n\n"
                    "Sizni va barcha yaqinlaringizni ham Yangi yil bilan chin qalbimizdan tabriklaymiz! 🎉\n\n"
                    "Yangi yil xonadoningizga cheksiz tinchlik, totuvlik, fayz-baraka va quvonch olib kelsin. "
                    "Mustahkam sog‘lik, oilaviy baxt-saodat, barcha ezgu orzu-niyatlaringizning ro‘yobini hamda "
                    "ishlaringizda ulkan zafarlar va muvaffaqiyatlar tilaymiz!\n\n"
                    "Yangi yilingiz muborak, har bir kuningiz fayzli va omadli bo‘lsin! ✨🤝"
                ),
                "ru": (
                    "Огромное спасибо за такие тёплые и искренние пожелания! 🎄✨\n\n"
                    "От всей души поздравляем Вас и Ваших близких с Новым годом! 🎉\n\n"
                    "Пусть новый год принесёт в Ваш дом мир, уют, достаток и радость. "
                    "Желаем крепкого здоровья, семейного счастья, исполнения всех заветных желаний, "
                    "вдохновения и больших успехов во всех делах и начинаниях!\n\n"
                    "С праздником! Пусть каждый день нового года будет наполнен добром и удачей! ✨🤝"
                ),
                "en": (
                    "Thank you so much for your warm and heartfelt wishes! 🎄✨\n\n"
                    "Wishing you and your loved ones a truly wonderful Happy New Year! 🎉\n\n"
                    "May the coming year fill your home with peace, joy, and abundance. "
                    "We wish you strong health, family happiness, the fulfillment of all your dreams, "
                    "and great achievements in everything you do!\n\n"
                    "Warmest wishes for a bright and prosperous year ahead! ✨🤝"
                ),
            }[lang]
        return {
            "uz": (
                "Rahmat! Sizni ham Yangi yil bilan chin dildan tabriklaymiz! 🎉✨\n"
                "Yangi yilda mustahkam sog‘lik, oilaviy baxt, fayz-baraka va ishlaringizda ulkan muvaffaqiyatlar tilaymiz!"
            ),
            "ru": (
                "Спасибо большое! От всей души поздравляем Вас с Новым годом! 🎉✨\n"
                "Желаем крепкого здоровья, счастья, благополучия и больших успехов в новом году!"
            ),
            "en": (
                "Thank you! Wishing you a very Happy New Year! 🎉✨\n"
                "May the new year bring you health, happiness, and great success!"
            ),
        }[lang]
    if key == "eid":
        if is_long:
            return {
                "uz": (
                    "Samimiy tilak va ezgu duolaringiz uchun katta rahmat! 🌙✨\n\n"
                    "Sizni va barcha oila a’zolaringizni ham muborak Hayit ayyomi bilan chin qalbimizdan tabriklaymiz!\n\n"
                    "Xonadoningizdan tinchlik, totuvlik, fayz-baraka va shodlik hech qachon arimasin. "
                    "Mustahkam sog‘lik, qalb xotirjamligi, xayrli amallar va barcha ezgu niyatlaringizning ijobat bo‘lishini tilaymiz!\n\n"
                    "Hayit ayyomingiz muborak bo‘lsin! ✨🤝"
                ),
                "ru": (
                    "Огромное спасибо за такие тёплые и добрые пожелания! 🌙✨\n\n"
                    "От всей души поздравляем Вас и Ваших близких со светлым праздником!\n\n"
                    "Пусть в Вашем доме всегда царят мир, согласие, тепло и благополучие. "
                    "Желаем крепкого здоровья, душевного спокойствия, светлых дней и исполнения всех добрых надежд!\n\n"
                    "С праздником! Добра и благодати Вашей семье! ✨🤝"
                ),
                "en": (
                    "Thank you so much for your kind and heartfelt blessings! 🌙✨\n\n"
                    "Eid Mubarak to you and your entire family!\n\n"
                    "May this blessed occasion bring lasting peace, joy, good health, and abundance to your home. "
                    "Wishing you and your loved ones warmth, harmony, and every success!\n\n"
                    "Warmest Eid greetings! ✨🤝"
                ),
            }[lang]
        return {
            "uz": (
                "Rahmat! Sizni ham muborak Hayit ayyomi bilan chin dildan tabriklaymiz! 🌙✨\n"
                "Xonadoningizga tinchlik, fayz-baraka va mustahkam sog‘lik tilaymiz!"
            ),
            "ru": (
                "Спасибо большое! Поздравляем Вас со светлым праздником! 🌙✨\n"
                "Желаем мира, добра, крепкого здоровья и благополучия Вашему дому!"
            ),
            "en": (
                "Thank you! Eid Mubarak to you and your loved ones! 🌙✨\n"
                "Wishing you peace, health, and prosperity!"
            ),
        }[lang]
    if key == "juma":
        if is_long:
            return (
                "Chiroyli tilak va duolaringiz uchun katta rahmat! 🌙✨\n\n"
                "Sizga va yaqinlaringizga ham ulug‘ Juma ayyomi muborak bo‘lsin!\n\n"
                "Ushbu muborak kunda xonadoningizga tinchlik, qalbingizga xotirjamlik, rizqingizga baraka "
                "va barcha ezgu ishlaringizda rivoj tilaymiz. Juma ayyomingiz xayrli va barakali o‘tsin! ✨🤝"
            )
        return (
            "Rahmat! Sizga ham Juma ayyomi muborak bo‘lsin! 🌙✨\n"
            "Kuningiz xayrli va barakali o‘tsin!"
        )
    if key == "navroz":
        if is_long:
            return {
                "uz": (
                    "Samimiy va go‘zal tilaklaringiz uchun katta rahmat! 🌸✨\n\n"
                    "Sizni va yaqinlaringizni ham yangilanish va yasharish bayrami — Navro‘z ayyomi bilan chin qalbimizdan tabriklaymiz!\n\n"
                    "Bahoriy iliqlik, mustahkam sog‘lik, xonadoningizga tinchlik, fayz-baraka va har bir kuningizga quvonch tilaymiz. "
                    "Barcha ezgu rejalaringiz amalga oshsin, ishlaringizda doimo omad yor bo‘lsin!\n\n"
                    "Navro‘z ayyomingiz muborak bo‘lsin! 🌸🤝"
                ),
                "ru": (
                    "Огромное спасибо за такие светлые и тёплые поздравления! 🌸✨\n\n"
                    "От всей души поздравляем Вас и Ваших близких с весенним праздником Навруз!\n\n"
                    "Пусть весна принесёт обновление, вдохновение, крепкое здоровье, мир и достаток в Ваш дом. "
                    "Желаем радостных дней, семейного благополучия и больших успехов во всех делах!\n\n"
                    "С праздником Навруз! 🌸🤝"
                ),
                "en": (
                    "Thank you so much for your wonderful spring wishes! 🌸✨\n\n"
                    "Wishing you and your family a joyful and blessed Navruz!\n\n"
                    "May this season of renewal bring you good health, peace, warmth, and prosperity "
                    "throughout the year ahead! 🌸🤝"
                ),
            }[lang]
        return {
            "uz": (
                "Rahmat! Sizni ham Navro‘z ayyomi bilan chin dildan tabriklaymiz! 🌸✨\n"
                "Bahoriy kayfiyat, mustahkam sog‘lik va fayz-baraka tilaymiz!"
            ),
            "ru": (
                "Спасибо большое! Поздравляем Вас с праздником Навруз! 🌸✨\n"
                "Желаем весеннего настроения, крепкого здоровья и благополучия!"
            ),
            "en": (
                "Thank you! Happy Navruz! 🌸✨\n"
                "Wishing you joy, health, and a wonderful spring season!"
            ),
        }[lang]
    if key == "march_8":
        if is_long:
            return {
                "uz": (
                    "Chiroyli va samimiy tabrikingiz uchun katta rahmat! 💐✨\n\n"
                    "Sizni va yaqinlaringizni ham 8-mart bayrami bilan chin qalbimizdan muborakbod etamiz!\n\n"
                    "Doimo bahoriy go‘zallik, cheksiz baxt-saodat, mustahkam sog‘lik, xonadoningizga tinchlik va fayz-baraka tilaymiz. "
                    "Yuzingizdan tabassum, qalbingizdan esa quvonch hech qachon arimasin!\n\n"
                    "Bayramingiz muborak bo‘lsin! 💐✨"
                ),
                "ru": (
                    "Огромное спасибо за такие тёплые и красивые поздравления! 💐✨\n\n"
                    "От всей души поздравляем с прекрасным весенним праздником 8 Марта!\n\n"
                    "Желаем весеннего настроения, крепкого здоровья, гармонии, любви, счастья и исполнения самых светлых желаний. "
                    "Пусть каждый день дарит радость и улыбки!\n\n"
                    "С праздником весны! 💐✨"
                ),
                "en": (
                    "Thank you so much for your lovely and heartfelt wishes! 💐✨\n\n"
                    "Wishing you a truly wonderful International Women's Day!\n\n"
                    "May every day bring you joy, good health, inspiration, warmth, and success! 💐✨"
                ),
            }[lang]
        return {
            "uz": (
                "Rahmat! Sizni ham 8-mart bayrami bilan chin dildan tabriklaymiz! 💐✨\n"
                "Bahoriy go‘zallik, baxt-saodat va mustahkam sog‘lik tilaymiz!"
            ),
            "ru": (
                "Спасибо большое! Поздравляем с праздником 8 Марта! 💐✨\n"
                "Желаем весеннего настроения, счастья, здоровья и улыбок!"
            ),
            "en": (
                "Thank you! Happy International Women's Day! 💐✨\n"
                "Wishing you joy, health, and happiness!"
            ),
        }[lang]
    if key == "muborak_general":
        return {
            "uz": (
                "Rahmat! Sizga ham ushbu muborak ayyom xayrli va barakali bo‘lsin! 🌙✨\n"
                "Xonadoningizga tinchlik, fayz-baraka va mustahkam sog‘lik tilaymiz!"
            ),
            "ru": (
                "Спасибо большое! Пусть этот благословенный день принесёт мир, добро и благополучие Вашему дому! 🌙✨"
            ),
            "en": (
                "Thank you! Wishing you peace, blessings, health, and prosperity! 🌙✨"
            ),
        }[lang]
    # holiday_general
    if is_long:
        return {
            "uz": (
                "Chiroyli va samimiy tilaklaringiz uchun katta rahmat! 🎉✨\n\n"
                "Sizni va barcha yaqinlaringizni ham ushbu quvonchli bayram bilan chin qalbimizdan tabriklaymiz!\n\n"
                "Xonadoningizga tinchlik, totuvlik, fayz-baraka va cheksiz quvonch tilaymiz. "
                "Mustahkam sog‘lik, oilaviy baxt-saodat, barcha ezgu orzu-niyatlaringizning ro‘yobi hamda "
                "ishlaringizda ulkan omad va muvaffaqiyatlar doimo hamroh bo‘lsin!\n\n"
                "Bayramingiz muborak bo‘lsin! ✨🤝"
            ),
            "ru": (
                "Огромное спасибо за такие тёплые и искренние пожелания! 🎉✨\n\n"
                "От всей души поздравляем Вас и Ваших близких с праздником!\n\n"
                "Пусть в Вашем доме всегда царят мир, уют, достаток и радость. "
                "Желаем крепкого здоровья, семейного счастья, благополучия, вдохновения и больших успехов во всех делах!\n\n"
                "С праздником! Пусть каждый день приносит добрые новости и удачу! ✨🤝"
            ),
            "en": (
                "Thank you so much for your kind and heartfelt wishes! 🎉✨\n\n"
                "Sending our warmest holiday greetings to you and your loved ones!\n\n"
                "Wishing you strong health, happiness, peace, and prosperity, along with great success "
                "in every endeavor ahead! ✨🤝"
            ),
        }[lang]
    return {
        "uz": (
            "Rahmat! Sizni ham bayramingiz bilan chin dildan tabriklaymiz! 🎉✨\n"
            "Mustahkam sog‘lik, baxt-saodat va ishlaringizda ulkan omad tilaymiz!"
        ),
        "ru": (
            "Спасибо большое! От всей души поздравляем Вас с праздником! 🎉✨\n"
            "Желаем крепкого здоровья, счастья и успехов во всех делах!"
        ),
        "en": (
            "Thank you! Warmest holiday wishes to you as well! 🎉✨\n"
            "Wishing you health, happiness, and continued success!"
        ),
    }[lang]


def _match_holiday_emoji_only(text: str) -> Optional[Tuple[str, str]]:
    """Detect standalone emoji messages. Sticker metadata does not use this path."""
    cleaned = re.sub(r"[\s\ufe0f\u200d!?.]+", "", str(text or ""))
    if not cleaned:
        return None
    # Must contain no letters or digits (pure emoji/punctuation)
    if re.search(r"[0-9a-zA-Zа-яА-ЯёЁўқғҳЎҚҒҲ]", cleaned):
        return None

    if any(em in cleaned for em in _HOLIDAY_NEW_YEAR_EMOJIS):
        return ("new_year", _holiday_reply_for_key("new_year", "uz", is_long=False))
    if any(em in cleaned for em in _HOLIDAY_ISLAMIC_EMOJIS) or (
        "🌙" in cleaned and any(em in cleaned for em in ("✨", "⭐", "🌟"))
    ):
        # 🕌 / ☪️ / 🕋 / 🌙✨ are used for BOTH Juma and Hayit — NEVER falsely say "Hayit"!
        # On Friday in Tashkent (UTC+5), reply with Juma; otherwise reply with a respectful neutral blessing.
        if datetime.now(TASHKENT_TZ).weekday() == 4:
            return ("juma", _holiday_reply_for_key("juma", "uz", is_long=False))
        return ("muborak_general", _holiday_reply_for_key("muborak_general", "uz", is_long=False))

    party_hits = sum(cleaned.count(em) for em in _HOLIDAY_PARTY_EMOJIS)
    extra_hits = sum(cleaned.count(em) for em in _HOLIDAY_EXTRA_FESTIVE_EMOJIS)
    if party_hits >= 1 and (party_hits + extra_hits) >= 2:
        return ("holiday_general", _holiday_reply_for_key("holiday_general", "uz", is_long=False))
    return None


def match_holiday_greeting(raw_text: str) -> Optional[Tuple[str, str]]:
    """
    Detect standalone holiday greetings & heartfelt wishes (New Year, Eid, Juma, Navruz,
    March 8, general, or festive emoji-only messages) in Uzbek (Latin/Cyrillic), Russian,
    and English and return (holiday_key, reply_text). Matches reply richness/length to short
    vs long poetic wishes.
    Returns None if the message also asks for hardware prices/models so real inquiries are never hijacked.
    """
    text = str(raw_text or "").strip()
    if not text or len(text) > 4000 or text.startswith("."):
        return None

    # Allow short standalone holiday emoji-only messages (e.g. "🎄", "🎄🎉✨", "🎅🥂")
    emoji_hit = _match_holiday_emoji_only(text)
    if emoji_hit is not None:
        return emoji_hit

    if len(text) < 4:
        return None

    # Never intercept real hardware/price/PC build inquiries that also begin with a greeting
    if PRICE_INTENT_RE.search(text) or HOLIDAY_HARDWARE_GUARD_RE.search(text):
        return None

    lang = _detect_holiday_lang(text)
    is_long = _is_long_heartfelt_wish(text)

    if HOLIDAY_NEW_YEAR_RE.search(text):
        return ("new_year", _holiday_reply_for_key("new_year", lang, is_long=is_long))

    if HOLIDAY_EID_RE.search(text):
        return ("eid", _holiday_reply_for_key("eid", lang, is_long=is_long))

    if HOLIDAY_JUMA_RE.search(text):
        return ("juma", _holiday_reply_for_key("juma", lang, is_long=is_long))

    if HOLIDAY_NAVROZ_RE.search(text):
        return ("navroz", _holiday_reply_for_key("navroz", lang, is_long=is_long))

    if HOLIDAY_MARCH8_RE.search(text):
        return ("march_8", _holiday_reply_for_key("march_8", lang, is_long=is_long))

    if HOLIDAY_GENERAL_RE.search(text) or _is_heartfelt_blessing_message(text):
        return ("holiday_general", _holiday_reply_for_key("holiday_general", lang, is_long=is_long))

    return None


# Allow small OCR gaps between the words on separate lines of a decorated sticker.
_STICKER_BLESSING_RE = re.compile(
    r"\b(?:robbim|alloh|роббим|алло[ҳх])\b.{0,40}\b(?:asrasin|асрасин)\b", re.I | re.S,
)
_STICKER_DAY_RE = re.compile(
    r"\b(?:kuningiz|кунингиз)\b.{0,40}\b(?:[xh]ayrli|fayz\w*|[хҳ]айрли|файз\w*)\b", re.I | re.S,
)


def _match_sticker_text(text: str) -> Optional[Tuple[str, str]]:
    """A sticker needs readable words. Never guess its occasion from artwork or tags."""
    if not text or len(text) > 4000 or not re.search(r"[a-zа-яёўқғҳ]", text, re.I):
        return None
    hit = match_holiday_greeting(text)
    if hit:
        key, _ = hit
        # Ramadan greetings alone do not establish Eid. Nor is a blessing a holiday.
        if key == "eid" and not re.search(
            r"\b(?:hayit\w*|ҳайит\w*|eid|(?:курбан|ураза)[-\s]*байрам\w*)\b", text, re.I,
        ):
            return None
        if key == "march_8" and not re.search(r"\b8\s*[-\s]?\s*(?:mart|март)|women'?s\s+day", text, re.I):
            return None
        if key != "holiday_general" or HOLIDAY_GENERAL_RE.search(text):
            return hit
    if _STICKER_BLESSING_RE.search(text):
        return ("blessing", "Omin, rahmat! Robbim sizni ham asrasin! 🤲")
    if _STICKER_DAY_RE.search(text):
        return ("day_wish", "Rahmat! Sizning ham kuningiz xayrli va fayzli o‘tsin! 😊")
    return None


def match_holiday_sticker_or_media(
    *,
    emoji: str = "",
    set_name: str = "",
    filename: str = "",
    caption: str = "",
    ocr_text: str = "",
    is_sticker: bool = False,
) -> Optional[Tuple[str, str]]:
    """Match sticker text, photo greetings and GIF/video greetings, yielding to sales queries."""
    cap = str(caption or "").strip()
    ocr = str(ocr_text or "").strip()

    # Never hijack hardware/price inquiries in caption or image OCR
    if cap and (PRICE_INTENT_RE.search(cap) or HOLIDAY_HARDWARE_GUARD_RE.search(cap)):
        return None
    if ocr and (PRICE_INTENT_RE.search(ocr) or HOLIDAY_HARDWARE_GUARD_RE.search(ocr)):
        return None

    # A mixed sticker pack may contain greetings, thanks, prayers and ordinary reactions.
    # Older callers supply only emoji/set_name, so treat those as sticker flags too.
    if is_sticker or emoji or set_name or str(filename or "").lower().endswith((".webp", ".tgs")):
        return _match_sticker_text(cap) or _match_sticker_text(ocr)

    # 1) Captioned holiday greeting (preserves short vs long heartfelt wish tone!)
    if cap:
        cap_hit = match_holiday_greeting(cap)
        if cap_hit is not None:
            return cap_hit

    # 2) OCR text extracted from greeting postcard photo or text sticker
    if ocr:
        ocr_hit = match_holiday_greeting(ocr)
        if ocr_hit is not None:
            return ocr_hit

    # 3) Non-sticker media filenames (e.g. "yangi_yil_tabrik.mp4").
    meta_text = _normalize_media_token(filename)
    meta_lang = "uz"
    if meta_text:
        if _MEDIA_RU_HINT_RE.search(meta_text) and not _UZ_CYR_HINT_RE.search(meta_text):
            meta_lang = "ru"

        if _MEDIA_NEW_YEAR_RE.search(meta_text):
            return ("new_year", _holiday_reply_for_key("new_year", meta_lang, is_long=False))
        if _MEDIA_EID_RE.search(meta_text):
            return ("eid", _holiday_reply_for_key("eid", meta_lang, is_long=False))
        if _MEDIA_JUMA_RE.search(meta_text):
            return ("juma", _holiday_reply_for_key("juma", meta_lang, is_long=False))
        if _MEDIA_NAVROZ_RE.search(meta_text):
            return ("navroz", _holiday_reply_for_key("navroz", meta_lang, is_long=False))
        if _MEDIA_MARCH8_RE.search(meta_text):
            return ("march_8", _holiday_reply_for_key("march_8", meta_lang, is_long=False))
        if _MEDIA_GENERAL_RE.search(meta_text):
            return ("holiday_general", _holiday_reply_for_key("holiday_general", meta_lang, is_long=False))

    return None



def parse_number(val: object) -> float:
    if isinstance(val, (int, float)):
        return float(val) if not math.isnan(float(val)) else 0.0
    s = str(val or "").strip()
    if not s:
        return 0.0
    s = re.sub(r"[\s\u00A0]+", "", s)
    s = s.rstrip(",")
    s = s.replace(",", ".")
    s = re.sub(r"[^0-9.]", "", s)
    try:
        return float(s) if s else 0.0
    except ValueError:
        return 0.0


def normalize_key(text: str) -> str:
    return re.sub(r"[^a-z0-9а-яё]", "", str(text or "").lower(), flags=re.I)


def sanitize_title(title: str) -> str:
    s = str(title or "").strip()
    s = re.sub(r"^[!.\s]+", "", s)
    s = re.sub(r"^A4\.\s*", "A4Tech ", s, flags=re.I)
    s = re.sub(r"^A4\s+", "A4Tech ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def strip_supplier_artifacts(title: str) -> str:
    s = sanitize_title(title)
    s = re.sub(r"\b(delcom|age\s*computers?|fort\s*pro|fortpro|buzzshop|unidis|r23|darian\s*e153)\b", "", s, flags=re.I)
    s = re.sub(r"\s*\(\s*на\s+количеств[еа][^)]*\)", "", s, flags=re.I)
    s = re.sub(r"\s*\(\s*опт[^)]*\)", "", s, flags=re.I)
    s = re.sub(r"\s*\(\s*маркировка\s*\)", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


def is_in_stock(stock: object) -> bool:
    s = str(stock or "").strip().lower()
    if not s:
        return False
    if s in ("0", "нет", "no", "yo'q", "yoq", "out", "false", "-", "—", "отсутствует", "нет в наличии"):
        return False
    if s in ("да", "yes", "bor", "есть", "в наличии", "+", "true", "mavjud"):
        return True
    try:
        return float(s.replace(",", ".")) > 0
    except ValueError:
        # Unknown non-empty positive status string (e.g. "5 dona", "в наличии (склад)")
        return not bool(re.match(r"^(?:0\b|нет\b|no\b|yo['’]?q\b)", s))


def is_delcom_priority_case_cooler(product: Product, category_hint: Optional[str] = None) -> bool:
    """True if product is a Delcom channel FP MAX or PCCooler Case/Cooler/PSU (strict top priority)."""
    if product.source.lower() != "delcom":
        return False
    hay = f"{product.name} {product.brand} {product.model} {product.params}"
    if not DELCOM_CASE_COOLER_PRIORITY_RE.search(hay):
        return False
    if category_hint in ("case", "cooler", "psu"):
        return True
    low = hay.lower()
    return bool(re.search(r"(корпус|\bcase\b|кейс|apex\s+p1|кулер|cooler|блок\s+питан|quvvat\s+blok|fp\s*max|pc\s*cooler|pccooler)", low))


_MODEL_CATEGORY_PREFIX_RE = re.compile(
    r"^(?:cpu\s+cooler|cpu|motherboard|материнская\s+плата|мат\.?\s*плата|mb|vga|видеокарта|"
    r"ddr\s+ddr|ddr|ssd|hdd|power\s+supp?ll?y|блок\s+питания|psu|case|корпус|monitors?|монитор|"
    r"portable\s+monitor|keyboard|клавиатура|mouse|мышь|мышка|headset|наушники|speaker|колонка|"
    r"printers?|принтер|modem|модем|web\s*camera|camera|ups|ибп|kovrik|коврик|pilot|аксессуары|"
    r"кулер|процессор|оперативная\s+память|usb\s+hdd|usb\s+flash\s+drive)\b[\s\-:]*",
    re.I,
)


def compute_model_key(name: str, model: str = "", brand: str = "", params: str = "") -> str:
    """
    Compute a canonical cross-supplier model key so identical models across
    Delcom, Age Computers, FortPro, and R23 are matched accurately for price comparison.
    """
    raw = str(name or model or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    # Common typo normalization across supplier sheets
    low = low.replace("samsumg", "samsung").replace("maxun", "maxsun").replace("aopus", "aorus")
    low = low.replace("suplly", "supply").replace("hunt key", "huntkey").replace("pc cooler", "pccooler")
    low = low.replace("wi-fi", "wifi").replace("ddr4", "d4").replace("ddr5", "d5")

    is_full_system = bool(
        (
            SYSTEM_KEYWORDS_RE.search(low)
            or re.search(
                r"\b(monoblok|моноблок|mini\s*pc|laptop|notebook|ноутбук|готовый\s*pc|"
                r"rog\s+strix\s+g1[5678]|legion\s+(?:pro\s+|slim\s+)?[579]\s*1[456]|omnidesk|"
                r"omen\s+(?:max\s+|transcend\s+)?1[4567]|aero\s+x\d{2}|"
                r"vivobook|zenbook|thinkpad|probook|elitebook|omnibook|desktop)\b|"
                r"/\s*(?:d[45]|ddr\d|lpddr\d)|/[^/]*\bssd\b",
                low,
            )
        )
        and not re.search(r"\b(monitors?|monitos|монитор|мышь|mouse|клавиатур|keyboard|headset|наушник|backpack|рюкзак|mouse\s*pad|коврик)\b", low)
    )
    is_accessory_for_cpu = bool(
        re.search(r"\b(cooler|кулер|motherboard|материн|^mb\b|корпус|case|блок|psu|монитор|monitor|vga|rtx|gtx|radeon)\b", low)
    )

    # 1) Exact CPU model key (matches R23 "CPU I5-12400F INTEL" == Age "Intel-Core i5 - 12400F, 2.7 GHz, LGA1700" == FortPro "Процессор Intel Core i5-12400F OEM")
    if not is_full_system and not is_accessory_for_cpu:
        m_intel = re.search(r"\b(i[3579])\s*[-]?\s*(\d{4,5}[a-z]{0,2})\b", low)
        if m_intel and (re.search(r"\b(cpu|intel|core|lga|процессор|box|oem|tray)\b", low) or re.match(r"^i[3579]", low)):
            return f"cpu:{m_intel.group(1)}{m_intel.group(2)}"
        m_ultra = re.search(r"\bultra\s*([579])\s*[-]?\s*(\d{3}[a-z]{0,2})(?:\s*(plus))?\b", low)
        if m_ultra:
            plus = m_ultra.group(3) or ""
            return f"cpu:ultra{m_ultra.group(1)}{m_ultra.group(2)}{plus}"
        m_ryzen = re.search(r"\bryzen\s*([3579])\s*[-]?\s*(\d{4}[a-z0-9]{0,3})\b", low)
        if m_ryzen:
            return f"cpu:ryzen{m_ryzen.group(1)}{m_ryzen.group(2)}"

    # 2) Strip generic prefixes, parenthetical manufacturer SKUs, packaging notes, and trailing duplicate brand
    s = strip_supplier_artifacts(low).lower()
    s = s.replace("samsumg", "samsung").replace("maxun", "maxsun").replace("aopus", "aorus")
    s = s.replace("suplly", "supply").replace("hunt key", "huntkey").replace("pc cooler", "pccooler")
    s = s.replace("wi-fi", "wifi")
    for _ in range(3):
        ns = _MODEL_CATEGORY_PREFIX_RE.sub("", s).strip()
        if ns == s:
            break
        s = ns

    # Remove packaging / warehouse / socket fluff & long parenthetical vendor part codes like (90MB1H70-M0EAY0)
    s = re.sub(r"\(\s*[кk]\d+\s*\)", " ", s)
    if not is_full_system:
        s = re.sub(r"\([a-z0-9\-/ ]{8,}\)", " ", s)
    s = re.sub(r"\b(no\s*name|noname|oem|tray|box|lga\s*\d{4}|am[45]|geforce|radeon)\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()

    # Remove duplicated trailing brand (R23 format: "ASUS PRIME H610M-F D4 R2.0 ASUS")
    words = s.split()
    if len(words) >= 3:
        last_w = re.sub(r"[^a-z0-9]", "", words[-1])
        prev_words = [re.sub(r"[^a-z0-9]", "", w) for w in words[:-1]]
        if last_w and last_w in prev_words:
            words = words[:-1]
            s = " ".join(words)

    # Motherboard canonical key
    if re.match(r"^(mb|motherboard|материн)", low) and not is_full_system:
        s_mb = s.replace("ddr4", "d4").replace("ddr5", "d5")
        # Remove consecutive/duplicate tokens like "d4 d4" or brand noise "amd"/"intel"
        mb_toks: List[str] = []
        for w in re.split(r"[\s]+", s_mb):
            if not w or w in ("amd", "intel"):
                continue
            if w not in mb_toks:
                mb_toks.append(w)
        compact = normalize_key(" ".join(mb_toks))
        return f"mb:{compact[:48]}" if compact else ""

    # SSD canonical key (order-independent tokens so "Samsung 1TB 990 PRO NVMe" == "SAMSUMG 990 PRO 1TB NVME")
    if re.match(r"^ssd\b", low) and not is_full_system:
        s_ssd = re.sub(r"\bm\.?2\b|\bnvme\b|\bsata\b|\bpcie\b", " ", s)
        ssd_toks = sorted({re.sub(r"[^a-z0-9]", "", w) for w in s_ssd.split() if re.sub(r"[^a-z0-9]", "", w)})
        compact = "".join(ssd_toks)
        return f"ssd:{compact[:48]}" if compact else ""

    # GPU canonical key
    if re.search(r"\b(rtx|gtx|rx\s*\d{3,4}|gt\s*730|gt\s*1030)\b", low) and not is_full_system:
        s_gpu = re.sub(r"\b(\d{1,2})\s*g(?:b|d6|ddr\d)?\b", r"\1gb", s)
        compact = normalize_key(s_gpu)
        return f"gpu:{compact[:48]}" if compact else ""

    # Router canonical key (matches "TP-Link TL-WR840N", "Роутер TP-Link TL-WR840N 300Mbps", etc.)
    if is_router_product(low) and not is_full_system:
        m_wr = re.search(r"\b(?:tl-?)?wr(\d{3,4})([a-z]{0,2})\b", low)
        if m_wr:
            suf = m_wr.group(2) or ("n" if m_wr.group(1) in _TPLINK_WR_SERIES else "")
            return f"router:tplink_tlwr{m_wr.group(1)}{suf}"
        m_arch = re.search(r"\barcher\s+([a-z]{1,2}\d{1,4}[a-z0-9]*)\b", low)
        if m_arch:
            return f"router:tplink_archer{normalize_key(m_arch.group(1))}"

    compact = normalize_key(s)
    if not compact:
        compact = normalize_key(raw)
    return compact[:48]


def extract_brand(name: str) -> str:
    low = str(name or "").lower()
    low_norm = low.replace("hunt key", "huntkey").replace("pc cooler", "pccooler").replace("samsumg", "samsung").replace("maxun", "maxsun")
    for b in KNOWN_BRANDS:
        if b.lower() in low_norm:
            return b
    return ""


_BRAND_WORDS = {
    w
    for b in KNOWN_BRANDS
    for w in re.findall(r"[a-z0-9]+", b.lower())
    if len(w) >= 4
} | {re.sub(r"[^a-z0-9]", "", b.lower()) for b in KNOWN_BRANDS if len(re.sub(r"[^a-z0-9]", "", b.lower())) >= 4} | {
    "diamond", "windshell", "windcore", "aircube", "battleship", "ideahub", "superlight", "novusse", "fuji", "bushido",
}

_FUZZY_VOCAB: List[str] = sorted(
    set(
        list(HARDWARE_SYNONYMS.keys())
        + [re.sub(r"[^a-z0-9]", "", b.lower()) for b in KNOWN_BRANDS if len(b) >= 4]
        + list(_BRAND_WORDS)
        + [
            "intel", "ryzen", "geforce", "radeon", "nvidia", "motherboard",
            "keyboard", "mouse", "monitor", "headset", "cooler", "laptop",
            "notebook", "macbook", "nvme", "sodimm", "gaming", "office",
        ]
    )
)


def fuzzy_correct_token(tok: str) -> str:
    """Correct hardware spelling typos using RapidFuzz (0 AI tokens, <0.2ms)."""
    if not HAS_RAPIDFUZZ or not tok or len(tok) < 4 or re.search(r"\d", tok):
        return tok
    if tok in _FUZZY_VOCAB or tok in HARDWARE_SYNONYMS or tok in FILLER_WORDS:
        return tok
    match = rf_process.extractOne(tok, _FUZZY_VOCAB, scorer=rf_fuzz.ratio, score_cutoff=80)
    if match:
        return str(match[0])
    return tok


def fuzzy_correct_tokens(tokens: List[str]) -> List[str]:
    return [fuzzy_correct_token(t) for t in tokens]


def is_hardware_keyword(tok: str) -> bool:
    if tok in HARDWARE_SYNONYMS:
        return True
    if re.match(r"^(ssd|hdd|nvme|ddr\d|ram|cpu|gpu|psu|ups|rtx|gtx|rx|oled|ips|wifi|usb|hub|case|fan|aio|mac|macbook|iphone|ipad|mb)$", tok):
        return True
    t_lat = CatalogStore._translit(tok) if hasattr(CatalogStore, "_translit") else tok.lower()
    t_clean = re.sub(r"[^a-z0-9]", "", t_lat)
    if t_clean in _BRAND_WORDS:
        return True
    if len(t_clean) >= 5:
        for bw in _BRAND_WORDS:
            if abs(len(bw) - len(t_clean)) <= 1 and CatalogStore._damerau_le(t_clean, bw, 1):
                return True
    corr = fuzzy_correct_token(tok)
    if corr != tok:
        return corr in HARDWARE_SYNONYMS or corr in _BRAND_WORDS or any(re.sub(r"[^a-z0-9]", "", b.lower()) == corr for b in KNOWN_BRANDS)
    return False


def format_int(n: float) -> str:
    return f"{int(round(n)):,}".replace(",", " ")


def round_to_thousand(n: float) -> int:
    return int(round(n / 1000.0) * 1000)


# ============================================================================
# PARSERS
# ============================================================================

def parse_telegram_price_post(
    text: str,
    post_id: int,
    date_str: str,
    source_name: str,
    channel_username: str,
) -> Optional[Product]:
    if not text:
        return None
    if re.search(r"https?://(www\.)?youtube\.com|pinned a file|pinned Deleted|chegirmalar kanal", text, re.I):
        return None

    price = 0.0
    currency = "USD"
    price_type = "Kanal"

    m_opt = re.search(r"\((\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$|usd)?\s*опт", text, re.I) or re.search(
        r"\(\s*опт\s*(\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$|usd)?", text, re.I
    )
    if m_opt:
        price = parse_number(m_opt.group(1))
        price_type = "Opt"

    if price <= 0:
        m_usd = re.search(
            r"(?:цена|narx|price)?[:\-\s]*(\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|usd|\$)(?=$|[\s.,;:()!?\n])",
            text,
            re.I,
        ) or re.search(r"\$\s*(\d+(?:[.,]\d+)?)", text)
        if m_usd:
            price = parse_number(m_usd.group(1))
            currency = "USD"
            price_type = "Kanal"

    if price <= 0:
        m_uzs = re.search(r"(\d[\d\s.,]{4,})\s*(?:сум|so'm|so‘m|uzs)(?=$|[\s.,;:()!?\n])", text, re.I)
        if m_uzs:
            price = parse_number(m_uzs.group(1))
            currency = "UZS"
            price_type = "So'm"

    if price <= 0:
        return None

    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not re.match(r"^[❤️🔥🔴]", ln.strip())]
    if not lines:
        return None

    title = re.sub(r"[\-\–—]\s*\d+(?:[.,]\d+)?\s*(?:y\.?e\.?|у\.?е\.?|usd|\$).*$", "", lines[0], flags=re.I)
    title = re.sub(r"(?:цена|narx|price)\s*[:\-].*$", "", title, flags=re.I).strip()

    if len(title) < 3 and len(lines) > 1:
        alt = re.sub(r"\(.*опт.*\)", "", lines[1], flags=re.I)
        alt = re.sub(r"(?:цена|narx|price)\s*[:\-].*$", "", alt, flags=re.I).strip()
        if len(alt) >= 3 and not re.match(r"^\d+(?:[.,]\d+)?\s*(?:y\.?e|у\.?е)", alt, re.I):
            title = alt

    title = sanitize_title(title)
    if len(title) < 3 or re.match(r"^\(?\s*опт\b", title, re.I):
        return None

    sku_match = re.search(r"\(([A-Z0-9][A-Z0-9\-/]{4,})\)", title, re.I)
    prefix = "DEL" if source_name == "Delcom" else "AGE-TG"
    sku = sku_match.group(1) if sku_match else f"{prefix}-{post_id}"
    params = " | ".join(ln for ln in lines[1:3] if not re.search(r"цена|опт|y\.?e|у\.?е", ln, re.I))[:140]

    return Product(
        sku=sku,
        name=title,
        brand=extract_brand(title),
        model=sku_match.group(1) if sku_match else title,
        params=params,
        price=price,
        currency=currency,
        stock="Bor",
        source=source_name,
        price_type=price_type,
        date=date_str,
        source_url=f"https://t.me/{channel_username}/{post_id}",
    )


def extract_iso_date(text: str) -> str:
    """Extract a valid YYYY-MM-DD date from text/filename (supports YYYY-MM-DD and DD.MM.YYYY)."""
    s = str(text or "").strip()
    if not s:
        return ""
    m = re.search(r"((?:19|20)\d{2})[-./](\d{1,2})[-./](\d{1,2})", s)
    if m:
        try:
            dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if 2020 <= dt.year <= 2035:
                return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    m2 = re.search(r"(\d{1,2})[-./](\d{1,2})[-./]((?:19|20)\d{2})", s)
    if m2:
        try:
            dt = datetime(int(m2.group(3)), int(m2.group(2)), int(m2.group(1)))
            if 2020 <= dt.year <= 2035:
                return dt.strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def extract_xlsx_date(xlsx_bytes: bytes, fallback_date: str = "") -> str:
    """Detect real YYYY-MM-DD date from explicit fallback, XLSX docProps/core.xml, or ZIP entry timestamps."""
    iso = extract_iso_date(fallback_date)
    if iso:
        return iso
    try:
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as z:
            if "docProps/core.xml" in z.namelist():
                core_xml = z.read("docProps/core.xml").decode("utf-8", errors="ignore")
                for tag in ("modified", "created"):
                    m_tag = re.search(rf"<[^:>]*:?{tag}[^>]*>([^<]+)</", core_xml, re.I)
                    if m_tag:
                        dt_found = extract_iso_date(m_tag.group(1))
                        if dt_found:
                            return dt_found
            # Fallback to newest valid zip member timestamp (ignore default 1980 DOS epoch)
            valid_dates: List[str] = []
            for info in z.infolist():
                yr, mo, dy = info.date_time[:3]
                if 2020 <= yr <= 2035:
                    try:
                        valid_dates.append(datetime(yr, mo, dy).strftime("%Y-%m-%d"))
                    except ValueError:
                        pass
            if valid_dates:
                return max(valid_dates)
    except Exception:
        pass
    return ""


def parse_age_xlsx(xlsx_bytes: bytes, file_date: str = "") -> List[Product]:
    products: List[Product] = []
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    resolved_date = extract_xlsx_date(xlsx_bytes, fallback_date=file_date)

    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as z:
        strings: List[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            ss = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in ss.findall(".//m:si", ns):
                strings.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))

        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        rel_map = {r.attrib["Id"]: r.attrib["Target"] for r in rels}

        sheet_targets: Dict[str, str] = {}
        for s in wb.findall(".//m:sheet", ns):
            sname = s.attrib["name"]
            rid = s.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
            target = rel_map.get(rid, "").lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            sheet_targets[sname] = target

        def read_rows(target_path: str) -> List[Dict[str, str]]:
            if target_path not in z.namelist():
                return []
            ws = ET.fromstring(z.read(target_path))
            out: List[Dict[str, str]] = []
            for r in ws.findall(".//m:sheetData/m:row", ns):
                row_vals: Dict[str, str] = {}
                for c in r.findall("m:c", ns):
                    ref = c.attrib.get("r", "")
                    col = re.sub(r"\d+", "", ref)
                    t = c.attrib.get("t", "")
                    val = ""
                    if t == "s":
                        v = c.find("m:v", ns)
                        if v is not None and v.text is not None:
                            idx = int(v.text)
                            val = strings[idx] if idx < len(strings) else ""
                    elif t == "inlineStr":
                        is_el = c.find("m:is", ns)
                        if is_el is not None:
                            val = "".join(x.text or "" for x in is_el.findall(".//m:t", ns))
                    else:
                        v = c.find("m:v", ns)
                        if v is not None and v.text is not None:
                            val = v.text
                    if val != "":
                        row_vals[col] = val
                if row_vals:
                    out.append(row_vals)
            return out

        if "Export" in sheet_targets:
            export_rows = read_rows(sheet_targets["Export"])
            if not resolved_date:
                for hdr in export_rows[:6]:
                    for v in hdr.values():
                        dt_cell = extract_iso_date(v)
                        if dt_cell:
                            resolved_date = dt_cell
                            break
                    if resolved_date:
                        break
            for r in export_rows:
                name = sanitize_title(r.get("A", ""))
                model = str(r.get("B", "")).strip()
                price = parse_number(r.get("C", ""))
                if not name or price <= 0:
                    continue
                products.append(
                    Product(
                        sku=model or f"AGE-{len(products) + 1}",
                        name=name,
                        brand=extract_brand(name),
                        model=model or name,
                        params="",
                        price=price,
                        currency="USD",
                        stock="Bor",
                        source="Age Computers",
                        price_type="Opt",
                        date=resolved_date,
                        source_url="Price of Age Computers.xlsx",
                    )
                )

        for sheet_name in ("Edifier", "Audio-technica", "Koss", "Fenda"):
            if sheet_name not in sheet_targets:
                continue
            for r in read_rows(sheet_targets[sheet_name]):
                cat = str(r.get("A", "")).strip()
                model = str(r.get("B", "")).strip()
                specs = str(r.get("D", "")).strip()
                price = parse_number(r.get("E", ""))
                if not model or price <= 0 or model.lower() == "наименование":
                    continue
                full_name = sanitize_title(f"{sheet_name} {model}" + (f" ({cat})" if cat else ""))
                products.append(
                    Product(
                        sku=model,
                        name=full_name,
                        brand=sheet_name,
                        model=model,
                        params=specs[:180],
                        price=round(price, 2),
                        currency="USD",
                        stock="Bor",
                        source="Age Computers",
                        price_type="Opt",
                        date=resolved_date,
                        source_url="Price of Age Computers.xlsx",
                    )
                )

    return products


def parse_fortpro_csv(raw_bytes: bytes, file_date: str = "") -> List[Product]:
    try:
        text = raw_bytes.decode("cp1251")
    except UnicodeDecodeError:
        text = raw_bytes.decode("utf-8-sig", errors="replace")

    lines = text.splitlines()
    header_idx = -1
    detected_date = file_date
    for i, ln in enumerate(lines[:10]):
        m_dt = re.search(r"(\d{4}-\d{2}-\d{2})", ln)
        if m_dt and not detected_date:
            detected_date = m_dt.group(1)
        if "Наименование" in ln and "Цена" in ln:
            header_idx = i
            break
    if header_idx == -1:
        return []

    reader = csv.reader(lines[header_idx:], delimiter=";")
    header = next(reader, None)
    if not header or len(header) < 3:
        return []

    header_joined = " ".join(header)
    is_uzs_file = bool(re.search(r"Витрина|Янгиюль", header_joined, re.I))
    price_idx = len(header) - 1
    reserve_idx = -1
    stock_cols: List[int] = []
    for c in range(1, price_idx):
        if re.search(r"Резерв", header[c], re.I):
            reserve_idx = c
        else:
            stock_cols.append(c)

    products: List[Product] = []
    for row in reader:
        if len(row) <= price_idx:
            continue
        raw_name = row[0].strip()
        raw_price = row[price_idx].strip()
        if not raw_name or not raw_price:
            continue
        price = parse_number(raw_price)
        if price <= 0:
            continue

        total_stock = 0
        for c in stock_cols:
            digits = re.sub(r"[^\d\-]", "", row[c] or "")
            if digits and digits != "-":
                val = int(digits)
                if val > 0:
                    total_stock += val
        reserve = 0
        if reserve_idx >= 0:
            rdig = re.sub(r"[^\d]", "", row[reserve_idx] or "")
            if rdig:
                reserve = int(rdig)

        available = max(0, total_stock - reserve)
        if available <= 0:
            continue

        currency = "UZS" if (is_uzs_file or price >= 10000) else "USD"
        clean_name = sanitize_title(raw_name)
        if len(clean_name) < 3:
            continue

        products.append(
            Product(
                sku=f"FP-{len(products) + 1}",
                name=clean_name,
                brand=extract_brand(clean_name),
                model=clean_name,
                params="",
                price=price,
                currency=currency,
                stock=str(available),
                source="FortPro",
                price_type="So'm" if currency == "UZS" else "Opt",
                date=detected_date,
                source_url="Gmail: Остатки FortPro",
            )
        )

    return products


def parse_r23_price_file(raw_bytes: bytes, filename: str = "r23.csv", file_date: str = "") -> List[Product]:
    """Parse R23 supplier CSV or XLSX price list into unified Product records."""
    fname = (filename or "").lower()
    if fname.endswith(".xlsx"):
        items = parse_age_xlsx(raw_bytes, file_date=file_date)
        for p in items:
            p.source = "R23"
            p.sku = p.sku.replace("AGE-", "R23-") if p.sku.startswith("AGE-") else f"R23-{p.sku}"
            p.source_url = f"R23 Excel ({filename})"
        return items

    items = parse_fortpro_csv(raw_bytes, file_date=file_date)
    if not items:
        try:
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw_bytes.decode("cp1251", errors="replace")
        lines = text.splitlines()
        delim = ";" if any(";" in ln for ln in lines[:10]) else ","
        header_idx = -1
        for i, ln in enumerate(lines[:10]):
            low_ln = ln.lower()
            if any(k in low_ln for k in ("наименование", "номенклатура", "товар", "name", "model", "mahsulot")) and any(
                k in low_ln for k in ("цена", "price", "narx")
            ):
                header_idx = i
                break
        if header_idx >= 0:
            reader = csv.reader(lines[header_idx:], delimiter=delim)
            header = [h.strip().lower() for h in (next(reader, None) or [])]
            name_i = next((i for i, h in enumerate(header) if any(k in h for k in ("наимен", "номенкл", "товар", "name", "model", "mahsulot"))), 0)
            price_i = next((i for i, h in enumerate(header) if any(k in h for k in ("цена", "price", "narx"))), len(header) - 1)
            stock_i = next((i for i, h in enumerate(header) if any(k in h for k in ("остат", "stock", "qty", "kol"))), -1)
            for row in reader:
                if len(row) <= max(name_i, price_i):
                    continue
                clean_name = sanitize_title(row[name_i])
                price = parse_number(row[price_i])
                if len(clean_name) < 3 or price <= 0:
                    continue
                stock_val = row[stock_i].strip() if 0 <= stock_i < len(row) else "Bor"
                if stock_val == "0":
                    continue
                cur = "UZS" if price >= 10000 else "USD"
                items.append(
                    Product(
                        sku=f"R23-{len(items) + 1}",
                        name=clean_name,
                        brand=extract_brand(clean_name),
                        model=clean_name,
                        params="",
                        price=price,
                        currency=cur,
                        stock=stock_val or "Bor",
                        source="R23",
                        price_type="So'm" if cur == "UZS" else "Opt",
                        date=file_date,
                        source_url=f"R23 CSV ({filename})",
                    )
                )
    for idx, p in enumerate(items, 1):
        p.source = "R23"
        p.sku = f"R23-{idx}"
        p.source_url = f"R23 CSV ({filename})"
        if file_date and not p.date:
            p.date = file_date
    return items


def parse_r23_xlsx(xlsx_bytes: bytes, file_date: str = "") -> List[Product]:
    """Parse R23 Excel (.xlsx) price lists purely in Python using openpyxl (0 AI tokens)."""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
    products: List[Product] = []
    detected_date = file_date or datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")

    for ws in wb.worksheets:
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            continue

        # Auto-detect header row (name / price / stock / sku columns)
        name_col, price_col, stock_col, sku_col = 0, 1, -1, -1
        start_idx = 0
        for idx, row in enumerate(rows[:12]):
            joined = " ".join(str(c or "").lower() for c in row)
            if any(k in joined for k in ("наименование", "название", "товар", "product", "name", "модель", "model")) and any(
                k in joined for k in ("цена", "price", "usd", "uzs", "сум", "so'm", "опт", "narx")
            ):
                start_idx = idx + 1
                for ci, cell in enumerate(row):
                    cs = str(cell or "").strip().lower()
                    if any(k in cs for k in ("артикул", "sku", "код", "code")):
                        sku_col = ci
                    elif any(k in cs for k in ("наименование", "название", "товар", "product", "name", "модель")):
                        name_col = ci
                    elif any(k in cs for k in ("цена", "price", "usd", "uzs", "сум", "опт", "narx")):
                        price_col = ci
                    elif any(k in cs for k in ("остаток", "наличие", "qty", "stock", "кол-во", "soni")):
                        stock_col = ci
                break

        for row in rows[start_idx:]:
            if not row or len(row) <= max(name_col, price_col):
                continue
            raw_name = str(row[name_col] or "").strip()
            raw_price = row[price_col]
            if not raw_name or raw_price is None:
                continue
            price = parse_number(raw_price)
            if price <= 0:
                continue

            stock_str = "Bor"
            if stock_col >= 0 and stock_col < len(row) and row[stock_col] is not None:
                st_raw = str(row[stock_col]).strip()
                digs = re.sub(r"[^\d\-]", "", st_raw)
                if digs and digs != "-":
                    val = int(digs)
                    if val <= 0:
                        continue
                    stock_str = str(val)
                elif st_raw.lower() in ("нет", "0", "yo'q", "yoq", "no", "out"):
                    continue

            sku = (
                str(row[sku_col]).strip()
                if (sku_col >= 0 and sku_col < len(row) and row[sku_col])
                else f"R23-{len(products) + 1}"
            )
            currency = "UZS" if price >= 20000 else "USD"
            clean_name = sanitize_title(raw_name)
            if len(clean_name) < 3:
                continue

            products.append(
                Product(
                    sku=sku,
                    name=clean_name,
                    brand=extract_brand(clean_name),
                    model=sku if not sku.startswith("R23-") else clean_name,
                    params="",
                    price=round(price, 2),
                    currency=currency,
                    stock=stock_str,
                    source="R23",
                    price_type="So'm" if currency == "UZS" else "Opt",
                    date=detected_date,
                    source_url="R23 Price.xlsx",
                )
            )
    wb.close()
    return products


def parse_r23_csv(raw_bytes: bytes, file_date: str = "") -> List[Product]:
    """Parse R23 CSV price lists purely in Python (0 AI tokens)."""
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw_bytes.decode("cp1251", errors="replace")

    delim = ";" if text.count(";") >= text.count(",") else ","
    reader = list(csv.reader(text.splitlines(), delimiter=delim))
    if not reader:
        return []

    detected_date = file_date or datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")
    name_col, price_col, stock_col, sku_col = 0, 1, -1, -1
    start_idx = 0
    for idx, row in enumerate(reader[:8]):
        joined = " ".join(str(c or "").lower() for c in row)
        if any(k in joined for k in ("наименование", "название", "товар", "product", "name")) and any(
            k in joined for k in ("цена", "price", "usd", "uzs", "сум", "narx")
        ):
            start_idx = idx + 1
            for ci, cell in enumerate(row):
                cs = str(cell or "").strip().lower()
                if any(k in cs for k in ("артикул", "sku", "код")):
                    sku_col = ci
                elif any(k in cs for k in ("наименование", "название", "товар", "product", "name")):
                    name_col = ci
                elif any(k in cs for k in ("цена", "price", "usd", "uzs", "сум", "narx")):
                    price_col = ci
                elif any(k in cs for k in ("остаток", "наличие", "qty", "stock", "soni")):
                    stock_col = ci
            break

    products: List[Product] = []
    for row in reader[start_idx:]:
        if len(row) <= max(name_col, price_col):
            continue
        clean_name = sanitize_title(row[name_col])
        price = parse_number(row[price_col])
        if len(clean_name) < 3 or price <= 0:
            continue
        stock_str = "Bor"
        if stock_col >= 0 and stock_col < len(row):
            digs = re.sub(r"[^\d\-]", "", row[stock_col] or "")
            if digs and digs != "-":
                if int(digs) <= 0:
                    continue
                stock_str = digs
        sku = row[sku_col].strip() if (sku_col >= 0 and sku_col < len(row) and row[sku_col].strip()) else f"R23-{len(products) + 1}"
        currency = "UZS" if price >= 20000 else "USD"
        products.append(
            Product(
                sku=sku,
                name=clean_name,
                brand=extract_brand(clean_name),
                model=clean_name,
                params="",
                price=round(price, 2),
                currency=currency,
                stock=stock_str,
                source="R23",
                price_type="So'm" if currency == "UZS" else "Opt",
                date=detected_date,
                source_url="R23 Price.csv",
            )
        )
    return products


def _extract_date_from_filename(filename: str, fallback: str = "") -> str:
    fn = str(filename or "")
    # ISO YYYY-MM-DD
    m_iso = re.search(r"(\d{4})[.\-_](\d{2})[.\-_](\d{2})", fn)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if 2020 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    # DD.MM.YYYY (e.g. "price 23.12.2026(1).xls")
    m_dmy = re.search(r"(\d{2})[.\-_](\d{2})[.\-_](\d{4})", fn)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if 2020 <= y <= 2035 and 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    if fallback:
        m_fb = re.search(r"(\d{4}-\d{2}-\d{2})", fallback)
        if m_fb:
            return m_fb.group(1)
    return fallback


def _clean_r23_name(raw_name: str, folder: str = "") -> Tuple[str, str]:
    """
    Clean R23 product title while preserving all model & technical tokens.
    Returns (display_name, extracted_model).
    """
    s = sanitize_title(raw_name)
    # Collapse consecutive identical tokens (e.g. "DDR DDR DDR5 ... ADATA ADATA")
    words = s.split()
    dedup_words: List[str] = []
    for w in words:
        if dedup_words and dedup_words[-1].lower() == w.lower():
            continue
        dedup_words.append(w)
    # Strip trailing duplicate brand if that exact brand already appeared earlier
    if len(dedup_words) >= 3:
        tail = re.sub(r"[^a-z0-9]", "", dedup_words[-1].lower())
        earlier = {re.sub(r"[^a-z0-9]", "", w.lower()) for w in dedup_words[:-1]}
        if tail and tail in earlier:
            dedup_words = dedup_words[:-1]
    # Strip literal "NO NAME" / "NONAME" tail
    if len(dedup_words) >= 3 and dedup_words[-1].upper() == "NONAME":
        dedup_words = dedup_words[:-1]
    elif len(dedup_words) >= 4 and dedup_words[-2].upper() == "NO" and dedup_words[-1].upper() == "NAME":
        dedup_words = dedup_words[:-2]

    display_name = " ".join(dedup_words).strip()
    # Extract model by stripping leading folder prefix & trailing brand token
    model = display_name
    if folder:
        f_esc = re.escape(folder.strip())
        model = re.sub(rf"^{f_esc}\b[\s\-:]*", "", model, flags=re.I).strip()
    model = _MODEL_CATEGORY_PREFIX_RE.sub("", model).strip() or display_name
    # Strip trailing single brand word from model field (e.g. "I5-12400F INTEL" -> "I5-12400F")
    m_words = model.split()
    if len(m_words) >= 2:
        last_b = extract_brand(m_words[-1])
        if last_b and re.sub(r"[^a-z0-9]", "", m_words[-1].lower()) == re.sub(r"[^a-z0-9]", "", last_b.lower()):
            model = " ".join(m_words[:-1]).strip()
    return display_name, model or display_name


def _normalize_r23_stock(raw_stock: object) -> Tuple[str, bool]:
    """Normalize R23 stock cell ('Да', numeric qty, 'Нет', '0', empty) without inventing availability."""
    if isinstance(raw_stock, (int, float)):
        if math.isnan(float(raw_stock)) or float(raw_stock) <= 0:
            return "0", False
        return str(int(round(float(raw_stock)))), True
    s = str(raw_stock or "").strip()
    low = s.lower()
    if not low or low in ("0", "нет", "no", "yo'q", "yoq", "-", "—", "отсутствует", "нет в наличии"):
        return "0", False
    if low in ("да", "yes", "bor", "есть", "в наличии", "+", "mavjud"):
        return "Bor", True
    num = parse_number(s)
    if num > 0:
        return str(int(round(num))), True
    return s, is_in_stock(s)


def _read_r23_rows_from_bytes(raw_bytes: bytes) -> Tuple[str, List[List[object]]]:
    """Read rows from legacy BIFF .xls (via xlrd) or .xlsx fallback."""
    if zipfile.is_zipfile(io.BytesIO(raw_bytes)):
        # Graceful .xlsx fallback in case future R23 sheet is uploaded as .xlsx
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as z:
            strings: List[str] = []
            if "xl/sharedStrings.xml" in z.namelist():
                ss = ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in ss.findall(".//m:si", ns):
                    strings.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))
            wb_xml = ET.fromstring(z.read("xl/workbook.xml"))
            rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            rel_map = {r.attrib["Id"]: r.attrib["Target"] for r in rels}
            first_sheet = wb_xml.find(".//m:sheet", ns)
            if first_sheet is None:
                return "", []
            sname = first_sheet.attrib.get("name", "Sheet1")
            rid = first_sheet.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "")
            target = rel_map.get(rid, "")
            if not target.startswith("xl/"):
                target = "xl/" + target.lstrip("/")
            ws = ET.fromstring(z.read(target))
            rows: List[List[object]] = []
            for r in ws.findall(".//m:sheetData/m:row", ns):
                vals: Dict[int, object] = {}
                max_c = 0
                for c in r.findall("m:c", ns):
                    ref = c.attrib.get("r", "")
                    col_letters = re.sub(r"\d+", "", ref)
                    col_idx = 0
                    for ch in col_letters:
                        col_idx = col_idx * 26 + (ord(ch.upper()) - ord("A") + 1)
                    col_idx = max(0, col_idx - 1)
                    max_c = max(max_c, col_idx)
                    t = c.attrib.get("t", "")
                    val: object = ""
                    if t == "s":
                        v = c.find("m:v", ns)
                        if v is not None and v.text is not None:
                            idx = int(v.text)
                            val = strings[idx] if idx < len(strings) else ""
                    elif t == "inlineStr":
                        is_el = c.find("m:is", ns)
                        if is_el is not None:
                            val = "".join(x.text or "" for x in is_el.findall(".//m:t", ns))
                    else:
                        v = c.find("m:v", ns)
                        if v is not None and v.text is not None:
                            val = v.text
                    vals[col_idx] = val
                row_list = [vals.get(i, "") for i in range(max_c + 1)]
                rows.append(row_list)
            return sname, rows

    import xlrd

    wb = xlrd.open_workbook(file_contents=raw_bytes)
    sh = wb.sheet_by_index(0)
    rows = [[sh.cell_value(r, c) for c in range(sh.ncols)] for r in range(sh.nrows)]
    return sh.name, rows


def parse_r23_xls_with_report(
    xls_bytes: bytes,
    file_date: str = "",
    filename: str = "",
) -> Tuple[List[Product], Dict[str, object]]:
    """
    Parse an R23 legacy .xls price list (auto-detecting Папка / Товар / Цена / Ост columns).
    Never fabricates prices or stock: rows with missing/invalid prices are skipped and logged in report["errors"].
    """
    detected_date = _extract_date_from_filename(filename, fallback=file_date)
    if not detected_date:
        detected_date = tashkent_today_str()

    report: Dict[str, object] = {
        "supplier": "R23",
        "filename": filename or "r23_latest.xls",
        "detected_date": detected_date,
        "sheet_name": "",
        "total_product_rows": 0,
        "loaded_count": 0,
        "in_stock_count": 0,
        "out_of_stock_count": 0,
        "skipped_no_price": 0,
        "skipped_invalid": 0,
        "categories_count": 0,
        "errors": [],
    }

    try:
        sheet_name, rows = _read_r23_rows_from_bytes(xls_bytes)
    except Exception as exc:
        report["errors"] = [{"row": 0, "folder": "", "name": filename or "file", "reason": f"XLS o'qish xatosi: {exc}"}]
        return [], report

    report["sheet_name"] = sheet_name
    if not rows:
        report["errors"] = [{"row": 0, "folder": "", "name": filename or "file", "reason": "Fayl bo'sh"}]
        return [], report

    # Auto-detect header row and column indices
    header_idx = -1
    col_folder = 1
    col_name = 2
    col_price = 3
    col_stock = 4

    for r_idx, row in enumerate(rows[:20]):
        norm_cells = [str(v or "").strip().lower() for v in row]
        idx_name = -1
        idx_price = -1
        idx_folder = -1
        idx_stock = -1
        for c_idx, cell in enumerate(norm_cells):
            if cell in ("папка", "категория", "группа", "раздел", "folder", "category"):
                idx_folder = c_idx
            elif cell in ("товар", "наименование", "номенклатура", "product", "name", "модель"):
                idx_name = c_idx
            elif cell.startswith("цен") or cell in ("price", "narx", "стоимость"):
                idx_price = c_idx
            elif cell.startswith("ост") or cell in ("наличие", "stock", "qty", "кол-во", "количество"):
                idx_stock = c_idx
        if idx_name >= 0 and idx_price >= 0:
            header_idx = r_idx
            col_name = idx_name
            col_price = idx_price
            col_folder = idx_folder if idx_folder >= 0 else max(0, idx_name - 1)
            col_stock = idx_stock if idx_stock >= 0 else idx_price + 1
            break

    start_row = header_idx + 1 if header_idx >= 0 else 0
    current_folder = ""
    folders_seen = set()
    products: List[Product] = []
    errors: List[Dict[str, object]] = []
    seen_row_keys = set()

    for r_idx in range(start_row, len(rows)):
        row = rows[r_idx]
        folder_val = str(row[col_folder]).strip() if col_folder < len(row) else ""
        name_val = str(row[col_name]).strip() if col_name < len(row) else ""
        price_val = row[col_price] if col_price < len(row) else ""
        stock_val = row[col_stock] if col_stock < len(row) else ""

        # Category/folder header row
        if folder_val and not name_val:
            current_folder = folder_val
            folders_seen.add(current_folder)
            continue

        if not name_val:
            continue

        # Skip stray title/header rows if header wasn't found cleanly
        if name_val.lower() in ("товар", "наименование", "присе товаров", "прайс товаров"):
            continue

        report["total_product_rows"] = int(report["total_product_rows"]) + 1
        if current_folder:
            folders_seen.add(current_folder)

        price = parse_number(price_val)
        if price <= 0:
            report["skipped_no_price"] = int(report["skipped_no_price"]) + 1
            errors.append(
                {
                    "row": r_idx + 1,
                    "folder": current_folder,
                    "name": name_val,
                    "reason": "Narx ko'rsatilmagan (bo'sh yoki 0)",
                }
            )
            continue

        clean_name, model_str = _clean_r23_name(name_val, current_folder)
        if len(clean_name) < 2:
            report["skipped_invalid"] = int(report["skipped_invalid"]) + 1
            errors.append(
                {
                    "row": r_idx + 1,
                    "folder": current_folder,
                    "name": name_val,
                    "reason": "Mahsulot nomi juda qisqa",
                }
            )
            continue

        stock_str, in_stock = _normalize_r23_stock(stock_val)
        if in_stock:
            report["in_stock_count"] = int(report["in_stock_count"]) + 1
        else:
            report["out_of_stock_count"] = int(report["out_of_stock_count"]) + 1

        currency = "UZS" if price >= 10000 else "USD"
        brand = extract_brand(name_val)
        # Preserve folder context in params ONLY when it does not conflict with the product's real category
        params = current_folder if current_folder else ""
        if params:
            try:
                from miniapp_db import sanitize_supplier_category_params
                params, was_fixed = sanitize_supplier_category_params(clean_name, params, brand)
                if was_fixed:
                    report["corrected_categories"] = int(report.get("corrected_categories", 0)) + 1
            except Exception:
                pass

        # Deduplicate exact identical rows inside the same R23 sheet (keep cheaper if duplicated)
        dedup_k = f"{normalize_key(clean_name)}|{currency}"
        if dedup_k in seen_row_keys:
            continue
        seen_row_keys.add(dedup_k)

        products.append(
            Product(
                sku=f"R23-{r_idx + 1}",
                name=clean_name,
                brand=brand,
                model=model_str,
                params=params,
                price=round(price, 2) if currency == "USD" else round(price, 0),
                currency=currency,
                stock=stock_str,
                source="R23",
                price_type="So'm" if currency == "UZS" else "Opt",
                date=detected_date,
                source_url=filename or "R23 price.xls",
            )
        )

    report["loaded_count"] = len(products)
    report["categories_count"] = len(folders_seen)
    report["errors"] = errors
    return products, report


def parse_r23_xls(xls_bytes: bytes, file_date: str = "", filename: str = "") -> List[Product]:
    products, _report = parse_r23_xls_with_report(xls_bytes, file_date=file_date, filename=filename)
    return products


def diff_source_products(old_items: List[Product], new_items: List[Product]) -> Dict[str, int]:
    """Compare previous vs newly parsed supplier items to report added / updated / unchanged / removed."""
    old_map = {normalize_key(p.name): (p.price, p.currency, p.stock) for p in old_items}
    new_map = {normalize_key(p.name): (p.price, p.currency, p.stock) for p in new_items}

    added = 0
    updated = 0
    unchanged = 0
    for k, val in new_map.items():
        if k not in old_map:
            added += 1
        elif old_map[k] != val:
            updated += 1
        else:
            unchanged += 1
    removed = sum(1 for k in old_map if k not in new_map)
    return {
        "added": added,
        "updated": updated,
        "unchanged": unchanged,
        "removed": removed,
        "total": len(new_items),
    }


# ============================================================================
# QUANTITY & CONFIGURATION LINE HELPERS
# ============================================================================

def extract_quantity(text: str) -> Tuple[int, str]:
    """Extract optional item quantity (e.g. '2x DDR4 8GB', '5 ta FK10', 'DDR4 8GB x2')."""
    s = text.strip()
    qty = 1

    # Leading: "2x ...", "2 x ...", "2*...", "2 ta ...", "2 dona ...", "2 шт ..."
    m_lead = re.match(
        r"^(\d{1,3})\s*(?:[xх×*]|ta|dona|шт\.?|pcs)\b[\s\-:]*",
        s,
        re.I,
    )
    if m_lead:
        q = int(m_lead.group(1))
        if 1 <= q <= 200:
            qty = q
            s = s[m_lead.end():].strip()
            return qty, s

    # Trailing: "... x2", "... 2x", "... 2 ta", "... 2 dona", "... 2 шт"
    m_trail = re.search(
        r"(?:[\s\-]+dan[\s\-]+|[\s\-]+)(?:[xх×*]\s*(\d{1,3})|(\d{1,3})\s*(?:[xх×*]|ta|dona|шт\.?|штук\w*|pcs))[\s?!.]*$",
        s,
        re.I,
    )
    if m_trail:
        q = int(m_trail.group(1) or m_trail.group(2))
        if 1 <= q <= 200:
            qty = q
            s = s[:m_trail.start()].strip()
            return qty, s

    # Inline UZ/RU/EN quantity: "TP-Link AX73 dan 5 dona kerak", "i5 14400F 3 ta bormi?", "RTX 4060 2 шт нужно"
    m_mid = re.search(
        r"(?:(?<=[\s\-])dan\s+|(?<=[a-z0-9а-яё])dan\s+|[\s\-]+)(\d{1,3})\s*(?:ta|dona|шт\.?|штук\w*|pcs)\b"
        r"(?:\s+(?:kerak|bormi|bor\s*mi|olmoqchi\w*|ber\w*|yubor\w*|qancha|narx\w*|нужн\w*|надо|сколько|стоит|есть))?",
        s,
        re.I,
    )
    if m_mid:
        q = int(m_mid.group(1))
        if 1 <= q <= 200:
            candidate = re.sub(r"\s+", " ", (s[:m_mid.start()] + " " + s[m_mid.end():])).strip(" ,.-?!")
            if len(candidate) >= 2:
                return q, candidate

    return qty, s


def split_config_lines(raw_text: str) -> List[str]:
    """Split a message into candidate configuration lines (multi-line or inline '+' / ';')."""
    raw_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if len(raw_lines) >= 2:
        # Also split any line containing multiple '+' components like "i5 12400f + H610M"
        expanded: List[str] = []
        for ln in raw_lines:
            if ln.count("+") >= 2 and not re.search(r"80\+", ln):
                expanded.extend(p.strip() for p in re.split(r"\s+\+\s+", ln) if p.strip())
            else:
                expanded.append(ln)
        return expanded

    # Single line with inline separators: "i5 12400f + H610M + 16gb ddr4 + rtx 5060"
    single = raw_lines[0] if raw_lines else ""
    if single.count(" + ") >= 1 and not re.search(r"80\+\s", single):
        parts = [p.strip() for p in re.split(r"\s+\+\s+", single) if p.strip()]
        if len(parts) >= 2:
            return parts
    if single.count(";") >= 1:
        parts = [p.strip() for p in single.split(";") if p.strip()]
        if len(parts) >= 2:
            return parts
    if single.count(",") >= 2:
        parts = [p.strip() for p in single.split(",") if p.strip()]
        if len(parts) >= 3:
            return parts
    return raw_lines


def parse_component_line(line: str) -> Tuple[int, Optional[str], str, str]:
    """
    Parse one configuration line.
    Returns: (qty, category_hint, display_raw, search_query_text)
    """
    s = line.strip()
    # Remove leading bullet or list numbering ("1.", "2)", "-", "•", "*")
    s = re.sub(r"^(?:\d{1,2}\s*[.)]\s*|[-•*▪️▫️✅🔹🔸➤]+\s*)", "", s).strip()
    display_raw = s

    category_hint: Optional[str] = None
    # Check for explicit component label prefix like "CPU: i5 12400f" or "БП - 650W"
    m_lbl = re.match(r"^([a-zа-яё\s]{2,20})\s*[:\-–—]\s*(.+)$", s, re.I)
    if m_lbl:
        lbl_key = re.sub(r"\s+", " ", m_lbl.group(1).strip().lower())
        if lbl_key in COMPONENT_LABEL_MAP:
            category_hint = COMPONENT_LABEL_MAP[lbl_key]
            s = m_lbl.group(2).strip()

    qty, s = extract_quantity(s)

    # Infer category hint if not explicitly labeled
    low = s.lower()
    if category_hint is None:
        if re.search(r"\b(i[3579][\-\s]?\d{4,5}|ryzen\s*[3579]|core\s*ultra|pentium|celeron)\b", low):
            category_hint = "cpu"
        elif re.search(r"\b([hbzx]\d{3}m?|a\d{3}m?|mb|motherboard|plata|materinka|материн)\b", low):
            category_hint = "mb"
        elif re.search(r"\b(ddr[345]|ram|operativka|озу|sodimm|dimm)\b", low):
            category_hint = "ram"
        elif re.search(r"\b(ssd|nvme|m\.?2|sata)\b", low):
            category_hint = "ssd"
        elif re.search(r"\b(rtx|gtx|rx\s*\d{3,4}|radeon|geforce|videokarta|vidyokarta|видеокарта)\b", low):
            category_hint = "gpu"
        elif re.search(r"\b(\d{3,4}\s*w|psu|blok|pitaniya|блок|бп)\b", low):
            category_hint = "psu"
        elif re.search(r"\b(korpus|keys|корпус|case)\b", low):
            category_hint = "case"
        elif re.search(r"\b(kuler|cooler|кулер|водян|aio)\b", low):
            category_hint = "cooler"
        elif re.search(r"\b(monitor|manitor|монитор)\b", low):
            category_hint = "monitor"

    return qty, category_hint, display_raw, s


# ============================================================================
# SEARCH & CUSTOMER REPLY ENGINE
# ============================================================================

TASHKENT_TZ = timezone(timedelta(hours=5))


def tashkent_today_str() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")


def parse_delcom_products_json(raw_data: object) -> List[Product]:
    """
    Parse Delcom_Products.json (dict, JSON string, or UTF-8 bytes) into Product items.
    Preserves Telegram post URLs, avoids duplicates, and retains verified retail/wholesale pricing.
    """
    if isinstance(raw_data, (bytes, bytearray)):
        payload = json.loads(raw_data.decode("utf-8"))
    elif isinstance(raw_data, str):
        payload = json.loads(raw_data)
    elif isinstance(raw_data, dict):
        payload = raw_data
    elif isinstance(raw_data, list):
        payload = {"products": raw_data}
    else:
        return []

    rows = payload.get("products", []) if isinstance(payload, dict) else []
    products: List[Product] = []
    seen = set()

    for row in rows:
        if not isinstance(row, dict):
            continue
        name = sanitize_title(str(row.get("name") or ""))
        model = str(row.get("model") or "").strip()
        brand = str(row.get("brand") or "").strip() or extract_brand(name)
        if not name:
            continue

        orig_cur = str(row.get("currency_original") or "").upper()
        ret_usd = row.get("retail_usd")
        wh_usd = row.get("wholesale_usd")
        ret_uzs = row.get("retail_uzs")
        wh_uzs = row.get("wholesale_uzs")

        price = 0.0
        currency = "USD"
        price_type = "Kanal"

        if orig_cur == "UZS" and (ret_uzs or wh_uzs):
            price = float(wh_uzs if (wh_uzs and not ret_uzs) else ret_uzs)
            currency = "UZS"
            price_type = "So'm"
        elif wh_usd and float(wh_usd) > 0:
            price = float(wh_usd)
            currency = "USD"
            price_type = "Opt"
        elif ret_usd and float(ret_usd) > 0:
            price = float(ret_usd)
            currency = "USD"
            price_type = "Kanal"
        elif ret_uzs and float(ret_uzs) > 0:
            price = float(ret_uzs)
            currency = "UZS"
            price_type = "So'm"

        if price <= 0:
            continue

        dkey = normalize_key(f"{brand}|{(model or name).replace('+', 'plus')}")
        if dkey in seen:
            continue
        seen.add(dkey)

        sku = str(row.get("id") or model or f"DEL-{row.get('post_id', len(products)+1)}")
        specs = str(row.get("specs") or "").strip()
        dims = str(row.get("dimensions") or "").strip()
        color = str(row.get("color") or "").strip()
        cat = str(row.get("category") or "").strip()
        param_parts = [p for p in [cat, specs, f"O'lcham: {dims}" if dims and dims != "Tasdiqlanmagan" else "", f"Rang: {color}" if color else ""] if p]
        params = " | ".join(param_parts)[:260]

        stock_raw = str(row.get("stock") or "Tekshirish kerak").strip()
        stock = stock_raw if stock_raw else "Bor"
        tg_url = str(row.get("telegram_url") or "").strip()
        date_str = str(row.get("updated_date") or row.get("post_date") or "").strip()

        products.append(
            Product(
                sku=sku,
                name=name,
                brand=brand,
                model=model or name,
                params=params,
                price=price,
                currency=currency,
                stock=stock,
                source="Delcom",
                price_type=price_type,
                date=date_str,
                source_url=tg_url,
            )
        )

    return products


def merge_delcom_products(live_items: List[Product], json_items: List[Product]) -> List[Product]:
    """
    Merge live Telegram @delcomuz items with Delcom_Products.json without creating duplicates.
    Matches by normalized name, brand+model, and order-independent token signature.
    """
    merged: List[Product] = []
    seen_keys = set()

    def _keys_for(p: Product) -> List[str]:
        clean = strip_supplier_artifacts(p.name)
        no_paren = re.sub(r"\([^)]*\)", " ", clean)
        tokens = sorted(set(re.findall(r"[a-z0-9а-яё]+", no_paren.lower())))
        keys = [normalize_key(clean.replace("+", "plus"))[:44]]
        if p.model:
            keys.append(normalize_key(f"{p.brand}{p.model}".replace("+", "plus"))[:44])
            mod_toks = sorted(set(re.findall(r"[a-z0-9а-яё]+", f"{p.brand} {p.model}".lower())))
            if len(mod_toks) >= 2:
                keys.append("tok:" + "_".join(mod_toks))
        if len(tokens) >= 2:
            keys.append("tok:" + "_".join(tokens))
        return [k for k in keys if k]

    json_by_key: Dict[str, int] = {}
    for p in json_items:
        ks = _keys_for(p)
        if any(k in seen_keys for k in ks):
            continue
        idx = len(merged)
        merged.append(p)
        for k in ks:
            seen_keys.add(k)
            json_by_key[k] = idx

    for p in live_items:
        ks = _keys_for(p)
        matched_idx = next((json_by_key[k] for k in ks if k in json_by_key), None)
        if matched_idx is not None:
            cur = merged[matched_idx]
            if (p.date or "") > (cur.date or "") and p.price > 0:
                merged[matched_idx] = Product(
                    sku=cur.sku,
                    name=cur.name,
                    brand=cur.brand or p.brand,
                    model=cur.model or p.model,
                    params=cur.params or p.params,
                    price=p.price,
                    currency=p.currency,
                    stock=p.stock or cur.stock,
                    source="Delcom",
                    price_type=p.price_type,
                    date=p.date,
                    source_url=p.source_url or cur.source_url,
                )
            continue
        if any(k in seen_keys for k in ks):
            continue
        merged.append(p)
        for k in ks:
            seen_keys.add(k)

    return merged


class CatalogStore:
    def __init__(self, state_path: str = "data/state.json", cache_store: Optional[Any] = None) -> None:
        self.state_path = state_path
        self.local_router = None
        data_dir = os.path.dirname(state_path) or "."
        self.quotes_log_path = os.path.join(data_dir, "quotes_log.json")
        self.by_source: Dict[str, List[Product]] = {
            "delcom": [],
            "age_xlsx": [],
            "age_tg": [],
            "unidis": [],
            "fortpro": [],
            "r23": [],
            "darian": [],
        }
        self.last_sync: Dict[str, str] = {}
        self.last_sync_delta: Dict[str, Dict[str, int]] = {}
        self.r23_last_report: Dict[str, object] = {}
        self.markup_mode: str = os.environ.get("MARKUP_MODE", "percent")  # "percent" | "fixed"
        self.markup_percent: float = float(os.environ.get("MARKUP_PERCENT", "10"))
        self.markup_fixed_usd: float = float(os.environ.get("MARKUP_FIXED_USD", "20"))
        self.product_margins: Dict[str, Dict[str, object]] = {}
        self.usd_rate: float = float(os.environ.get("USD_RATE", "12250"))
        self.currency_display: str = os.environ.get("CURRENCY_DISPLAY", "UZS")
        self.auto_reply_enabled: bool = os.environ.get("AUTO_REPLY_ENABLED", "true").lower() not in ("0", "false", "off", "no")
        self.admin_notify_enabled: bool = os.environ.get("ADMIN_NOTIFY_ENABLED", "true").lower() not in ("0", "false", "off", "no")
        self.disabled_chats: set[int] = set()
        _env_disabled = (os.environ.get("DISABLED_CHATS") or os.environ.get("DISABLED_CHAT_IDS") or "").strip()
        if _env_disabled:
            for _part in re.split(r"[\s,;]+", _env_disabled):
                _part = _part.strip()
                if _part.lstrip("-").isdigit():
                    self.disabled_chats.add(int(_part))
        self.stale_warn_days: int = int(os.environ.get("STALE_WARN_DAYS", "3"))
        self.stale_max_days: int = int(os.environ.get("STALE_MAX_DAYS", "60"))
        self.delcom_catalog_max_days: int = int(os.environ.get("DELCOM_CATALOG_MAX_DAYS", "185"))
        self.min_score: float = 0.55
        self.max_results: int = 5
        # Stateful per-chat / per-session memory (bounded LRU to keep 24/7 RAM flat)
        from v6.memory_optimizer import BoundedLRUDict
        self.chat_sessions: Dict[str, object] = BoundedLRUDict(maxsize=400)
        # V5 Smart Cache & Telemetry Store (SQLite)
        if cache_store is not None:
            self.cache_store = cache_store
        else:
            from smart_cache import SmartCacheStore
            self.cache_store = SmartCacheStore(db_path=os.path.join(data_dir, "v5_cache.db"))
        self._load_state()

    def _load_state(self) -> None:
        if not os.path.exists(self.state_path):
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if "markup_mode" in data and data["markup_mode"] in ("percent", "fixed"):
                self.markup_mode = str(data["markup_mode"])
            if "markup_percent" in data:
                self.markup_percent = float(data["markup_percent"])
            if "markup_fixed_usd" in data:
                self.markup_fixed_usd = float(data["markup_fixed_usd"])
            if "product_margins" in data and isinstance(data["product_margins"], dict):
                self.product_margins = data["product_margins"]
            if "usd_rate" in data:
                self.usd_rate = float(data["usd_rate"])
            if "currency_display" in data:
                self.currency_display = str(data["currency_display"])
            if "auto_reply_enabled" in data:
                self.auto_reply_enabled = bool(data["auto_reply_enabled"])
            if "admin_notify_enabled" in data:
                self.admin_notify_enabled = bool(data["admin_notify_enabled"])
            if "disabled_chats" in data and isinstance(data["disabled_chats"], list):
                for cid in data["disabled_chats"]:
                    try:
                        self.disabled_chats.add(int(cid))
                    except (TypeError, ValueError):
                        pass
        except Exception:
            pass

    def save_state(self) -> None:
        state_dir = os.path.dirname(self.state_path) or "."
        os.makedirs(state_dir, exist_ok=True)
        payload = {
            "markup_mode": self.markup_mode,
            "markup_percent": self.markup_percent,
            "markup_fixed_usd": self.markup_fixed_usd,
            "product_margins": self.product_margins,
            "usd_rate": self.usd_rate,
            "currency_display": self.currency_display,
            "auto_reply_enabled": self.auto_reply_enabled,
            "admin_notify_enabled": self.admin_notify_enabled,
            "disabled_chats": sorted(self.disabled_chats),
        }
        tmp_path = f"{self.state_path}.{os.getpid()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self.state_path)
        if self.cache_store is not None:
            self.cache_store.invalidate_price_cache(reason="settings_updated")
        hook = getattr(self, "_on_state_saved", None)
        if callable(hook):
            try:
                hook()
            except Exception:
                pass

    def is_chat_disabled(self, chat_id: object) -> bool:
        try:
            return int(chat_id) in self.disabled_chats
        except (TypeError, ValueError):
            return False

    def disable_chat(self, chat_id: object, persist: bool = True) -> bool:
        try:
            cid = int(chat_id)
        except (TypeError, ValueError):
            return False
        self.disabled_chats.add(cid)
        if persist:
            self.save_state()
        return True

    def enable_chat(self, chat_id: object, persist: bool = True) -> bool:
        try:
            cid = int(chat_id)
        except (TypeError, ValueError):
            return False
        self.disabled_chats.discard(cid)
        if persist:
            self.save_state()
        return True

    def list_disabled_chats(self) -> List[int]:
        return sorted(self.disabled_chats)

    def margin_summary_str(self) -> str:
        if self.markup_mode == "fixed":
            base = f"${self.markup_fixed_usd:g} (belgilangan)"
        else:
            base = f"{self.markup_percent:g}% (foizli)"
        if not self.product_margins:
            return base
        ov = ", ".join(
            f"{k}: {'$' + str(v['value']) if v.get('mode') == 'fixed' else str(v['value']) + '%'}"
            for k, v in self.product_margins.items()
        )
        return f"{base} | Alohida: {ov}"

    def set_source_products(
        self,
        key: str,
        items: List[Product],
        timestamp: str,
        file_hash: Optional[str] = None,
        last_post_id: Optional[int] = None,
    ) -> Dict[str, int]:
        """
        Delta-aware catalog update:
          - Computes per-item hashes and processes specs ONLY for new or changed products.
          - Immediately invalidates Smart Query & Analog caches if any price/stock changed
            so stale prices are NEVER served to customers.
        """
        from smart_cache import sha256_text

        self.by_source[key] = items
        self.last_sync[key] = timestamp

        delta = {"total": len(items), "added": len(items), "updated": 0, "unchanged": 0, "removed": 0}
        if self.cache_store is not None:
            prev_state = self.cache_store.get_sync_state(key)
            prev_hashes: Dict[str, str] = prev_state.get("item_hashes") or {}
            new_hashes: Dict[str, str] = {}
            changed_products: List[Product] = []

            added = updated = unchanged = 0
            for p in items:
                pk = normalize_key(f"{p.sku}|{p.name}|{p.currency}")[:48]
                val_h = sha256_text(f"{p.name}|{p.price:.4f}|{p.currency}|{p.stock}")[:16]
                new_hashes[pk] = val_h
                old_h = prev_hashes.get(pk)
                if old_h is None:
                    added += 1
                    changed_products.append(p)
                elif old_h != val_h:
                    updated += 1
                    changed_products.append(p)
                else:
                    unchanged += 1
            removed = len(set(prev_hashes.keys()) - set(new_hashes.keys()))
            delta = {
                "total": len(items),
                "added": added,
                "updated": updated,
                "unchanged": unchanged,
                "removed": removed,
            }

            # Cache technical specs ONLY for new/changed products (0 redundant work, 0 AI)
            if changed_products:
                try:
                    from miniapp_db import classify_product, extract_specs

                    spec_rows = []
                    for p in changed_products:
                        ph = sha256_text(f"{p.source}|{p.sku}|{p.name}|{p.params}")[:24]
                        if self.cache_store.get_product_specs(ph) is None:
                            cat = classify_product(p.name, p.params, p.brand)
                            specs = extract_specs(p.name, cat, p.params)
                            spec_rows.append((ph, p.source, p.sku, p.name, cat, specs))
                    if spec_rows:
                        self.cache_store.set_product_specs_bulk(spec_rows)
                except Exception:
                    pass

            self.cache_store.save_sync_state(
                key,
                file_hash=file_hash,
                last_post_id=last_post_id,
                item_hashes=new_hashes,
                stats=delta,
                updated_at=timestamp,
            )
            if added > 0 or updated > 0 or removed > 0 or not prev_hashes:
                self.cache_store.invalidate_catalog_cache(reason=f"sync:{key}:+{added}/~{updated}/-{removed}")

        self.last_sync_delta[key] = delta
        return delta

    def all_products(self) -> List[Product]:
        out: List[Product] = []
        for k in ("delcom", "age_tg", "age_xlsx", "unidis", "fortpro", "r23", "darian"):
            out.extend(self.by_source.get(k, []))
        return out

    def _parse_date(self, date_str: str) -> Optional[datetime]:
        m = re.search(r"(\d{4}-\d{2}-\d{2})", str(date_str or ""))
        if not m:
            return None
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=TASHKENT_TZ)
        except ValueError:
            return None

    def fresh_products(self) -> List[Product]:
        """Return only in-stock products within freshness window (Delcom 6-month catalog supported)."""
        now = datetime.now(TASHKENT_TZ)
        out: List[Product] = []
        for p in self.all_products():
            if p.price <= 0:
                continue
            if not is_in_stock(p.stock):
                continue
            dt = self._parse_date(p.date)
            if dt is not None:
                age_days = (now - dt).days
                max_days = max(self.stale_max_days, self.delcom_catalog_max_days) if p.source.lower() == "delcom" else self.stale_max_days
                if age_days > max_days:
                    continue
            out.append(p)
        return out

    def freshness_report(self) -> Dict[str, Dict[str, object]]:
        """Report newest date, age in days, and freshness status per supplier source."""
        now = datetime.now(TASHKENT_TZ)
        report: Dict[str, Dict[str, object]] = {}
        for key in ("delcom", "age_xlsx", "age_tg", "unidis", "fortpro", "r23", "darian"):
            items = self.by_source.get(key, [])
            dates = [self._parse_date(p.date) for p in items]
            valid = [d for d in dates if d is not None]
            if not valid:
                report[key] = {"count": len(items), "latest_date": "nomaʼlum", "age_days": None, "status": "EMPTY" if not items else "WARN"}
                continue
            newest = max(valid)
            age = max(0, (now - newest).days)
            status = "STALE" if age > self.stale_max_days else ("WARN" if age > self.stale_warn_days else "FRESH")
            report[key] = {
                "count": len(items),
                "latest_date": newest.strftime("%Y-%m-%d"),
                "age_days": age,
                "status": status,
            }
        return report

    def stale_warnings(self) -> List[str]:
        rep = self.freshness_report()
        warns: List[str] = []
        names = {"delcom": "Delcom", "age_xlsx": "Age Excel", "age_tg": "Age Kanal", "unidis": "Unidis", "fortpro": "FortPro", "r23": "R23", "darian": "Darian E153"}
        for k, info in rep.items():
            if info["status"] in ("WARN", "STALE"):
                warns.append(f"{names.get(k, k)}: {info['latest_date']} ({info['age_days']} kun oldingi)")
        return warns

    def counts(self) -> Dict[str, int]:
        return {
            "delcom": len(self.by_source.get("delcom", [])),
            "age_xlsx": len(self.by_source.get("age_xlsx", [])),
            "age_tg": len(self.by_source.get("age_tg", [])),
            "fortpro": len(self.by_source.get("fortpro", [])),
            "unidis": len(self.by_source.get("unidis", [])),
            "r23": len(self.by_source.get("r23", [])),
            "darian": len(self.by_source.get("darian", [])),
            "total": sum(len(v) for v in self.by_source.values()),
        }

    # --- Daily Potential Profit Ledger (Requirement #5: .profit today) ---
    def record_quote(
        self,
        session_id: str,
        query: str,
        cost_usd: float,
        sell_usd: float,
        cost_uzs: int,
        sell_uzs: int,
        kind: str = "build",
    ) -> None:
        entry = {
            "date": tashkent_today_str(),
            "ts": datetime.now(TASHKENT_TZ).strftime("%H:%M:%S"),
            "session_id": str(session_id or ""),
            "kind": kind,
            "query": str(query or "")[:120],
            "cost_usd": round(cost_usd, 2),
            "sell_usd": round(sell_usd, 2),
            "profit_usd": round(sell_usd - cost_usd, 2),
            "cost_uzs": int(cost_uzs),
            "sell_uzs": int(sell_uzs),
            "profit_uzs": int(sell_uzs - cost_uzs),
        }
        try:
            os.makedirs(os.path.dirname(self.quotes_log_path) or ".", exist_ok=True)
            entries = []
            if os.path.exists(self.quotes_log_path):
                with open(self.quotes_log_path, "r", encoding="utf-8") as f:
                    entries = json.load(f)
            entries.append(entry)
            # Keep last 2000 quote records
            entries = entries[-2000:]
            with open(self.quotes_log_path, "w", encoding="utf-8") as f:
                json.dump(entries, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def get_profit_summary(self, day_str: Optional[str] = None) -> Dict[str, object]:
        target_day = day_str or tashkent_today_str()
        entries = []
        if os.path.exists(self.quotes_log_path):
            try:
                with open(self.quotes_log_path, "r", encoding="utf-8") as f:
                    entries = [e for e in json.load(f) if e.get("date") == target_day]
            except Exception:
                entries = []

        tot_cost_usd = round(sum(float(e.get("cost_usd", 0)) for e in entries), 2)
        tot_sell_usd = round(sum(float(e.get("sell_usd", 0)) for e in entries), 2)
        tot_prof_usd = round(sum(float(e.get("profit_usd", 0)) for e in entries), 2)
        tot_cost_uzs = int(sum(int(e.get("cost_uzs", 0)) for e in entries))
        tot_sell_uzs = int(sum(int(e.get("sell_uzs", 0)) for e in entries))
        tot_prof_uzs = int(sum(int(e.get("profit_uzs", 0)) for e in entries))
        avg_margin = round((tot_prof_usd / tot_cost_usd * 100.0), 1) if tot_cost_usd > 0 else 0.0

        return {
            "date": target_day,
            "quotes_count": len(entries),
            "cost_usd": tot_cost_usd,
            "sell_usd": tot_sell_usd,
            "profit_usd": tot_prof_usd,
            "cost_uzs": tot_cost_uzs,
            "sell_uzs": tot_sell_uzs,
            "profit_uzs": tot_prof_uzs,
            "avg_margin_pct": avg_margin,
        }

    def has_session(self, session_id: Optional[str]) -> bool:
        return bool(session_id and str(session_id) in self.chat_sessions)

    def handle_query(
        self,
        raw_message: str,
        include_admin: bool = False,
        routed_intent: Optional[object] = None,
        session_id: Optional[str] = None,
        record_profit: bool = False,
        use_cache: bool = True,
        user_id: str = "",
        record_telemetry: bool = True,
        reply_on_no_match: bool = False,
    ) -> Dict[str, object]:
        import time as _time

        t0 = _time.perf_counter()

        def _finalize(
            payload: Dict[str, object],
            *,
            query_type: str = "other",
            level: int = 0,
            provider: str = "local_nlu",
            model: str = "local_nlu",
            cache_hit: bool = False,
            in_tok: int = 0,
            out_tok: int = 0,
            cost_usd: float = 0.0,
        ) -> Dict[str, object]:
            lat_ms = round((_time.perf_counter() - t0) * 1000.0, 2)
            payload.setdefault("router_level", level)
            payload.setdefault("router_provider", provider)
            payload.setdefault("router_model", model)
            payload.setdefault("cache_hit", cache_hit)
            payload.setdefault("query_type", query_type)
            payload.setdefault("input_tokens", in_tok)
            payload.setdefault("output_tokens", out_tok)
            payload.setdefault("cost_usd", cost_usd)
            payload["latency_ms"] = lat_ms
            if record_telemetry and self.cache_store is not None and payload.get("reason") not in ("auto_reply_disabled", "admin_command_blocked", "invalid_length"):
                try:
                    self.cache_store.record_telemetry(
                        user_id=str(user_id or session_id or ""),
                        query_type=query_type,
                        level=level,
                        provider=provider,
                        model=model,
                        cache_hit=cache_hit,
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                        cost_usd=cost_usd,
                        latency_ms=lat_ms,
                        status="ok" if payload.get("should_reply") else str(payload.get("reason") or "no_reply"),
                    )
                except Exception:
                    pass
            return payload

        if not self.auto_reply_enabled and not include_admin:
            return {"should_reply": False, "reason": "auto_reply_disabled", "matches_count": 0, "reply": ""}

        text = str(raw_message or "").strip()
        if len(text) < 2 or len(text) > 4000:
            return {"should_reply": False, "reason": "invalid_length", "matches_count": 0, "reply": ""}

        # Security guard (Requirement #13): never execute or respond to dot-prefixed admin commands via query engine
        if text.startswith("."):
            return {"should_reply": False, "reason": "admin_command_blocked", "matches_count": 0, "reply": ""}

        clean_chitchat = re.sub(r"[!?.,\s]+", " ", text.lower()).strip()
        if CHITCHAT_RE.match(clean_chitchat):
            return {"should_reply": False, "reason": "chitchat", "matches_count": 0, "reply": ""}

        holiday_hit = match_holiday_greeting(text)
        if holiday_hit is not None:
            holiday_key, holiday_reply = holiday_hit
            return {
                "should_reply": True,
                "reason": f"holiday_{holiday_key}",
                "matches_count": 0,
                "reply": holiday_reply,
            }

        rows = [line.strip() for line in text.splitlines() if line.strip()]
        bullets = [re.fullmatch(r"(?:[•●▪*–-]|\d+[.)])\s*(.+)", row) for row in rows]
        if len(rows) >= 2 and all(bullets):
            items = [m.group(1).strip() for m in bullets if m]
            if all(re.search(r"[^\W\d_]", item) for item in items) and re.search(r"\d", text):
                return _finalize(self._quote_product_list(items), query_type="product_list")

        from ai_router import SmartModelRouter
        from pc_builder import (
            MAX_BUDGET_USD,
            MIN_BUDGET_USD,
            PCBuildResult,
            build_pc_for_budget,
            format_admin_build,
            format_customer_build,
            format_no_price_build,
            modify_existing_build,
        )

        sid = str(session_id) if session_id is not None else ""
        prev_session = self.chat_sessions.get(sid) if sid else None
        has_sess = prev_session is not None

        routed = (
            routed_intent
            if routed_intent is not None
            else (self.local_router or SmartModelRouter()).route_local(text, self.usd_rate, has_session=has_sess)
        )
        r_intent = getattr(routed, "intent", "other")
        r_level = int(getattr(routed, "level", 0) or 0)
        r_provider = str(getattr(routed, "provider_used", "local_nlu") or "local_nlu")
        r_model = str(getattr(routed, "model_used", r_provider) or r_provider)
        r_in_tok = int(getattr(routed, "input_tokens", 0) or 0)
        r_out_tok = int(getattr(routed, "output_tokens", 0) or 0)
        r_cost = float(getattr(routed, "cost_usd", 0.0) or 0.0)
        want_table = bool(getattr(routed, "want_table", False))

        # Smart Query Cache check for stateless queries (never serves stale prices — versioned by catalog_ver + price_ver)
        is_stateful_followup = has_sess and r_intent in ("no_price", "adjust_budget", "alternative", "modify_part", "export_excel", "export_pdf")
        cache_key = ""
        if use_cache and self.cache_store is not None and not is_stateful_followup and not record_profit:
            scope = "admin" if include_admin else "customer"
            cache_key = self.cache_store.make_query_key(text, scope=scope, currency=self.currency_display)
            cached = self.cache_store.get_query_cache(cache_key)
            if cached is not None:
                return _finalize(
                    dict(cached),
                    query_type=str(cached.get("query_type") or "price_search"),
                    level=0,
                    provider="smart_cache",
                    model="local_cache",
                    cache_hit=True,
                    in_tok=0,
                    out_tok=0,
                    cost_usd=0.0,
                )

        def _maybe_store_cache(res_dict: Dict[str, object], qtype: str) -> None:
            if use_cache and self.cache_store is not None and cache_key and res_dict.get("should_reply"):
                try:
                    to_save = {k: v for k, v in res_dict.items() if k not in ("latency_ms", "cache_hit")}
                    to_save["query_type"] = qtype
                    self.cache_store.set_query_cache(cache_key, to_save, level=r_level, provider=r_provider)
                except Exception:
                    pass

        # 0) Zero-AI Excel / PDF export request for active session
        if r_intent in ("export_excel", "export_pdf"):
            rows = self.get_session_export_rows(sid)
            if not rows:
                return _finalize(
                    {
                        "should_reply": True,
                        "matches_count": 0,
                        "reply": "Hozircha eksport qilish uchun oldingi konfiguratsiya yo'q. Avval budjet yoki qismlar ro'yxatini yozing.",
                    },
                    query_type="table_export",
                    level=0,
                    provider="local_nlu",
                    model="local_nlu",
                )
            fmt = "excel" if r_intent == "export_excel" else "pdf"
            return _finalize(
                {
                    "should_reply": True,
                    "is_export": True,
                    "export_format": fmt,
                    "export_rows": rows,
                    "matches_count": len(rows),
                    "reply": f"📄 Tayyor! {len(rows)} ta mahsulotdan iborat {fmt.upper()} fayl (so'mda) yaratildi.",
                },
                query_type="table_export",
                level=0,
                provider="local_nlu",
                model="local_nlu",
            )

        # 0A) "Narxsiz tashlab ber" (Requirement #10)
        if r_intent == "no_price":
            if isinstance(prev_session, PCBuildResult):
                return _finalize(
                    {
                        "should_reply": True,
                        "is_no_price": True,
                        "matches_count": len(prev_session.parts),
                        "reply": format_no_price_build(prev_session),
                    },
                    query_type="followup",
                    level=r_level,
                    provider=r_provider,
                    model=r_model,
                    in_tok=r_in_tok,
                    out_tok=r_out_tok,
                    cost_usd=r_cost,
                )
            if isinstance(prev_session, list) and prev_session:
                lines = ["📋 Oxirgi konfiguratsiya ro'yxati (narxsiz):\n"]
                for idx, (qty, prod) in enumerate(prev_session, 1):
                    q_pref = f"{qty}× " if qty > 1 else ""
                    lines.append(f"{idx}. {q_pref}{strip_supplier_artifacts(prod.name)}")
                return _finalize(
                    {
                        "should_reply": True,
                        "is_no_price": True,
                        "matches_count": len(prev_session),
                        "reply": "\n".join(lines),
                    },
                    query_type="followup",
                    level=r_level,
                    provider=r_provider,
                    model=r_model,
                    in_tok=r_in_tok,
                    out_tok=r_out_tok,
                    cost_usd=r_cost,
                )
            return _finalize(
                {
                    "should_reply": True,
                    "is_no_price": True,
                    "matches_count": 0,
                    "reply": "Hozircha saqlangan oldingi konfiguratsiya yo'q. Avval budjet yoki qismlar ro'yxatini yozing (masalan: «10 mln so'mga kompyuter hisoblab ber»).",
                },
                query_type="followup",
                level=0,
                provider="local_nlu",
                model="local_nlu",
            )

        # 0A-2) Price Comparison ("RTX 5060 vs RTX 4060", "i5 12400f va Ryzen 5 5600 solishtir") — Level 0!
        if r_intent == "compare":
            targets = list(getattr(routed, "compare_queries", []) or [])
            cmp_res = self.handle_compare_query(targets, include_admin=include_admin)
            if cmp_res is not None:
                _maybe_store_cache(cmp_res, "price_compare")
                return _finalize(
                    cmp_res,
                    query_type="price_compare",
                    level=0,
                    provider="local_nlu",
                    model="local_nlu",
                )

        # 0A-3) Technical Analog selection (Rule-based + Analog Cache first; optional Level 2 selection)
        if r_intent == "analog":
            target_q = getattr(routed, "analog_target", "") or text
            sel_ids = list(getattr(routed, "selected_ids", []) or [])
            ai_note = str(getattr(routed, "ai_notes", "") or "")
            ana_res = self.handle_analog_query(
                target_q,
                include_admin=include_admin,
                ai_selected_ids=sel_ids or None,
                ai_note=ai_note,
                provider=r_provider,
            )
            if ana_res is not None:
                is_ana_cache = bool(ana_res.get("cache_hit", False))
                _maybe_store_cache(ana_res, "analog")
                return _finalize(
                    ana_res,
                    query_type="analog",
                    level=0 if is_ana_cache else r_level,
                    provider="analog_cache" if is_ana_cache else r_provider,
                    model="local_cache" if is_ana_cache else r_model,
                    cache_hit=is_ana_cache,
                    in_tok=0 if is_ana_cache else r_in_tok,
                    out_tok=0 if is_ana_cache else r_out_tok,
                    cost_usd=0.0 if is_ana_cache else r_cost,
                )

        # 0B) Stateful follow-ups: adjust_budget / alternative / modify_part (Requirements #9, #11)
        if isinstance(prev_session, PCBuildResult) and r_intent in ("adjust_budget", "alternative", "modify_part"):
            new_build: Optional[PCBuildResult] = None
            if r_intent == "adjust_budget":
                delta = float(getattr(routed, "budget_delta_usd", 0.0) or 0.0)
                new_budget = max(MIN_BUDGET_USD, min(MAX_BUDGET_USD, prev_session.budget_usd + delta))
                new_build = build_pc_for_budget(
                    self,
                    budget_usd=new_budget,
                    role=prev_session.role,
                    with_monitor=prev_session.with_monitor,
                    with_keyboard=prev_session.with_keyboard,
                    with_mouse=prev_session.with_mouse,
                    router_provider=r_provider,
                )
            elif r_intent == "alternative":
                alt_dir = getattr(routed, "alternative_dir", "cheaper")
                pref_p = getattr(routed, "prefer_platform", None)
                if alt_dir == "cheaper":
                    alt_budget = max(MIN_BUDGET_USD, round(prev_session.budget_usd * 0.85 / 50.0) * 50.0)
                    new_build = build_pc_for_budget(
                        self, budget_usd=alt_budget, role=prev_session.role,
                        with_monitor=prev_session.with_monitor, with_keyboard=prev_session.with_keyboard,
                        with_mouse=prev_session.with_mouse, prefer_platform=pref_p, router_provider=r_provider,
                    )
                elif alt_dir == "stronger":
                    alt_budget = min(MAX_BUDGET_USD, round(prev_session.budget_usd * 1.20 / 50.0) * 50.0)
                    new_build = build_pc_for_budget(
                        self, budget_usd=alt_budget, role=prev_session.role,
                        with_monitor=prev_session.with_monitor, with_keyboard=prev_session.with_keyboard,
                        with_mouse=prev_session.with_mouse, prefer_platform=pref_p, router_provider=r_provider,
                    )
                else:
                    rival = pref_p or ("amd" if prev_session.chosen_vendor.lower() == "intel" else "intel")
                    new_build = build_pc_for_budget(
                        self, budget_usd=prev_session.budget_usd, role=prev_session.role,
                        with_monitor=prev_session.with_monitor, with_keyboard=prev_session.with_keyboard,
                        with_mouse=prev_session.with_mouse, prefer_platform=rival, router_provider=r_provider,
                    )
            elif r_intent == "modify_part":
                new_build = modify_existing_build(
                    self,
                    prev=prev_session,
                    modify_text=getattr(routed, "modify_text", text),
                    with_monitor=bool(getattr(routed, "with_monitor", False)),
                    with_keyboard=bool(getattr(routed, "with_keyboard", False)),
                    with_mouse=bool(getattr(routed, "with_mouse", False)),
                    explicit_no_monitor=bool(getattr(routed, "explicit_no_monitor", False)),
                    explicit_no_peripherals=bool(getattr(routed, "explicit_no_peripherals", False)),
                )

            if new_build is not None:
                if sid:
                    self.chat_sessions[sid] = new_build
                if record_profit:
                    self.record_quote(
                        sid, text, new_build.total_cost_usd, new_build.total_sell_usd,
                        new_build.total_cost_uzs, new_build.total_sell_uzs, kind="followup_build",
                    )
                res_mod: Dict[str, object] = {
                    "should_reply": True,
                    "is_budget_build": True,
                    "matches_count": len(new_build.parts),
                    "role": new_build.role,
                    "budget_usd": new_build.budget_usd,
                    "total_sell_usd": new_build.total_sell_usd,
                    "total_sell_uzs": new_build.total_sell_uzs,
                    "compatible": new_build.compatible,
                    "candidates_evaluated": new_build.candidates_evaluated,
                    "chosen_vendor": new_build.chosen_vendor,
                    "router_provider": new_build.router_provider,
                    "reply": format_customer_build(
                        new_build,
                        currency_display=self.currency_display,
                        usd_rate=self.usd_rate,
                        want_table=want_table,
                    ),
                }
                if include_admin:
                    res_mod["admin_reply"] = format_admin_build(new_build)
                return _finalize(
                    res_mod,
                    query_type="followup",
                    level=r_level,
                    provider=r_provider,
                    model=r_model,
                    in_tok=r_in_tok,
                    out_tok=r_out_tok,
                    cost_usd=r_cost,
                )

        # 0C) Fresh Autonomous Budget PC Builder ($500 - $5000)
        if r_intent in ("budget_build", "tender") and getattr(routed, "budget_usd", None) is not None and not getattr(routed, "extracted_items", None):
            budget = float(routed.budget_usd)
            if budget < MIN_BUDGET_USD or budget > MAX_BUDGET_USD:
                if self.currency_display.lower() == "uzs":
                    min_uzs = format_int(round_to_thousand(MIN_BUDGET_USD * self.usd_rate))
                    max_uzs = format_int(round_to_thousand(MAX_BUDGET_USD * self.usd_rate))
                    reply_oob = (
                        f"Assalomu alaykum! Avtomatik konfiguratsiya yig'ish hozircha "
                        f"{min_uzs} so'm dan {max_uzs} so'm gacha bo'lgan budjetlar uchun ishlaydi.\n"
                        f"Masalan: «10 mln so'mga kompyuter hisoblab ber» yoki «8 mln so'm ofis kompyuter monitor bilan» deb yozing."
                    )
                else:
                    reply_oob = (
                        f"Assalomu alaykum! Avtomatik konfiguratsiya yig'ish hozircha "
                        f"${int(MIN_BUDGET_USD)} dan ${format_int(MAX_BUDGET_USD)} gacha bo'lgan budjetlar uchun ishlaydi.\n"
                        f"Masalan: «800$ ga kompyuter xisoplab ber» yoki «600$ ofis kompyuter monitor bilan» deb yozing."
                    )
                return _finalize(
                    {
                        "should_reply": True,
                        "is_budget_build": True,
                        "matches_count": 0,
                        "reply": reply_oob,
                        "admin_reply": "" if not include_admin else f"🔐 ADMIN: Budjet chegaradan tashqarida (${budget:g})",
                    },
                    query_type="budget_build",
                    level=r_level,
                    provider=r_provider,
                    model=r_model,
                    in_tok=r_in_tok,
                    out_tok=r_out_tok,
                    cost_usd=r_cost,
                )

            build = build_pc_for_budget(
                self,
                budget_usd=budget,
                role=getattr(routed, "role", "universal"),
                with_monitor=bool(getattr(routed, "with_monitor", False)),
                with_keyboard=bool(getattr(routed, "with_keyboard", False)),
                with_mouse=bool(getattr(routed, "with_mouse", False)),
                prefer_platform=getattr(routed, "prefer_platform", None),
                router_provider=r_provider,
            )
            if build is not None:
                if sid:
                    self.chat_sessions[sid] = build
                if record_profit:
                    self.record_quote(
                        sid, text, build.total_cost_usd, build.total_sell_usd,
                        build.total_cost_uzs, build.total_sell_uzs, kind="budget_build",
                    )
                res_obj: Dict[str, object] = {
                    "should_reply": True,
                    "is_budget_build": True,
                    "matches_count": len(build.parts),
                    "role": build.role,
                    "budget_usd": build.budget_usd,
                    "total_sell_usd": build.total_sell_usd,
                    "total_sell_uzs": build.total_sell_uzs,
                    "compatible": build.compatible,
                    "candidates_evaluated": build.candidates_evaluated,
                    "chosen_vendor": build.chosen_vendor,
                    "intel_best": build.intel_best.__dict__ if build.intel_best else None,
                    "amd_best": build.amd_best.__dict__ if build.amd_best else None,
                    "router_provider": build.router_provider,
                    "reply": format_customer_build(
                        build,
                        currency_display=self.currency_display,
                        usd_rate=self.usd_rate,
                        want_table=want_table,
                    ),
                }
                if include_admin:
                    res_obj["admin_reply"] = format_admin_build(build)
                qtype = "tender" if r_intent == "tender" else "budget_build"
                _maybe_store_cache(res_obj, qtype)
                return _finalize(
                    res_obj,
                    query_type=qtype,
                    level=r_level,
                    provider=r_provider,
                    model=r_model,
                    in_tok=r_in_tok,
                    out_tok=r_out_tok,
                    cost_usd=r_cost,
                )

        # 0D) Level 1 / Level 2 extracted items (from long unstructured text or tender spec)
        extracted_items = list(getattr(routed, "extracted_items", []) or [])
        if len(extracted_items) >= 2:
            config_res = self._try_handle_configuration(
                extracted_items,
                include_admin=include_admin,
                session_id=sid,
                record_profit=record_profit,
                raw_query=text,
                want_table=want_table or (r_intent == "tender"),
            )
            if config_res is not None:
                qtype = "tender" if r_intent == "tender" else "mixed_nlu"
                _maybe_store_cache(config_res, qtype)
                return _finalize(
                    config_res,
                    query_type=qtype,
                    level=r_level,
                    provider=r_provider,
                    model=r_model,
                    in_tok=r_in_tok,
                    out_tok=r_out_tok,
                    cost_usd=r_cost,
                )

        # 1) Multi-item / custom PC configuration quote request (Level 0!)
        config_lines = split_config_lines(text)
        if 2 <= len(config_lines) <= 20:
            config_res = self._try_handle_configuration(
                config_lines,
                include_admin=include_admin,
                session_id=sid,
                record_profit=record_profit,
                raw_query=text,
                want_table=want_table,
            )
            if config_res is not None:
                _maybe_store_cache(config_res, "multi_quote")
                return _finalize(
                    config_res,
                    query_type="multi_quote",
                    level=r_level,
                    provider=r_provider,
                    model=r_model,
                    in_tok=r_in_tok,
                    out_tok=r_out_tok,
                    cost_usd=r_cost,
                )

        # 2) Standard single-item price / stock lookup (Level 0 + RapidFuzz + Canonical Aliases!)
        has_price_intent = bool(PRICE_INTENT_RE.search(text))
        qty, stripped_qty_text = extract_quantity(text)
        alias_info = resolve_canonical_query_alias(stripped_qty_text)
        cleaned = self._extract_query(stripped_qty_text)
        raw_tokens = [w for w in cleaned.split() if len(w) >= 2]
        if not raw_tokens:
            return _finalize(
                {"should_reply": False, "reason": "no_tokens", "matches_count": 0, "reply": ""},
                query_type="other",
                level=r_level,
                provider=r_provider,
                model=r_model,
                in_tok=r_in_tok,
                out_tok=r_out_tok,
                cost_usd=r_cost,
            )

        # RapidFuzz typo correction for hardware & brand tokens (0 AI tokens!)
        tokens = fuzzy_correct_tokens(raw_tokens)
        cleaned_corr = " ".join(tokens)

        has_model_like = bool(alias_info.get("matched_alias")) or any(
            bool(re.search(r"\d", t)) or is_hardware_keyword(t) for t in tokens
        )
        if not has_price_intent and not has_model_like:
            return _finalize(
                {"should_reply": False, "reason": "not_hardware_query", "matches_count": 0, "reply": ""},
                query_type="other",
                level=r_level,
                provider=r_provider,
                model=r_model,
                in_tok=r_in_tok,
                out_tok=r_out_tok,
                cost_usd=r_cost,
            )

        _, cat_hint, _, _ = parse_component_line(cleaned_corr)
        if cat_hint is None:
            _, cat_hint, _, _ = parse_component_line(stripped_qty_text)
        if cat_hint is None and alias_info.get("category"):
            cat_hint = str(alias_info["category"])

        if alias_info.get("matched_alias"):
            search_q = str(alias_info["canonical_query"])
            search_toks = list(alias_info["search_tokens"])
            matches = self._search(search_q, search_toks, category_hint=cat_hint, is_desktop_build=False)
        else:
            matches = self._search(cleaned_corr, tokens, category_hint=cat_hint, is_desktop_build=False)

        if not matches:
            if reply_on_no_match:
                alternatives = []
                # For the explicit WR840N alias, only suggest the verified, same-family
                # WR841N if fresh and in stock. Never label the alternative as exact.
                if alias_info.get("canonical_label") == "TP-Link TL-WR840N":
                    alternatives = [
                        p for p in self.find_smart_alternatives(
                            "TP-Link TL-WR840N", category_hint="router",
                            brand_hint="tp-link", model_digits="840", limit=12
                        )
                        if re.search(r"\b(?:tl[- ]?)?wr841n\b", p.name + " " + p.model, re.I)
                    ][:1]
                nf_payload: Dict[str, object] = {
                    "should_reply": True,
                    "reason": "not_found_reply",
                    "not_found": True,
                    "canonical_target": alias_info.get("canonical_label") or cleaned_corr,
                    "matches_count": 0,
                    "alternatives_count": len(alternatives),
                    "alternatives": [],
                    "reply": self.format_not_found_reply(text, alternatives, str(alias_info.get("canonical_label") or "")),
                }
                return _finalize(
                    nf_payload,
                    query_type="not_found_fallback",
                    level=0,
                    provider="local_zero_token",
                    model="local_zero_token",
                    in_tok=0,
                    out_tok=0,
                    cost_usd=0.0,
                )
            return _finalize(
                {
                    "should_reply": False,
                    "reason": "no_match",
                    "canonical_target": str(alias_info.get("canonical_label") or ""),
                    "matches_count": 0,
                    "reply": "",
                },
                query_type="price_search",
                level=r_level,
                provider=r_provider,
                model=r_model,
                in_tok=r_in_tok,
                out_tok=r_out_tok,
                cost_usd=r_cost,
            )

        if sid:
            self.chat_sessions[sid] = [(qty, m) for m in matches]

        if record_profit and matches:
            top = matches[0]
            c_usd = round(top.price / self.usd_rate, 2) if top.currency == "UZS" else round(top.price, 2)
            c_uzs = int(round(top.price)) if top.currency == "UZS" else int(round(top.price * self.usd_rate))
            s_usd, s_uzs = self.compute_unit_prices(top.price, top.currency, product=top, category=cat_hint or "")
            self.record_quote(sid, text, c_usd * qty, s_usd * qty, c_uzs * qty, s_uzs * qty, kind="single")

        if want_table:
            from exporters import format_uzs_table

            t_rows = []
            for m in matches:
                _, u_uzs = self.compute_unit_prices(m.price, m.currency, product=m, category=cat_hint or "")
                t_rows.append(
                    {
                        "slot": cat_hint or "Mahsulot",
                        "name": strip_supplier_artifacts(m.name),
                        "qty": qty,
                        "unit_uzs": u_uzs,
                        "total_uzs": u_uzs * qty,
                    }
                )
            reply = format_uzs_table(t_rows, title="Topilgan mahsulotlar (so'mda)", show_total=(qty > 1))
        else:
            reply = self._format_customer_reply(matches, qty=qty, category=cat_hint or "")

        is_stock_q = bool(re.search(r"(bormi|bor\s*mi|mavjud|наличи|ostatka|остат)", text, re.I))
        qtype = "stock_check" if is_stock_q else "price_search"
        out: Dict[str, object] = {
            "should_reply": True,
            "matches_count": len(matches),
            "reply": reply,
        }
        if include_admin:
            out["admin_reply"] = self._format_admin_items([(qty, m) for m in matches], title="Mahsulot qidiruvi", category=cat_hint or "")
        _maybe_store_cache(out, qtype)
        return _finalize(
            out,
            query_type=qtype,
            level=r_level,
            provider=r_provider,
            model=r_model,
            in_tok=r_in_tok,
            out_tok=r_out_tok,
            cost_usd=r_cost,
        )

    def _try_handle_configuration(
        self,
        lines: List[str],
        include_admin: bool = False,
        session_id: str = "",
        record_profit: bool = False,
        raw_query: str = "",
        want_table: bool = False,
    ) -> Optional[Dict[str, object]]:
        parsed_entries = []
        desktop_signals = 0

        for ln in lines:
            clean_cc = re.sub(r"[!?.,\s]+", " ", ln.lower()).strip()
            if not clean_cc or CHITCHAT_RE.match(clean_cc):
                continue

            qty, cat_hint, display_raw, body = parse_component_line(ln)
            cleaned = self._extract_query(body)
            tokens = fuzzy_correct_tokens([w for w in cleaned.split() if len(w) >= 2])
            cleaned = " ".join(tokens)

            if not tokens and cat_hint:
                tokens = [cat_hint]
                cleaned = cat_hint
            if not tokens:
                continue

            has_hw = any(bool(re.search(r"\d", t)) or is_hardware_keyword(t) for t in tokens)
            if not has_hw and cat_hint is None:
                continue

            if cat_hint in ("cpu", "mb", "psu", "case", "gpu"):
                desktop_signals += 1

            parsed_entries.append((qty, cat_hint, display_raw, cleaned, tokens))

        if len(parsed_entries) < 2:
            return None

        is_desktop_build = desktop_signals >= 2
        matched_rows: List[Tuple[int, Product, str]] = []
        unmatched_labels: List[str] = []

        for qty, cat_hint, display_raw, cleaned, tokens in parsed_entries:
            search_tokens = list(tokens)
            if cat_hint in ("psu", "mb", "case", "cooler", "monitor", "ssd") and cat_hint not in search_tokens:
                if not any(t in HARDWARE_SYNONYMS and cat_hint in t for t in search_tokens):
                    search_tokens.append(cat_hint)

            candidates = self._search(
                cleaned,
                search_tokens,
                category_hint=cat_hint,
                is_desktop_build=is_desktop_build,
                limit=3,
            )
            if candidates:
                matched_rows.append((qty, candidates[0], display_raw))
            else:
                unmatched_labels.append(display_raw)

        if len(matched_rows) < 2:
            return None

        if session_id:
            self.chat_sessions[session_id] = [(q, p) for q, p, _ in matched_rows]

        if record_profit:
            c_usd_tot, s_usd_tot, c_uzs_tot, s_uzs_tot = 0.0, 0.0, 0, 0
            for q, p, _ in matched_rows:
                cu = round(p.price / self.usd_rate, 2) if p.currency == "UZS" else round(p.price, 2)
                cz = int(round(p.price)) if p.currency == "UZS" else int(round(p.price * self.usd_rate))
                su, sz = self.compute_unit_prices(p.price, p.currency, product=p)
                c_usd_tot += cu * q
                s_usd_tot += su * q
                c_uzs_tot += cz * q
                s_uzs_tot += sz * q
            self.record_quote(session_id, raw_query, c_usd_tot, s_usd_tot, c_uzs_tot, s_uzs_tot, kind="custom_config")

        if want_table:
            from exporters import format_uzs_table

            t_rows = []
            for q, p, _raw in matched_rows:
                _, u_uzs = self.compute_unit_prices(p.price, p.currency, product=p)
                t_rows.append(
                    {
                        "slot": "Komponent",
                        "name": strip_supplier_artifacts(p.name),
                        "qty": q,
                        "unit_uzs": u_uzs,
                        "total_uzs": u_uzs * q,
                    }
                )
            footer = "✅ Barcha qismlar mavjud" if not unmatched_labels else ("❓ Topilmadi: " + ", ".join(unmatched_labels))
            reply = format_uzs_table(t_rows, title="Konfiguratsiya hisob-kitobi (so'mda)", footer=footer)
        else:
            reply = self._format_config_reply(matched_rows, unmatched_labels)

        res: Dict[str, object] = {
            "should_reply": True,
            "matches_count": len(matched_rows),
            "is_config": True,
            "reply": reply,
        }
        if include_admin:
            res["admin_reply"] = self._format_admin_items(
                [(q, p) for q, p, _ in matched_rows],
                title="Konfiguratsiya hisob-kitobi",
                sum_total=True,
            )
        return res

    def _extract_query(self, text: str) -> str:
        s = normalize_hardware_query(text)
        for phrase in FILLER_PHRASES:
            s = s.replace(phrase, " ")
        parts = [w for w in s.split() if w and w not in FILLER_WORDS]
        return " ".join(parts).strip()

    _CYR_MAP = str.maketrans({
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "j", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "x", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sh",
        "ы": "i", "э": "e", "ю": "yu", "я": "ya", "ъ": "", "ь": "",
    })

    @classmethod
    def _translit(cls, s: str) -> str:
        return s.lower().replace("кс", "x").replace("юс", "us").translate(cls._CYR_MAP)

    @staticmethod
    def _damerau_le(a: str, b: str, max_d: int) -> bool:
        if abs(len(a) - len(b)) > max_d:
            return False
        if a == b:
            return True
        la, lb = len(a), len(b)
        prev2 = list(range(lb + 1))
        prev1 = [1] + [0] * lb
        for j in range(1, lb + 1):
            cost = 0 if a[0] == b[j - 1] else 1
            prev1[j] = min(prev1[j - 1] + 1, prev2[j] + 1, prev2[j - 1] + cost)
        for i in range(2, la + 1):
            curr = [i] + [0] * lb
            row_min = i
            for j in range(1, lb + 1):
                cost = 0 if a[i - 1] == b[j - 1] else 1
                d = min(curr[j - 1] + 1, prev1[j] + 1, prev1[j - 1] + cost)
                if a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1] and j > 1:
                    d = min(d, prev2[j - 2] + 1)
                curr[j] = d
                if d < row_min:
                    row_min = d
            if row_min > max_d:
                return False
            prev2, prev1 = prev1, curr
        return prev1[lb] <= max_d

    def _fuzzy_token_matches(self, tok: str, haystack: str, compact_hay: str) -> bool:
        """Smart Search typo-tolerant match: handles misspellings & Cyrillic/Latin while preserving exact digits."""
        t_clean = re.sub(r"[^a-z0-9]", "", self._translit(tok))
        if len(t_clean) < 4:
            return False
        if t_clean in compact_hay:
            return True

        t_digits = re.sub(r"[^0-9]", "", t_clean)
        t_alpha = re.sub(r"[0-9]", "", t_clean)
        max_d = 1 if len(t_clean) <= 6 else 2

        words = re.findall(r"[a-z0-9]+", self._translit(haystack))
        for w in words:
            if len(w) < 3:
                continue
            if t_digits:
                w_digits = re.sub(r"[^0-9]", "", w)
                if w_digits != t_digits:
                    continue
                if t_alpha and len(t_alpha) >= 2:
                    w_alpha = re.sub(r"[0-9]", "", w)
                    if self._damerau_le(t_alpha, w_alpha, 1):
                        return True
                continue
            if self._damerau_le(t_clean, w, max_d):
                return True
        return False

    def _token_matches(self, tok: str, haystack: str, compact_hay: str) -> bool:
        if re.search(r"\d", tok):
            esc = re.escape(tok)
            prefix = r"(?:^|[^0-9])" if re.match(r"^\d", tok) else r"(?:^|[^a-zа-яё0-9])"
            suffix = r"(?:$|[^0-9])" if re.search(r"\d$", tok) else r"(?:$|[^a-zа-яё0-9])"
            if re.search(prefix + esc + suffix, haystack, re.I):
                return True
            clean_tok = re.sub(r"[^a-z0-9а-яё]", "", tok, flags=re.I)
            if len(clean_tok) >= 3:
                esc_c = re.escape(clean_tok)
                pre_c = r"(?:^|[^0-9])" if re.match(r"^\d", clean_tok) else ""
                suf_c = r"(?:$|[^0-9])" if re.search(r"\d$", clean_tok) else ""
                if re.search(pre_c + esc_c + suf_c, compact_hay, re.I):
                    return True
            t_lat = self._translit(clean_tok)
            if t_lat and t_lat != clean_tok and len(t_lat) >= 2:
                esc_l = re.escape(t_lat)
                pre_l = r"(?:^|[^0-9])" if re.match(r"^\d", t_lat) else r"(?:^|[^a-zа-яё0-9])"
                suf_l = r"(?:$|[^0-9])" if re.search(r"\d$", t_lat) else r"(?:$|[^a-zа-яё0-9])"
                if re.search(pre_l + esc_l + suf_l, haystack, re.I) or (len(t_lat) >= 3 and re.search(esc_l, compact_hay, re.I)):
                    return True
            return False
        if tok in haystack:
            return True
        t_lat = self._translit(tok)
        if len(t_lat) >= 3 and (t_lat in haystack or t_lat in compact_hay):
            return True
        return False

    def _category_adjustment(
        self,
        p: Product,
        category_hint: Optional[str],
        cleaned_query: str,
        is_desktop_build: bool,
    ) -> float:
        if not category_hint:
            return 1.0

        txt = p.search_text
        q_low = cleaned_query.lower()

        if category_hint in ("cpu", "mb", "ram", "ssd", "hdd", "gpu", "psu", "cooler", "case"):
            if SYSTEM_KEYWORDS_RE.search(txt) and not SYSTEM_KEYWORDS_RE.search(q_low):
                return 0.35

        if category_hint == "cpu":
            if re.search(r"\b(intel|ryzen|core|lga\d{4}|am[45]|oem|box)\b", txt) and not re.search(r"(\bmb\b|motherboard|материн|корпус|\bcase\b|кулер|cooler)", txt):
                return 1.15
            if re.search(r"(\bmb\b|motherboard|корпус|\bcase\b|кулер|cooler)", txt):
                return 0.40
        elif category_hint == "mb":
            if re.search(r"(\bmb\b|motherboard|материн|плата)", txt):
                return 1.15
            return 0.50
        elif category_hint == "ram":
            if "mb " in txt or "motherboard" in txt or "rtx" in txt or "gtx" in txt or "ssd" in txt:
                return 0.35
            if is_desktop_build and "sodimm" in txt and "sodimm" not in q_low and "nout" not in q_low:
                return 0.78
            if re.search(r"\bddr[345]\b", txt):
                return 1.12
        elif category_hint == "ssd":
            if re.search(r"\b(ssd|nvme|m\.?2)\b", txt):
                return 1.12
            return 0.45
        elif category_hint == "gpu":
            if re.search(r"\b(rtx|gtx|radeon|geforce|gddr|\bvga\b)\b", txt):
                return 1.12
            return 0.45
        elif category_hint == "psu":
            if re.search(r"(блок\s+питан|power\s+supp?ll?y|\bpsu\b|80\s*\+|80\s*plus|litepower|hydro|fp\s*max.*(?:cf|cs|fox|fx))", txt):
                return 1.15
            if re.search(r"\b(ups|ибп|корпус|case)\b", txt):
                return 0.40
        elif category_hint == "case":
            if ACCESSORY_CASE_RE.search(txt):
                return 0.25
            if re.search(r"(корпус|\bcase\b|кейс|atx|tg\b|mesh|apex\s+p1|fp\s*max|diamond\s*r|wind\s*(?:shell|core)|air\s*cube)", txt):
                return 1.12
            return 0.45
        elif category_hint == "cooler":
            if ("корпус" in txt or re.match(r"^case\b", txt)) and ("кулер" in txt or "cooler" in txt):
                return 0.45
            if re.search(r"(кулер|cooler|aio\s+liquid|fan|pccooler|rt500|dx360|dv360)", txt):
                return 1.12
        elif category_hint == "monitor":
            if re.search(r"(монитор|monitor|display)", txt):
                return 1.12
            return 0.45
        elif category_hint == "router":
            if is_router_product(p.name + " " + p.params):
                return 1.22
            return 0.10

        return 1.0

    def _score_product(
        self,
        p: Product,
        tokens: List[str],
        compact_query: str,
        requested_brands: List[str],
        category_hint: Optional[str] = None,
        cleaned_query: str = "",
        is_desktop_build: bool = False,
    ) -> float:
        compact_lat = re.sub(r"[^a-z0-9]", "", self._translit(compact_query))
        if len(compact_query) >= 4 and p.compact_model and (p.compact_model == compact_query or (compact_lat and p.compact_model == compact_lat)):
            adj = self._category_adjustment(p, category_hint, cleaned_query, is_desktop_build)
            return min(1.0, 1.0 * adj)

        matched_w = 0.0
        total_w = 0.0
        for tok in tokens:
            w = 2.5 if re.search(r"\d", tok) else (1.5 if len(tok) >= 4 else 1.0)
            total_w += w
            if self._token_matches(tok, p.search_text, p.compact_text):
                matched_w += w
            else:
                syns = HARDWARE_SYNONYMS.get(tok)
                if syns and any(s in p.search_text for s in syns):
                    matched_w += w * 0.85
                elif self._fuzzy_token_matches(tok, p.search_text, p.compact_text):
                    matched_w += w * 0.84

        if total_w == 0:
            return 0.0
        score = matched_w / total_w

        if len(compact_query) >= 4 and (compact_query in p.compact_text or (len(compact_lat) >= 4 and compact_lat in p.compact_text)):
            score = min(1.0, score + 0.25)

        if requested_brands:
            if not any(b in p.search_text or re.sub(r"[^a-z0-9]", "", b) in p.compact_text for b in requested_brands):
                score *= 0.25

        numeric_tokens = [t for t in tokens if re.search(r"\d", t)]
        if numeric_tokens and not any(
            self._token_matches(t, p.search_text, p.compact_text) or self._fuzzy_token_matches(t, p.search_text, p.compact_text)
            for t in numeric_tokens
        ):
            score *= 0.30

        adj = self._category_adjustment(p, category_hint, cleaned_query, is_desktop_build)
        return min(1.0, score * adj)

    def _search(
        self,
        cleaned_query: str,
        tokens: List[str],
        category_hint: Optional[str] = None,
        is_desktop_build: bool = False,
        limit: Optional[int] = None,
    ) -> List[Product]:
        max_out = limit if limit is not None else self.max_results
        if category_hint is None and any(
            t in ("router", "роутер", "маршрутизатор") or re.match(r"^(?:tl-?)?wr\d{3,4}", t)
            for t in tokens
        ):
            category_hint = "router"
        compact_q = re.sub(r"[^a-z0-9а-яё]", "", cleaned_query.lower(), flags=re.I)
        requested_brands = [
            b.lower()
            for b in KNOWN_BRANDS
            if b.lower() in cleaned_query or re.sub(r"[^a-z0-9]", "", b.lower()) in tokens
        ]

        scored: List[Tuple[float, int, float, Product]] = []
        for p in self.fresh_products():
            sc = self._score_product(
                p,
                tokens,
                compact_q,
                requested_brands,
                category_hint=category_hint,
                cleaned_query=cleaned_query,
                is_desktop_build=is_desktop_build,
            )
            if sc >= self.min_score:
                # Priority tiers:
                # 0: Delcom FP MAX / PCCooler Case & Cooler
                # 1: Delcom channel items
                # 2: All other suppliers (Age Computers, FortPro, R23) -> cheapest available wins!
                if is_delcom_priority_case_cooler(p, category_hint=category_hint):
                    prio_tier = 0
                elif SUPPLIER_PRIORITY.get(p.source.lower(), 5) == 1:
                    prio_tier = 1
                else:
                    prio_tier = 2
                norm_price = p.price / self.usd_rate if p.currency == "UZS" else p.price
                scored.append((sc, prio_tier, norm_price, p))

        if not scored and HAS_RAPIDFUZZ and len(cleaned_query) >= 4:
            # Level 0 RapidFuzz fallback for complex typos (0 AI tokens!)
            numeric_tokens = [t for t in tokens if re.search(r"\d", t)]
            for p in self.fresh_products():
                # Never false-match a totally different numeric model (e.g., M60 vs M607)
                if numeric_tokens and not any(self._token_matches(t, p.search_text, p.compact_text) for t in numeric_tokens):
                    continue
                if requested_brands and not any(b in p.search_text for b in requested_brands):
                    continue
                adj = self._category_adjustment(p, category_hint, cleaned_query, is_desktop_build)
                if adj < 0.6:
                    continue
                rf_sc = rf_fuzz.token_set_ratio(cleaned_query, p.search_text) / 100.0
                if rf_sc >= 0.80:
                    prio = SUPPLIER_PRIORITY.get(p.source.lower(), 5)
                    norm_price = p.price / self.usd_rate if p.currency == "UZS" else p.price
                    scored.append((min(0.95, rf_sc * adj), prio, norm_price, p))

        if not scored:
            return []

        # Delcom FP MAX/PCCooler (0) -> Delcom (1) -> Cheapest across Age/FortPro/R23 (2)
        scored.sort(key=lambda item: (-round(item[0] / 0.05), item[1], item[2]))
        top_score = scored[0][0]
        min_keep = top_score - 0.15 if top_score >= 0.85 else self.min_score

        # Share the Telegram card alias and date rules. Import after catalog initialization.
        from product_cards_db import _is_black_8520d, _price_time

        unique: List[Product] = []
        by_model = {}
        by_name = {}
        for sc, _prio, _price, prod in scored:
            if sc < min_keep:
                continue
            mkey = prod.model_key or normalize_key(prod.name)[:40]
            nkey = normalize_key(prod.name)[:40]
            if _is_black_8520d(prod.name, prod.brand):
                mkey = nkey = "a4tech:kr8520d:black"
            idx = by_model.get(mkey, by_name.get(nkey))
            if idx is not None:
                if _price_time(prod.date) > _price_time(unique[idx].date):
                    unique[idx] = prod
                continue
            # Later matches can still carry newer prices for the first results.
            if len(unique) < max_out:
                by_model[mkey] = by_name[nkey] = len(unique)
                unique.append(prod)
        return unique

    def _cost_usd_uzs(self, p: Product) -> Tuple[float, int]:
        if p.currency.upper() == "UZS":
            return round(p.price / self.usd_rate, 2), int(round(p.price))
        return round(p.price, 2), int(round(p.price * self.usd_rate))

    def compare_suppliers(
        self,
        query: str = "",
        model_key: Optional[str] = None,
        only_in_stock: bool = True,
        only_duplicates: bool = False,
        limit: int = 15,
    ) -> List[Dict[str, object]]:
        """
        Group products by canonical model_key across Delcom, Age Computers, FortPro, and R23,
        compare supplier prices, and identify the cheapest in-stock option (plus Delcom FP MAX/PCCooler preference).
        """
        pool = self.fresh_products() if only_in_stock else [p for p in self.all_products() if p.price > 0]
        q_str = str(query or "").strip()

        if model_key:
            candidates = [p for p in pool if p.model_key == model_key]
        elif q_str:
            _, cat_hint, _, stripped = parse_component_line(q_str)
            cleaned = self._extract_query(stripped)
            tokens = [w for w in cleaned.split() if len(w) >= 2]
            if not tokens:
                return []
            compact_q = re.sub(r"[^a-z0-9а-яё]", "", cleaned.lower(), flags=re.I)
            requested_brands = [
                b.lower()
                for b in KNOWN_BRANDS
                if b.lower() in cleaned or re.sub(r"[^a-z0-9]", "", b.lower()) in tokens
            ]
            scored_cands: List[Tuple[float, Product]] = []
            for p in pool:
                sc = self._score_product(
                    p, tokens, compact_q, requested_brands, category_hint=cat_hint, cleaned_query=cleaned
                )
                if sc >= self.min_score:
                    scored_cands.append((sc, p))
            if not scored_cands:
                return []
            top_sc = max(s for s, _ in scored_cands)
            min_keep = top_sc - 0.15 if top_sc >= 0.85 else self.min_score
            candidates = [p for s, p in scored_cands if s >= min_keep]
        else:
            candidates = pool

        groups: Dict[str, List[Product]] = {}
        for p in candidates:
            mk = p.model_key or normalize_key(p.name)[:40]
            if not mk:
                continue
            groups.setdefault(mk, []).append(p)

        results: List[Dict[str, object]] = []
        for mk, prods in groups.items():
            # Keep cheapest offer per supplier per model_key
            best_per_supplier: Dict[str, Product] = {}
            for p in prods:
                skey = p.source.lower()
                c_usd, _ = self._cost_usd_uzs(p)
                prev = best_per_supplier.get(skey)
                if prev is None:
                    best_per_supplier[skey] = p
                else:
                    prev_in = is_in_stock(prev.stock)
                    cur_in = is_in_stock(p.stock)
                    prev_usd, _ = self._cost_usd_uzs(prev)
                    if (cur_in and not prev_in) or (cur_in == prev_in and c_usd < prev_usd):
                        best_per_supplier[skey] = p

            if only_duplicates and len(best_per_supplier) < 2:
                continue

            offers: List[Dict[str, object]] = []
            for p in best_per_supplier.values():
                cost_usd, cost_uzs = self._cost_usd_uzs(p)
                sell_usd, sell_uzs = self.compute_unit_prices(p.price, p.currency, product=p)
                offers.append(
                    {
                        "source": p.source,
                        "name": p.name,
                        "model": p.model,
                        "cost_usd": cost_usd,
                        "cost_uzs": cost_uzs,
                        "sell_usd": sell_usd,
                        "sell_uzs": sell_uzs,
                        "price_formatted_uzs": f"{format_int(sell_uzs)} so'm",
                        "stock": p.stock,
                        "in_stock": is_in_stock(p.stock),
                        "date": p.date,
                        "is_delcom_priority": is_delcom_priority_case_cooler(p),
                    }
                )

            offers.sort(key=lambda o: (not bool(o["in_stock"]), float(o["cost_usd"])))
            in_stock_offers = [o for o in offers if o["in_stock"]]
            cheapest = in_stock_offers[0] if in_stock_offers else (offers[0] if offers else None)
            delcom_prio = [o for o in in_stock_offers if o["is_delcom_priority"]]
            preferred = delcom_prio[0] if delcom_prio else cheapest

            savings_usd = 0.0
            savings_uzs = 0
            if len(in_stock_offers) >= 2:
                max_o = in_stock_offers[-1]
                min_o = in_stock_offers[0]
                savings_usd = round(float(max_o["cost_usd"]) - float(min_o["cost_usd"]), 2)
                savings_uzs = int(max_o["cost_uzs"]) - int(min_o["cost_uzs"])

            results.append(
                {
                    "model_key": mk,
                    "display_name": strip_supplier_artifacts(str((preferred or offers[0])["name"])),
                    "suppliers_count": len(offers),
                    "offers": offers,
                    "cheapest_available": cheapest,
                    "preferred_offer": preferred,
                    "savings_usd": savings_usd,
                    "savings_uzs": savings_uzs,
                }
            )

        results.sort(key=lambda g: (-int(g["suppliers_count"]), float((g["cheapest_available"] or {}).get("cost_usd", 1e9))))
        return results[: max(1, limit)]

    def find_cheapest_available(self, query: str) -> Optional[Dict[str, object]]:
        """Find the single cheapest in-stock variant matching query across all suppliers (Delcom, Age, FortPro, R23)."""
        groups = self.compare_suppliers(query=query, only_in_stock=True, limit=25)
        best: Optional[Dict[str, object]] = None
        for g in groups:
            ch = g.get("cheapest_available")
            if not isinstance(ch, dict) or not ch.get("in_stock"):
                continue
            if best is None or float(ch["cost_usd"]) < float(best["cheapest_available"]["cost_usd"]):  # type: ignore[index]
                best = g
        return best

    def format_supplier_comparison(self, query: str) -> str:
        """Admin-only formatted cross-supplier price comparison report highlighting cheapest in-stock option."""
        groups = self.compare_suppliers(query=query, only_in_stock=False, limit=6)
        if not groups:
            return f"⚠️ «{query}» bo'yicha hech qanday yetkazib beruvchida mahsulot topilmadi."

        lines: List[str] = [f"⚖️ YETKAZIB BERUVCHILAR SOLISHTIRMASI — «{query}»\n"]
        for idx, g in enumerate(groups, 1):
            lines.append(f"{idx}. {g['display_name']} (model: `{g['model_key']}`)")
            cheapest = g.get("cheapest_available")
            for o in g["offers"]:  # type: ignore[union-attr]
                is_best = cheapest is not None and o["source"] == cheapest["source"] and o["in_stock"]
                mark = "🏆 " if is_best else "   • "
                stk = f"{o['stock']} dona" if str(o["stock"]).isdigit() else (o["stock"] or "Bor")
                avail = "✅" if o["in_stock"] else "❌"
                lines.append(
                    f"{mark}[{o['source']}] Tannarx: ${o['cost_usd']:g} ({format_int(o['cost_uzs'])} so'm) | "
                    f"Sotuv: {o['price_formatted_uzs']} | {avail} {stk}"
                )
            if float(g["savings_usd"]) > 0:
                lines.append(f"   💡 Farq: ${g['savings_usd']:g} ({format_int(g['savings_uzs'])} so'm tejaladi)")
        return "\n".join(lines)

    def search_public(self, query: str, limit: int = 10) -> List[Dict[str, object]]:
        """Unified customer-safe product search for Website, ChatGPT, and Telegram (zero cost/supplier leaks)."""
        q = str(query or "").strip()
        if not q or q.startswith("."):
            return []
        max_out = max(1, min(int(limit or 10), 25))
        _, cat_hint, _, stripped = parse_component_line(q)
        alias_info = resolve_canonical_query_alias(stripped)
        if cat_hint is None and alias_info.get("category"):
            cat_hint = str(alias_info["category"])
        if alias_info.get("matched_alias"):
            cleaned = str(alias_info["canonical_query"])
            tokens = list(alias_info["search_tokens"])
        else:
            cleaned = self._extract_query(stripped)
            tokens = fuzzy_correct_tokens([w for w in cleaned.split() if len(w) >= 2])
            cleaned = " ".join(tokens)
        if not tokens:
            return []
        matches = self._search(cleaned, tokens, category_hint=cat_hint, is_desktop_build=False, limit=max_out)
        items: List[Dict[str, object]] = []
        for p in matches:
            sell_usd, sell_uzs = self.compute_unit_prices(p.price, p.currency, product=p, category=cat_hint or "")
            items.append(
                {
                    "name": strip_supplier_artifacts(p.name),
                    "price_usd": sell_usd,
                    "price_uzs": sell_uzs,
                    "price_formatted": self.format_money(sell_usd, sell_uzs, base_currency=p.currency),
                    "available": True,
                }
            )
        return items

    def find_smart_alternatives(
        self,
        query: str,
        category_hint: str = "",
        brand_hint: str = "",
        model_digits: str = "",
        limit: int = 4,
    ) -> List[Product]:
        """
        Zero-token smart fallback: find closest in-stock cheapest alternatives
        strictly matching category (and preferring same brand & closest model number).
        Never returns wrong-category products (e.g. never a motherboard/PC for a router query).
        """
        alias = resolve_canonical_query_alias(query)
        cat = (category_hint or str(alias.get("category") or "")).strip().lower()
        brand = (brand_hint or str(alias.get("brand") or "")).strip().lower()
        digits = (model_digits or str(alias.get("model_digits") or "")).strip()
        cleaned = self._extract_query(query)
        if not brand:
            for b in KNOWN_BRANDS:
                bl = b.lower()
                if bl in cleaned or re.sub(r"[^a-z0-9]", "", bl) in cleaned.split():
                    brand = bl
                    break

        pool = self.fresh_products()
        scored: List[Tuple[int, int, float, Product]] = []
        for p in pool:
            txt = p.name + " " + p.params
            low_txt = p.search_text
            if cat == "router":
                if not is_router_product(txt):
                    continue
            elif cat:
                if self._category_adjustment(p, cat, cleaned, False) < 0.9:
                    continue
            elif brand:
                if brand not in low_txt and re.sub(r"[^a-z0-9]", "", brand) not in p.compact_text:
                    continue
            else:
                continue

            same_brand = 0 if (brand and (brand in low_txt or re.sub(r"[^a-z0-9]", "", brand) in p.compact_text)) else 1

            # Proximity by model number (e.g. TL-WR841N is distance 1 from 840!)
            num_dist = 9999
            if digits and digits.isdigit():
                target_n = int(digits)
                for m_n in re.finditer(r"(?:^|[^0-9])(\d{3,4})(?:$|[^0-9])", p.name):
                    cand_n = int(m_n.group(1))
                    d = abs(cand_n - target_n)
                    if d < num_dist:
                        num_dist = d

            _, sell_uzs = self.compute_unit_prices(p.price, p.currency, product=p, category=cat)
            scored.append((same_brand, 0 if num_dist <= 20 else (1 if num_dist <= 100 else 2), float(sell_uzs), p))

        if not scored:
            return []

        scored.sort(key=lambda x: (x[0], x[1], x[2]))
        out: List[Product] = []
        seen_models = set()
        seen_names = set()
        for _sb, _nd, _pr, prod in scored:
            mk = prod.model_key or normalize_key(prod.name)[:40]
            nk = normalize_key(prod.name)[:40]
            if mk in seen_models or nk in seen_names:
                continue
            seen_models.add(mk)
            seen_names.add(nk)
            out.append(prod)
            if len(out) >= max(1, limit):
                break
        return out

    def format_not_found_reply(
        self,
        raw_query: str,
        alternatives: List[Product],
        canonical_label: str = "",
    ) -> str:
        target = (canonical_label or raw_query).strip()
        lines = [f"Assalomu alaykum!\n\n«{target}» katalogda topilmadi."]
        filtered: List[Product] = []
        if alternatives:
            q_low = f"{raw_query} {canonical_label}".lower()
            q_ddr = set(re.findall(r"\bddr[345]\b", q_low))
            q_router = is_router_product(q_low) or bool(re.search(r"\b(router|роутер|wifi|wi-fi)\b", q_low))
            q_ram = bool(q_ddr) or bool(re.search(r"\b(ram|озу|operativka|dimm|sodimm)\b", q_low))
            for item in alternatives:
                item_low = f"{item.name} {item.params}".lower()
                if q_ddr:
                    item_ddr = set(re.findall(r"\bddr[345]\b", item_low))
                    if item_ddr and not (item_ddr & q_ddr):
                        continue
                    if not item_ddr and not re.search(r"\b(ram|озу|operativka|dimm|sodimm)\b", item_low):
                        continue
                elif q_ram and not re.search(r"\b(ddr[345]|ram|озу|operativka|dimm|sodimm)\b", item_low):
                    continue
                if q_router and not is_router_product(item_low):
                    continue
                filtered.append(item)
        if filtered:
            lines.append("Mavjud yaqin analog (aynan so'ralgan model emas):")
            for item in filtered:
                _, sell_uzs = self.compute_unit_prices(item.price, item.currency, product=item)
                lines.append(f"{strip_supplier_artifacts(item.name)} — {format_int(sell_uzs)} so'm")
        return "\n".join(lines)

    def _quote_product_list(self, items: List[str]) -> Dict[str, object]:
        def terms(value: str) -> set:
            value = value.casefold().replace("×", "x").replace("х", "x")
            value = re.sub(r"(\d)\s*x\s*(?=\d)", r"\1x", value)
            value = re.sub(r"(\d)\s+(gb|tb|hz|mhz)\b", r"\1\2", value)
            return set(re.findall(r"[^\W_]+", value))

        products = [(p, terms(" ".join([p.brand, p.model, p.name, p.params])))
                    for p in self.fresh_products()]
        lines = ["Assalomu alaykum!", ""]
        found = 0
        for i, item in enumerate(items, 1):
            required = terms(item)
            matches = [p for p, fields in products if required and required <= fields]
            if matches:
                price = min(self.compute_unit_prices(p.price, p.currency, product=p)[1]
                            for p in matches)
                result = f"{format_int(price)} so'm"
                found += 1
            else:
                result = "Aniq mos mahsulot topilmadi"
            lines.append(f"{i}. {item} — {result}")
        return {"should_reply": True, "reason": "product_list", "matches_count": found,
                "not_found": not found, "alternatives": [], "alternatives_count": 0,
                "reply": "\n".join(lines)}

    def prefilter_candidates(self, query: str, limit: int = 8) -> List[Dict[str, Any]]:
        """
        V5 AI Context Minimizer:
        Returns AT MOST 5-10 locally pre-filtered, customer-safe candidate items so
        we NEVER send the entire product database to an AI model.
        """
        max_out = max(5, min(int(limit or 8), 10))
        _, cat_hint, _, stripped = parse_component_line(query)
        cleaned = self._extract_query(stripped)
        tokens = fuzzy_correct_tokens([w for w in cleaned.split() if len(w) >= 2])
        cleaned = " ".join(tokens)

        prods: List[Product] = []
        if tokens:
            prods = self._search(cleaned, tokens, category_hint=cat_hint, is_desktop_build=False, limit=max_out)

        # If exact search was too narrow (e.g., discontinued model for analog), pull same-category candidates locally
        if len(prods) < 5:
            try:
                from miniapp_db import classify_product

                inferred_cat = cat_hint or classify_product(query)
                seen_names = {normalize_key(p.name)[:40] for p in prods}
                if inferred_cat and inferred_cat != "other":
                    cat_items = []
                    for p in self.fresh_products():
                        if classify_product(p.name, p.params, p.brand) == inferred_cat:
                            nk = normalize_key(p.name)[:40]
                            if nk not in seen_names:
                                seen_names.add(nk)
                                cat_items.append(p)
                    # Sort by fuzzy similarity to query if RapidFuzz is available, else price
                    if HAS_RAPIDFUZZ and cleaned:
                        cat_items.sort(key=lambda x: -rf_fuzz.token_set_ratio(cleaned, x.search_text))
                    else:
                        cat_items.sort(key=lambda x: x.price)
                    prods.extend(cat_items[: max_out - len(prods)])
            except Exception:
                pass

        out: List[Dict[str, Any]] = []
        for idx, p in enumerate(prods[:max_out], 1):
            s_usd, s_uzs = self.compute_unit_prices(p.price, p.currency, product=p, category=cat_hint or "")
            out.append(
                {
                    "id": idx,
                    "name": strip_supplier_artifacts(p.name),
                    "price_usd": s_usd,
                    "price_uzs": s_uzs,
                    "stock": "Bor",
                    "category": cat_hint or "",
                    "_product": p,
                }
            )
        return out

    def find_technical_analogs(
        self,
        target_query: str,
        limit: int = 5,
    ) -> Dict[str, Any]:
        """
        Deterministic Technical Analog Engine (Level 0 + Smart Analog Cache):
          1. Checks SQLite analog_cache first (instant, 0 AI tokens).
          2. Extracts category + specs (socket, RAM DDR, capacity GB, wattage, VRAM, perf tier).
          3. Scores fresh in-stock catalog items in the same category by technical compatibility & tier.
          4. Caches high-confidence results; returns low-confidence flag + top 8 candidates if Level 2 AI is needed.
        """
        from miniapp_db import classify_product, extract_specs
        from smart_cache import sha256_text

        sig = sha256_text(f"analog|{normalize_key(target_query)}")[:24]
        if self.cache_store is not None:
            cached = self.cache_store.get_analog_cache(sig)
            if cached is not None:
                return {
                    "target_name": cached["target_name"],
                    "analogs": cached["analogs"],
                    "confidence": 1.0,
                    "needs_ai": False,
                    "cache_hit": True,
                    "provider": cached.get("provider", "analog_cache"),
                    "candidates": cached["analogs"][:8],
                }

        _, cat_hint, _, stripped = parse_component_line(target_query)
        cleaned = self._extract_query(stripped)
        tokens = fuzzy_correct_tokens([w for w in cleaned.split() if len(w) >= 2])
        cleaned_corr = " ".join(tokens)

        direct = self._search(cleaned_corr, tokens, category_hint=cat_hint, limit=3) if tokens else []
        target_prod = direct[0] if direct else None
        target_name = strip_supplier_artifacts(target_prod.name) if target_prod else stripped.strip()
        target_cat = classify_product(target_name)
        if target_cat == "other" and cat_hint:
            target_cat = cat_hint
        target_specs = extract_specs(target_name, target_cat)
        target_usd = (
            self.compute_unit_prices(target_prod.price, target_prod.currency, product=target_prod)[0]
            if target_prod is not None
            else 0.0
        )

        # Extract numeric capacity / wattage / vram / hz from target string if not in target_specs
        low_t = target_name.lower()
        m_gb = re.search(r"\b(\d{1,4})\s*(gb|tb)\b", low_t)
        target_gb = int(m_gb.group(1)) * (1000 if m_gb.group(2) == "tb" else 1) if m_gb else int(target_specs.get("capacity_gb") or 0)
        m_w = re.search(r"\b(\d{3,4})\s*w\b", low_t)
        target_w = int(m_w.group(1)) if m_w else int(target_specs.get("watts") or 0)

        scored_analogs: List[Tuple[float, Product, str]] = []
        target_nk = normalize_key(target_name)[:40]

        for p in self.fresh_products():
            p_nk = normalize_key(p.name)[:40]
            if p_nk == target_nk:
                continue
            p_cat = classify_product(p.name, p.params, p.brand)
            if target_cat != "other" and p_cat != target_cat:
                continue

            p_specs = extract_specs(p.name, p_cat, p.params)
            score = 0.0
            reasons: List[str] = []

            if p_cat == target_cat and target_cat != "other":
                score += 0.35

            # Socket compatibility (CPU / MB)
            if target_specs.get("socket"):
                if p_specs.get("socket") == target_specs.get("socket"):
                    score += 0.35
                    reasons.append(f"{p_specs['socket']} soket")
                else:
                    score -= 0.40

            # RAM DDR generation (RAM / MB)
            if target_specs.get("ram_type"):
                if p_specs.get("ram_type") == target_specs.get("ram_type"):
                    score += 0.30
                    reasons.append(str(p_specs["ram_type"]))
                else:
                    score -= 0.45

            # Capacity similarity (RAM / SSD / GPU VRAM)
            p_gb = int(p_specs.get("capacity_gb") or p_specs.get("vram_gb") or 0)
            if target_gb > 0 and p_gb > 0:
                ratio = min(target_gb, p_gb) / max(target_gb, p_gb)
                if ratio >= 0.9:
                    score += 0.25
                    reasons.append(f"{p_gb}GB")
                elif ratio >= 0.5:
                    score += 0.10

            # PSU wattage similarity
            p_w = int(p_specs.get("watts") or 0)
            if target_w > 0 and p_w > 0:
                if p_w >= target_w and p_w <= target_w + 150:
                    score += 0.30
                    reasons.append(f"{p_w}W")
                elif abs(p_w - target_w) <= 100:
                    score += 0.15

            # Tier / performance proximity
            t_tier = float(target_specs.get("tier") or 0)
            p_tier = float(p_specs.get("tier") or 0)
            if t_tier > 0 and p_tier > 0:
                diff = abs(t_tier - p_tier)
                if diff <= 12:
                    score += 0.25
                    reasons.append("teng quvvatli")
                elif diff <= 25:
                    score += 0.12

            # Price proximity if target product exists in catalog
            p_usd, _ = self.compute_unit_prices(p.price, p.currency, product=p)
            if target_usd > 0 and p_usd > 0:
                pr_diff = abs(p_usd - target_usd) / target_usd
                if pr_diff <= 0.20:
                    score += 0.15
                elif pr_diff <= 0.40:
                    score += 0.08

            if HAS_RAPIDFUZZ and score > 0:
                score += (rf_fuzz.token_set_ratio(low_t, p.search_text) / 100.0) * 0.12

            if score >= 0.45:
                scored_analogs.append((min(1.0, score), p, ", ".join(reasons) or "mos texnik sinf"))

        scored_analogs.sort(key=lambda x: (-x[0], SUPPLIER_PRIORITY.get(x[1].source.lower(), 5), x[1].price))

        analogs_out: List[Dict[str, Any]] = []
        seen_k = set()
        for sc, prod, reason in scored_analogs:
            dk = normalize_key(prod.name)[:40]
            if dk in seen_k:
                continue
            seen_k.add(dk)
            s_usd, s_uzs = self.compute_unit_prices(prod.price, prod.currency, product=prod)
            analogs_out.append(
                {
                    "id": len(analogs_out) + 1,
                    "name": strip_supplier_artifacts(prod.name),
                    "category": target_cat,
                    "price_usd": s_usd,
                    "price_uzs": s_uzs,
                    "stock": "Bor",
                    "score": round(sc, 2),
                    "reason": reason,
                }
            )
            if len(analogs_out) >= max(limit, 8):
                break

        top_conf = analogs_out[0]["score"] if analogs_out else 0.0
        needs_ai = top_conf < 0.62 or len(analogs_out) == 0

        if not needs_ai and self.cache_store is not None and analogs_out:
            self.cache_store.set_analog_cache(sig, target_name, analogs_out[:limit], provider="local_rules")

        return {
            "target_name": target_name,
            "category": target_cat,
            "analogs": analogs_out[:limit],
            "candidates": analogs_out[:8] if analogs_out else [
                {k: v for k, v in c.items() if k != "_product"}
                for c in self.prefilter_candidates(target_query, limit=8)
            ],
            "confidence": top_conf,
            "needs_ai": needs_ai,
            "cache_hit": False,
            "provider": "local_rules",
        }

    def handle_analog_query(
        self,
        target_query: str,
        include_admin: bool = False,
        ai_selected_ids: Optional[List[int]] = None,
        ai_note: str = "",
        provider: str = "local_rules",
    ) -> Optional[Dict[str, object]]:
        """Format technical analog results in a clean UZS-only table (0 AI tokens when rules/cache hit)."""
        from exporters import format_uzs_table
        from smart_cache import sha256_text

        data = self.find_technical_analogs(target_query, limit=5)
        analogs = list(data.get("analogs") or [])

        # If Level 2 AI selected specific candidate IDs from the top 5-10 pre-filtered list
        if ai_selected_ids and data.get("candidates"):
            by_id = {int(c["id"]): c for c in data["candidates"] if "id" in c}
            picked = [by_id[i] for i in ai_selected_ids if i in by_id]
            if picked:
                analogs = picked
                sig = sha256_text(f"analog|{normalize_key(target_query)}")[:24]
                if self.cache_store is not None:
                    self.cache_store.set_analog_cache(sig, data["target_name"], analogs, provider=provider)

        if not analogs:
            return None

        rows = [
            {
                "slot": str(a.get("category") or "Analog"),
                "name": str(a["name"]),
                "qty": 1,
                "unit_uzs": int(a["price_uzs"]),
                "total_uzs": int(a["price_uzs"]),
            }
            for a in analogs[:5]
        ]
        reasons_txt = "\n".join(
            f"• {a['name']} — {a.get('reason') or 'mos texnik analog'}"
            for a in analogs[:5]
        )
        footer = f"🔧 Texnik moslik:\n{reasons_txt}"
        if ai_note:
            footer += f"\n💡 Izoh: {ai_note}"
        reply = format_uzs_table(
            rows,
            title=f"«{data['target_name']}» uchun texnik analoglar (so'mda)",
            footer=footer,
            show_total=False,
        )
        return {
            "should_reply": True,
            "is_analog": True,
            "matches_count": len(rows),
            "cache_hit": bool(data.get("cache_hit", False)),
            "analog_confidence": float(data.get("confidence", 0.0)),
            "analogs": analogs[:5],
            "reply": reply,
        }

    def handle_compare_query(
        self,
        targets: List[str],
        include_admin: bool = False,
    ) -> Optional[Dict[str, object]]:
        """Compare 2-4 products locally in UZS (Level 0, 0 AI tokens!)."""
        from exporters import format_compare_table

        found: List[Tuple[Product, Dict[str, Any]]] = []
        for tq in targets[:4]:
            _, cat_hint, _, stripped = parse_component_line(tq)
            cleaned = self._extract_query(stripped)
            tokens = fuzzy_correct_tokens([w for w in cleaned.split() if len(w) >= 2])
            if not tokens:
                continue
            matches = self._search(" ".join(tokens), tokens, category_hint=cat_hint, limit=1)
            if matches:
                p = matches[0]
                s_usd, s_uzs = self.compute_unit_prices(p.price, p.currency, product=p, category=cat_hint or "")
                found.append(
                    (
                        p,
                        {
                            "name": strip_supplier_artifacts(p.name),
                            "price_usd": s_usd,
                            "price_uzs": s_uzs,
                            "stock": "Bor",
                        },
                    )
                )
        if len(found) < 2:
            return None

        reply = format_compare_table([it for _, it in found])
        res: Dict[str, object] = {
            "should_reply": True,
            "is_compare": True,
            "matches_count": len(found),
            "items": [it for _, it in found],
            "reply": reply,
        }
        if include_admin:
            res["admin_reply"] = self._format_admin_items([(1, p) for p, _ in found], title="Narxlarni solishtirish")
        return res

    def get_session_export_rows(self, session_id: str) -> List[Dict[str, Any]]:
        """Extract customer-safe UZS rows from the active session for zero-AI Excel/PDF export."""
        from pc_builder import PCBuildResult, SLOT_LABELS_UZ

        sess = self.chat_sessions.get(str(session_id or ""))
        if isinstance(sess, PCBuildResult):
            return [
                {
                    "slot": SLOT_LABELS_UZ.get(slot, slot.upper()),
                    "name": strip_supplier_artifacts(part.product.name),
                    "qty": qty,
                    "unit_uzs": int(part.sell_uzs),
                    "total_uzs": int(part.sell_uzs * qty),
                }
                for slot, part, qty in sess.parts
            ]
        if isinstance(sess, list) and sess:
            rows: List[Dict[str, Any]] = []
            for qty, prod in sess:
                _, u_uzs = self.compute_unit_prices(prod.price, prod.currency, product=prod)
                rows.append(
                    {
                        "slot": "Mahsulot",
                        "name": strip_supplier_artifacts(prod.name),
                        "qty": int(qty),
                        "unit_uzs": int(u_uzs),
                        "total_uzs": int(u_uzs * int(qty)),
                    }
                )
            return rows
        return []

    def _resolve_margin(self, product: Optional[Product] = None, category: str = "") -> Tuple[str, float]:
        """Resolve effective (mode, value): product-specific override -> category override -> global."""
        if self.product_margins:
            if product is not None:
                for key, cfg in self.product_margins.items():
                    norm_k = normalize_key(key)
                    if norm_k and (norm_k in product.compact_text or key.lower() in product.search_text):
                        return str(cfg.get("mode", "percent")), float(cfg.get("value", 0.0))
            if category:
                cat_cfg = self.product_margins.get(category.lower())
                if cat_cfg:
                    return str(cat_cfg.get("mode", "percent")), float(cat_cfg.get("value", 0.0))
        if self.markup_mode == "fixed":
            return "fixed", self.markup_fixed_usd
        return "percent", self.markup_percent

    def compute_unit_prices(
        self,
        base_price: float,
        currency: str,
        product: Optional[Product] = None,
        category: str = "",
    ) -> Tuple[float, int]:
        """Return exact customer-facing (final_usd, final_uzs) supporting % and fixed $ markups + overrides."""
        mode, val = self._resolve_margin(product=product, category=category)
        cur = currency.upper()

        if mode == "fixed":
            if cur == "UZS":
                final_uzs = round_to_thousand(base_price + val * self.usd_rate)
                approx_usd = float(math.ceil(round(final_uzs / self.usd_rate, 6)))
                return approx_usd, final_uzs
            raw_usd = round(base_price + val, 6)
            final_usd = math.ceil(round(raw_usd * 2.0, 6)) / 2.0 if raw_usd < 20 else float(math.ceil(raw_usd))
            final_uzs = round_to_thousand(final_usd * self.usd_rate)
            return final_usd, final_uzs

        # Percentage mode
        mult = 1.0 + (val / 100.0)
        if cur == "UZS":
            final_uzs = round_to_thousand(base_price * mult)
            approx_usd = float(math.ceil(round(final_uzs / self.usd_rate, 6)))
            return approx_usd, final_uzs

        raw_usd = round(base_price * mult, 6)
        final_usd = math.ceil(round(raw_usd * 2.0, 6)) / 2.0 if raw_usd < 20 else float(math.ceil(raw_usd))
        final_uzs = round_to_thousand(final_usd * self.usd_rate)
        return final_usd, final_uzs

    def format_money(self, usd_amount: float, uzs_amount: int, base_currency: str = "USD") -> str:
        mode = self.currency_display.lower()
        usd_label = f"${format_int(usd_amount)}" if float(usd_amount).is_integer() else f"${usd_amount:.1f}"
        uzs_label = f"{format_int(uzs_amount)} so'm"

        if mode == "usd":
            return usd_label
        if mode == "uzs":
            return uzs_label
        if base_currency.upper() == "UZS":
            return f"{uzs_label} (≈ {usd_label})"
        return f"{usd_label} (≈ {uzs_label})"

    def format_final_price(self, base_price: float, currency: str, product: Optional[Product] = None) -> str:
        final_usd, final_uzs = self.compute_unit_prices(base_price, currency, product=product)
        return self.format_money(final_usd, final_uzs, base_currency=currency)

    def _format_customer_reply(self, matches: List[Product], qty: int = 1, category: str = "") -> str:
        lines: List[str] = []
        if len(matches) == 1:
            lines.append("Assalomu alaykum! Mana so'ralgan mahsulot narxi:\n")
        else:
            lines.append("Assalomu alaykum! Mana mos variantlar va narxlar:\n")

        for idx, item in enumerate(matches, 1):
            clean_title = strip_supplier_artifacts(item.name)
            unit_usd, unit_uzs = self.compute_unit_prices(item.price, item.currency, product=item, category=category)
            price_str = self.format_money(unit_usd, unit_uzs, base_currency=item.currency)
            prefix = f"{idx}. " if len(matches) > 1 else "• "
            lines.append(f"{prefix}{clean_title}")
            if qty > 1:
                tot_str = self.format_money(unit_usd * qty, unit_uzs * qty, base_currency=item.currency)
                lines.append(f"   💰 Narxi: {price_str} ({qty} dona = {tot_str})")
            else:
                lines.append(f"   💰 Narxi: {price_str}")
            st_raw = str(item.stock or "").strip()
            if st_raw.isdigit() and int(st_raw) > 0:
                lines.append("   ✅ Mavjud")

        lines.append("\nBuyurtma berish yoki qo'shimcha ma'lumot uchun yozishingiz mumkin.")
        return "\n".join(lines)

    def _format_config_reply(
        self,
        matched_rows: List[Tuple[int, Product, str]],
        unmatched_labels: List[str],
    ) -> str:
        lines: List[str] = ["Assalomu alaykum! Mana so'ralgan konfiguratsiya bo'yicha hisob-kitob:\n"]
        total_usd = 0.0
        total_uzs = 0

        for idx, (qty, prod, _raw) in enumerate(matched_rows, 1):
            clean_title = strip_supplier_artifacts(prod.name)
            unit_usd, unit_uzs = self.compute_unit_prices(prod.price, prod.currency, product=prod)
            line_usd = unit_usd * qty
            line_uzs = unit_uzs * qty
            total_usd += line_usd
            total_uzs += line_uzs

            qty_prefix = f"{qty}× " if qty > 1 else ""
            lines.append(f"{idx}. {qty_prefix}{clean_title}")
            if qty > 1:
                unit_str = self.format_money(unit_usd, unit_uzs, base_currency=prod.currency)
                line_str = self.format_money(line_usd, line_uzs, base_currency=prod.currency)
                lines.append(f"   💰 {qty} × {unit_str} = {line_str}")
            else:
                lines.append(f"   💰 {self.format_money(unit_usd, unit_uzs, base_currency=prod.currency)}")

        lines.append("\n━━━━━━━━━━━━━━")
        total_str = self.format_money(total_usd, total_uzs, base_currency="USD")
        if unmatched_labels:
            lines.append(f"🧮 Topilganlar jami: {total_str}")
            lines.append("❓ Aniqlashtiriladi (bazada topilmadi):")
            for lbl in unmatched_labels:
                lines.append(f"   • {lbl}")
        else:
            lines.append(f"🧮 Jami: {total_str}")
            lines.append("✅ Barcha qismlar mavjud")

        lines.append("\nBuyurtma berish yoki qo'shimcha ma'lumot uchun yozishingiz mumkin.")
        return "\n".join(lines)

    def _format_admin_items(
        self,
        rows: List[Tuple[int, Product]],
        title: str = "Admin hisoboti",
        sum_total: bool = False,
        category: str = "",
    ) -> str:
        lines: List[str] = [f"🔐 ADMIN HISOBOTI — {title}\n"]
        tot_cost_usd = 0.0
        tot_cost_uzs = 0
        tot_sell_usd = 0.0
        tot_sell_uzs = 0

        for idx, (qty, p) in enumerate(rows, 1):
            if p.currency.upper() == "UZS":
                cost_uzs = int(round(p.price))
                cost_usd = round(p.price / self.usd_rate, 2)
            else:
                cost_usd = round(p.price, 2)
                cost_uzs = int(round(p.price * self.usd_rate))

            sell_usd, sell_uzs = self.compute_unit_prices(p.price, p.currency, product=p, category=category)
            c_usd_tot = round(cost_usd * qty, 2)
            c_uzs_tot = cost_uzs * qty
            s_usd_tot = round(sell_usd * qty, 2)
            s_uzs_tot = sell_uzs * qty
            pr_usd = round(s_usd_tot - c_usd_tot, 2)
            pr_uzs = s_uzs_tot - c_uzs_tot

            tot_cost_usd += c_usd_tot
            tot_cost_uzs += c_uzs_tot
            tot_sell_usd += s_usd_tot
            tot_sell_uzs += s_uzs_tot

            stock_str = f"{p.stock} dona" if str(p.stock).isdigit() else (p.stock or "Bor")
            qty_lbl = f"{qty}× " if qty > 1 else ""
            c_lbl = f"${format_int(c_usd_tot)}" if abs(c_usd_tot - round(c_usd_tot)) < 0.05 else f"${c_usd_tot:.1f}"
            s_lbl = f"${format_int(s_usd_tot)}" if abs(s_usd_tot - round(s_usd_tot)) < 0.05 else f"${s_usd_tot:.1f}"
            p_lbl = f"${format_int(pr_usd)}" if abs(pr_usd - round(pr_usd)) < 0.05 else f"${pr_usd:.1f}"
            lines.append(f"{idx}. [{p.source} | Ostatka: {stock_str} | Sana: {p.date or 'nomaʼlum'}] {qty_lbl}{p.name}")
            lines.append(
                f"   Tannarx: {c_lbl} | Sotuv: {s_lbl} ({format_int(s_uzs_tot)} so'm) | Foyda: +{p_lbl} (+{format_int(pr_uzs)} so'm)"
            )
            if p.model_key:
                cmp_groups = self.compare_suppliers(model_key=p.model_key, only_in_stock=True, only_duplicates=True, limit=1)
                if cmp_groups:
                    offers = cmp_groups[0]["offers"]
                    cmp_str = " | ".join(f"{o['source']} ${o['cost_usd']:g}" for o in offers)  # type: ignore[union-attr]
                    best_o = cmp_groups[0]["cheapest_available"]
                    best_lbl = f" → Eng arzon: {best_o['source']} (${best_o['cost_usd']:g})" if isinstance(best_o, dict) else ""
                    lines.append(f"   ⚖️ Solishtirma: {cmp_str}{best_lbl}")

        if sum_total and rows:
            tot_pr_usd = round(tot_sell_usd - tot_cost_usd, 2)
            tot_pr_uzs = tot_sell_uzs - tot_cost_uzs
            margin = (tot_pr_usd / tot_cost_usd * 100.0) if tot_cost_usd > 0 else 0.0
            lines.append("\n━━━━━━━━━━━━━━")
            lines.append(f"📦 Jami tannarx: ${format_int(tot_cost_usd)} ({format_int(tot_cost_uzs)} so'm)")
            lines.append(f"💰 Jami sotuv:   ${format_int(tot_sell_usd)} ({format_int(tot_sell_uzs)} so'm)")
            lines.append(f"📈 Sof foyda:    +${format_int(tot_pr_usd)} (+{format_int(tot_pr_uzs)} so'm | {margin:.1f}%)")

        warns = self.stale_warnings()
        if warns:
            lines.append("\n⚠️ Eskirgan baza: " + "; ".join(warns))
        return "\n".join(lines)


def format_freshness_lines(cat_store: CatalogStore) -> str:
    rep = cat_store.freshness_report()
    labels = {"delcom": "Delcom", "age_xlsx": "Age Excel", "age_tg": "Age Kanal", "unidis": "Unidis", "fortpro": "FortPro", "r23": "R23", "darian": "Darian E153"}
    icons = {"FRESH": "🟢", "OK": "🟢", "WARN": "🟡", "STALE": "🔴", "EMPTY": "⚪"}
    lines: List[str] = []
    for key in ("delcom", "age_xlsx", "age_tg", "unidis", "fortpro", "r23", "darian"):
        info = rep[key]
        ico = icons.get(str(info["status"]), "⚪")
        age_str = f", {info['age_days']} kun" if info["age_days"] is not None else ""
        lines.append(f"   • {ico} {labels[key]}: {info['count']} ta ({info['latest_date']}{age_str})")
    return "\n".join(lines)


def format_profit_report(cat_store: CatalogStore, day_str: Optional[str] = None) -> str:
    p = cat_store.get_profit_summary(day_str=day_str)
    return (
        f"📊 POTENSIAL FOYDA HISOBOTI ({p['date']})\n"
        f"🧾 Hisoblangan takliflar: {p['quotes_count']} ta\n"
        f"💰 Jami tannarx: ${format_int(p['cost_usd'])} ({format_int(p['cost_uzs'])} so'm)\n"
        f"💵 Jami sotuv: ${format_int(p['sell_usd'])} ({format_int(p['sell_uzs'])} so'm)\n"
        f"📈 Potensial sof foyda: ${format_int(p['profit_usd'])} ({format_int(p['profit_uzs'])} so'm)\n"
        f"📐 O'rtacha ustama: {p['avg_margin_pct']}%"
    )


def apply_admin_setting_command(text: str, cat_store: CatalogStore) -> Optional[str]:
    """
    Execute synchronous Saved Messages admin commands (.rate, .margin, .profit, .ustama, .kurs, .valyuta, .fresh, .compare, .cheapest).
    Must ONLY be invoked for verified owner messages in Saved Messages — never for incoming customer DMs!
    """
    raw = text.strip()
    low = raw.lower()

    if low in (".rate", ".kurs"):
        return f"💵 Joriy dollar kursi: {format_int(cat_store.usd_rate)} so'm"
    if low.startswith(".rate ") or low.startswith(".kurs "):
        arg = raw.split(None, 1)[1].strip()
        try:
            val = float(arg.replace(" ", "").replace(",", ".").replace("so'm", "").replace("uzs", "").strip())
            if 1000 <= val <= 100000:
                cat_store.usd_rate = val
                cat_store.save_state()
                return f"✅ Yangi dollar kursi saqlandi: {format_int(val)} so'm"
        except Exception:
            pass
        return "⚠️ Format: `.rate 12250` (yoki `.rate` — joriy kursni ko'rish)"

    if low == ".margin":
        return (
            f"💰 Joriy ustama: {cat_store.margin_summary_str()}\n\n"
            "Boshqarish buyruqlari:\n"
            "• `.margin 10%` — umumiy foizli ustama\n"
            "• `.margin 20$` — umumiy belgilangan ($)\n"
            "• `.margin rtx 5060 35$` — aniq mahsulotga ustama\n"
            "• `.margin gpu 8%` — kategoriya ustamasi (`cpu`, `gpu`, `ram`, `ssd`, `mb`, `monitor`)\n"
            "• `.margin clear <nomi|all>` — alohida ustamani o'chirish"
        )
    if low.startswith(".margin "):
        arg = raw[8:].strip()
        arg_low = arg.lower()

        if arg_low in ("clear all", "reset"):
            cat_store.product_margins = {}
            cat_store.save_state()
            return f"✅ Barcha alohida mahsulot ustamalari tozalandi. Joriy umumiy ustama: {cat_store.margin_summary_str()}"

        if arg_low.startswith("clear "):
            key = arg[6:].strip().lower()
            if key in cat_store.product_margins:
                del cat_store.product_margins[key]
                cat_store.save_state()
                return f"✅ `{key}` uchun alohida ustama o'chirildi. Joriy: {cat_store.margin_summary_str()}"
            return f"⚠️ `{key}` nomli alohida ustama topilmadi."

        m_pct = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*%", arg)
        if m_pct:
            val = float(m_pct.group(1).replace(",", "."))
            if 0 <= val <= 300:
                cat_store.markup_mode = "percent"
                cat_store.markup_percent = val
                cat_store.save_state()
                return f"✅ Umumiy foizli ustama saqlandi: {val:g}% (Joriy: {cat_store.margin_summary_str()})"

        m_usd = re.fullmatch(r"(?:\$\s*(\d+(?:[.,]\d+)?)|(\d+(?:[.,]\d+)?)\s*\$)", arg)
        if m_usd:
            val = float((m_usd.group(1) or m_usd.group(2)).replace(",", "."))
            if 0 <= val <= 5000:
                cat_store.markup_mode = "fixed"
                cat_store.markup_fixed_usd = val
                cat_store.save_state()
                return f"✅ Umumiy belgilangan ustama saqlandi: ${val:g} (Joriy: {cat_store.margin_summary_str()})"

        m_ov = re.match(r"^(.+?)\s+(?:(\$\s*\d+(?:[.,]\d+)?)|(\d+(?:[.,]\d+)?\s*\$)|(\d+(?:[.,]\d+)?\s*%))$", arg)
        if m_ov:
            key = re.sub(r"\s+", " ", m_ov.group(1)).strip().lower()
            if m_ov.group(4):
                val = float(m_ov.group(4).replace("%", "").replace(",", ".").strip())
                if 0 <= val <= 300 and key:
                    cat_store.product_margins[key] = {"mode": "percent", "value": val}
                    cat_store.save_state()
                    return f"✅ `{key}` uchun alohida ustama saqlandi: {val:g}%\nJoriy: {cat_store.margin_summary_str()}"
            else:
                num_str = (m_ov.group(2) or m_ov.group(3) or "").replace("$", "").replace(",", ".").strip()
                val = float(num_str)
                if 0 <= val <= 5000 and key:
                    cat_store.product_margins[key] = {"mode": "fixed", "value": val}
                    cat_store.save_state()
                    return f"✅ `{key}` uchun alohida ustama saqlandi: ${val:g}\nJoriy: {cat_store.margin_summary_str()}"

        return "⚠️ Format: `.margin 10%`, `.margin 20$`, `.margin rtx 5060 35$`, `.margin gpu 8%`, `.margin clear all`"

    if low.startswith(".ustama "):
        try:
            val = float(raw.split(None, 1)[1].replace("%", "").replace(",", "."))
            if 0 <= val <= 300:
                cat_store.markup_mode = "percent"
                cat_store.markup_percent = val
                cat_store.save_state()
                return f"✅ Yangi foizli ustama saqlandi: {val:g}%"
        except Exception:
            pass
        return "⚠️ Format: `.ustama 12` yoki `.margin 12%`"

    if low in (".profit", ".profit today"):
        return format_profit_report(cat_store)
    if low.startswith(".profit "):
        arg = raw.split(None, 1)[1].strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", arg):
            return format_profit_report(cat_store, day_str=arg)
        return "⚠️ Format: `.profit today` yoki `.profit 2026-12-23`"

    if low in (".fresh", ".freshness"):
        warns = cat_store.stale_warnings()
        w_txt = ("\n⚠️ Ogohlantirishlar:\n" + "\n".join(f"• {w}" for w in warns)) if warns else "\n✅ Barcha bazalar dolzarb."
        return f"📅 BAZA YANGILIK HOLATI:\n{format_freshness_lines(cat_store)}{w_txt}"

    if low.startswith((".compare ", ".solishtir ", ".cheapest ", ".arzon ")):
        q = raw.split(None, 1)[1].strip()
        if q:
            return cat_store.format_supplier_comparison(q)
        return "⚠️ Format: `.compare i5 12400f` yoki `.arzon RTX 5060`"

    if low.startswith(".valyuta "):
        mode = raw.split(None, 1)[1].strip()
        if mode.lower() in ("usd", "uzs", "ikkalasi"):
            cat_store.currency_display = mode.capitalize() if mode.lower() == "ikkalasi" else mode.upper()
            cat_store.save_state()
            return f"✅ Valyuta ko'rsatish: {cat_store.currency_display}"
        return "⚠️ Variantlar: `.valyuta usd`, `.valyuta uzs`, `.valyuta ikkalasi`"

    return None



