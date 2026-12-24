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
from datetime import datetime, timedelta, timezone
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
    "r23": 4,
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
    s = re.sub(r"\s*\(\s*на\s+количеств[еа][^)]*\)", "", s, flags=re.I)
    s = re.sub(r"\s*\(\s*опт[^)]*\)", "", s, flags=re.I)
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

TASHKENT_TZ = timezone(timedelta(hours=5))


def tashkent_today_str() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")


class CatalogStore:
    def __init__(self, state_path: str = "data/state.json") -> None:
        self.state_path = state_path
        data_dir = os.path.dirname(state_path) or "."
        self.quotes_log_path = os.path.join(data_dir, "quotes_log.json")
        self.by_source: Dict[str, List[Product]] = {
            "delcom": [],
            "age_xlsx": [],
            "age_tg": [],
            "fortpro": [],
        }
        self.last_sync: Dict[str, str] = {}
        self.markup_mode: str = os.environ.get("MARKUP_MODE", "percent")  # "percent" | "fixed"
        self.markup_percent: float = float(os.environ.get("MARKUP_PERCENT", "10"))
        self.markup_fixed_usd: float = float(os.environ.get("MARKUP_FIXED_USD", "20"))
        self.product_margins: Dict[str, Dict[str, object]] = {}
        self.usd_rate: float = float(os.environ.get("USD_RATE", "12250"))
        self.currency_display: str = os.environ.get("CURRENCY_DISPLAY", "Ikkalasi")
        self.auto_reply_enabled: bool = os.environ.get("AUTO_REPLY_ENABLED", "true").lower() not in ("0", "false", "off", "no")
        self.admin_notify_enabled: bool = os.environ.get("ADMIN_NOTIFY_ENABLED", "true").lower() not in ("0", "false", "off", "no")
        self.stale_warn_days: int = int(os.environ.get("STALE_WARN_DAYS", "14"))
        self.stale_max_days: int = int(os.environ.get("STALE_MAX_DAYS", "60"))
        self.min_score: float = 0.55
        self.max_results: int = 5
        # Stateful per-chat / per-session memory (stores PCBuildResult or custom config items)
        self.chat_sessions: Dict[str, object] = {}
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
        except Exception:
            pass

    def save_state(self) -> None:
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "markup_mode": self.markup_mode,
                    "markup_percent": self.markup_percent,
                    "markup_fixed_usd": self.markup_fixed_usd,
                    "product_margins": self.product_margins,
                    "usd_rate": self.usd_rate,
                    "currency_display": self.currency_display,
                    "auto_reply_enabled": self.auto_reply_enabled,
                    "admin_notify_enabled": self.admin_notify_enabled,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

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

    def set_source_products(self, key: str, items: List[Product], timestamp: str) -> None:
        self.by_source[key] = items
        self.last_sync[key] = timestamp

    def all_products(self) -> List[Product]:
        out: List[Product] = []
        for k in ("delcom", "age_tg", "age_xlsx", "fortpro", "r23"):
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
        """Return only in-stock products whose price list date is within stale_max_days (Requirement #7)."""
        now = datetime.now(TASHKENT_TZ)
        out: List[Product] = []
        for p in self.all_products():
            if p.price <= 0:
                continue
            if str(p.stock).strip() == "0":
                continue
            dt = self._parse_date(p.date)
            if dt is not None:
                age_days = (now - dt).days
                if age_days > self.stale_max_days:
                    continue
            out.append(p)
        return out

    def freshness_report(self) -> Dict[str, Dict[str, object]]:
        """Report newest date, age in days, and freshness status per supplier source."""
        now = datetime.now(TASHKENT_TZ)
        report: Dict[str, Dict[str, object]] = {}
        for key in ("delcom", "age_xlsx", "age_tg", "fortpro", "r23"):
            items = self.by_source.get(key, [])
            dates = [self._parse_date(p.date) for p in items]
            valid = [d for d in dates if d is not None]
            if not valid:
                report[key] = {"count": len(items), "latest_date": "nomaʼlum", "age_days": None, "status": "EMPTY" if not items else "OK"}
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
        names = {"delcom": "Delcom", "age_xlsx": "Age Excel", "age_tg": "Age Kanal", "fortpro": "FortPro", "r23": "R23"}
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
            "r23": len(self.by_source.get("r23", [])),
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
    ) -> Dict[str, object]:
        if not self.auto_reply_enabled and not include_admin:
            return {"should_reply": False, "reason": "auto_reply_disabled", "matches_count": 0, "reply": ""}

        text = str(raw_message or "").strip()
        if len(text) < 2 or len(text) > 1500:
            return {"should_reply": False, "reason": "invalid_length", "matches_count": 0, "reply": ""}

        # Security guard (Requirement #13): never execute or respond to dot-prefixed admin commands via query engine
        if text.startswith("."):
            return {"should_reply": False, "reason": "admin_command_blocked", "matches_count": 0, "reply": ""}

        clean_chitchat = re.sub(r"[!?.,\s]+", " ", text.lower()).strip()
        if CHITCHAT_RE.match(clean_chitchat):
            return {"should_reply": False, "reason": "chitchat", "matches_count": 0, "reply": ""}

        from ai_router import FreeAIRouter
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
            else FreeAIRouter().route_local(text, self.usd_rate, has_session=has_sess)
        )
        r_intent = getattr(routed, "intent", "other")
        r_provider = getattr(routed, "provider_used", "local_nlu")

        # 0A) "Narxsiz tashlab ber" (Requirement #10)
        if r_intent == "no_price":
            if isinstance(prev_session, PCBuildResult):
                return {
                    "should_reply": True,
                    "is_no_price": True,
                    "matches_count": len(prev_session.parts),
                    "router_provider": r_provider,
                    "reply": format_no_price_build(prev_session),
                }
            if isinstance(prev_session, list) and prev_session:
                lines = ["📋 Oxirgi konfiguratsiya ro'yxati (narxsiz):\n"]
                for idx, (qty, prod) in enumerate(prev_session, 1):
                    q_pref = f"{qty}× " if qty > 1 else ""
                    lines.append(f"{idx}. {q_pref}{strip_supplier_artifacts(prod.name)}")
                return {
                    "should_reply": True,
                    "is_no_price": True,
                    "matches_count": len(prev_session),
                    "router_provider": r_provider,
                    "reply": "\n".join(lines),
                }
            return {
                "should_reply": True,
                "is_no_price": True,
                "matches_count": 0,
                "router_provider": r_provider,
                "reply": "Hozircha saqlangan oldingi konfiguratsiya yo'q. Avval budjet yoki qismlar ro'yxatini yozing (masalan: «800$ ga kompyuter hisoblab ber»).",
            }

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
                    # Switch Intel <-> AMD rival platform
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
                    "reply": format_customer_build(new_build),
                }
                if include_admin:
                    res_mod["admin_reply"] = format_admin_build(new_build)
                return res_mod

        # 0C) Fresh Autonomous Budget PC Builder ($500 - $5000)
        if r_intent == "budget_build" and getattr(routed, "budget_usd", None) is not None:
            budget = float(routed.budget_usd)
            if budget < MIN_BUDGET_USD or budget > MAX_BUDGET_USD:
                reply_oob = (
                    f"Assalomu alaykum! Avtomatik konfiguratsiya yig'ish hozircha "
                    f"${int(MIN_BUDGET_USD)} dan ${format_int(MAX_BUDGET_USD)} gacha bo'lgan budjetlar uchun ishlaydi.\n"
                    f"Masalan: «800$ ga kompyuter xisoplab ber» yoki «600$ ofis kompyuter monitor bilan» deb yozing."
                )
                return {
                    "should_reply": True,
                    "is_budget_build": True,
                    "matches_count": 0,
                    "router_provider": r_provider,
                    "reply": reply_oob,
                    "admin_reply": "" if not include_admin else f"🔐 ADMIN: Budjet chegaradan tashqarida (${budget:g})",
                }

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
                    "reply": format_customer_build(build),
                }
                if include_admin:
                    res_obj["admin_reply"] = format_admin_build(build)
                return res_obj

        # 1) Multi-item / custom PC configuration quote request
        config_lines = split_config_lines(text)
        if 2 <= len(config_lines) <= 15:
            config_res = self._try_handle_configuration(
                config_lines,
                include_admin=include_admin,
                session_id=sid,
                record_profit=record_profit,
                raw_query=text,
            )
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

        if record_profit and matches:
            top = matches[0]
            c_usd = round(top.price / self.usd_rate, 2) if top.currency == "UZS" else round(top.price, 2)
            c_uzs = int(round(top.price)) if top.currency == "UZS" else int(round(top.price * self.usd_rate))
            s_usd, s_uzs = self.compute_unit_prices(top.price, top.currency, product=top, category=cat_hint or "")
            self.record_quote(sid, text, c_usd * qty, s_usd * qty, c_uzs * qty, s_uzs * qty, kind="single")

        reply = self._format_customer_reply(matches, qty=qty, category=cat_hint or "")
        out: Dict[str, object] = {
            "should_reply": True,
            "matches_count": len(matches),
            "reply": reply,
        }
        if include_admin:
            out["admin_reply"] = self._format_admin_items([(qty, m) for m in matches], title="Mahsulot qidiruvi", category=cat_hint or "")
        return out

    def _try_handle_configuration(
        self,
        lines: List[str],
        include_admin: bool = False,
        session_id: str = "",
        record_profit: bool = False,
        raw_query: str = "",
    ) -> Optional[Dict[str, object]]:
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
        if not category_hint:
            return 1.0

        txt = p.search_text
        q_low = cleaned_query.lower()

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
                prio = SUPPLIER_PRIORITY.get(p.source.lower(), 5)
                norm_price = p.price / self.usd_rate if p.currency == "UZS" else p.price
                scored.append((sc, prio, norm_price, p))

        if not scored:
            return []

        # Delcom (prio 1) prioritized; between non-Delcom suppliers, cheaper price wins!
        scored.sort(key=lambda item: (-round(item[0] / 0.05), 0 if item[1] == 1 else 1, item[2]))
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

    def search_public(self, query: str, limit: int = 10) -> List[Dict[str, object]]:
        """Unified customer-safe product search for Website, ChatGPT, and Telegram (zero cost/supplier leaks)."""
        q = str(query or "").strip()
        if not q or q.startswith("."):
            return []
        max_out = max(1, min(int(limit or 10), 25))
        _, cat_hint, _, stripped = parse_component_line(q)
        cleaned = self._extract_query(stripped)
        tokens = [w for w in cleaned.split() if len(w) >= 2]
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
    labels = {"delcom": "Delcom", "age_xlsx": "Age Excel", "age_tg": "Age Kanal", "fortpro": "FortPro", "r23": "R23"}
    icons = {"FRESH": "🟢", "OK": "🟢", "WARN": "🟡", "STALE": "🔴", "EMPTY": "⚪"}
    lines: List[str] = []
    for key in ("delcom", "age_xlsx", "age_tg", "fortpro", "r23"):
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
    Execute synchronous Saved Messages admin commands (.rate, .margin, .profit, .ustama, .kurs, .valyuta, .fresh).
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

    if low.startswith(".valyuta "):
        mode = raw.split(None, 1)[1].strip()
        if mode.lower() in ("usd", "uzs", "ikkalasi"):
            cat_store.currency_display = mode.capitalize() if mode.lower() == "ikkalasi" else mode.upper()
            cat_store.save_state()
            return f"✅ Valyuta ko'rsatish: {cat_store.currency_display}"
        return "⚠️ Variantlar: `.valyuta usd`, `.valyuta uzs`, `.valyuta ikkalasi`"

    return None



