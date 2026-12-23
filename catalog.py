"""
Catalog parsing, indexing, search, PC configuration quote calculator, and
customer-facing markup pricing engine.
Supports:
  1. Telegram @delcomuz channel posts
  2. Age Computers Excel ("Price of Age Computers.xlsx") + @agecomputer posts
  3. FortPro Gmail stock CSVs (both USD and UZS, cp1251, semicolon-delimited)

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
from typing import Dict, List, Optional, Tuple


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
    source: str    # "Delcom", "Age Computers", "FortPro"
    price_type: str
    date: str
    source_url: str
    search_text: str = ""
    compact_text: str = ""
    compact_model: str = ""

    def __post_init__(self) -> None:
        combined = " ".join([self.sku, self.name, self.brand, self.model, self.params]).lower()
        self.search_text = combined
        self.compact_text = re.sub(r"[^a-z0-9а-яё]", "", combined, flags=re.I)
        self.compact_model = re.sub(r"[^a-z0-9а-яё]", "", (self.sku or self.model).lower(), flags=re.I)


SUPPLIER_PRIORITY = {
    "delcom": 1,
    "age computers": 2,
    "fortpro": 3,
}

KNOWN_BRANDS = [
    "ASUS", "MSI", "Gigabyte", "Intel", "AMD", "NVIDIA", "Zotac", "Palit", "Deepcool",
    "Lian Li", "Edifier", "Audio-Technica", "Koss", "Fenda", "Apple", "Lenovo", "HP",
    "HyperX", "Logitech", "A4Tech", "Redragon", "Aula", "Defender", "Genius", "Gembird",
    "Thermaltake", "CoolerMaster", "Montech", "FSP", "Jonsbo", "DXRacer", "Sharkoon",
    "Gamdias", "TRYX", "ID Cooling", "Maxsun", "Acer", "Dell", "Samsung", "LG", "BenQ",
    "Huawei", "Fujitsu", "TP-Link", "MikroTik", "Cortex", "APEX", "Premier", "Kingston",
    "Crucial", "WD", "Seagate", "Toshiba", "Epson", "Canon", "Xprinter", "Meetion",
    "Manli", "Inno3D", "PNY", "HKC", "Lexar", "Hiksemi", "Hikvision",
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
    "router": ["роутер", "router", "wifi"],
    "роутер": ["роутер", "router", "wifi"],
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
]

FILLER_WORDS = {
    "assalom", "salom", "aka", "uka", "opa", "brat", "do'st", "iltimos",
    "menga", "manga", "bizga", "narxi", "narxini", "narx", "qancha", "nechpul",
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
    s = re.sub(r"\b(delcom|age\s*computers?|fort\s*pro|fortpro|buzzshop)\b", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip()


def extract_brand(name: str) -> str:
    low = str(name or "").lower()
    for b in KNOWN_BRANDS:
        if b.lower() in low:
            return b
    return ""


def is_hardware_keyword(tok: str) -> bool:
    if tok in HARDWARE_SYNONYMS:
        return True
    if re.match(r"^(ssd|hdd|nvme|ddr\d|ram|cpu|gpu|psu|ups|rtx|gtx|rx|oled|ips|wifi|usb|hub|case|fan|aio|mac|macbook|iphone|ipad|mb)$", tok):
        return True
    return any(re.sub(r"[^a-z0-9]", "", b.lower()) == tok for b in KNOWN_BRANDS)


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


def parse_age_xlsx(xlsx_bytes: bytes, file_date: str = "") -> List[Product]:
    products: List[Product] = []
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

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
            target = rel_map.get(rid, "")
            if not target.startswith("xl/"):
                target = "xl/" + target.lstrip("/")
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
            for r in read_rows(sheet_targets["Export"]):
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
                        date=file_date,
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
                        date=file_date,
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
        r"[\s\-]+(?:[xх×*]\s*(\d{1,3})|(\d{1,3})\s*(?:[xх×*]|ta|dona|шт\.?|pcs))$",
        s,
        re.I,
    )
    if m_trail:
        q = int(m_trail.group(1) or m_trail.group(2))
        if 1 <= q <= 200:
            qty = q
            s = s[:m_trail.start()].strip()
            return qty, s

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

class CatalogStore:
    def __init__(self, state_path: str = "data/state.json") -> None:
        self.state_path = state_path
        self.by_source: Dict[str, List[Product]] = {
            "delcom": [],
            "age_xlsx": [],
            "age_tg": [],
            "fortpro": [],
        }
        self.last_sync: Dict[str, str] = {}
        self.markup_percent: float = float(os.environ.get("MARKUP_PERCENT", "10"))
        self.usd_rate: float = float(os.environ.get("USD_RATE", "12900"))
        self.currency_display: str = os.environ.get("CURRENCY_DISPLAY", "Ikkalasi")
        self.auto_reply_enabled: bool = os.environ.get("AUTO_REPLY_ENABLED", "true").lower() not in ("0", "false", "off", "no")
        self.admin_notify_enabled: bool = os.environ.get("ADMIN_NOTIFY_ENABLED", "true").lower() not in ("0", "false", "off", "no")
        self.min_score: float = 0.55
        self.max_results: int = 5
        self._load_state()

    def _load_state(self) -> None:
        if not os.path.exists(self.state_path):
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if "markup_percent" in data:
                self.markup_percent = float(data["markup_percent"])
            if "usd_rate" in data:
                self.usd_rate = float(data["usd_rate"])
            if "currency_display" in data:
                self.currency_display = str(data["currency_display"])
            if "auto_reply_enabled" in data:
                self.auto_reply_enabled = bool(data["auto_reply_enabled"])
            if "admin_notify_enabled" in data:
                self.admin_notify_enabled = bool(data["admin_notify_enabled"])
        except Exception:
            pass

    def save_state(self) -> None:
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "markup_percent": self.markup_percent,
                    "usd_rate": self.usd_rate,
                    "currency_display": self.currency_display,
                    "auto_reply_enabled": self.auto_reply_enabled,
                    "admin_notify_enabled": self.admin_notify_enabled,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

    def set_source_products(self, key: str, items: List[Product], timestamp: str) -> None:
        self.by_source[key] = items
        self.last_sync[key] = timestamp

    def all_products(self) -> List[Product]:
        out: List[Product] = []
        for k in ("delcom", "age_tg", "age_xlsx", "fortpro"):
            out.extend(self.by_source.get(k, []))
        return out

    def counts(self) -> Dict[str, int]:
        return {
            "delcom": len(self.by_source.get("delcom", [])),
            "age_xlsx": len(self.by_source.get("age_xlsx", [])),
            "age_tg": len(self.by_source.get("age_tg", [])),
            "fortpro": len(self.by_source.get("fortpro", [])),
            "total": sum(len(v) for v in self.by_source.values()),
        }

    def handle_query(
        self,
        raw_message: str,
        include_admin: bool = False,
        routed_intent: Optional[object] = None,
    ) -> Dict[str, object]:
        if not self.auto_reply_enabled and not include_admin:
            return {"should_reply": False, "reason": "auto_reply_disabled", "matches_count": 0, "reply": ""}

        text = str(raw_message or "").strip()
        if len(text) < 2 or len(text) > 1500:
            return {"should_reply": False, "reason": "invalid_length", "matches_count": 0, "reply": ""}

        clean_chitchat = re.sub(r"[!?.,\s]+", " ", text.lower()).strip()
        if CHITCHAT_RE.match(clean_chitchat):
            return {"should_reply": False, "reason": "chitchat", "matches_count": 0, "reply": ""}

        # 0) Autonomous Budget PC Builder ($500 - $5000) via Free AI Router
        from ai_router import FreeAIRouter
        from pc_builder import (
            MAX_BUDGET_USD,
            MIN_BUDGET_USD,
            build_pc_for_budget,
            format_admin_build,
            format_customer_build,
        )

        routed = routed_intent if routed_intent is not None else FreeAIRouter().route_local(text, self.usd_rate)
        if getattr(routed, "intent", "") == "budget_build" and getattr(routed, "budget_usd", None) is not None:
            budget = float(routed.budget_usd)
            if budget < MIN_BUDGET_USD or budget > MAX_BUDGET_USD:
                reply_oob = (
                    f"Assalomu alaykum! Avtomatik konfiguratsiya yig'ish hozircha "
                    f"${int(MIN_BUDGET_USD)} dan ${format_int(MAX_BUDGET_USD)} gacha bo'lgan budjetlar uchun ishlaydi.\n"
                    f"Masalan: «900$ lik gaming kompyuter yig'ib ber» yoki «600$ ofis kompyuter monitor bilan» deb yozing."
                )
                return {
                    "should_reply": True,
                    "is_budget_build": True,
                    "matches_count": 0,
                    "router_provider": getattr(routed, "provider_used", "local_nlu"),
                    "reply": reply_oob,
                    "admin_reply": "" if not include_admin else f"🔐 ADMIN: Budjet chegaradan tashqarida (${budget:g})",
                }

            build = build_pc_for_budget(
                self,
                budget_usd=budget,
                role=getattr(routed, "role", "universal"),
                with_monitor=bool(getattr(routed, "with_monitor", False)),
                with_peripherals=bool(getattr(routed, "with_peripherals", False)),
                router_provider=getattr(routed, "provider_used", "local_nlu"),
            )
            if build is not None:
                res_obj: Dict[str, object] = {
                    "should_reply": True,
                    "is_budget_build": True,
                    "matches_count": len(build.parts),
                    "role": build.role,
                    "budget_usd": build.budget_usd,
                    "total_sell_usd": build.total_sell_usd,
                    "total_sell_uzs": build.total_sell_uzs,
                    "compatible": build.compatible,
                    "router_provider": build.router_provider,
                    "reply": format_customer_build(build),
                }
                if include_admin:
                    res_obj["admin_reply"] = format_admin_build(build)
                return res_obj

        # 1) Multi-item / custom PC configuration quote request
        config_lines = split_config_lines(text)
        if 2 <= len(config_lines) <= 15:
            config_res = self._try_handle_configuration(config_lines, include_admin=include_admin)
            if config_res is not None:
                return config_res

        # 2) Standard single-item price lookup
        has_price_intent = bool(PRICE_INTENT_RE.search(text))
        qty, stripped_qty_text = extract_quantity(text)
        cleaned = self._extract_query(stripped_qty_text)
        tokens = [w for w in cleaned.split() if len(w) >= 2]
        if not tokens:
            return {"should_reply": False, "reason": "no_tokens", "matches_count": 0, "reply": ""}

        has_model_like = any(bool(re.search(r"\d", t)) or is_hardware_keyword(t) for t in tokens)
        if not has_price_intent and not has_model_like:
            return {"should_reply": False, "reason": "not_hardware_query", "matches_count": 0, "reply": ""}

        _, cat_hint, _, _ = parse_component_line(stripped_qty_text)
        matches = self._search(cleaned, tokens, category_hint=cat_hint, is_desktop_build=False)
        if not matches:
            return {"should_reply": False, "reason": "no_match", "matches_count": 0, "reply": ""}

        reply = self._format_customer_reply(matches, qty=qty)
        out: Dict[str, object] = {
            "should_reply": True,
            "matches_count": len(matches),
            "reply": reply,
        }
        if include_admin:
            out["admin_reply"] = self._format_admin_items([(qty, m) for m in matches], title="Mahsulot qidiruvi")
        return out

    def _try_handle_configuration(
        self,
        lines: List[str],
        include_admin: bool = False,
    ) -> Optional[Dict[str, object]]:
        """Evaluate multi-line or '+'-separated PC configuration / multi-item list."""
        parsed_entries = []
        desktop_signals = 0

        for ln in lines:
            clean_cc = re.sub(r"[!?.,\s]+", " ", ln.lower()).strip()
            if not clean_cc or CHITCHAT_RE.match(clean_cc):
                continue

            qty, cat_hint, display_raw, body = parse_component_line(ln)
            cleaned = self._extract_query(body)
            tokens = [w for w in cleaned.split() if len(w) >= 2]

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
        s = re.sub(r"[?!,;:\"'()\[\]{}]+", " ", text.lower())
        s = re.sub(r"\s+", " ", s).strip()
        for phrase in FILLER_PHRASES:
            s = s.replace(phrase, " ")
        parts = [w for w in s.split() if w and w not in FILLER_WORDS]
        return " ".join(parts).strip()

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
            return False
        return tok in haystack

    def _category_adjustment(
        self,
        p: Product,
        category_hint: Optional[str],
        cleaned_query: str,
        is_desktop_build: bool,
    ) -> float:
        """Apply domain-aware adjustments so PC component queries pick real components, not laptops/sleeves."""
        if not category_hint:
            return 1.0

        txt = p.search_text
        q_low = cleaned_query.lower()

        # Component categories should NOT pick full laptops / AIO monoblocks / servers
        if category_hint in ("cpu", "mb", "ram", "ssd", "hdd", "gpu", "psu", "cooler", "case"):
            if SYSTEM_KEYWORDS_RE.search(txt) and not SYSTEM_KEYWORDS_RE.search(q_low):
                return 0.35

        if category_hint == "cpu":
            if re.search(r"\b(intel|ryzen|core|lga\d{4}|am[45]|oem|box)\b", txt) and "mb " not in txt:
                return 1.15
            if "mb " in txt or "корпус" in txt or "кулер" in txt:
                return 0.40

        elif category_hint == "mb":
            if re.search(r"(\bmb\b|motherboard|материн|плата)", txt):
                return 1.15
            return 0.50

        elif category_hint == "ram":
            if "mb " in txt or "rtx" in txt or "gtx" in txt or "ssd" in txt:
                return 0.35
            if is_desktop_build and "sodimm" in txt and "sodimm" not in q_low and "nout" not in q_low:
                return 0.78
            if re.search(r"\bddr[345]\b", txt):
                return 1.12

        elif category_hint == "ssd":
            if re.search(r"\b(ssd|nvme|m\.2)\b", txt):
                return 1.12
            return 0.45

        elif category_hint == "gpu":
            if re.search(r"\b(rtx|gtx|radeon|geforce|gddr)\b", txt):
                return 1.12
            return 0.45

        elif category_hint == "psu":
            if re.search(r"(блок\s+питан|power\s+supply|\bpsu\b|80\s*\+|80\s*plus|litepower|hydro)", txt):
                return 1.15
            if re.search(r"\b(ups|ибп|корпус)\b", txt):
                return 0.40

        elif category_hint == "case":
            if ACCESSORY_CASE_RE.search(txt):
                return 0.25
            if re.search(r"(корпус|\bcase\b|кейс|atx|tg\b|mesh)", txt):
                return 1.12
            return 0.45

        elif category_hint == "cooler":
            if "корпус" in txt and "кулер" in txt:
                return 0.45
            if re.search(r"(кулер|cooler|aio\s+liquid|fan)", txt):
                return 1.12

        elif category_hint == "monitor":
            if re.search(r"(монитор|monitor|display)", txt):
                return 1.12
            return 0.45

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
        if len(compact_query) >= 4 and p.compact_model and p.compact_model == compact_query:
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

        if total_w == 0:
            return 0.0
        score = matched_w / total_w

        if len(compact_query) >= 4 and compact_query in p.compact_text:
            score = min(1.0, score + 0.25)

        if requested_brands:
            if not any(b in p.search_text for b in requested_brands):
                score *= 0.25

        numeric_tokens = [t for t in tokens if re.search(r"\d", t)]
        if numeric_tokens and not any(self._token_matches(t, p.search_text, p.compact_text) for t in numeric_tokens):
            score *= 0.30

        adj = self._category_adjustment(p, category_hint, cleaned_query, is_desktop_build)
        score = min(1.0, score * adj)
        return score

    def _search(
        self,
        cleaned_query: str,
        tokens: List[str],
        category_hint: Optional[str] = None,
        is_desktop_build: bool = False,
        limit: Optional[int] = None,
    ) -> List[Product]:
        max_out = limit if limit is not None else self.max_results
        compact_q = re.sub(r"[^a-z0-9а-яё]", "", cleaned_query.lower(), flags=re.I)
        requested_brands = [
            b.lower()
            for b in KNOWN_BRANDS
            if b.lower() in cleaned_query or re.sub(r"[^a-z0-9]", "", b.lower()) in tokens
        ]

        scored: List[Tuple[float, int, float, Product]] = []
        for p in self.all_products():
            if p.price <= 0:
                continue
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
                prio = SUPPLIER_PRIORITY.get(p.source.lower(), 5)
                # Normalize price to USD for fair tie-breaking
                norm_price = p.price / self.usd_rate if p.currency == "UZS" else p.price
                scored.append((sc, prio, norm_price, p))

        if not scored:
            return []

        scored.sort(key=lambda item: (-round(item[0] / 0.05), item[1], item[2]))
        top_score = scored[0][0]
        min_keep = top_score - 0.15 if top_score >= 0.85 else self.min_score

        unique: List[Product] = []
        seen = set()
        for sc, _prio, _price, prod in scored:
            if sc < min_keep:
                break
            dkey = normalize_key(prod.name)[:40]
            if dkey in seen:
                continue
            seen.add(dkey)
            unique.append(prod)
            if len(unique) >= max_out:
                break
        return unique

    def compute_unit_prices(self, base_price: float, currency: str) -> Tuple[float, int]:
        """Return exact customer-facing (final_usd, final_uzs) for one unit."""
        mult = 1.0 + (self.markup_percent / 100.0)
        cur = currency.upper()

        if cur == "UZS":
            final_uzs = round_to_thousand(base_price * mult)
            approx_usd = float(math.ceil(final_uzs / self.usd_rate))
            return approx_usd, final_uzs

        raw_usd = base_price * mult
        final_usd = math.ceil(raw_usd * 2.0) / 2.0 if raw_usd < 20 else float(math.ceil(raw_usd))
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

    def format_final_price(self, base_price: float, currency: str) -> str:
        final_usd, final_uzs = self.compute_unit_prices(base_price, currency)
        return self.format_money(final_usd, final_uzs, base_currency=currency)

    def _format_customer_reply(self, matches: List[Product], qty: int = 1) -> str:
        lines: List[str] = []
        if len(matches) == 1:
            lines.append("Assalomu alaykum! Mana so'ralgan mahsulot narxi:\n")
        else:
            lines.append("Assalomu alaykum! Mana mos variantlar va narxlar:\n")

        for idx, item in enumerate(matches, 1):
            clean_title = strip_supplier_artifacts(item.name)
            unit_usd, unit_uzs = self.compute_unit_prices(item.price, item.currency)
            price_str = self.format_money(unit_usd, unit_uzs, base_currency=item.currency)
            prefix = f"{idx}. " if len(matches) > 1 else "• "
            lines.append(f"{prefix}{clean_title}")
            if qty > 1:
                tot_str = self.format_money(unit_usd * qty, unit_uzs * qty, base_currency=item.currency)
                lines.append(f"   💰 Narxi: {price_str} ({qty} dona = {tot_str})")
            else:
                lines.append(f"   💰 Narxi: {price_str}")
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
            unit_usd, unit_uzs = self.compute_unit_prices(prod.price, prod.currency)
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

            sell_usd, sell_uzs = self.compute_unit_prices(p.price, p.currency)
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
            lines.append(f"{idx}. [{p.source} | Ostatka: {stock_str}] {qty_lbl}{p.name}")
            lines.append(
                f"   Tannarx: {c_lbl} | Sotuv: {s_lbl} ({format_int(s_uzs_tot)} so'm) | Foyda: +{p_lbl} (+{format_int(pr_uzs)} so'm)"
            )

        if sum_total and rows:
            tot_pr_usd = round(tot_sell_usd - tot_cost_usd, 2)
            tot_pr_uzs = tot_sell_uzs - tot_cost_uzs
            margin = (tot_pr_usd / tot_cost_usd * 100.0) if tot_cost_usd > 0 else 0.0
            lines.append("\n━━━━━━━━━━━━━━")
            lines.append(f"📦 Jami tannarx: ${format_int(tot_cost_usd)} ({format_int(tot_cost_uzs)} so'm)")
            lines.append(f"💰 Jami sotuv:   ${format_int(tot_sell_usd)} ({format_int(tot_sell_uzs)} so'm)")
            lines.append(f"📈 Sof foyda:    +${format_int(tot_pr_usd)} (+{format_int(tot_pr_uzs)} so'm | {margin:.1f}%)")

        return "\n".join(lines)

