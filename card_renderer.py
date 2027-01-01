"""
AIDelcom V5 — Professional DELCOM Product Card Renderer (Python Pillow).

Zero generative AI: creates unified 1080x1080 minimalist retail cards
optimized for Telegram & iPhone readability on a pure white background.
  - Base card: NO price baked in (prices stay live in Telegram captions).
  - Priced card: dynamically renders live UZS price when customer explicitly requests it.
  - Gentle edge-only white-background cleanup preserves original product shape & colors.
"""

from __future__ import annotations

import hashlib
import io
import os
from collections import deque
from functools import lru_cache
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

CARD_SIZE = 1080
BG_WHITE = (255, 255, 255)
INK_PRIMARY = (15, 23, 42)      # #0F172A deep slate
INK_SECONDARY = (71, 85, 105)   # #475569 slate
INK_MUTED = (100, 116, 139)     # #64748B
BRAND_ACCENT = (14, 116, 144)   # #0E7490 crisp tech cyan-blue
BRAND_DARK = (11, 18, 32)       # #0B1220
BORDER_LIGHT = (226, 232, 240)  # #E2E8F0
CHIP_BG = (241, 245, 249)       # #F1F5F9
CHIP_BORDER = (226, 232, 240)
PRICE_BG = (15, 23, 42)
PRICE_ACCENT = (16, 185, 129)   # #10B981 emerald

_FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
]
_FONT_REG_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
]


def _load_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = _FONT_BOLD_CANDIDATES if bold else _FONT_REG_CANDIDATES
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def format_uzs_price(amount: int) -> str:
    return f"{int(round(amount)):,}".replace(",", " ") + " so'm"


def _corner_samples(img: Image.Image) -> List[Tuple[int, int, int]]:
    rgb = img.convert("RGB")
    w, h = rgb.size
    m = max(2, min(w, h) // 40)
    coords = [
        (m, m), (w - 1 - m, m), (m, h - 1 - m), (w - 1 - m, h - 1 - m),
        (w // 2, m), (w // 2, h - 1 - m), (m, h // 2), (w - 1 - m, h // 2),
    ]
    return [rgb.getpixel((max(0, min(w - 1, x)), max(0, min(h - 1, y)))) for x, y in coords]


def analyze_image_cleanliness(raw_bytes: bytes) -> dict:
    """
    Validate raw image quality, dimensions, aspect ratio, and detect clean white
    backgrounds vs obvious store promotional banners.
    """
    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            w, h = im.size
            fmt = (im.format or "").upper()
            has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
            if w < 260 or h < 260:
                return {"ok": False, "reason": f"low_resolution ({w}x{h})", "w": w, "h": h}
            aspect = w / float(h)
            if aspect < 0.42 or aspect > 2.35:
                return {"ok": False, "reason": f"bad_aspect_ratio ({aspect:.2f})", "w": w, "h": h}

            # Composite alpha onto white for inspection
            if has_alpha:
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, BG_WHITE)
                bg.paste(rgba, mask=rgba.split()[3])
                check_img = bg
            else:
                check_img = im.convert("RGB")

            samples = _corner_samples(check_img)
            corners = samples[:4]
            white_corners = sum(1 for r, g, b in corners if r >= 236 and g >= 236 and b >= 236)
            light_corners = sum(1 for r, g, b in corners if r >= 215 and g >= 215 and b >= 215 and max(r, g, b) - min(r, g, b) <= 22)

            # Detect harsh colored promotional header/footer bars (saturated red/orange/yellow/purple banners)
            saturated_corners = sum(
                1 for r, g, b in corners
                if (max(r, g, b) - min(r, g, b)) >= 90 and max(r, g, b) >= 130
            )
            # Check top strip uniformity for promo store ribbon
            small = check_img.resize((64, 64), Image.Resampling.BILINEAR)
            top_sat = 0
            for x in range(64):
                r, g, b = small.getpixel((x, 2))
                if (max(r, g, b) - min(r, g, b)) >= 95 and max(r, g, b) >= 140:
                    top_sat += 1
            promo_banner_suspected = (saturated_corners >= 3) or (top_sat >= 42)

            return {
                "ok": not promo_banner_suspected,
                "reason": "promo_banner_detected" if promo_banner_suspected else "ok",
                "w": w,
                "h": h,
                "format": fmt,
                "has_alpha": has_alpha,
                "white_bg": has_alpha or white_corners >= 3,
                "light_uniform_bg": has_alpha or light_corners >= 4,
            }
    except Exception as exc:
        return {"ok": False, "reason": f"invalid_image: {exc}", "w": 0, "h": 0}


def analyze_monitor_front_view(raw_bytes: bytes) -> dict:
    """
    Deterministic (0 AI tokens, <15ms) front-view check for monitor product photos.
    Rejects narrow side-profile shots (fg_aspect < 0.90) and distinguishes bright/detailed
    front-facing display panels from uniformly dark matte plastic rear/back panels.
    """
    try:
        prod_img, is_clean_white = prepare_product_photo(raw_bytes)
        pw, ph = prod_img.size
        if pw <= 0 or ph <= 0:
            return {"ok": False, "is_front_likely": False, "fg_aspect": 0.0, "front_score": 0.0, "reason": "empty_image"}
        fg_aspect = pw / float(ph)
        if fg_aspect < 0.90:
            return {
                "ok": False,
                "is_front_likely": False,
                "fg_aspect": round(fg_aspect, 3),
                "front_score": 0.0,
                "reason": f"monitor_side_profile (fg_aspect={fg_aspect:.2f})",
            }

        # Inspect upper screen interior (excluding bezel & stand at bottom 32%)
        crop = prod_img.crop(
            (int(pw * 0.10), int(ph * 0.08), max(1, int(pw * 0.90)), max(1, int(ph * 0.65)))
        ).resize((48, 32), Image.Resampling.BILINEAR)
        pixels = list(crop.get_flattened_data()) if hasattr(crop, "get_flattened_data") else list(crop.getdata())
        total_px = max(1, len(pixels))
        bright_px = 0
        colorful_px = 0
        dark_matte_px = 0
        lum_sum = 0.0
        for r, g, b in pixels:
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            sat = max(r, g, b) - min(r, g, b)
            lum_sum += lum
            if lum >= 80:
                bright_px += 1
            if sat >= 28 and lum >= 45:
                colorful_px += 1
            if lum <= 55 and sat <= 20:
                dark_matte_px += 1

        mean_lum = lum_sum / total_px
        bright_ratio = bright_px / total_px
        colorful_ratio = colorful_px / total_px
        dark_matte_ratio = dark_matte_px / total_px

        # Rear/back monitor photos are mostly uniform matte dark plastic (>72% dark low-sat pixels)
        rear_suspected = (dark_matte_ratio >= 0.70 and bright_ratio < 0.22 and colorful_ratio < 0.18)
        ideal_aspect = 1.10 <= fg_aspect <= 2.30

        front_score = 0.45
        if ideal_aspect:
            front_score += 0.20
        if is_clean_white:
            front_score += 0.10
        if not rear_suspected:
            front_score += 0.15
        if bright_ratio >= 0.25 or colorful_ratio >= 0.20 or mean_lum >= 75:
            front_score += 0.10

        return {
            "ok": True,
            "is_front_likely": (not rear_suspected) and ideal_aspect,
            "rear_suspected": rear_suspected,
            "fg_aspect": round(fg_aspect, 3),
            "front_score": round(min(1.0, front_score), 3),
            "reason": "rear_view_suspected" if rear_suspected else "front_ok",
        }
    except Exception as exc:
        return {"ok": False, "is_front_likely": False, "fg_aspect": 0.0, "front_score": 0.0, "reason": f"error: {exc}"}


def prepare_product_photo(raw_bytes: bytes) -> Tuple[Image.Image, bool]:
    """
    Load product image cleanly without altering product geometry or colors.
    - Transparent PNG/WebP -> composited onto pure white (#FFFFFF).
    - Uniform light-gray/off-white studio backdrop -> conservative edge-connected
      flood-fill turns ONLY outer studio border pure white so product blends seamlessly.
    - Non-white real lifestyle/studio photo -> kept untouched, returns is_clean_white=False
      so renderer frames it tastefully with a thin border.
    """
    with Image.open(io.BytesIO(raw_bytes)) as opened:
        im = ImageOps.exif_transpose(opened)
        has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
        if has_alpha:
            rgba = im.convert("RGBA")
            # Tight crop transparent margins
            alpha_bbox = rgba.split()[3].getbbox()
            if alpha_bbox:
                rgba = rgba.crop(alpha_bbox)
            canvas = Image.new("RGB", rgba.size, BG_WHITE)
            canvas.paste(rgba, mask=rgba.split()[3])
            return canvas, True

        rgb = im.convert("RGB")

    # Check if all 4 corners are near-white / very light uniform studio backdrop
    corners = _corner_samples(rgb)[:4]
    is_near_white = all(
        r >= 228 and g >= 228 and b >= 228 and (max(r, g, b) - min(r, g, b)) <= 18
        for r, g, b in corners
    )
    if not is_near_white:
        return rgb, False

    # Already pure white? Trim excess white padding so product fills showcase nicely
    if all(r >= 250 and g >= 250 and b >= 250 for r, g, b in corners):
        trimmed = _trim_white_border(rgb, threshold=248)
        return trimmed, True

    # Conservative edge-connected flood-fill ONLY on a downsampled max-900px copy
    # so it stays super fast (<40ms) and NEVER touches product interiors!
    work = rgb.copy()
    work.thumbnail((900, 900), Image.Resampling.LANCZOS)
    w, h = work.size
    avg_r = sum(c[0] for c in corners) / 4.0
    avg_g = sum(c[1] for c in corners) / 4.0
    avg_b = sum(c[2] for c in corners) / 4.0
    px = work.load()
    visited = bytearray(w * h)
    q = deque()

    def _is_bg(r: int, g: int, b: int) -> bool:
        return (
            r >= 222
            and g >= 222
            and b >= 222
            and abs(r - avg_r) <= 18
            and abs(g - avg_g) <= 18
            and abs(b - avg_b) <= 18
        )

    for x in range(w):
        for y in (0, h - 1):
            idx = y * w + x
            if not visited[idx] and _is_bg(*px[x, y]):
                visited[idx] = 1
                q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            idx = y * w + x
            if not visited[idx] and _is_bg(*px[x, y]):
                visited[idx] = 1
                q.append((x, y))

    while q:
        cx, cy = q.popleft()
        px[cx, cy] = BG_WHITE
        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                nidx = ny * w + nx
                if not visited[nidx]:
                    r, g, b = px[nx, ny]
                    if _is_bg(r, g, b):
                        visited[nidx] = 1
                        q.append((nx, ny))

    trimmed = _trim_white_border(work, threshold=248)
    return trimmed, True


def _trim_white_border(img: Image.Image, threshold: int = 248) -> Image.Image:
    gray = img.convert("L")
    mask = gray.point(lambda v: 255 if v < threshold else 0)
    bbox = mask.getbbox()
    if not bbox:
        return img
    # Keep tiny 8px safety margin
    x0, y0, x1, y1 = bbox
    w, h = img.size
    if (x1 - x0) < w * 0.15 or (y1 - y0) < h * 0.15:
        return img
    return img.crop((max(0, x0 - 6), max(0, y0 - 6), min(w, x1 + 6), min(h, y1 + 6)))


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_width: int, max_lines: int = 2) -> List[str]:
    words = text.split()
    if not words:
        return []
    lines: List[str] = []
    cur = words[0]
    for w in words[1:]:
        test = f"{cur} {w}"
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = test
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines - 1:
                break
    remaining_idx = sum(len(ln.split()) for ln in lines)
    leftover = " ".join(words[remaining_idx:]).strip()
    if leftover:
        # Ellipsize last line only if it overflows max_width
        while leftover:
            bbox = draw.textbbox((0, 0), leftover, font=font)
            if (bbox[2] - bbox[0]) <= max_width:
                break
            if len(leftover) <= 4:
                break
            leftover = leftover[:-4].rstrip() + "..."
        lines.append(leftover)
    return lines[:max_lines]


def _draw_delcom_header(draw: ImageDraw.ImageDraw, category_label: str) -> None:
    """Draw minimalist vector-style DELCOM logo mark + subtle category pill."""
    # Left geometric tech mark (clean rounded square + stylized 'D')
    lx, ly = 56, 40
    draw.rounded_rectangle([lx, ly, lx + 48, ly + 48], radius=12, fill=BRAND_DARK)
    # Inner accent bar
    draw.rounded_rectangle([lx + 11, ly + 11, lx + 20, ly + 37], radius=3, fill=BRAND_ACCENT)
    draw.arc([lx + 13, ly + 11, lx + 37, ly + 37], start=270, end=90, fill=BG_WHITE, width=5)

    # DELCOM wordmark
    font_brand = _load_font(34, bold=True)
    font_sub = _load_font(15, bold=False)
    draw.text((lx + 62, ly + 1), "DELCOM", font=font_brand, fill=BRAND_DARK)
    draw.text((lx + 64, ly + 38), "TECH STORE  •  UZBEKISTAN", font=font_sub, fill=INK_MUTED)

    # Right category pill
    if category_label:
        font_cat = _load_font(20, bold=True)
        cat_txt = category_label.upper()
        cb = draw.textbbox((0, 0), cat_txt, font=font_cat)
        cw = (cb[2] - cb[0]) + 36
        ch = 38
        cx1 = CARD_SIZE - 56
        cx0 = cx1 - cw
        cy0 = ly + 6
        draw.rounded_rectangle([cx0, cy0, cx1, cy0 + ch], radius=19, fill=CHIP_BG, outline=CHIP_BORDER, width=1)
        draw.text((cx0 + 18, cy0 + 8), cat_txt, font=font_cat, fill=BRAND_ACCENT)

    # Subtle top divider
    draw.line([(56, 108), (CARD_SIZE - 56, 108)], fill=BORDER_LIGHT, width=2)


def render_product_card(
    raw_image_bytes: bytes,
    brand: str,
    display_name: str,
    category_label: str,
    specs: List[str],
    output_path: Optional[str] = None,
    price_uzs: Optional[int] = None,
    quality: int = 86,
) -> Tuple[bytes, str]:
    """
    Render a unified 1080x1080 DELCOM product card (JPEG bytes + sha256).
    Base cards MUST leave price_uzs=None (price stays live in Telegram caption).
    When price_uzs is explicitly provided (on-demand customer request), renders
    a crisp live UZS price pill in the top-right / footer.
    """
    canvas = Image.new("RGB", (CARD_SIZE, CARD_SIZE), BG_WHITE)
    draw = ImageDraw.Draw(canvas)

    # 1. Top DELCOM header
    _draw_delcom_header(draw, category_label)

    # 2. Product image showcase area: x=[84..996], y=[132..682] (912 x 550)
    prod_img, is_clean_white = prepare_product_photo(raw_image_bytes)
    box_w, box_h = 880, 520
    box_cx, box_cy = CARD_SIZE // 2, 405

    # Aspect-ratio-preserving high-quality resize (never distorts product!)
    src_w, src_h = prod_img.size
    scale = min(box_w / float(src_w), box_h / float(src_h))
    # Don't overly upscale tiny images beyond 1.6x
    scale = min(scale, 1.6)
    new_w = max(1, int(round(src_w * scale)))
    new_h = max(1, int(round(src_h * scale)))
    resized = prod_img.resize((new_w, new_h), Image.Resampling.LANCZOS)

    px0 = box_cx - new_w // 2
    py0 = box_cy - new_h // 2

    if not is_clean_white:
        # Subtle minimalist frame for studio/lifestyle photos that don't have white borders
        pad = 10
        draw.rounded_rectangle(
            [px0 - pad, py0 - pad, px0 + new_w + pad, py0 + new_h + pad],
            radius=18,
            fill=(248, 250, 252),
            outline=BORDER_LIGHT,
            width=2,
        )
    canvas.paste(resized, (px0, py0))

    # 3. Lower info zone divider
    draw.line([(56, 694), (CARD_SIZE - 56, 694)], fill=BORDER_LIGHT, width=2)

    # 4. Brand Eyebrow + Model Title
    y_cursor = 716
    if brand:
        font_eyebrow = _load_font(22, bold=True)
        draw.text((60, y_cursor), brand.upper(), font=font_eyebrow, fill=BRAND_ACCENT)
        y_cursor += 32

    # Auto-fit model title (readable on iPhone screens!)
    title_max_w = CARD_SIZE - 120
    title_font = _load_font(42, bold=True)
    lines = _wrap_text(draw, display_name, title_font, title_max_w, max_lines=2)
    if len(lines) == 2 and lines[1].endswith("..."):
        title_font = _load_font(34, bold=True)
        lines = _wrap_text(draw, display_name, title_font, title_max_w, max_lines=2)

    line_h = int(title_font.size * 1.24)
    for ln in lines:
        draw.text((60, y_cursor), ln, font=title_font, fill=INK_PRIMARY)
        y_cursor += line_h

    # 5. Technical Specs (3-5 clean retail pills/chips wrapping neatly)
    y_cursor += 16
    clean_specs = [s.strip() for s in specs if s and s.strip()][:5]
    font_spec = _load_font(23, bold=False)
    chip_h = 46
    chip_pad_x = 20
    gap_x, gap_y = 14, 14
    x_cur = 60
    max_x = CARD_SIZE - 60

    for spec in clean_specs:
        txt = spec if len(spec) <= 38 else (spec[:35].rstrip() + "...")
        sb = draw.textbbox((0, 0), txt, font=font_spec)
        sw = (sb[2] - sb[0]) + chip_pad_x * 2 + 16
        if x_cur + sw > max_x and x_cur > 60:
            x_cur = 60
            y_cursor += chip_h + gap_y
        if y_cursor + chip_h > CARD_SIZE - 70:
            break
        draw.rounded_rectangle(
            [x_cur, y_cursor, x_cur + sw, y_cursor + chip_h],
            radius=12,
            fill=CHIP_BG,
            outline=CHIP_BORDER,
            width=1,
        )
        # Small cyan bullet dot
        draw.ellipse([x_cur + 14, y_cursor + 19, x_cur + 22, y_cursor + 27], fill=BRAND_ACCENT)
        draw.text((x_cur + 30, y_cursor + 10), txt, font=font_spec, fill=INK_SECONDARY)
        x_cur += sw + gap_x

    # 6. Optional on-demand Live UZS Price Badge (ONLY when explicitly requested!)
    if price_uzs is not None and price_uzs > 0:
        price_str = format_uzs_price(price_uzs)
        font_price = _load_font(34, bold=True)
        pb = draw.textbbox((0, 0), price_str, font=font_price)
        pw = (pb[2] - pb[0]) + 56
        ph = 64
        px1 = CARD_SIZE - 56
        px0_b = px1 - pw
        py0_b = 132
        draw.rounded_rectangle([px0_b, py0_b, px1, py0_b + ph], radius=18, fill=PRICE_BG)
        draw.ellipse([px0_b + 18, py0_b + 26, px0_b + 30, py0_b + 38], fill=PRICE_ACCENT)
        draw.text((px0_b + 40, py0_b + 12), price_str, font=font_price, fill=BG_WHITE)

    # 7. Minimalist footer bar
    font_foot = _load_font(18, bold=False)
    draw.text((60, CARD_SIZE - 42), "DELCOM  •  @delcomuz", font=font_foot, fill=INK_MUTED)
    right_txt = "Original mahsulot"
    rb = draw.textbbox((0, 0), right_txt, font=font_foot)
    draw.text((CARD_SIZE - 60 - (rb[2] - rb[0]), CARD_SIZE - 42), right_txt, font=font_foot, fill=INK_MUTED)

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True, subsampling=0)
    out_bytes = buf.getvalue()
    sha = hashlib.sha256(out_bytes).hexdigest()

    if output_path:
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        tmp_path = f"{output_path}.tmp"
        with open(tmp_path, "wb") as f:
            f.write(out_bytes)
        os.replace(tmp_path, output_path)

    return out_bytes, sha


def stamp_price_on_existing_card(card_path: str, price_uzs: int) -> bytes:
    """
    Fast on-demand (<15ms) live UZS price stamp onto an already-rendered 1080x1080 DELCOM card.
    """
    with Image.open(card_path) as im:
        canvas = im.convert("RGB")
    draw = ImageDraw.Draw(canvas)
    price_str = format_uzs_price(price_uzs)
    font_price = _load_font(34, bold=True)
    pb = draw.textbbox((0, 0), price_str, font=font_price)
    pw = (pb[2] - pb[0]) + 56
    ph = 64
    px1 = CARD_SIZE - 56
    px0_b = px1 - pw
    py0_b = 132
    draw.rounded_rectangle([px0_b, py0_b, px1, py0_b + ph], radius=18, fill=PRICE_BG)
    draw.ellipse([px0_b + 18, py0_b + 26, px0_b + 30, py0_b + 38], fill=PRICE_ACCENT)
    draw.text((px0_b + 40, py0_b + 12), price_str, font=font_price, fill=BG_WHITE)

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=88, optimize=True, progressive=True, subsampling=0)
    return buf.getvalue()


# V7 portrait presentation: reuse the verified base photo; no image search or AI.
# The key includes base file version and all live fields, so old prices cannot
# be returned after a catalog update. Cache only bounded in-process JPEG bytes.
def _fit_card_text(draw, text, width, start=42, minimum=17, bold=True):
    text = str(text or "").strip()
    for size in range(start, minimum - 1, -1):
        font = _load_font(size, bold=bold)
        if draw.textlength(text, font=font) <= width:
            return text, font
    font = _load_font(minimum, bold=bold)
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…", font


def live_stock_label(product):
    raw = product.get("stock_qty")
    qty = str(raw).strip() if raw is not None else ""
    if not qty:
        return "Ombor holatini aniqlashtiring", False
    if not product.get("in_stock", True):
        return "Omborda yo'q", False
    if qty.isdigit():
        n = int(qty)
        return (f"Omborda bor: {n} dona", True) if n > 0 else ("Omborda yo'q", False)
    return "Ombor holatini aniqlashtiring", False


def render_live_product_card(product, price_uzs):
    if not product.get("is_ready_verified") or product.get("mismatch_warning"):
        raise ValueError("verified product card required")
    path = str(product.get("card_path") or "")
    stat = os.stat(path)
    status, confirmed = live_stock_label(product)
    name = str(product.get("display_name") or product.get("model") or "")
    model = str(product.get("model") or name)
    if name == model and product.get("category_label"):
        name = " ".join(filter(None, [product.get("brand"), product["category_label"].lower()]))
        if product.get("category") == "mb":
            model = model.removeprefix("MB ").removeprefix((product.get("brand") or "") + " ")
            model = model.removesuffix(" LGA1700")
    return _render_live_card_cached(
        path, stat.st_mtime_ns, stat.st_size, str(product.get("card_sha256") or ""),
        name, model, max(0, int(price_uzs or 0)), status, confirmed,
    )


@lru_cache(maxsize=48)
def _render_live_card_cached(path, mtime_ns, size, sha, name, model, price, status, confirmed):
    with Image.open(path) as im:
        base = ImageOps.exif_transpose(im).convert("RGB")
    # Legacy verified photos have no template. Clean near-white studio borders onto pure white.
    if base.size == (CARD_SIZE, CARD_SIZE):
        photo = base.crop((56, 120, 1024, 693))
    else:
        with open(path, "rb") as fh:
            photo, _ = prepare_product_photo(fh.read())
    canvas = Image.new("RGB", (1080, 1350), BG_WHITE)
    draw = ImageDraw.Draw(canvas)
    _draw_delcom_header(draw, "")
    subtitle, f = _fit_card_text(draw, "Kompyuter va elektronika do'koni", 600, 27, 18, False)
    draw.text((425, 52), subtitle, font=f, fill=INK_SECONDARY)
    photo = ImageOps.contain(photo, (990, 750), method=Image.Resampling.LANCZOS)
    canvas.paste(photo, ((1080 - photo.width)//2, 120 + (750-photo.height)//2))
    draw.rounded_rectangle((48, 900, 56, 946), radius=4, fill=(37, 99, 235))
    draw.text((76, 900), "Mahsulot nomi", font=_load_font(30), fill=INK_SECONDARY)
    text, font = _fit_card_text(draw, name, 980, 49, 20)
    draw.text((48, 956), text, font=font, fill=INK_PRIMARY)
    draw.text((48, 1045), "Model", font=_load_font(28), fill=INK_SECONDARY)
    draw.text((568, 1045), "Narxi", font=_load_font(28), fill=INK_SECONDARY)
    draw.rounded_rectangle((48, 1090, 548, 1175), radius=15, fill=(243,244,246))
    draw.rounded_rectangle((568, 1090, 1032, 1175), radius=15, fill=(219,234,254))
    t, f = _fit_card_text(draw, model, 462, 35, 16)
    draw.text((67, 1111), t, font=f, fill=INK_PRIMARY)
    t, f = _fit_card_text(draw, format_uzs_price(price) if price > 0 else "Narx aniqlashtiriladi", 424, 36, 18)
    draw.text((587, 1111), t, font=f, fill=(30,64,175))
    t, f = _fit_card_text(draw, status, 920, 32, 18)
    w = min(984, int(draw.textlength(t,font=f)) + 44)
    draw.rounded_rectangle((48, 1210, 48+w, 1290), radius=16,
                           fill=(22,163,74) if confirmed else (226,232,240))
    draw.text((70, 1230), t, font=f, fill=BG_WHITE if confirmed else INK_PRIMARY)
    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=90, optimize=True, progressive=True, subsampling=0)
    return buf.getvalue()
