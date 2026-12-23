"""
Catalog parsing, indexing, search, and customer-facing markup pricing engine.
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
    "Manli", "Inno3D", "PNY", "HKC",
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
    "plata": ["mb ", "motherboard", "плата", "материн"],
    "materinka": ["mb ", "motherboard", "плата", "материн"],
    "материнка": ["mb ", "motherboard", "плата"],
    "videokarta": ["rtx", "gtx", "radeon", "gpu", "geforce"],
    "vidyokarta": ["rtx", "gtx", "radeon", "gpu", "geforce"],
    "видеокарта": ["rtx", "gtx", "radeon", "gpu", "geforce"],
    "protsessor": ["intel", "ryzen", "core", "cpu"],
    "prosessor": ["intel", "ryzen", "core", "cpu"],
    "pratsessor": ["intel", "ryzen", "core", "cpu"],
    "процессор": ["intel", "ryzen", "core", "cpu"],
    "operativka": ["ddr4", "ddr5", "ddr3", "ram", "dimm"],
    "озу": ["ddr4", "ddr5", "ddr3", "ram", "dimm"],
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

FILLER_PHRASES = [
    "assalomu alaykum", "necha pul", "bor mi", "kerak edi", "olmoqchi edim",
    "aytib yuboring", "yozib yuboring", "bilmoqchi edim", "сколько стоит",
    "есть ли", "в наличии",
]

FILLER_WORDS = {
    "assalom", "salom", "aka", "uka", "opa", "brat", "do'st", "iltimos",
    "menga", "manga", "bizga", "narxi", "narxini", "narx", "qancha", "nechpul",
    "pul", "bormi", "mavjudmi", "kerak", "ayting", "сколько", "стоит", "цена",
    "цену", "подскажите", "нужен", "нужна", "нужно", "привет", "здравствуйте",
    "пожалуйста", "прайс", "va", "yoki", "bilan", "uchun", "и", "или", "на",
    "по", "от", "до", "для", "the", "for", "with", "and",
}

CHITCHAT_RE = re.compile(
    r"^(salom|assalom|assalomu alaykum|vaalaykum|alaykum|rahmat|raxmat|ok|okay|"
    r"xo'p|xop|hop|mayli|ha|yo'q|yoq|qalesiz|qalaysiz|yaxshimisiz|tinchmisiz|"
    r"привет|здравствуйте|спасибо|ок|да|нет|хорошо|понятно|ладно|hi|hello|thanks|thx)$",
    re.I,
)

PRICE_INTENT_RE = re.compile(
    r"(narx|necha|qancha|pul|bormi|bor\s*mi|kerak|olmoqchi|цена|сколько|стоит|прайс|есть\s*ли|наличи|price|cost|buy|stock)",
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
    if re.match(r"^(ssd|hdd|nvme|ddr\d|ram|cpu|gpu|psu|ups|rtx|gtx|rx|oled|ips|wifi|usb|hub|case|fan|aio|mac|macbook|iphone|ipad)$", tok):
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

    # Pattern 1: Wholesale price in parentheses
    m_opt = re.search(r"\((\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$|usd)?\s*опт", text, re.I) or re.search(
        r"\(\s*опт\s*(\d+(?:[.,]\d+)?)\s*(?:y\.?e\.?|у\.?е\.?|\$|usd)?", text, re.I
    )
    if m_opt:
        price = parse_number(m_opt.group(1))
        price_type = "Opt"

    # Pattern 2: Standard USD / y.e. / у.е.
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

    # Pattern 3: UZS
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

        # 1. Main Export sheet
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

        # 2. Extra audio brand sheets not in Export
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

    def handle_query(self, raw_message: str) -> Dict[str, object]:
        if not self.auto_reply_enabled:
            return {"should_reply": False, "reason": "auto_reply_disabled", "matches_count": 0, "reply": ""}

        text = str(raw_message or "").strip()
        if len(text) < 2 or len(text) > 400:
            return {"should_reply": False, "reason": "invalid_length", "matches_count": 0, "reply": ""}

        clean_chitchat = re.sub(r"[!?.,\s]+", " ", text.lower()).strip()
        if CHITCHAT_RE.match(clean_chitchat):
            return {"should_reply": False, "reason": "chitchat", "matches_count": 0, "reply": ""}

        has_price_intent = bool(PRICE_INTENT_RE.search(text))
        cleaned = self._extract_query(text)
        tokens = [w for w in cleaned.split() if len(w) >= 2]
        if not tokens:
            return {"should_reply": False, "reason": "no_tokens", "matches_count": 0, "reply": ""}

        has_model_like = any(bool(re.search(r"\d", t)) or is_hardware_keyword(t) for t in tokens)
        if not has_price_intent and not has_model_like:
            return {"should_reply": False, "reason": "not_hardware_query", "matches_count": 0, "reply": ""}

        matches = self._search(cleaned, tokens)
        if not matches:
            return {"should_reply": False, "reason": "no_match", "matches_count": 0, "reply": ""}

        reply = self._format_customer_reply(matches)
        return {
            "should_reply": True,
            "matches_count": len(matches),
            "reply": reply,
        }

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
            if len(clean_tok) >= 4:
                esc_c = re.escape(clean_tok)
                suf_c = r"(?:$|[^0-9])" if re.search(r"\d$", clean_tok) else ""
                if re.search(esc_c + suf_c, compact_hay, re.I):
                    return True
            return False
        return tok in haystack

    def _score_product(
        self,
        p: Product,
        tokens: List[str],
        compact_query: str,
        requested_brands: List[str],
    ) -> float:
        if len(compact_query) >= 4 and p.compact_model and p.compact_model == compact_query:
            return 1.0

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

        return score

    def _search(self, cleaned_query: str, tokens: List[str]) -> List[Product]:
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
            sc = self._score_product(p, tokens, compact_q, requested_brands)
            if sc >= self.min_score:
                prio = SUPPLIER_PRIORITY.get(p.source.lower(), 5)
                scored.append((sc, prio, p.price, p))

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
            if len(unique) >= self.max_results:
                break
        return unique

    def format_final_price(self, base_price: float, currency: str) -> str:
        mult = 1.0 + (self.markup_percent / 100.0)
        cur = currency.upper()
        mode = self.currency_display.lower()

        if cur == "UZS":
            final_uzs = round_to_thousand(base_price * mult)
            approx_usd = math.ceil(final_uzs / self.usd_rate)
            if mode == "usd":
                return f"${format_int(approx_usd)}"
            if mode == "uzs":
                return f"{format_int(final_uzs)} so'm"
            return f"{format_int(final_uzs)} so'm (≈ ${format_int(approx_usd)})"

        raw_usd = base_price * mult
        final_usd = math.ceil(raw_usd * 2.0) / 2.0 if raw_usd < 20 else float(math.ceil(raw_usd))
        final_uzs = round_to_thousand(final_usd * self.usd_rate)
        usd_label = f"${format_int(final_usd)}" if final_usd.is_integer() else f"${final_usd:.1f}"

        if mode == "usd":
            return usd_label
        if mode == "uzs":
            return f"{format_int(final_uzs)} so'm"
        return f"{usd_label} (≈ {format_int(final_uzs)} so'm)"

    def _format_customer_reply(self, matches: List[Product]) -> str:
        lines: List[str] = []
        if len(matches) == 1:
            lines.append("Assalomu alaykum! Mana so'ralgan mahsulot narxi:\n")
        else:
            lines.append("Assalomu alaykum! Mana mos variantlar va narxlar:\n")

        for idx, item in enumerate(matches, 1):
            clean_title = strip_supplier_artifacts(item.name)
            price_str = self.format_final_price(item.price, item.currency)
            prefix = f"{idx}. " if len(matches) > 1 else "• "
            lines.append(f"{prefix}{clean_title}")
            lines.append(f"   💰 Narxi: {price_str}")
            lines.append("   ✅ Mavjud")

        lines.append("\nBuyurtma berish yoki qo'shimcha ma'lumot uchun yozishingiz mumkin.")
        return "\n".join(lines)
