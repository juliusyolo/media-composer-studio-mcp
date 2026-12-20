"""Pillow-based CJK+English typography, SRT/VTT parser, subtitle overlays, cards, badges & contact sheets.

All visual typography is rendered via Pillow into transparent RGBA PNGs and composited using FFmpeg's
standard `overlay` filter, completely avoiding `drawtext` / `libass` build dependencies across OSes.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .ffmpeg_util import parse_color
from .presets import CAPTION_STYLES

_CJK_RE = re.compile(r"[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]")
_NO_LINE_START_PUNCT = set("，。！？、；：）》】」』.,!?;:)]}%”’")

_MAC_CJK_FONTS = [
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/Library/Fonts/NotoSansCJK-Bold.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
]

_LINUX_CJK_FONTS = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
]

_WIN_CJK_FONTS = [
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/YuGothB.ttc",
    "C:/Windows/Fonts/malgunbd.ttf",
]

_MAC_LATIN_FONTS = [
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
]

_LINUX_LATIN_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]

_WIN_LATIN_FONTS = [
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arial.ttf",
]

_DISCOVERED_FONTS_CACHE: Optional[Dict[str, Any]] = None


@dataclass
class CaptionEntry:
    start: float
    end: float
    text: str


def has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(text or ""))


def _scan_linux_font_dirs(patterns: Sequence[str]) -> List[str]:
    found: List[str] = []
    roots = [Path("/usr/share/fonts"), Path.home() / ".local" / "share" / "fonts"]
    for root in roots:
        if not root.is_dir():
            continue
        for pat in patterns:
            try:
                for p in sorted(root.rglob(pat)):
                    if p.is_file():
                        found.append(str(p))
                        if len(found) >= 6:
                            return found
            except OSError:
                continue
    return found


def discover_fonts(force_refresh: bool = False) -> Dict[str, Any]:
    """Discover available CJK and Latin TrueType/OpenType fonts on macOS, Linux, or Windows."""
    global _DISCOVERED_FONTS_CACHE
    if _DISCOVERED_FONTS_CACHE is not None and not force_refresh:
        return _DISCOVERED_FONTS_CACHE

    cjk_candidates = _MAC_CJK_FONTS + _LINUX_CJK_FONTS + _WIN_CJK_FONTS
    latin_candidates = _MAC_LATIN_FONTS + _LINUX_LATIN_FONTS + _WIN_LATIN_FONTS

    cjk_found = [p for p in cjk_candidates if os.path.isfile(p)]
    latin_found = [p for p in latin_candidates if os.path.isfile(p)]

    if not cjk_found and os.path.isdir("/usr/share/fonts"):
        cjk_found.extend(_scan_linux_font_dirs(["*NotoSansCJK*", "*SourceHanSans*", "*WenQuanYi*"]))
    if not latin_found and os.path.isdir("/usr/share/fonts"):
        latin_found.extend(_scan_linux_font_dirs(["*DejaVuSans-Bold*", "*DejaVuSans*", "*LiberationSans*"]))

    # Deduplicate preserving order
    cjk_found = list(dict.fromkeys(cjk_found))
    latin_found = list(dict.fromkeys(latin_found))

    _DISCOVERED_FONTS_CACHE = {
        "cjk_fonts": cjk_found,
        "latin_fonts": latin_found,
        "preferred_cjk": cjk_found[0] if cjk_found else None,
        "preferred_latin": latin_found[0] if latin_found else (cjk_found[0] if cjk_found else None),
    }
    return _DISCOVERED_FONTS_CACHE


def load_font(
    size: int,
    text: str = "",
    font_path: Optional[str] = None,
    prefer_cjk: bool = False,
) -> Tuple[ImageFont.ImageFont, Optional[str]]:
    """Load the best available Pillow font for `text` at `size` px, returning (font, resolved_path)."""
    px = max(8, int(round(size)))
    fonts_info = discover_fonts()

    candidates: List[str] = []
    if font_path and os.path.isfile(os.path.expanduser(font_path)):
        candidates.append(os.path.expanduser(font_path))

    need_cjk = prefer_cjk or has_cjk(text)
    if need_cjk:
        candidates.extend(fonts_info["cjk_fonts"])
        candidates.extend(fonts_info["latin_fonts"])
    else:
        candidates.extend(fonts_info["latin_fonts"])
        candidates.extend(fonts_info["cjk_fonts"])

    for cand in candidates:
        try:
            return ImageFont.truetype(cand, size=px), cand
        except Exception:
            continue

    try:
        return ImageFont.load_default(size=px), None
    except TypeError:
        return ImageFont.load_default(), None


def _measure_text_width(text: str, font: ImageFont.ImageFont, stroke_width: int = 0) -> float:
    if not text:
        return 0.0
    try:
        bbox = font.getbbox(text, stroke_width=stroke_width)
        return float(bbox[2] - bbox[0])
    except Exception:
        try:
            return float(font.getlength(text)) + stroke_width * 2
        except Exception:
            return float(len(text) * 10)


def _char_weight(ch: str) -> float:
    return 1.85 if _CJK_RE.match(ch) else 1.0


def wrap_text(
    text: str,
    font: ImageFont.ImageFont,
    max_width_px: int,
    stroke_width: int = 0,
    max_chars_per_line: Optional[int] = None,
) -> List[str]:
    """Pixel-aware word + CJK wrapping so captions and titles never clip off-screen."""
    raw_lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: List[str] = []

    for para in raw_lines:
        para = para.strip()
        if not para:
            continue

        # Tokenize into Latin words, whitespace, or individual CJK chars
        tokens: List[str] = re.findall(
            r"[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]"
            r"|\s+|[^\s\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]+",
            para,
        )

        cur = ""
        for tok in tokens:
            if not cur and tok.isspace():
                continue
            cand = cur + tok
            cand_strip = cand.strip()
            too_wide = _measure_text_width(cand_strip, font, stroke_width) > max_width_px
            too_many_chars = False
            if max_chars_per_line is not None and max_chars_per_line > 0:
                # Count weighted length so mixed CJK/Latin wraps naturally
                wlen = sum(_char_weight(c) for c in cand_strip)
                too_many_chars = len(cand_strip) > max_chars_per_line or (has_cjk(cand_strip) and wlen > max_chars_per_line * 1.35)

            if cur and (too_wide or too_many_chars):
                # Avoid starting next line with closing punctuation
                if len(tok) == 1 and tok in _NO_LINE_START_PUNCT:
                    out.append((cur + tok).strip())
                    cur = ""
                    continue
                out.append(cur.strip())
                cur = "" if tok.isspace() else tok
                # If a single very long token exceeds max_width_px, split character by character
                if cur and _measure_text_width(cur.strip(), font, stroke_width) > max_width_px:
                    sub = ""
                    for ch in cur:
                        if sub and _measure_text_width(sub + ch, font, stroke_width) > max_width_px:
                            out.append(sub)
                            sub = ch
                        else:
                            sub += ch
                    cur = sub
            else:
                cur = cand

        if cur.strip():
            out.append(cur.strip())

    return out or [text.strip()]


def _parse_timestamp(raw: str) -> float:
    """Parse SRT/VTT timestamp like `00:01:02,345` or `01:02.345` into float seconds."""
    cleaned = raw.strip().replace(",", ".")
    parts = cleaned.split(":")
    if len(parts) == 3:
        hh, mm, ss = float(parts[0]), float(parts[1]), float(parts[2])
        return round(hh * 3600.0 + mm * 60.0 + ss, 4)
    if len(parts) == 2:
        mm, ss = float(parts[0]), float(parts[1])
        return round(mm * 60.0 + ss, 4)
    return round(float(cleaned), 4)


def _strip_cue_tags(text: str) -> str:
    # Remove simple HTML / VTT inline tags like <i>, <b>, <c.color>, <00:01.000>
    cleaned = re.sub(r"<[^>]+>", "", text)
    cleaned = cleaned.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ")
    return cleaned.strip()


def parse_srt_or_vtt(content: str) -> List[CaptionEntry]:
    """Parse SRT or WebVTT text content into sorted `CaptionEntry` cues."""
    text = (content or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", text.strip())
    entries: List[CaptionEntry] = []

    ts_re = re.compile(
        r"(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3}|\d{1,2}:\d{2}[,\.]\d{1,3})\s*-->\s*"
        r"(\d{1,2}:\d{2}:\d{2}[,\.]\d{1,3}|\d{1,2}:\d{2}[,\.]\d{1,3})"
    )

    for block in blocks:
        lines = [ln.rstrip() for ln in block.split("\n") if ln.strip()]
        if not lines:
            continue
        head = lines[0].strip().upper()
        if head.startswith("WEBVTT") or head.startswith("NOTE") or head.startswith("STYLE") or head.startswith("REGION"):
            continue

        ts_idx = -1
        ts_match = None
        for i, ln in enumerate(lines[:3]):
            m = ts_re.search(ln)
            if m:
                ts_idx = i
                ts_match = m
                break
        if ts_match is None:
            continue

        start = _parse_timestamp(ts_match.group(1))
        end = _parse_timestamp(ts_match.group(2))
        if end <= start:
            continue

        body_lines = [_strip_cue_tags(ln) for ln in lines[ts_idx + 1 :]]
        body = "\n".join(ln for ln in body_lines if ln)
        if not body:
            continue
        entries.append(CaptionEntry(start=start, end=end, text=body))

    entries.sort(key=lambda c: (c.start, c.end))
    return entries


def parse_subtitle_file(subtitle_path: str) -> List[CaptionEntry]:
    p = Path(os.path.expanduser(subtitle_path)).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Subtitle file not found: {p}")
    content = p.read_text(encoding="utf-8", errors="replace")
    return parse_srt_or_vtt(content)


def render_caption_overlay(
    width: int,
    height: int,
    text: str,
    output_path: Path,
    style_preset: str = "social_bold",
    font_size: Optional[int] = None,
    font_path: Optional[str] = None,
    text_color: Optional[str] = None,
    outline_color: Optional[str] = None,
    box_color: Optional[str] = None,
    position: str = "bottom",
    margin_y: Optional[float] = None,
    max_chars_per_line: Optional[int] = None,
) -> Dict[str, Any]:
    """Render a single subtitle cue into a full-frame transparent RGBA PNG."""
    if style_preset not in CAPTION_STYLES:
        raise ValueError(
            f"Unsupported style_preset '{style_preset}'. Valid options: {', '.join(CAPTION_STYLES.keys())}."
        )
    style = CAPTION_STYLES[style_preset]

    ref_dim = min(width, height)
    # Give portrait videos a slightly bigger proportional caption scale
    portrait_boost = 1.08 if height > width else 1.0
    computed_size = int(round(ref_dim * float(style["font_scale"]) * portrait_boost))
    px = int(font_size) if font_size is not None else max(18, min(96, computed_size))

    font, resolved_font = load_font(px, text=text, font_path=font_path)
    stroke_ratio = float(style.get("stroke_ratio", 0.0))
    eff_outline = outline_color if outline_color is not None else style.get("outline_color")
    stroke_w = max(1, int(round(px * stroke_ratio))) if (eff_outline and stroke_ratio > 0) else 0
    if outline_color is not None and stroke_w == 0 and outline_color.lower() not in ("none", "transparent"):
        stroke_w = max(1, int(round(px * 0.06)))

    t_rgba = parse_color(text_color if text_color is not None else style["text_color"], (255, 255, 255, 255))
    o_rgba = parse_color(eff_outline, (0, 0, 0, 255)) if eff_outline else None

    eff_box = box_color if box_color is not None else style.get("box_color")
    b_rgba = parse_color(eff_box, (0, 0, 0, 0)) if eff_box else None
    if b_rgba and b_rgba[3] == 0:
        b_rgba = None

    shadow_offset = style.get("shadow_offset") or (0, 0)
    shadow_rgba = parse_color(style.get("shadow_color"), (0, 0, 0, 0)) if style.get("shadow_color") else None

    pad_x = max(8, int(round(style.get("pad_x", 16) * (px / 42.0))))
    pad_y = max(6, int(round(style.get("pad_y", 10) * (px / 42.0))))
    box_radius = max(4, int(round(style.get("box_radius", 12) * (px / 42.0))))

    max_text_w = max(60, int(width * 0.88) - (pad_x * 2 if b_rgba else 0))
    lines = wrap_text(
        text,
        font=font,
        max_width_px=max_text_w,
        stroke_width=stroke_w,
        max_chars_per_line=max_chars_per_line,
    )

    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    line_metrics: List[Tuple[str, int, int, int, int]] = []
    line_gap = max(4, int(round(px * (float(style.get("line_spacing", 1.25)) - 1.0))))
    max_line_w = 0
    total_text_h = 0

    for i, ln in enumerate(lines):
        bb = draw.textbbox((0, 0), ln, font=font, stroke_width=stroke_w)
        lw = max(1, bb[2] - bb[0])
        lh = max(px, bb[3] - bb[1])
        line_metrics.append((ln, lw, lh, bb[0], bb[1]))
        max_line_w = max(max_line_w, lw)
        total_text_h += lh + (line_gap if i > 0 else 0)

    # Resolve margin_y (supports ratio 0..1 or pixel value >= 1)
    if margin_y is None:
        my = int(round(height * float(style.get("default_margin_ratio", 0.08))))
    elif 0.0 < float(margin_y) < 1.0:
        my = int(round(height * float(margin_y)))
    else:
        my = int(round(float(margin_y)))

    block_h = total_text_h + (pad_y * 2 if b_rgba else 0)
    pos = (position or "bottom").lower()
    if pos == "top":
        top_y = max(8, my)
    elif pos == "center":
        top_y = max(8, (height - block_h) // 2)
    else:
        top_y = max(8, height - my - block_h)

    if b_rgba:
        bx0 = max(6, (width - max_line_w) // 2 - pad_x)
        bx1 = min(width - 6, (width + max_line_w) // 2 + pad_x)
        by0 = max(6, top_y)
        by1 = min(height - 6, top_y + block_h)
        draw.rounded_rectangle([bx0, by0, bx1, by1], radius=box_radius, fill=b_rgba)
        cur_y = by0 + pad_y
    else:
        cur_y = top_y

    for ln, lw, lh, ox, oy in line_metrics:
        tx = (width - lw) // 2 - ox
        ty = cur_y - oy
        if shadow_rgba and shadow_rgba[3] > 0 and (shadow_offset[0] != 0 or shadow_offset[1] != 0):
            draw.text(
                (tx + shadow_offset[0], ty + shadow_offset[1]),
                ln,
                font=font,
                fill=shadow_rgba,
                stroke_width=stroke_w,
                stroke_fill=shadow_rgba if stroke_w > 0 else None,
            )
        draw.text(
            (tx, ty),
            ln,
            font=font,
            fill=t_rgba,
            stroke_width=stroke_w,
            stroke_fill=o_rgba if stroke_w > 0 else None,
        )
        cur_y += lh + line_gap

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG")
    return {
        "path": str(output_path),
        "lines": lines,
        "font_size": px,
        "font_path": resolved_font,
    }


def render_card_image(
    width: int,
    height: int,
    output_path: Path,
    title: Optional[str] = None,
    subtitle: Optional[str] = None,
    logo_path: Optional[str] = None,
    bg_color: str = "#0B0F19",
    text_color: str = "#FFFFFF",
    font_path: Optional[str] = None,
) -> Path:
    """Render a studio-grade end card or title card PNG with subtle gradient, optional logo, title & subtitle."""
    bg_rgba = parse_color(bg_color, (11, 15, 25, 255))
    fg_rgba = parse_color(text_color, (255, 255, 255, 255))
    sub_rgba = (fg_rgba[0], fg_rgba[1], fg_rgba[2], 195)

    img = Image.new("RGBA", (width, height), (bg_rgba[0], bg_rgba[1], bg_rgba[2], 255))
    draw = ImageDraw.Draw(img)

    # Subtle vertical tone shift so card looks refined instead of flat
    r0, g0, b0 = bg_rgba[0], bg_rgba[1], bg_rgba[2]
    r1 = min(255, r0 + 18)
    g1 = min(255, g0 + 22)
    b1 = min(255, b0 + 32)
    for y in range(height):
        t = abs((y / max(1, height - 1)) - 0.5) * 2.0
        cr = int(r1 * (1.0 - t) + r0 * t)
        cg = int(g1 * (1.0 - t) + g0 * t)
        cb = int(b1 * (1.0 - t) + b0 * t)
        draw.line([(0, y), (width, y)], fill=(cr, cg, cb, 255))

    ref = min(width, height)
    logo_img: Optional[Image.Image] = None
    if logo_path and os.path.isfile(os.path.expanduser(logo_path)):
        with Image.open(os.path.expanduser(logo_path)) as raw_logo:
            logo_rgba = raw_logo.convert("RGBA")
            max_logo = max(48, int(ref * 0.28))
            logo_rgba.thumbnail((max_logo, max_logo), Image.Resampling.LANCZOS)
            logo_img = logo_rgba

    title_px = max(24, min(92, int(ref * 0.075)))
    sub_px = max(16, min(52, int(ref * 0.040)))
    title_font, _ = load_font(title_px, text=title or "", font_path=font_path)
    sub_font, _ = load_font(sub_px, text=subtitle or "", font_path=font_path)

    max_text_w = int(width * 0.82)
    title_lines = wrap_text(title, title_font, max_text_w) if title else []
    sub_lines = wrap_text(subtitle, sub_font, max_text_w) if subtitle else []

    # Measure vertical stack height
    gap_lg = max(16, int(ref * 0.038))
    gap_sm = max(8, int(ref * 0.018))

    title_h = 0
    title_metrics = []
    for i, ln in enumerate(title_lines):
        bb = draw.textbbox((0, 0), ln, font=title_font)
        lw, lh = bb[2] - bb[0], max(title_px, bb[3] - bb[1])
        title_metrics.append((ln, lw, lh, bb[0], bb[1]))
        title_h += lh + (gap_sm if i > 0 else 0)

    sub_h = 0
    sub_metrics = []
    for i, ln in enumerate(sub_lines):
        bb = draw.textbbox((0, 0), ln, font=sub_font)
        lw, lh = bb[2] - bb[0], max(sub_px, bb[3] - bb[1])
        sub_metrics.append((ln, lw, lh, bb[0], bb[1]))
        sub_h += lh + (gap_sm if i > 0 else 0)

    sections_h = 0
    parts_count = 0
    if logo_img is not None:
        sections_h += logo_img.height
        parts_count += 1
    if title_h > 0:
        sections_h += title_h
        parts_count += 1
    if sub_h > 0:
        sections_h += sub_h
        parts_count += 1
    if parts_count > 1:
        sections_h += gap_lg * (parts_count - 1)

    cur_y = max(20, (height - sections_h) // 2)

    if logo_img is not None:
        lx = (width - logo_img.width) // 2
        img.alpha_composite(logo_img, (lx, cur_y))
        cur_y += logo_img.height + gap_lg

    if title_metrics:
        for ln, lw, lh, ox, oy in title_metrics:
            tx = (width - lw) // 2 - ox
            draw.text((tx, cur_y - oy), ln, font=title_font, fill=fg_rgba)
            cur_y += lh + gap_sm
        cur_y += gap_lg - gap_sm

    if sub_metrics:
        for ln, lw, lh, ox, oy in sub_metrics:
            tx = (width - lw) // 2 - ox
            draw.text((tx, cur_y - oy), ln, font=sub_font, fill=sub_rgba)
            cur_y += lh + gap_sm

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(output_path, format="PNG")
    return output_path


def render_text_badge(
    max_width: int,
    text: Optional[str] = None,
    subtitle_text: Optional[str] = None,
    bg_color: Optional[str] = None,
    text_color: Optional[str] = None,
    font_size: Optional[int] = None,
    font_path: Optional[str] = None,
    opacity: float = 1.0,
) -> Image.Image:
    """Render a crisp translucent rounded badge / lower-third RGBA PIL Image."""
    title_str = (text or "").strip()
    sub_str = (subtitle_text or "").strip()
    if not title_str and not sub_str:
        raise ValueError("Provide `text` or `subtitle_text` to render a text badge.")

    t_px = int(font_size) if font_size is not None else max(20, min(56, int(max_width * 0.036)))
    s_px = max(14, int(round(t_px * 0.68)))

    t_font, _ = load_font(t_px, text=title_str, font_path=font_path)
    s_font, _ = load_font(s_px, text=sub_str, font_path=font_path)

    fg_rgba = parse_color(text_color, (255, 255, 255, 255))
    sub_rgba = (fg_rgba[0], fg_rgba[1], fg_rgba[2], int(fg_rgba[3] * 0.82))
    bg_rgba = parse_color(bg_color, (11, 15, 25, 205)) if bg_color is not None else (11, 15, 25, 205)

    pad_x = max(16, int(t_px * 0.7))
    pad_y = max(12, int(t_px * 0.45))
    accent_w = 5 if (bg_rgba[3] > 0 and title_str and sub_str) else 0
    accent_gap = 12 if accent_w > 0 else 0
    inner_max_w = max(80, int(max_width * 0.82) - pad_x * 2 - accent_w - accent_gap)

    t_lines = wrap_text(title_str, t_font, inner_max_w) if title_str else []
    s_lines = wrap_text(sub_str, s_font, inner_max_w) if sub_str else []

    dummy = ImageDraw.Draw(Image.new("RGBA", (16, 16), (0, 0, 0, 0)))
    line_gap = max(4, int(t_px * 0.22))
    section_gap = max(6, int(t_px * 0.28))

    t_metrics = []
    max_w = 0
    total_h = 0
    for i, ln in enumerate(t_lines):
        bb = dummy.textbbox((0, 0), ln, font=t_font)
        lw, lh = bb[2] - bb[0], max(t_px, bb[3] - bb[1])
        t_metrics.append((ln, lw, lh, bb[0], bb[1]))
        max_w = max(max_w, lw)
        total_h += lh + (line_gap if i > 0 else 0)

    s_metrics = []
    if s_lines:
        if t_metrics:
            total_h += section_gap
        for i, ln in enumerate(s_lines):
            bb = dummy.textbbox((0, 0), ln, font=s_font)
            lw, lh = bb[2] - bb[0], max(s_px, bb[3] - bb[1])
            s_metrics.append((ln, lw, lh, bb[0], bb[1]))
            max_w = max(max_w, lw)
            total_h += lh + (line_gap if i > 0 else 0)

    badge_w = max(32, max_w + pad_x * 2 + accent_w + accent_gap)
    badge_h = max(24, total_h + pad_y * 2)
    badge = Image.new("RGBA", (badge_w, badge_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(badge)

    if bg_rgba[3] > 0:
        draw.rounded_rectangle([0, 0, badge_w - 1, badge_h - 1], radius=max(8, int(t_px * 0.35)), fill=bg_rgba)
        if accent_w > 0:
            draw.rounded_rectangle(
                [pad_x, pad_y, pad_x + accent_w, badge_h - pad_y],
                radius=2,
                fill=(59, 130, 246, 255),
            )

    text_x = pad_x + accent_w + accent_gap
    cur_y = pad_y
    stroke_w = 2 if bg_rgba[3] == 0 else 0
    stroke_col = (0, 0, 0, 220) if stroke_w > 0 else None

    for ln, _lw, lh, ox, oy in t_metrics:
        draw.text((text_x - ox, cur_y - oy), ln, font=t_font, fill=fg_rgba, stroke_width=stroke_w, stroke_fill=stroke_col)
        cur_y += lh + line_gap

    if s_metrics:
        if t_metrics:
            cur_y += section_gap - line_gap
        for ln, _lw, lh, ox, oy in s_metrics:
            draw.text((text_x - ox, cur_y - oy), ln, font=s_font, fill=sub_rgba, stroke_width=stroke_w, stroke_fill=stroke_col)
            cur_y += lh + line_gap

    if opacity < 1.0:
        alpha = badge.getchannel("A")
        alpha = alpha.point(lambda a: int(round(a * max(0.05, min(1.0, opacity)))))
        badge.putalpha(alpha)

    return badge


def render_contact_sheet(
    items: Sequence[Dict[str, Any]],
    output_path: Path,
    columns: Optional[int] = None,
    cell_width: int = 420,
    cell_height: int = 420,
    title: Optional[str] = None,
    subtitle: Optional[str] = None,
    theme: str = "dark",
    fit_mode: str = "contain",
    font_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Render a crisp, labeled PNG contact sheet grid from prepared image items."""
    if not items:
        raise ValueError("Cannot render an empty contact sheet.")

    n = len(items)
    if columns is not None and columns > 0:
        cols = min(n, int(columns))
    elif n <= 3:
        cols = n
    elif n == 4:
        cols = 2
    elif n <= 9:
        cols = 3
    elif n <= 16:
        cols = 4
    else:
        cols = int(math.ceil(math.sqrt(n)))
    rows = int(math.ceil(n / float(cols)))

    is_light = (theme or "dark").lower() == "light"
    if is_light:
        bg_col = (246, 248, 250)
        card_col = (255, 255, 255)
        img_bg_col = (234, 238, 242)
        border_col = (208, 215, 222)
        title_col = (31, 35, 40)
        sub_col = (87, 96, 106)
    else:
        bg_col = (13, 17, 23)
        card_col = (22, 27, 34)
        img_bg_col = (10, 13, 18)
        border_col = (48, 54, 61)
        title_col = (240, 246, 252)
        sub_col = (139, 148, 158)

    outer_pad = 28
    gap = 18
    has_any_sub = any(bool(it.get("sublabel")) for it in items)
    footer_h = 62 if has_any_sub else 42
    card_h = cell_height + footer_h

    header_h = 0
    if title or subtitle:
        header_h = 46 if (title and not subtitle) else (36 if (subtitle and not title) else 76)

    sheet_w = outer_pad * 2 + cols * cell_width + max(0, cols - 1) * gap
    sheet_h = outer_pad * 2 + header_h + rows * card_h + max(0, rows - 1) * gap

    sheet = Image.new("RGB", (sheet_w, sheet_h), bg_col)
    draw = ImageDraw.Draw(sheet)

    if title or subtitle:
        cur_y = outer_pad
        if title:
            h_font, _ = load_font(28, text=title, font_path=font_path)
            draw.text((outer_pad, cur_y), title, font=h_font, fill=title_col)
            cur_y += 36
        if subtitle:
            s_font, _ = load_font(16, text=subtitle, font_path=font_path)
            draw.text((outer_pad, cur_y), subtitle, font=s_font, fill=sub_col)

    grid_top = outer_pad + header_h
    lbl_font_px = max(13, min(20, int(cell_width * 0.044)))
    sub_font_px = max(11, min(16, int(cell_width * 0.034)))

    for idx, item in enumerate(items):
        r = idx // cols
        c = idx % cols
        x0 = outer_pad + c * (cell_width + gap)
        y0 = grid_top + r * (card_h + gap)
        x1 = x0 + cell_width
        y1 = y0 + card_h

        # Card container
        draw.rounded_rectangle([x0, y0, x1, y1], radius=10, fill=card_col, outline=border_col, width=1)
        # Image viewport area
        draw.rectangle([x0 + 1, y0 + 1, x1 - 1, y0 + cell_height], fill=img_bg_col)

        img_path = Path(item["image_path"])
        with Image.open(img_path) as raw:
            transposed = ImageOps.exif_transpose(raw)
            has_alpha = (
                transposed.mode in ("RGBA", "LA")
                or (transposed.mode == "P" and "transparency" in transposed.info)
            )
            if has_alpha:
                rgba = transposed.convert("RGBA")
                # Check if alpha channel actually contains non-opaque pixels
                alpha_extrema = rgba.getchannel("A").getextrema()
                if alpha_extrema[0] < 255:
                    dark_theme = (theme or "dark").lower() != "light"
                    c1 = (30, 36, 46, 255) if dark_theme else (222, 227, 235, 255)
                    c2 = (44, 52, 66, 255) if dark_theme else (244, 246, 250, 255)
                    tile = max(12, min(28, min(rgba.width, rgba.height) // 24))
                    checker = Image.new("RGBA", rgba.size, c1)
                    cdraw = ImageDraw.Draw(checker)
                    for cy in range(0, rgba.height, tile):
                        for cx in range(0, rgba.width, tile):
                            if ((cx // tile) + (cy // tile)) % 2 == 1:
                                cdraw.rectangle([cx, cy, cx + tile - 1, cy + tile - 1], fill=c2)
                    im = Image.alpha_composite(checker, rgba).convert("RGB")
                else:
                    im = rgba.convert("RGB")
            else:
                im = transposed.convert("RGB")
            iw, ih = cell_width - 2, cell_height - 2
            if (fit_mode or "contain").lower() == "cover":
                fitted = ImageOps.fit(im, (iw, ih), method=Image.Resampling.LANCZOS)
                sheet.paste(fitted, (x0 + 1, y0 + 1))
            else:
                contained = ImageOps.contain(im, (iw, ih), method=Image.Resampling.LANCZOS)
                px_off = x0 + 1 + (iw - contained.width) // 2
                py_off = y0 + 1 + (ih - contained.height) // 2
                sheet.paste(contained, (px_off, py_off))

        # Divider between image and footer
        draw.line([(x0 + 1, y0 + cell_height), (x1 - 1, y0 + cell_height)], fill=border_col, width=1)

        label = str(item.get("label") or f"#{idx + 1}")
        sublabel = str(item.get("sublabel") or "")

        l_font, _ = load_font(lbl_font_px, text=label, font_path=font_path)
        l_lines = wrap_text(label, l_font, max_width_px=cell_width - 24)
        shown_label = l_lines[0] + ("…" if len(l_lines) > 1 else "")
        draw.text((x0 + 12, y0 + cell_height + 9), shown_label, font=l_font, fill=title_col)

        if sublabel:
            sf, _ = load_font(sub_font_px, text=sublabel, font_path=font_path)
            s_lines = wrap_text(sublabel, sf, max_width_px=cell_width - 24)
            shown_sub = s_lines[0] + ("…" if len(s_lines) > 1 else "")
            draw.text((x0 + 12, y0 + cell_height + 34), shown_sub, font=sf, fill=sub_col)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output_path, format="PNG")
    return {
        "output_path": str(output_path),
        "width": sheet_w,
        "height": sheet_h,
        "item_count": n,
        "columns": cols,
        "rows": rows,
        "file_size_bytes": output_path.stat().st_size,
    }
