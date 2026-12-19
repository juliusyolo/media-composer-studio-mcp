"""Built-in export presets, aspect ratios, caption styles, and transitions for Media Composer Studio."""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple


def even_dim(value: float, minimum: int = 2) -> int:
    """Round a dimension to the nearest positive even integer (>= minimum)."""
    iv = int(round(value))
    even = (iv // 2) * 2
    return max(minimum, even)


ASPECT_RATIOS: Dict[str, Dict[str, Any]] = {
    "9:16": {
        "width": 1080,
        "height": 1920,
        "ratio": 9.0 / 16.0,
        "label": "Vertical 9:16 (TikTok, Reels, Shorts, WeChat Channels)",
    },
    "16:9": {
        "width": 1920,
        "height": 1080,
        "ratio": 16.0 / 9.0,
        "label": "Widescreen 16:9 (YouTube, Bilibili, Desktop)",
    },
    "1:1": {
        "width": 1080,
        "height": 1080,
        "ratio": 1.0,
        "label": "Square 1:1 (Instagram Feed, Social Cards)",
    },
    "4:5": {
        "width": 1080,
        "height": 1350,
        "ratio": 4.0 / 5.0,
        "label": "Portrait 4:5 (Instagram Feed Vertical)",
    },
    "4:3": {
        "width": 1440,
        "height": 1080,
        "ratio": 4.0 / 3.0,
        "label": "Classic 4:3 (Presentation / Retro Cinema)",
    },
    "21:9": {
        "width": 2560,
        "height": 1080,
        "ratio": 21.0 / 9.0,
        "label": "Anamorphic 21:9 (Cinematic Ultrawide)",
    },
}

SOCIAL_PRESETS: Dict[str, Dict[str, Any]] = {
    "tiktok_9x16": {
        "name": "TikTok / Douyin 9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "format": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "audio_bitrate": "192k",
        "crf": 20,
        "fit_mode": "cover",
        "description": "Vertical 9:16 1080x1920 30fps H.264/AAC fast-start MP4 for TikTok and Douyin.",
    },
    "reels_9x16": {
        "name": "Instagram Reels / YouTube Shorts 9:16",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "format": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "audio_bitrate": "192k",
        "crf": 19,
        "fit_mode": "cover",
        "description": "High-clarity vertical 9:16 1080x1920 30fps MP4 for Instagram Reels & YouTube Shorts.",
    },
    "youtube_1080p": {
        "name": "YouTube 1080p Full HD",
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "format": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "audio_bitrate": "192k",
        "crf": 18,
        "fit_mode": "contain",
        "description": "Standard 16:9 1920x1080 30fps H.264/AAC MP4 for YouTube, Bilibili, and web players.",
    },
    "youtube_4k": {
        "name": "YouTube 4K UHD",
        "width": 3840,
        "height": 2160,
        "fps": 30,
        "format": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "audio_bitrate": "256k",
        "crf": 17,
        "fit_mode": "contain",
        "description": "High-bitrate 16:9 3840x2160 4K UHD MP4 master for YouTube and showcase decks.",
    },
    "wechat_share": {
        "name": "WeChat / Mobile Share",
        "width": 720,
        "height": 1280,
        "fps": 24,
        "format": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "audio_bitrate": "128k",
        "crf": 24,
        "default_max_size_mb": 20.0,
        "fit_mode": "cover",
        "description": "Compact 720x1280 24fps MP4 targeting <=20MB for instant WeChat / WhatsApp / Slack sharing.",
    },
    "x_twitter": {
        "name": "X / Twitter 720p",
        "width": 1280,
        "height": 720,
        "fps": 30,
        "format": "mp4",
        "video_codec": "libx264",
        "audio_codec": "aac",
        "audio_bitrate": "128k",
        "crf": 21,
        "fit_mode": "contain",
        "description": "Fast-loading 16:9 1280x720 30fps MP4 optimized for X / Twitter timelines.",
    },
    "gif": {
        "name": "Animated GIF (Palette-Optimized)",
        "width": 640,
        "height": 0,
        "fps": 12,
        "format": "gif",
        "fit_mode": "contain",
        "description": "2-pass palettegen/paletteuse looping animated GIF (max width 640px, 12fps).",
    },
    "webp_anim": {
        "name": "Animated WebP",
        "width": 720,
        "height": 0,
        "fps": 15,
        "format": "webp",
        "quality": 80,
        "fit_mode": "contain",
        "description": "Compact looping animated WebP (max width 720px, 15fps; uses libwebp or Pillow fallback).",
    },
}

CAPTION_STYLES: Dict[str, Dict[str, Any]] = {
    "social_bold": {
        "name": "Social Bold",
        "description": "High-impact bold white text with thick black outline and drop shadow — ideal for TikTok/Reels/Shorts.",
        "text_color": "#FFFFFF",
        "outline_color": "#000000",
        "box_color": None,
        "stroke_ratio": 0.095,
        "font_scale": 0.056,
        "line_spacing": 1.24,
        "shadow_offset": (3, 4),
        "shadow_color": "rgba(0,0,0,150)",
        "pad_x": 16,
        "pad_y": 10,
        "box_radius": 14,
        "default_margin_ratio": 0.10,
    },
    "cinema_clean": {
        "name": "Cinema Clean",
        "description": "Refined warm-white theatrical subtitles with crisp subtle outline and generous safe margin.",
        "text_color": "#F7F6F0",
        "outline_color": "#101010",
        "box_color": None,
        "stroke_ratio": 0.048,
        "font_scale": 0.042,
        "line_spacing": 1.28,
        "shadow_offset": (2, 2),
        "shadow_color": "rgba(0,0,0,165)",
        "pad_x": 14,
        "pad_y": 8,
        "box_radius": 8,
        "default_margin_ratio": 0.075,
    },
    "karaoke_box": {
        "name": "Karaoke Box",
        "description": "Vibrant gold-yellow bold captions inside a rounded dark translucent pill card for maximum readability.",
        "text_color": "#FFE600",
        "outline_color": "#000000",
        "box_color": "rgba(12,16,28,215)",
        "stroke_ratio": 0.055,
        "font_scale": 0.052,
        "line_spacing": 1.25,
        "shadow_offset": (0, 2),
        "shadow_color": "rgba(0,0,0,120)",
        "pad_x": 24,
        "pad_y": 14,
        "box_radius": 18,
        "default_margin_ratio": 0.10,
    },
    "minimal": {
        "name": "Minimal",
        "description": "Clean modern white text on a subtle translucent dark bar with no heavy stroke.",
        "text_color": "#FFFFFF",
        "outline_color": None,
        "box_color": "rgba(0,0,0,145)",
        "stroke_ratio": 0.0,
        "font_scale": 0.038,
        "line_spacing": 1.26,
        "shadow_offset": (0, 0),
        "shadow_color": None,
        "pad_x": 20,
        "pad_y": 10,
        "box_radius": 10,
        "default_margin_ratio": 0.075,
    },
}

TRANSITIONS: Dict[str, Dict[str, Any]] = {
    "cut": {
        "xfade": None,
        "description": "Hard cut with zero overlap (frame-exact concat).",
    },
    "crossfade": {
        "xfade": "fade",
        "description": "Smooth linear crossfade between clips with audio acrossfade.",
    },
    "fade_black": {
        "xfade": "fadeblack",
        "description": "Dip through black between clips with audio acrossfade.",
    },
    "wipeleft": {
        "xfade": "wipeleft",
        "description": "Horizontal wipe moving right-to-left.",
    },
    "wiperight": {
        "xfade": "wiperight",
        "description": "Horizontal wipe moving left-to-right.",
    },
    "slideleft": {
        "xfade": "slideleft",
        "description": "Incoming clip slides in from the right.",
    },
    "dissolve": {
        "xfade": "dissolve",
        "description": "Organic pixel dissolve between clips.",
    },
}

FIT_MODES = ("cover", "contain", "blur_bg")
KEN_BURNS_MODES = ("none", "zoom_in", "zoom_out")
POSITIONS = (
    "top_left",
    "top_right",
    "bottom_left",
    "bottom_right",
    "center",
    "top_center",
    "bottom_center",
)


def resolve_dimensions(
    aspect_ratio: Optional[str] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    fallback: Tuple[int, int] = (1280, 720),
) -> Tuple[int, int]:
    """Resolve target even (width, height) from optional aspect_ratio, width, height, and fallback."""
    if aspect_ratio is not None and aspect_ratio not in ASPECT_RATIOS:
        raise ValueError(
            f"Unsupported aspect_ratio '{aspect_ratio}'. Valid options: {', '.join(ASPECT_RATIOS.keys())}."
        )

    if width is not None and height is not None:
        return even_dim(width), even_dim(height)

    if aspect_ratio is not None:
        spec = ASPECT_RATIOS[aspect_ratio]
        ratio = float(spec["ratio"])
        if width is not None:
            return even_dim(width), even_dim(width / ratio)
        if height is not None:
            return even_dim(height * ratio), even_dim(height)
        return even_dim(spec["width"]), even_dim(spec["height"])

    fb_w = max(2, int(fallback[0]))
    fb_h = max(2, int(fallback[1]))
    fb_ratio = fb_w / float(fb_h)
    if width is not None:
        return even_dim(width), even_dim(width / fb_ratio)
    if height is not None:
        return even_dim(height * fb_ratio), even_dim(height)
    return even_dim(fb_w), even_dim(fb_h)


def list_presets_payload() -> Dict[str, Any]:
    """Return structured catalog of all built-in presets, aspect ratios, caption styles, and transitions."""
    return {
        "ok": True,
        "social_presets": SOCIAL_PRESETS,
        "aspect_ratios": ASPECT_RATIOS,
        "caption_styles": CAPTION_STYLES,
        "transitions": TRANSITIONS,
        "fit_modes": list(FIT_MODES),
        "ken_burns_modes": list(KEN_BURNS_MODES),
    }
