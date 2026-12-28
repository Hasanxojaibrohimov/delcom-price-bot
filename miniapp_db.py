"""
Aidelcom Mini App — Domain Engine, Auto-Categorizer, PC Compatibility Checker,
FPS Estimator, Auto-Presets, and Persistent SQLite Storage.

Integrates directly with CatalogStore from catalog.py while keeping supplier
names strictly hidden from customer-facing responses.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from catalog import (
    CatalogStore,
    Product,
    SUPPLIER_PRIORITY,
    is_delcom_priority_case_cooler,
    is_in_stock,
    normalize_key,
    round_to_thousand,
    strip_supplier_artifacts,
)


CATEGORIES: List[Dict[str, Any]] = [
    {"id": "cpu", "uz": "Protsessor", "ru": "Процессор", "slot": True, "order": 1},
    {"id": "cooler", "uz": "Sovitgich", "ru": "Охлаждение", "slot": True, "order": 2},
    {"id": "ram", "uz": "Operativ xotira", "ru": "Оперативная память", "slot": True, "order": 3},
    {"id": "mb", "uz": "Ona plata", "ru": "Материнская плата", "slot": True, "order": 4},
    {"id": "ssd", "uz": "SSD", "ru": "SSD", "slot": True, "order": 5},
    {"id": "gpu", "uz": "Videokarta", "ru": "Видеокарта", "slot": True, "order": 6},
    {"id": "psu", "uz": "Blok pitaniya", "ru": "Блок питания", "slot": True, "order": 7},
    {"id": "case", "uz": "Korpus", "ru": "Корпус", "slot": True, "order": 8},
    {"id": "monitor", "uz": "Monitor", "ru": "Монитор", "peripheral": True, "order": 9},
    {"id": "keyboard", "uz": "Klaviatura", "ru": "Клавиатура", "peripheral": True, "order": 10},
    {"id": "mouse", "uz": "Sichqoncha", "ru": "Мышь", "peripheral": True, "order": 11},
    {"id": "headset", "uz": "Quloqchin", "ru": "Наушники", "peripheral": True, "order": 12},
    {"id": "chair", "uz": "O'yin kreslosi", "ru": "Игровое кресло", "peripheral": True, "order": 13},
    {"id": "laptop", "uz": "Noutbuk", "ru": "Ноутбук", "peripheral": False, "order": 14},
    {"id": "other", "uz": "Boshqa", "ru": "Другое", "peripheral": False, "order": 15},
]

CORE_SLOTS = ["cpu", "cooler", "ram", "mb", "ssd", "gpu", "psu", "case"]
PERIPHERAL_SLOTS = ["monitor", "keyboard", "mouse", "headset", "chair"]
ALL_BUILDER_SLOTS = CORE_SLOTS + PERIPHERAL_SLOTS

VALID_ORDER_STATUSES = ("new", "accepted", "delivering", "delivered", "cancelled")


def stable_product_id(prod: Product) -> str:
    raw = f"{prod.source.lower()}|{normalize_key(prod.name)}|{prod.currency.upper()}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    return f"p_{digest}"


# ---------------------------------------------------------------------------
# Auto-categorizer & hardware spec extraction (tuned on real Aidelcom catalog)
# ---------------------------------------------------------------------------

# Accessories / non-system items that MUST NOT be misclassified as laptops, monitors, headsets, mice, SSDs, etc.
_ACCESSORY_TRAP_RE = re.compile(
    r"(рюкзак\w*|сумк\w*|\bbackpack\b|\blaptop\s+bag\b|\btech\s+bag\b|\bsleeve\b|"
    r"кронштейн|\bmonitor\s+(?:arm|stand|mount)\b|\bheadset\s+stand\b|"
    r"^\s*подставк|подставк\w*\s+для\s+(?:ноут|наушник|монитор|телефон|планшет|систем|пк)|"
    r"cooling\s+pad|охлаждающ\w*\s+подставк|"
    r"держател\w*\s+для|креплени\w*\s+для|"
    r"\benclosure\b|бокс\s+для|карман\s+для|радиатор\s+для\s+ssd|"
    r"термопаст|thermal\s+paste|"
    r"зарядн\w*\s+для\s+ноут|адаптер\s+питан\w*\s+для\s+ноут|аккумулятор\s+для\s+ноут|батаре\w*\s+для\s+ноут|"
    r"матриц\w*\s+для\s+ноут|клавиатур\w*\s+для\s+ноут|чехол\s+для|"
    r"tarmoq\s+shkafi|сетев\w*\s+шкаф|планка\s+для\s+плинтов|\b19[\"”']\s*\d+u\b|"
    r"gaming\s+station-ce|станция\s+для\s+зарядк)",
    re.I,
)
_MOUSEPAD_ONLY_RE = re.compile(r"(коврик|\bmouse\s*pad\b|\bmousepad\b|\bdesk\s*mat\b)", re.I)

# Full-PC internal spec signals (CPU + RAM + SSD / OS) distinguishing real computers from monitors/peripherals
_FULL_PC_SPEC_RE = re.compile(
    r"(/\s*(?:d[345]|ddr[345]|lpddr[45]x?)\b.*/\s*[^/]*\b(?:ssd|nvme|hdd)\b|"
    r"\b(?:ddr[345]|lpddr[45]x?)\s*\d+\s*gb\b.*\b(?:ssd|nvme)\s*\d+|"
    r"\b(?:core\s+(?:i[3579]|ultra|[357])|ryzen\s+(?:ai\s+)?[3579]|intel\s+n\d{3}|snapdragon\s+x\d|apple\s+m[1-5])\b.*"
    r"\b(?:ddr[345]|lpddr[45]x?|ram|ssd|nvme)\b)",
    re.I,
)

# Explicit monitor / display keywords, typos, and known monitor model families
_MONITOR_WORD_RE = re.compile(
    r"(^\s*монитор\b|\bмонитор\b|\bmonitors?\b|\bmonitos\b|portable\s+monitor)",
    re.I,
)
_MONITOR_MODEL_FAMILY_RE = re.compile(
    r"(\bomen\s+(?:transcend\s+)?\d{2}[a-z]{0,3}\b|"
    r"\bloq\s+(?:24|25|27|32)[-\s]\d|"
    r"\blegion\s+[ry]\d{2}[a-z]?\b|"
    r"\bthinkvision\b|\bultragear\b|\bodyssey\s+(?:oled\s+|neo\s+|ark\s+)?g\d|"
    r"\brog\s+swift\b|\brog\s+strix\s+xg\d|\btuf\s+gaming\s+vg\d|\bproart\s+display\b|"
    r"\bpredator\s+(?:xb|x\d{2})\b|\bmobiuz\b|\boptix\s+(?:g|mag|mpg)\d|"
    r"\bs5\s+pro\s+\d{3}[a-z]{2}\b|\barzopa\s+(?:a1|z1|z3))",
    re.I,
)
_MONITOR_SPEC_COMBO_RE = re.compile(
    r"(?:\b(19|21\.5|22|23\.8|24|24\.5|25|27|28|29|31\.5|32|34|38|49)\s*(?:[\"”']|inch|дюйм)\b|"
    r"\b(21\.5|23\.8|24|24\.5|25|27|28|29|31\.5|32|34|38|49)\s+(?:fhd|qhd|wqhd|uwqhd|uhd|4k|ips|va|oled|curved))",
    re.I,
)
_MONITOR_DISPLAY_TRAIT_RE = re.compile(
    r"(\b(?:fast\s+ips|ips|va|tn|oled|qd-oled|mini-led|wled)\b|"
    r"\b\d{2,3}\s*hz\b|\b\d+(?:[.,]\d+)?\s*(?:ms|mc|мс)\b|"
    r"\b(?:fhd|qhd|wqhd|uwqhd|uhd|wqxga|4k|1920\s*[x×]\s*1080|2560\s*[x×]\s*1440|3440\s*[x×]\s*1440|3840\s*[x×]\s*2160)\b|"
    r"\b(?:g-sync|freesync|display\s*port|\bdp\b)\b)",
    re.I,
)
_MONITOR_FALSE_RE = re.compile(
    r"(кронштейн|подставк\w*\s+для|кабел|переходник|креплени|держател|матриц\w*\s+для|стекло|пленк|салфетк|чистящ|"
    r"моноблок|monoblok|\baio\b|all[- ]in[- ]one|^\s*mb\b|motherboard|материнск|"
    r"можно\s+подключить.*монитор|support\s+\d+\s+monitors?|customized\s+monitor|"
    r"dual\s+monitor|телевизор|\btv\b|проектор|projector|tarmoq\s+shkafi|сетев\w*\s+шкаф|\b\d+u\b)",
    re.I,
)

# AIO / Monoblok / Desktop / Mini PC (checked BEFORE laptop so 23.8"/27"/32" AIOs never land in laptop!)
_SYSTEM_AIO_DESKTOP_RE = re.compile(
    r"(моноблок|\bmonoblok\b|\baio\b(?!\s*(?:120|240|280|360|420)\b)|\ball[- ]in[- ]one\b|"
    r"\bmini\s*pc\b|\bmini\s*netbook\b|\bmini\s*tower\b|\bpro\s+mini\b|"
    r"\bdesktop\b(?!\s+monitor\b)|готовый\s+pc|\bideacentre\b|\bthinkcentre\b|\bexpertcenter\b|\boptiplex\b|"
    r"\bproone\b|\beliteone\b|\bomnistudio\b|\bprostudio\b|\belitestudio\b|\beliteboard\b|"
    r"\bprodesk\b|\belitedesk\b|\bveriton\b|\bthinkstation\b|\bprecision\s+tower\b|"
    r"\bimac\b|\bmac\s+mini\b|\bmac\s+studio\b|\bmac\s+pro\b|"
    r"\byoga\s+(?:aio\s+)?(?:27|32)[a-z0-9]*\b|"
    r"\bhp\s+(?:22|24|27)-c[a-z]\d+|\bacer\s+aspire\s+c2\d|\blenovo\s+[av]10[05]\b)",
    re.I,
)
_AIO_DESKTOP_SCREEN_OR_BUNDLE_RE = re.compile(
    r"(\b(21\.5|23[.,]8|24|27|31[.,]5|32)\s*(?:[\"”']|\s+(?:fhd|qhd|4k|uhd|ips))\b|"
    r"(?:wireless\s+|wired\s+)?(?:key|keyboard|клавиатур\w*)\s*\+\s*(?:mouse|мыш\w*))",
    re.I,
)

# Genuine Laptop signals (explicit keywords, laptop-only model lines, or brand + laptop specs)
_EXPLICIT_LAPTOP_WORD_RE = re.compile(
    r"(ноутбук|\blaptop\b|\bnotebook\b|\bmacbook\b|\bultrabook\b|ультрабук)",
    re.I,
)
_LAPTOP_ONLY_SERIES_RE = re.compile(
    r"(\bvivobook\b|\bzenbook\b|\bthinkpad\b|\bthinkbook\b|\bprobook\b|\belitebook\b|\bomnibook\b|"
    r"\bmatebook\b|\bmagicbook\b|\baero\s+x\d{2}\b|\bstealth\s+1[45678]\b|\bvector\s+1[5678]\b|"
    r"\braider\s+1[678]\b|\bprestige\s+1[3456]\b|\bmodern\s+1[45]\b|\bsurface\s+laptop\b|"
    r"\bxps\s+1[34567]\b|\blatitude\s+\d|\bvostro\s+1[456]\b|\binspiron\s+1[3456]\b|"
    r"\bswift\s+(?:go\s+|edge\s+|x\s+)?\d|\bdell\s+pro\s+1[3456]\b|"
    r"\btuf\s+gaming\s+[af]1[4567]\b|\brog\s+strix\s+g1[5678]\b|\brog\s+zephyrus\b|\brog\s+flow\b|"
    r"\bomen\s+(?:max\s+|transcend\s+)?1[4567]\b|\bvictus\s+1[56]\b|"
    r"\bloq\s+1[56]\b|\blegion\s+(?:pro\s+|slim\s+)?[579]\s*1[456]\b|"
    r"\bkatana\s+(?:1[57]|a1[57]|b1[23]|gf\d{2})\b|\bcyborg\s+1[45]\b|\bthin\s+1[45]\b)",
    re.I,
)
_LAPTOP_SHARED_SERIES_RE = re.compile(
    r"(\bideapad\b|\bvictus\b|\bomen\b|\bpredator\b|\bloq\b|\blegion\b|\bkatana\b|\bpavilion\b|\benvy\b|\bnitro\b|\baspire\b)",
    re.I,
)
_LAPTOP_BRAND_FULL_SPEC_RE = re.compile(
    r"\b(acer|asus|hp|lenovo|msi|dell|gigabyte|huawei|honor|chuwi|tecno|techno|infinix|thunderobot|machenike|apple|samsung|lg|razer)\b.*"
    r"(?:/.*(?:ddr|lpddr).*/.*(?:ssd|nvme)|\b(?:ddr[45]|lpddr[45]x?)\s*\d+\s*gb\b.*\b(?:ssd|nvme)\b)",
    re.I,
)

_MB_RE = re.compile(
    r"(^\s*mb\b|\bmb\s+(asus|msi|gigabyte|asrock|maxsun|biostar|colorful|huananzhi|esonic|arktek)\b|"
    r"материнск|мат\.\s*плат|\bmotherboard\b|\bmainboard\b|"
    r"\b(h610|h670|h770|b660|b760|b860|z690|z790|z890|h510|h410|h310|h81|h61|a520|b450|b550|a620|b650|b850|x670|x870e?)[a-z0-9\-]*\b.*(ddr|d[45]|lga|am[45]|wifi|atx|m-atx|micro|pro|gaming|prime|tuf|aorus|tomahawk|challenger))",
    re.I,
)
_CPU_RE = re.compile(
    r"(^\s*cpu\b(?!\s+cooler)|\bintel[- ]?core\b|\bcore\s+ultra\b|\bultra\s+[579]\s+\d{3}|\bamd\s+ryzen\b|\bryzen\s+[3579]\b|"
    r"\bi[3579]\s*-\s*\d{4,5}[a-z]*\b|\bpentium\s+gold\b|\bceleron\s+g\d{4}\b|\bxeon\b|\bathlon\s+\d{3,4}\b|процессор)",
    re.I,
)
_GPU_RE = re.compile(
    r"(^\s*vga\b|видеокарт|\bvideo\s*card\b|\bgeforce\b|\brtx\s*(?:\w+\s+){0,2}\d{4}\b|\bgtx\s*(?:\w+\s+){0,2}\d{4}\b|"
    r"\bradeon\s+rx\s*\d{3,4}\b|\brx\s*[5679]\d{3}\b|\bgt\s*(730|1030)\b|\bgddr[567]x?\b|\bintel\s+arc\s+[ab]\d{3}\b)",
    re.I,
)
_CASE_RE = re.compile(
    r"(^\s*корпус\b|\bкорпус\b|^\s*case\b|mid[- ]?tower|full[- ]?tower|mini[- ]?tower|\bpc\s*case\b|apex\s+p1|"
    r"\b(cortex|apex|lian\s*li|montech|jonsbo|deepcool|cougar|zalman|aerocool|1stplayer|gamemax|darkflash|msi\s+mag\s+forge|thermaltake\s+view|huntkey|avtech|fp\s*max)\b.*(\bcase\b|корпус|tg\b|mesh|\batx\b|\bpsu\b|gaming))",
    re.I,
)
_CASE_FALSE_RE = re.compile(
    r"(^\s*(водян|кулер|cpu\s+cooler|блок\s*питан|power\s+supp?ll?y|вентилятор|mouse|keyboard|headset|fan\b)|"
    r"принтер|экран|штатив|чехол|сумк|рюкзак|кейс\s+для|наушник|кабел|картридж|микрофон|аксессуар|подставк|переходник|адаптер|хаб|hub|держател|веб-камер|роутер|router|свитч|switch|ибп|ups|водяной\s+кулер|"
    r"\bx-fan\b|\b120mm\s+fan\b|\b140mm\s+fan\b)",
    re.I,
)
_PSU_RE = re.compile(
    r"(блок\s*питан|\bpower\s*supp?ll?y\b|\bpsu\b|80\s*\+|80\s*plus|\b(pf|pk|pl|pn|pq|px|dq)\d{3,4}[a-z]?\b|"
    r"\b(litepower|smart\s+bx|toughpower|hydro|hyper\s+k|mwe\s+\d{3}|mag\s+a\d{3}|mpg\s+a\d{3}|rm\d{3,4}|cx\d{3}|cv\d{3})\b)",
    re.I,
)
_PSU_FALSE_RE = re.compile(r"(ибп|\bups\b|стабилизатор|сетев\w*\s+фильтр|удлинител|зарядн|адаптер\s+питан|кабель\s+питан|корпус|^\s*case\b)", re.I)
_COOLER_RE = re.compile(
    r"(кулер|\bcooler\b|водян\w*\s+охлажд|охлажден|сво\b|\bliquid\s+cool|\baio\s+(120|240|280|360|420)\b|"
    r"\bdeepcool\s+(ag|ak|le|ls|lt|lq|lm|gammaxx|ice|alta|theta|assassin|mystique)\b|"
    r"\bid[- ]?cooling\s+(se|frozn|zoomflow|frostflow|dashflow|fx|sl|dx|is)\b|"
    r"\btryx\b|\bthermalright\b|\bpc\s*cooler\b|\bpccooler\b|вентилятор\s+для\s+корп|case\s+fan|"
    r"^\s*fan\s*-|\b(?:80|92|120|140)mm\s+fan\b|\bx-fan\b|\bjonsbo\s+fan\b|\bfan\.air\b)",
    re.I,
)
_COOLER_FALSE_RE = re.compile(r"(подставк\w*\s+для\s+ноут|cooling\s+pad|ноутбук|термопаст|thermal\s+paste)", re.I)
_RAM_RE = re.compile(
    r"(\bddr[345]\b|оперативн\w*\s+памят|\bdimm\b|\bsodimm\b|\bso-dimm\b|\budimm\b)",
    re.I,
)
_RAM_FALSE_RE = re.compile(r"(\bmb\b|motherboard|материн|видеокарт|\brtx\b|\bgtx\b|\bssd\b|ноутбук|моноблок|monoblok|\baio\b)", re.I)
_SSD_RE = re.compile(
    r"(\bssd\b|\bnvme\b|\bm\.?2\s*(2280|2242|2230|nvme|pcie|sata)?\b|\bhdd\b|жестк\w*\s+диск|накопител)",
    re.I,
)
_SSD_FALSE_RE = re.compile(r"(бокс\s+для|карман\s+для|enclosure|переходник|адаптер|радиатор\s+для\s+ssd|кабел|hub|хаб)", re.I)
_MONITOR_RE = _MONITOR_WORD_RE
_CHAIR_RE = re.compile(r"(кресл|\bchair\b|\bdxracer\b|\bcougar\s+(armor|hotrod|defensor|fusion|terminator)\b|\bandaseat\b|\b2e\s+gaming\s+(bushido|ogre|hebi|cha)\b)", re.I)
_HEADSET_RE = re.compile(r"(наушник|гарнитур|\bheadset\b|\bhedaset\b|\bheadphone|\bearphone|\bearbuds|\bairpods\b|\btws\b)", re.I)
_HEADSET_FALSE_RE = re.compile(r"(подставк\w*\s+для\s+наушник|\bheadset\s+stand\b|амбушюр|чехол\s+для\s+наушник|кабел\w*\s+для\s+наушник)", re.I)
_KEYBOARD_RE = re.compile(r"(клавиатур|\bклав\.|\bклв\b|\bkeyboard\b|\blegion\s+k\d{3}\b)", re.I)
_KEYBOARD_FALSE_RE = re.compile(r"(клавиатур\w*\s+для\s+ноут|key\s*\+\s*mouse|keyboard\s*\+\s*mouse)", re.I)
_MOUSE_RE = re.compile(r"(мышь|мышк|\bmouse\b)", re.I)
_MOUSE_FALSE_RE = re.compile(r"(коврик|\bmouse\s*pad\b|\bmousepad\b|\bpad\b|глайд|ножк|key\s*\+\s*mouse|keyboard\s*\+\s*mouse)", re.I)
_SPEAKER_INLINE_RE = re.compile(r"(\bspeaker\b|колонк|акустич|сабвуфер|soundbar)", re.I)


def _is_monitor_text(txt: str) -> bool:
    if _MONITOR_FALSE_RE.search(txt):
        return False
    # Never classify a full PC (CPU + DDR + SSD) as a monitor
    if _FULL_PC_SPEC_RE.search(txt) or _EXPLICIT_LAPTOP_WORD_RE.search(txt) or _SYSTEM_AIO_DESKTOP_RE.search(txt):
        return False
    if _MONITOR_WORD_RE.search(txt):
        return True
    if _MONITOR_MODEL_FAMILY_RE.search(txt) and not _MOUSE_RE.search(txt) and not _KEYBOARD_RE.search(txt) and not _HEADSET_RE.search(txt):
        return True
    if _MONITOR_SPEC_COMBO_RE.search(txt) and _MONITOR_DISPLAY_TRAIT_RE.search(txt):
        return True
    return False


def _is_aio_or_desktop_text(txt: str) -> bool:
    if _COOLER_RE.search(txt) and not re.search(r"(моноблок|monoblok|all[- ]in[- ]one|ideacentre|omnistudio|prostudio|elitestudio)", txt, re.I):
        return False
    if _SYSTEM_AIO_DESKTOP_RE.search(txt):
        return True
    if _FULL_PC_SPEC_RE.search(txt) and not _EXPLICIT_LAPTOP_WORD_RE.search(txt):
        if _AIO_DESKTOP_SCREEN_OR_BUNDLE_RE.search(txt):
            return True
    return False


def _is_standalone_mousepad(txt: str) -> bool:
    return bool(_MOUSEPAD_ONLY_RE.search(txt) and not _KEYBOARD_RE.search(txt))


def _is_laptop_text(txt: str) -> bool:
    if _ACCESSORY_TRAP_RE.search(txt) or _is_standalone_mousepad(txt):
        return False
    if _is_monitor_text(txt):
        return False
    if _is_aio_or_desktop_text(txt):
        return False
    if _EXPLICIT_LAPTOP_WORD_RE.search(txt):
        return True
    if _LAPTOP_ONLY_SERIES_RE.search(txt):
        return True
    if _LAPTOP_BRAND_FULL_SPEC_RE.search(txt):
        return True
    if _LAPTOP_SHARED_SERIES_RE.search(txt) and _FULL_PC_SPEC_RE.search(txt):
        return True
    return False


def _classify_single_text(txt: str, brand: str = "") -> str:
    low = txt.lower().strip()
    if not low:
        return "other"

    # 0. Explicit PC Cases first when title begins with Корпус/Case (cases may mention built-in monitor/AIO/fans)
    if re.match(r"^\s*(?:корпус|case)\b", low) and not _CASE_FALSE_RE.search(txt):
        return "case"

    # 1. Explicit Motherboards before Monitor/RAM/CPU (MB descriptions mention "support 3 monitors", DDR4/DDR5, LGA1700)
    if _MB_RE.search(txt) and not _FULL_PC_SPEC_RE.search(txt) and not _SYSTEM_AIO_DESKTOP_RE.search(txt):
        return "mb"

    # 2. Explicit Accessory Traps (backpacks, standalone mousepads, stands, brackets, enclosures, thermal paste, racks)
    if _ACCESSORY_TRAP_RE.search(txt) or _is_standalone_mousepad(txt):
        return "other"

    # 3. Standalone Monitors BEFORE Laptops (so HP OMEN 27qs G2, Lenovo LOQ 25-10, LG UltraGear, etc. are ALWAYS monitors!)
    if _is_monitor_text(txt):
        return "monitor"

    # 4. Standalone Peripherals BEFORE Laptops (so HP OMEN Mouse/Keyboard/Headset, Defender Katana Mouse, Redragon Predator Mouse are NEVER laptops!)
    if not _FULL_PC_SPEC_RE.search(txt) and not _EXPLICIT_LAPTOP_WORD_RE.search(txt) and not _SYSTEM_AIO_DESKTOP_RE.search(txt):
        if _CHAIR_RE.search(txt):
            return "chair"
        if _HEADSET_RE.search(txt) and not _HEADSET_FALSE_RE.search(txt):
            return "headset"
        if (_KEYBOARD_RE.search(txt) and not _KEYBOARD_FALSE_RE.search(txt)) or "ms combo" in low:
            return "keyboard"
        if _MOUSE_RE.search(txt) and not _MOUSE_FALSE_RE.search(txt):
            return "mouse"
        if _SPEAKER_INLINE_RE.search(txt):
            return "other"

    # 5. Full systems: AIO / Monoblok / Desktop FIRST, then Laptop
    if _is_aio_or_desktop_text(txt):
        return "other"
    if _is_laptop_text(txt):
        return "laptop"

    # 6. Gaming chairs
    if _CHAIR_RE.search(txt):
        return "chair"

    # 7. GPUs (before RAM/CPU)
    if _GPU_RE.search(txt):
        return "gpu"

    # 8. CPUs
    if _CPU_RE.search(txt) and not _COOLER_RE.search(txt) and "корпус" not in low:
        return "cpu"

    # 9. Cases (before PSU/Cooler because cases can include bundled PSU or AIO)
    if _CASE_RE.search(txt) and not _CASE_FALSE_RE.search(txt):
        return "case"

    # 10. Coolers
    if _COOLER_RE.search(txt) and not _COOLER_FALSE_RE.search(txt):
        return "cooler"

    # 11. PSUs
    if _PSU_RE.search(txt) and not _PSU_FALSE_RE.search(txt):
        return "psu"

    # 12. RAM
    if _RAM_RE.search(txt) and not _RAM_FALSE_RE.search(txt):
        return "ram"

    # 13. SSD / Storage
    if _SSD_RE.search(txt) and not _SSD_FALSE_RE.search(txt):
        return "ssd"

    # 14. Headsets / Keyboards / Mice fallback
    if _HEADSET_RE.search(txt) and not _HEADSET_FALSE_RE.search(txt):
        return "headset"
    if (_KEYBOARD_RE.search(txt) and not _KEYBOARD_FALSE_RE.search(txt)) or "ms combo" in low:
        return "keyboard"
    if _MOUSE_RE.search(txt) and not _MOUSE_FALSE_RE.search(txt):
        return "mouse"

    return "other"


def classify_product(name: str, params: str = "", brand: str = "") -> str:
    """
    Determine canonical hardware category from product name, model, and technical parameters.
    Name/model/spec signals ALWAYS override potentially wrong supplier folder/category labels in `params`.
    """
    clean_name = str(name or "").strip()
    clean_params = str(params or "").strip()

    # 1. Classify strictly from name + brand first so wrong supplier folder labels in `params`
    #    (e.g., supplier putting a Gaming Monitor under "Ноутбуки") can NEVER poison the category!
    name_cat = _classify_single_text(clean_name, brand=brand)
    if name_cat != "other":
        return name_cat

    # If name itself is already a confirmed AIO/Desktop or explicit accessory trap, do NOT let params override it!
    if clean_name and (_ACCESSORY_TRAP_RE.search(clean_name) or _is_aio_or_desktop_text(clean_name)):
        return "other"

    # 2. Only consult `params` when name itself had no clear category (e.g. bare SKU like "B760M-K")
    if clean_params:
        combined_cat = _classify_single_text(f"{clean_name} {clean_params}".strip(), brand=brand)
        return combined_cat

    return "other"


def sanitize_supplier_category_params(name: str, params: str = "", brand: str = "") -> Tuple[str, bool]:
    """
    Detect and remove wrong supplier folder/category labels stored in `params`
    when they conflict with the real category inferred from `name`.
    Returns (cleaned_params, was_corrected).
    """
    raw_params = str(params or "").strip()
    if not raw_params:
        return "", False

    real_cat = classify_product(name, "", brand)
    if real_cat == "other":
        # Check if name is an AIO/monoblok/accessory while supplier labeled it laptop/monitor/etc.
        if _ACCESSORY_TRAP_RE.search(name) or _is_aio_or_desktop_text(name):
            param_cat = _classify_single_text(raw_params, brand=brand)
            if param_cat != "other":
                return "", True
        return raw_params, False

    param_cat = _classify_single_text(raw_params, brand=brand)
    if param_cat != "other" and param_cat != real_cat:
        # Supplier put this product under a wrong category folder (e.g. Monitor under "Ноутбуки")!
        return "", True
    return raw_params, False


def extract_specs(name: str, category: str, params: str = "") -> Dict[str, Any]:
    txt = f"{name} {params}".strip()
    low = txt.lower()
    specs: Dict[str, Any] = {}

    # Socket detection
    socket = ""
    if re.search(r"lga\s*1851|core\s+ultra|\bultra\s+[579]\s+\d{3}|[bhz]860|z890", low):
        socket = "LGA1851"
    elif re.search(r"lga\s*1700|alder\s+lake|raptor\s+lake|\bi[3579]\s*[-]?\s*1[234]\d{3}|[bhz][67][1679]0|h610|h670|h770|b660|b760|z690|z790", low):
        socket = "LGA1700"
    elif re.search(r"lga\s*1200|\bi[3579]\s*[-]?\s*1[01]\d{3}|h410|h510|b460|b560|z490|z590", low):
        socket = "LGA1200"
    elif re.search(r"\bam5\b|ryzen\s+[579]\s*[- ]?[789]\d{3}|a620|b650|b850|x670|x870e?", low):
        socket = "AM5"
    elif re.search(r"\bam4\b|ryzen\s+[3579]\s*[- ]?[12345]\d{3}|a320|a520|b450|b550|x570", low):
        socket = "AM4"
    elif re.search(r"lga\s*1151|h310|h110|b360|b365", low):
        socket = "LGA1151"
    elif re.search(r"lga\s*1155|h61\b", low):
        socket = "LGA1155"

    if socket and category in ("cpu", "mb"):
        specs["socket"] = socket

    # RAM Type detection
    ram_type = ""
    if re.search(r"\bddr5\b|\bd5\b", low):
        ram_type = "DDR5"
    elif re.search(r"\bddr4\b|\bd4\b", low):
        ram_type = "DDR4"
    elif re.search(r"\bddr3\b|\bd3\b", low):
        ram_type = "DDR3"
    elif category == "mb" and socket == "AM5":
        ram_type = "DDR5"
    elif category == "mb" and socket == "LGA1851":
        ram_type = "DDR5"
    elif category == "mb" and socket in ("AM4", "LGA1200"):
        ram_type = "DDR4"

    if ram_type and category in ("ram", "mb"):
        specs["ram_type"] = ram_type

    # Category-specific specs
    if category == "cpu":
        has_igpu = True
        if re.search(r"\b\d{4,5}k?f\b|\b2\d{2}kf\b", low):
            has_igpu = False
        elif "ryzen" in low and re.search(r"ryzen\s+[3579]\s*[- ]?[12345]\d{3}(?!g)", low):
            has_igpu = False
        specs["has_igpu"] = has_igpu

        # Estimate CPU TDP and gaming tier (1-100)
        tdp = 65
        score = 50
        if re.search(r"i9|ultra\s*9|9950|9900|7950|7900|9800x3d|7800x3d", low):
            tdp, score = 150, 98
        elif re.search(r"i7|ultra\s*7|9700|7700|5800|5700", low):
            tdp, score = 125, 86
        elif re.search(r"14600|13600|12600|245k|250k|9600|7600|7500f", low):
            tdp, score = 105, 78
        elif re.search(r"i5|ultra\s*5|ryzen\s*5|5600|5500", low):
            tdp, score = 65, 68
        elif re.search(r"i3|ryzen\s*3", low):
            tdp, score = 60, 52
        else:
            tdp, score = 55, 38
        specs["tdp_w"] = tdp
        specs["cpu_score"] = score

    elif category == "gpu":
        m_vram = re.search(r"(\d{1,2})\s*gb", low)
        if m_vram:
            specs["vram_gb"] = int(m_vram.group(1))
        # GPU gaming score (1-100) and TDP
        gpu_table = [
            (r"5090", 500, 100),
            (r"5080|4090", 360, 96),
            (r"5070\s*ti|4080", 300, 92),
            (r"5070|4070\s*ti|7900\s*xt|9070\s*xt", 250, 86),
            (r"5060\s*ti|4070|7800\s*xt|9070", 200, 78),
            (r"5060|4060\s*ti|3070|7700\s*xt|6800", 170, 72),
            (r"4060|3060\s*ti|7600\s*xt|6700", 140, 64),
            (r"3060|7600|6650|6600|arc\s*b580", 130, 56),
            (r"3050|2060|1660|5050|arc\s*a750", 115, 45),
            (r"1650|6500|6400|1050", 75, 34),
            (r"1030|730|710|210", 35, 16),
        ]
        tdp, score = 150, 52
        for pat, w, sc in gpu_table:
            if re.search(pat, low):
                tdp, score = w, sc
                break
        specs["tdp_w"] = tdp
        specs["gpu_score"] = score

    elif category == "ram":
        is_sodimm = bool(re.search(r"so-?dimm?|ноутбук|laptop", low))
        specs["form_factor"] = "SODIMM" if is_sodimm else "DIMM"
        m_cap = re.search(r"(\d{1,3})\s*gb", low)
        if m_cap:
            specs["capacity_gb"] = int(m_cap.group(1))
        m_mhz = re.search(r"(\d{4})\s*mhz", low)
        if m_mhz:
            specs["speed_mhz"] = int(m_mhz.group(1))

    elif category == "ssd":
        is_ext = bool(re.search(r"\bext\b|external|внешн|\busb\b|type-c|portable", low))
        is_hdd = bool(re.search(r"\bhdd\b|жестк|rpm|5400|5700|7200", low)) and "ssd" not in low
        specs["external"] = is_ext
        specs["storage_type"] = "HDD" if is_hdd else ("NVMe M.2" if re.search(r"nvme|m\.?2|pcie", low) else "SATA SSD")
        m_tb = re.search(r"(\d+(?:\.\d+)?)\s*tb", low)
        m_gb = re.search(r"(\d{3,4})\s*gb", low)
        if m_tb:
            specs["capacity_gb"] = int(float(m_tb.group(1)) * 1000)
        elif m_gb:
            specs["capacity_gb"] = int(m_gb.group(1))

    elif category == "psu":
        m_w = re.search(r"\b(350|400|450|500|550|600|650|700|750|800|850|1000|1200|1300|1600)\s*(?:w|вт)?\b", low)
        if not m_w:
            m_w = re.search(r"\b(?:pf|pk|pl|pn|pq|px|dq|mwe|a|rm|cx|cv|vx|vp|sp|sc|gx|eco|p)(\d{3,4})\b", low)
        if m_w:
            w = int(m_w.group(1))
            if 300 <= w <= 2000:
                specs["wattage"] = w
        if re.search(r"platinum|titanium", low):
            specs["efficiency"] = "80+ Platinum"
        elif "gold" in low:
            specs["efficiency"] = "80+ Gold"
        elif "bronze" in low:
            specs["efficiency"] = "80+ Bronze"
        elif "80+" in low or "80 plus" in low:
            specs["efficiency"] = "80+ Standard"

    elif category == "cooler":
        is_liquid = bool(re.search(r"водян|liquid|aio|240|280|360|420|mystique|le\d{3}|ls\d{3}|lt\d{3}|lq\d{3}|zoomflow|frostflow|poseidon", low))
        is_case_fan = bool(
            re.search(
                r"вентилятор\s+для\s+корп|case\s+fan|корпусн\w*\s+вентилятор|\bfan\s+pack\b|\b3\s*in\s*1\b|"
                r"^\s*fan\s*-|\b(?:80|92|120|140)mm\s+fan\b|\bx-fan\b|\bjonsbo\s+fan\b|\bfan\.air\b",
                low,
            )
        )
        specs["cooler_type"] = "Case Fan" if is_case_fan else ("Liquid AIO" if is_liquid else "Air Tower")

    elif category == "monitor":
        m_in = re.search(r"\b(\d{2}(?:[.,]\d)?)\s*(?:\"|”|''|inch|дюйм)", low)
        if m_in:
            specs["screen_inch"] = m_in.group(1).replace(",", ".") + '"'
        m_hz = re.search(r"(\d{2,3})\s*hz", low)
        if m_hz:
            specs["refresh_hz"] = f"{m_hz.group(1)} Hz"
        m_ms = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ms|mc|мс)\b", low)
        if m_ms:
            specs["response_ms"] = f"{m_ms.group(1).replace(',', '.')} ms"
        for panel in ("QD-OLED", "OLED", "Mini-LED", "Fast IPS", "IPS", "VA", "TN"):
            if re.search(rf"\b{re.escape(panel.lower())}\b", low):
                specs["panel"] = panel
                break
        for res_pat, res_lbl in [
            (r"4k|uhd|3840\s*[x×]\s*2160", "4K UHD 3840×2160"),
            (r"uwqhd|3440\s*[x×]\s*1440", "UWQHD 3440×1440"),
            (r"wqhd", "WQHD 3440×1440" if "3440" in low else "QHD 2560×1440"),
            (r"qhd|2560\s*[x×]\s*1440|2k\b", "QHD 2560×1440"),
            (r"wqxga|2520\s*[x×]\s*1600", "WQXGA 2520×1600"),
            (r"fhd|1920\s*[x×]\s*1080|full\s*hd", "FHD 1920×1080"),
        ]:
            if re.search(res_pat, low):
                specs["resolution"] = res_lbl
                break

    elif category == "case":
        specs["includes_psu"] = bool(re.search(r"\+\s*\d{3}w|с\s+блок\w*\s+питан|with\s+psu|\d{3}w\s+psu|\b450w\b", low))

    return specs


def is_builder_eligible(category: str, specs: Dict[str, Any], name: str) -> bool:
    if category not in ALL_BUILDER_SLOTS:
        return False
    low = name.lower()
    if category == "monitor" and "portable" in low:
        return False
    if category == "ram" and specs.get("form_factor") == "SODIMM":
        return False
    if category == "ssd" and (specs.get("external") or specs.get("storage_type") == "HDD"):
        return False
    if category == "cooler" and specs.get("cooler_type") == "Case Fan":
        return False
    if category == "psu" and not specs.get("wattage"):
        return False
    if category == "mb" and not specs.get("socket"):
        return False
    if category == "cpu" and ("xeon" in low or not specs.get("socket")):
        return False
    return True


def check_build_compatibility(parts: Dict[str, Optional[Dict[str, Any]]]) -> Dict[str, Any]:
    """Evaluate PC build compatibility, estimated power draw, and 1080p game FPS."""
    issues: List[Dict[str, str]] = []
    cpu = parts.get("cpu")
    mb = parts.get("mb")
    ram = parts.get("ram")
    gpu = parts.get("gpu")
    psu = parts.get("psu")

    cpu_s = (cpu or {}).get("specs") or {}
    mb_s = (mb or {}).get("specs") or {}
    ram_s = (ram or {}).get("specs") or {}
    gpu_s = (gpu or {}).get("specs") or {}
    psu_s = (psu or {}).get("specs") or {}

    # 1. CPU vs Motherboard socket
    if cpu and mb:
        cs = cpu_s.get("socket")
        ms = mb_s.get("socket")
        if cs and ms and cs != ms:
            issues.append({
                "severity": "error",
                "uz": f"Protsessor {cs}, ona plata {ms} — soket mos emas",
                "ru": f"Процессор {cs}, материнская плата {ms} — сокет не совпадает",
            })

    # 2. RAM type vs Motherboard
    if ram and mb:
        rt = ram_s.get("ram_type")
        mt = mb_s.get("ram_type")
        if rt and mt and rt != mt:
            issues.append({
                "severity": "error",
                "uz": f"Operativ xotira {rt}, ona plata {mt} — xotira turi mos emas",
                "ru": f"Оперативная память {rt}, материнская плата {mt} — тип памяти не совпадает",
            })
        if ram_s.get("form_factor") == "SODIMM":
            issues.append({
                "severity": "error",
                "uz": "Tanlangan xotira noutbuk uchun (SODIMM) — stol kompyuteriga tushmaydi",
                "ru": "Выбранная память для ноутбука (SODIMM) — не подходит для ПК",
            })

    # 3. Power draw vs PSU wattage
    cpu_w = int(cpu_s.get("tdp_w") or (65 if cpu else 0))
    gpu_w = int(gpu_s.get("tdp_w") or (150 if gpu else 0))
    est_power = cpu_w + gpu_w + 90
    recommended_psu = int(math.ceil((est_power * 1.35) / 50.0) * 50)
    if psu and psu_s.get("wattage"):
        psu_w = int(psu_s["wattage"])
        if psu_w < est_power + 50:
            issues.append({
                "severity": "error",
                "uz": f"Blok pitaniya quvvati ({psu_w}W) kam — kamida {recommended_psu}W tavsiya etiladi",
                "ru": f"Мощность блока питания ({psu_w}W) мала — рекомендуется от {recommended_psu}W",
            })
        elif psu_w < recommended_psu:
            issues.append({
                "severity": "warning",
                "uz": f"Blok pitaniya ({psu_w}W) chegara holatida — zaxira uchun {recommended_psu}W ma'qul",
                "ru": f"Блок питания ({psu_w}W) впритык — для запаса лучше {recommended_psu}W",
            })

    # 4. No integrated graphics & no GPU
    if cpu and not gpu and cpu_s.get("has_igpu") is False:
        issues.append({
            "severity": "warning",
            "uz": "Bu protsessorda ichki grafika yo'q — videokarta tanlash tavsiya etiladi",
            "ru": "У этого процессора нет встроенной графики — нужно добавить видеокарту",
        })

    # 5. Estimate 1080p FPS
    cpu_score = int(cpu_s.get("cpu_score") or 55)
    if gpu:
        gpu_score = int(gpu_s.get("gpu_score") or 55)
        combined = gpu_score * 0.72 + cpu_score * 0.28
        cs2_fps = int(round(75 + (cpu_score * 1.65 + gpu_score * 1.95)))
        dota_fps = int(round(65 + (cpu_score * 1.15 + gpu_score * 1.35)))
        cp_fps = int(round(max(22, (combined - 18) * 1.65)))
    else:
        # Integrated graphics estimate
        cs2_fps = int(round(45 + cpu_score * 0.65))
        dota_fps = int(round(40 + cpu_score * 0.55))
        cp_fps = int(round(14 + cpu_score * 0.18))

    has_error = any(i["severity"] == "error" for i in issues)
    has_warn = any(i["severity"] == "warning" for i in issues)
    status = "error" if has_error else ("warning" if has_warn else "ok")

    return {
        "status": status,
        "compatible": not has_error,
        "issues": issues,
        "estimated_power_w": est_power,
        "recommended_psu_w": recommended_psu,
        "fps": [
            {"game": "CS2", "fps": min(420, cs2_fps), "pct": min(100, int(cs2_fps / 3.6))},
            {"game": "Dota 2", "fps": min(280, dota_fps), "pct": min(100, int(dota_fps / 2.4))},
            {"game": "Cyberpunk 2077", "fps": min(180, cp_fps), "pct": min(100, int(cp_fps / 1.45))},
        ],
    }


# ---------------------------------------------------------------------------
# Persistent SQLite Storage (Orders, Overrides, Custom Products, Settings)
# ---------------------------------------------------------------------------

DEFAULT_SETTINGS: Dict[str, str] = {
    "store_name": "Aidelcom",
    "phone_1": "+998 90 000 00 00",
    "phone_2": "",
    "work_hours": "Har kuni 10:00 - 20:00",
    "work_hours_ru": "Ежедневно 10:00 - 20:00",
    "telegram_handle": "@delcomuz",
    "store_address_uz": "Toshkent sh., Malika savdo majmuasi",
    "store_address_ru": "г. Ташкент, торговый комплекс Малика",
    "installment_months": "12",
    "installment_markup_pct": "24",
    "admin_pin": "",
    "tg_bot_token": "",
    "admin_chat_id": "",
}


class MiniAppStorage:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_no TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'new',
                    customer_name TEXT NOT NULL DEFAULT '',
                    tg_user_id TEXT NOT NULL DEFAULT '',
                    tg_username TEXT NOT NULL DEFAULT '',
                    client_token TEXT NOT NULL DEFAULT '',
                    lang TEXT NOT NULL DEFAULT 'uz',
                    phone TEXT NOT NULL,
                    address TEXT NOT NULL DEFAULT '',
                    location_lat REAL,
                    location_lng REAL,
                    note TEXT NOT NULL DEFAULT '',
                    items_json TEXT NOT NULL,
                    total_uzs INTEGER NOT NULL,
                    total_usd REAL NOT NULL,
                    usd_rate REAL NOT NULL,
                    markup_percent REAL NOT NULL,
                    include_assembly INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS product_overrides (
                    product_id TEXT PRIMARY KEY,
                    hidden INTEGER NOT NULL DEFAULT 0,
                    in_stock INTEGER,
                    custom_price_usd REAL,
                    old_price_uzs INTEGER,
                    custom_category TEXT,
                    featured INTEGER NOT NULL DEFAULT 0,
                    badge TEXT NOT NULL DEFAULT '',
                    description TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS custom_products (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    brand TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT 'other',
                    price_usd REAL NOT NULL,
                    old_price_uzs INTEGER,
                    in_stock INTEGER NOT NULL DEFAULT 1,
                    hidden INTEGER NOT NULL DEFAULT 0,
                    featured INTEGER NOT NULL DEFAULT 0,
                    badge TEXT NOT NULL DEFAULT 'new',
                    description TEXT NOT NULL DEFAULT '',
                    specs_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS bot_order_requests (
                    request_token TEXT PRIMARY KEY,
                    chat_id TEXT NOT NULL,
                    product_id TEXT NOT NULL,
                    qty INTEGER NOT NULL DEFAULT 1,
                    phone TEXT NOT NULL DEFAULT '',
                    state TEXT NOT NULL DEFAULT 'draft',
                    order_no TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)",
                    (k, v),
                )

    # --- Settings ---
    def get_settings(self) -> Dict[str, str]:
        with self._conn() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
        out = dict(DEFAULT_SETTINGS)
        for r in rows:
            out[r["key"]] = r["value"]
        return out

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, str]:
        with self._conn() as conn:
            for k, v in updates.items():
                if k in DEFAULT_SETTINGS:
                    conn.execute(
                        "INSERT INTO app_settings (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (k, "" if v is None else str(v).strip()),
                    )
        return self.get_settings()

    # --- Overrides ---
    def get_overrides(self) -> Dict[str, Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM product_overrides").fetchall()
        return {r["product_id"]: dict(r) for r in rows}

    def upsert_override(self, product_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        existing = self.get_overrides().get(product_id) or {}
        merged = {
            "product_id": product_id,
            "hidden": int(bool(data["hidden"])) if "hidden" in data else int(existing.get("hidden", 0)),
            "in_stock": (None if data["in_stock"] is None else int(bool(data["in_stock"])))
            if "in_stock" in data
            else existing.get("in_stock"),
            "custom_price_usd": (
                None if data["custom_price_usd"] in (None, "") else float(data["custom_price_usd"])
            )
            if "custom_price_usd" in data
            else existing.get("custom_price_usd"),
            "old_price_uzs": (
                None if data["old_price_uzs"] in (None, "") else int(data["old_price_uzs"])
            )
            if "old_price_uzs" in data
            else existing.get("old_price_uzs"),
            "custom_category": (data["custom_category"] or None)
            if "custom_category" in data
            else existing.get("custom_category"),
            "featured": int(bool(data["featured"])) if "featured" in data else int(existing.get("featured", 0)),
            "badge": str(data["badge"]) if "badge" in data else str(existing.get("badge", "")),
            "description": str(data["description"]) if "description" in data else str(existing.get("description", "")),
            "updated_at": now,
        }
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO product_overrides
                  (product_id, hidden, in_stock, custom_price_usd, old_price_uzs, custom_category, featured, badge, description, updated_at)
                VALUES
                  (:product_id, :hidden, :in_stock, :custom_price_usd, :old_price_uzs, :custom_category, :featured, :badge, :description, :updated_at)
                ON CONFLICT(product_id) DO UPDATE SET
                  hidden=excluded.hidden,
                  in_stock=excluded.in_stock,
                  custom_price_usd=excluded.custom_price_usd,
                  old_price_uzs=excluded.old_price_uzs,
                  custom_category=excluded.custom_category,
                  featured=excluded.featured,
                  badge=excluded.badge,
                  description=excluded.description,
                  updated_at=excluded.updated_at
                """,
                merged,
            )
        return merged

    # --- Custom products ---
    def list_custom_products(self) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM custom_products ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def create_custom_product(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        pid = "c_" + hashlib.sha1(f"{data['name']}|{now}".encode("utf-8")).hexdigest()[:10]
        rec = {
            "id": pid,
            "name": str(data["name"]).strip(),
            "brand": str(data.get("brand", "")).strip(),
            "category": str(data.get("category") or classify_product(str(data["name"]))).strip(),
            "price_usd": float(data["price_usd"]),
            "old_price_uzs": int(data["old_price_uzs"]) if data.get("old_price_uzs") else None,
            "in_stock": int(bool(data.get("in_stock", True))),
            "hidden": int(bool(data.get("hidden", False))),
            "featured": int(bool(data.get("featured", False))),
            "badge": str(data.get("badge", "new")).strip(),
            "description": str(data.get("description", "")).strip(),
            "specs_json": json.dumps(data.get("specs") or {}, ensure_ascii=False),
            "created_at": now,
        }
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO custom_products
                  (id, name, brand, category, price_usd, old_price_uzs, in_stock, hidden, featured, badge, description, specs_json, created_at)
                VALUES
                  (:id, :name, :brand, :category, :price_usd, :old_price_uzs, :in_stock, :hidden, :featured, :badge, :description, :specs_json, :created_at)
                """,
                rec,
            )
        return rec

    def update_custom_product(self, pid: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM custom_products WHERE id=?", (pid,)).fetchone()
            if not row:
                return None
            cur = dict(row)
            for field in ("name", "brand", "category", "badge", "description"):
                if field in data and data[field] is not None:
                    cur[field] = str(data[field]).strip()
            if "price_usd" in data and data["price_usd"] not in (None, ""):
                cur["price_usd"] = float(data["price_usd"])
            if "custom_price_usd" in data and data["custom_price_usd"] not in (None, ""):
                cur["price_usd"] = float(data["custom_price_usd"])
            if "old_price_uzs" in data:
                cur["old_price_uzs"] = int(data["old_price_uzs"]) if data["old_price_uzs"] else None
            for bfield in ("in_stock", "hidden", "featured"):
                if bfield in data and data[bfield] is not None:
                    cur[bfield] = int(bool(data[bfield]))
            conn.execute(
                """
                UPDATE custom_products SET
                  name=:name, brand=:brand, category=:category, price_usd=:price_usd,
                  old_price_uzs=:old_price_uzs, in_stock=:in_stock, hidden=:hidden,
                  featured=:featured, badge=:badge, description=:description
                WHERE id=:id
                """,
                cur,
            )
            return cur

    def delete_custom_product(self, pid: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM custom_products WHERE id=?", (pid,))
            return cur.rowcount > 0

    # --- Telegram Bot order drafts (duplicate-click protection) ---
    def save_bot_order_request(
        self,
        request_token: str,
        chat_id: Any,
        product_id: str,
        qty: int,
        phone: str = "",
        state: str = "draft",
        order_no: str = "",
    ) -> None:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO bot_order_requests
                  (request_token, chat_id, product_id, qty, phone, state, order_no, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(request_token) DO UPDATE SET
                  chat_id=excluded.chat_id,
                  product_id=excluded.product_id,
                  qty=excluded.qty,
                  phone=excluded.phone,
                  state=excluded.state,
                  order_no=excluded.order_no,
                  updated_at=excluded.updated_at
                """,
                (
                    str(request_token),
                    str(chat_id),
                    str(product_id),
                    int(qty),
                    str(phone or ""),
                    str(state or "draft"),
                    str(order_no or ""),
                    now,
                    now,
                ),
            )

    def get_bot_order_request(self, request_token: str) -> Optional[Dict[str, Any]]:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM bot_order_requests WHERE request_token=?",
                (str(request_token),),
            ).fetchone()
        return dict(row) if row else None

    # --- Orders ---
    def create_order(self, order: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        with self._conn() as conn:
            row = conn.execute("SELECT COALESCE(MAX(id), 0) AS mx FROM orders").fetchone()
            next_num = 1001 + int(row["mx"])
            order_no = f"AD-{next_num}"
            cur = conn.execute(
                """
                INSERT INTO orders
                  (order_no, created_at, status, customer_name, tg_user_id, tg_username, client_token,
                   lang, phone, address, location_lat, location_lng, note, items_json,
                   total_uzs, total_usd, usd_rate, markup_percent, include_assembly)
                VALUES (?, ?, 'new', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_no,
                    now,
                    order.get("customer_name", ""),
                    str(order.get("tg_user_id", "")),
                    order.get("tg_username", ""),
                    order.get("client_token", ""),
                    order.get("lang", "uz"),
                    order["phone"],
                    order.get("address", ""),
                    order.get("location_lat"),
                    order.get("location_lng"),
                    order.get("note", ""),
                    json.dumps(order["items"], ensure_ascii=False),
                    int(order["total_uzs"]),
                    float(order["total_usd"]),
                    float(order["usd_rate"]),
                    float(order["markup_percent"]),
                    int(bool(order.get("include_assembly", True))),
                ),
            )
            oid = cur.lastrowid
            saved = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        return self._row_to_order(dict(saved))

    def list_orders(
        self,
        status: Optional[str] = None,
        tg_user_id: Optional[str] = None,
        client_token: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if status and status in VALID_ORDER_STATUSES:
            clauses.append("status = ?")
            params.append(status)
        if tg_user_id or client_token:
            sub = []
            if tg_user_id:
                sub.append("tg_user_id = ?")
                params.append(str(tg_user_id))
            if client_token:
                sub.append("client_token = ?")
                params.append(str(client_token))
            clauses.append("(" + " OR ".join(sub) + ")")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM orders {where} ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_order(dict(r)) for r in rows]

    def update_order_status(self, order_id: int, status: str) -> Optional[Dict[str, Any]]:
        if status not in VALID_ORDER_STATUSES:
            return None
        with self._conn() as conn:
            conn.execute("UPDATE orders SET status=? WHERE id=?", (status, order_id))
            row = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
        return self._row_to_order(dict(row)) if row else None

    def delete_order(self, order_id: int) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM orders WHERE id=?", (order_id,))
            return cur.rowcount > 0

    @staticmethod
    def _row_to_order(r: Dict[str, Any]) -> Dict[str, Any]:
        r["items"] = json.loads(r.pop("items_json", "[]"))
        r["include_assembly"] = bool(r.get("include_assembly", 1))
        return r


# ---------------------------------------------------------------------------
# Unified Catalog Projection (Live CatalogStore + Overrides + Custom Products)
# ---------------------------------------------------------------------------

def build_catalog_items(
    store: CatalogStore,
    storage: MiniAppStorage,
    include_admin_fields: bool = False,
    include_hidden: bool = False,
) -> List[Dict[str, Any]]:
    overrides = storage.get_overrides()
    custom_rows = storage.list_custom_products()
    items: List[Dict[str, Any]] = []
    seen_ids = set()

    # 1. Custom admin-created products first
    for c in custom_rows:
        if c["hidden"] and not include_hidden:
            continue
        price_usd = float(c["price_usd"])
        price_uzs = round_to_thousand(price_usd * store.usd_rate)
        cat = c["category"]
        auto_specs = extract_specs(c["name"], cat)
        try:
            extra_specs = json.loads(c.get("specs_json") or "{}")
            if isinstance(extra_specs, dict):
                auto_specs.update(extra_specs)
        except Exception:
            pass
        item: Dict[str, Any] = {
            "id": c["id"],
            "name": c["name"],
            "brand": c["brand"],
            "category": cat,
            "price_usd": price_usd,
            "price_uzs": price_uzs,
            "old_price_uzs": c["old_price_uzs"],
            "in_stock": bool(c["in_stock"]),
            "featured": bool(c["featured"]),
            "badge": c["badge"] or "",
            "description": c["description"] or "",
            "specs": auto_specs,
            "builder_eligible": is_builder_eligible(cat, auto_specs, c["name"]),
            "is_custom": True,
        }
        if include_admin_fields:
            item["hidden"] = bool(c["hidden"])
            item["source"] = "Custom"
            item["base_price"] = price_usd
            item["base_currency"] = "USD"
        items.append(item)
        seen_ids.add(c["id"])

    # 2. Live CatalogStore products (model-based dedup for customers: Delcom FP MAX/PCCooler -> Delcom -> cheapest in-stock across Age/FortPro/R23)
    raw_products = [p for p in store.all_products() if p.price > 0]
    if not include_admin_fields:
        def _customer_sort_key(p: Product) -> Tuple[int, int, float]:
            avail = 0 if is_in_stock(p.stock) else 1
            if is_delcom_priority_case_cooler(p):
                prio = 0
            elif SUPPLIER_PRIORITY.get(p.source.lower(), 5) == 1:
                prio = 1
            else:
                prio = 2
            cost_usd = p.price / store.usd_rate if p.currency.upper() == "UZS" else p.price
            return (avail, prio, cost_usd)

        raw_products.sort(key=_customer_sort_key)

    seen_names = set()
    seen_models = set()
    for p in raw_products:
        pid = stable_product_id(p)
        if pid in seen_ids:
            continue
        clean_name = strip_supplier_artifacts(p.name)
        if not clean_name:
            continue
        nkey = normalize_key(clean_name)
        mkey = p.model_key or nkey
        if not include_admin_fields and (nkey in seen_names or mkey in seen_models):
            continue
        seen_names.add(nkey)
        seen_models.add(mkey)
        seen_ids.add(pid)

        ov = overrides.get(pid) or {}
        hidden = bool(ov.get("hidden", 0))
        if hidden and not include_hidden:
            continue

        category = ov.get("custom_category") or classify_product(clean_name, p.params, p.brand)
        specs = extract_specs(clean_name, category, p.params)

        if ov.get("custom_price_usd") is not None:
            final_usd = float(ov["custom_price_usd"])
            final_uzs = round_to_thousand(final_usd * store.usd_rate)
        else:
            final_usd, final_uzs = store.compute_unit_prices(p.price, p.currency, product=p, category=category)

        in_stock = (
            bool(ov["in_stock"])
            if ov.get("in_stock") is not None
            else is_in_stock(p.stock)
        )

        item = {
            "id": pid,
            "name": clean_name,
            "brand": p.brand or "",
            "category": category,
            "price_usd": final_usd,
            "price_uzs": final_uzs,
            "old_price_uzs": ov.get("old_price_uzs"),
            "in_stock": in_stock,
            "featured": bool(ov.get("featured", 0)),
            "badge": ov.get("badge") or "",
            "description": ov.get("description") or p.params or "",
            "specs": specs,
            "builder_eligible": is_builder_eligible(category, specs, clean_name),
            "is_custom": False,
        }
        if is_delcom_priority_case_cooler(p, category_hint=category):
            item["_delcom_priority"] = True
        if include_admin_fields:
            item["hidden"] = hidden
            item["source"] = p.source
            item["base_price"] = p.price
            item["base_currency"] = p.currency
            item["sku"] = p.sku
            item["model"] = p.model
            item["model_key"] = p.model_key
            item["stock"] = p.stock
            item["date"] = p.date
            item["telegram_url"] = p.source_url if p.source_url.startswith("http") else ""
        items.append(item)

    return items


def _pick_closest(
    candidates: List[Dict[str, Any]],
    target_usd: float,
    predicate=None,
    prefer_delcom_priority: bool = False,
) -> Optional[Dict[str, Any]]:
    pool = [c for c in candidates if c["in_stock"] and (predicate(c) if predicate else True)]
    if not pool:
        pool = [c for c in candidates if (predicate(c) if predicate else True)]
    if not pool:
        return None
    if prefer_delcom_priority:
        prio_pool = [c for c in pool if c.get("_delcom_priority") and c["price_usd"] <= max(target_usd * 2.2, 220.0)]
        if prio_pool:
            prio_pool.sort(key=lambda x: abs(x["price_usd"] - target_usd))
            return prio_pool[0]
    pool.sort(key=lambda x: abs(x["price_usd"] - target_usd))
    return pool[0]


def build_auto_presets(all_items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Generate 4 guaranteed-compatible PC build presets directly from live inventory."""
    by_slot: Dict[str, List[Dict[str, Any]]] = {s: [] for s in CORE_SLOTS}
    for it in all_items:
        cat = it["category"]
        if cat in by_slot and it.get("builder_eligible"):
            by_slot[cat].append(it)

    tier_specs = [
        {
            "id": "office",
            "uz": "Ofis",
            "ru": "Офис",
            "cpu_usd": 115,
            "need_igpu": True,
            "need_gpu": False,
            "gpu_usd": 0,
            "mb_usd": 85,
            "ram_usd": 30,
            "ssd_usd": 45,
            "cooler_usd": 18,
            "psu_usd": 38,
            "min_psu_w": 450,
            "case_usd": 35,
        },
        {
            "id": "gaming_start",
            "uz": "Gaming Start",
            "ru": "Gaming Start",
            "cpu_usd": 135,
            "need_igpu": False,
            "need_gpu": True,
            "gpu_usd": 310,
            "mb_usd": 105,
            "ram_usd": 45,
            "ssd_usd": 65,
            "cooler_usd": 28,
            "psu_usd": 58,
            "min_psu_w": 600,
            "case_usd": 55,
        },
        {
            "id": "gaming_pro",
            "uz": "Gaming Pro",
            "ru": "Gaming Pro",
            "cpu_usd": 240,
            "need_igpu": False,
            "need_gpu": True,
            "gpu_usd": 560,
            "mb_usd": 165,
            "ram_usd": 85,
            "ssd_usd": 95,
            "cooler_usd": 55,
            "psu_usd": 95,
            "min_psu_w": 750,
            "case_usd": 85,
        },
        {
            "id": "studio",
            "uz": "Studio",
            "ru": "Studio",
            "cpu_usd": 420,
            "need_igpu": False,
            "need_gpu": True,
            "gpu_usd": 950,
            "mb_usd": 260,
            "ram_usd": 160,
            "ssd_usd": 160,
            "cooler_usd": 110,
            "psu_usd": 140,
            "min_psu_w": 850,
            "case_usd": 130,
        },
    ]

    presets: List[Dict[str, Any]] = []
    for cfg in tier_specs:
        cpu = _pick_closest(
            by_slot["cpu"],
            cfg["cpu_usd"],
            predicate=(lambda c: c["specs"].get("has_igpu") is True) if cfg["need_igpu"] else None,
        )
        cpu_socket = (cpu or {}).get("specs", {}).get("socket")
        prefer_ddr4 = cfg["id"] == "office"
        mb = _pick_closest(
            by_slot["mb"],
            cfg["mb_usd"],
            predicate=(
                lambda m: (not cpu_socket or m["specs"].get("socket") == cpu_socket)
                and (not prefer_ddr4 or m["specs"].get("ram_type") == "DDR4")
            ),
        )
        if not mb and cpu_socket:
            mb = _pick_closest(by_slot["mb"], cfg["mb_usd"], predicate=lambda m: m["specs"].get("socket") == cpu_socket)
        mb_ram = (mb or {}).get("specs", {}).get("ram_type")
        min_ram_gb = 32 if cfg["id"] == "studio" else (16 if cfg["id"] in ("gaming_start", "gaming_pro") else 8)
        ram = _pick_closest(
            by_slot["ram"],
            cfg["ram_usd"],
            predicate=lambda r: (not mb_ram or r["specs"].get("ram_type") == mb_ram)
            and int(r["specs"].get("capacity_gb") or 8) >= min_ram_gb,
        )
        if not ram:
            ram = _pick_closest(
                by_slot["ram"],
                cfg["ram_usd"],
                predicate=(lambda r: r["specs"].get("ram_type") == mb_ram) if mb_ram else None,
            )
        ssd = _pick_closest(by_slot["ssd"], cfg["ssd_usd"])
        gpu = _pick_closest(by_slot["gpu"], cfg["gpu_usd"]) if cfg["need_gpu"] else None
        cooler = _pick_closest(by_slot["cooler"], cfg["cooler_usd"], prefer_delcom_priority=True)
        psu = _pick_closest(
            by_slot["psu"],
            cfg["psu_usd"],
            predicate=lambda p: int(p["specs"].get("wattage") or 0) >= cfg["min_psu_w"],
        )
        case = _pick_closest(by_slot["case"], cfg["case_usd"], prefer_delcom_priority=True)

        chosen = {
            "cpu": cpu,
            "cooler": cooler,
            "ram": ram,
            "mb": mb,
            "ssd": ssd,
            "gpu": gpu,
            "psu": psu,
            "case": case,
        }
        total_uzs = sum(int(p["price_uzs"]) for p in chosen.values() if p)
        total_usd = round(sum(float(p["price_usd"]) for p in chosen.values() if p), 1)
        presets.append(
            {
                "id": cfg["id"],
                "uz": cfg["uz"],
                "ru": cfg["ru"],
                "slots": {k: (v["id"] if v else None) for k, v in chosen.items()},
                "total_uzs": total_uzs,
                "total_usd": total_usd,
            }
        )
    # Strip internal priority helper key from public items so supplier hints never leak!
    for it in all_items:
        it.pop("_delcom_priority", None)
    return presets
