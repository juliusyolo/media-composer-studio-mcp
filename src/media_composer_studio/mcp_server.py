"""Universal Zero-GPU Local Stdio MCP Server for Media Composer Studio.

Provides 12 production-grade local media assembly tools (macOS / Linux / Windows) backed by FFmpeg + Pillow:
- `media_list_presets`, `media_doctor`, `media_probe`
- `media_concat`, `media_trim_speed`, `media_mix_audio`
- `media_burn_subtitles`, `media_overlay`, `media_extract`
- `media_contact_sheet`, `media_package_social`, `media_convert`
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from typing import Any, Dict, List, Optional, TextIO

from . import __version__
from .composer import MediaComposer
from .config import MediaComposerConfig, load_config
from .ffmpeg_util import MediaComposerError

SERVER_NAME = "media-composer-studio-mcp"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"

SERVER_INSTRUCTIONS = (
    "Media Composer Studio is a 100% local, zero-GPU production media assembly service (macOS, Linux, Windows) "
    "that turns raw clips, images, voiceovers, BGM, SFX, and SRT/VTT subtitles into broadcast-ready deliverables.\n\n"
    "Key tools:\n"
    "- Inspection: `media_list_presets`, `media_doctor`, `media_probe` (with optional EBU R128 loudness stats).\n"
    "- Editing & Assembly: `media_concat` (clips + images + Ken Burns + transitions + end cards), "
    "`media_trim_speed` (trim, speed ramp 0.25x-4x, crop, rotate, flip, reverse, mute).\n"
    "- Audio Mastering: `media_mix_audio` (original + voiceover + auto-looped BGM + SFX + automatic sidechain ducking + EBU R128 loudnorm).\n"
    "- Typography & Overlays (CJK+EN via Pillow RGBA PNGs — zero drawtext/libass requirement): "
    "`media_burn_subtitles` (SRT/VTT or inline cues), `media_overlay` (logo/PiP/badge/lower-third).\n"
    "- Delivery & Extraction: `media_extract` (audio/muted video/frames), `media_contact_sheet` (labeled PNG grids), "
    "`media_package_social` (TikTok/Reels/YouTube/WeChat/X/GIF/WebP), `media_convert` (universal converter)."
)

_ASPECT_RATIOS = ["9:16", "16:9", "1:1", "4:5", "4:3", "21:9"]
_FIT_MODES = ["cover", "contain", "blur_bg"]
_TRANSITIONS = ["cut", "crossfade", "fade_black", "wipeleft", "wiperight", "slideleft", "dissolve"]
_KEN_BURNS = ["none", "zoom_in", "zoom_out"]
_CAPTION_STYLES = ["social_bold", "cinema_clean", "karaoke_box", "minimal"]
_POSITIONS = ["top_left", "top_right", "bottom_left", "bottom_right", "center", "top_center", "bottom_center"]
_SOCIAL_PRESETS = [
    "tiktok_9x16",
    "reels_9x16",
    "youtube_1080p",
    "youtube_4k",
    "wechat_share",
    "x_twitter",
    "gif",
    "webp_anim",
]
_CONVERT_FORMATS = [
    "mp4", "mov", "mkv", "webm", "gif", "webp",
    "mp3", "wav", "m4a", "flac", "ogg", "aac",
    "png", "jpg", "jpeg", "bmp", "tiff",
]

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "media_list_presets",
        "description": "List all built-in social export presets (tiktok_9x16, reels_9x16, youtube_1080p, youtube_4k, wechat_share, x_twitter, gif, webp_anim), aspect ratios, caption styles, and transitions.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "media_doctor",
        "description": "Inspect local FFmpeg/FFprobe binaries and versions, Pillow capabilities, discovered CJK & Latin system fonts, available encoders, and default output directory.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "media_probe",
        "description": "Inspect any local video, audio, or image file: format, duration, file size, video/audio stream specs, and optional EBU R128 loudness measurements.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_path": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Absolute or local path to the video, audio, or image file.",
                },
                "measure_loudness": {
                    "type": "boolean",
                    "description": "Measure EBU R128 integrated loudness (LUFS), true peak, and loudness range.",
                },
            },
            "required": ["media_path"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "media_concat",
        "description": "Concatenate multiple video clips and/or still images (with optional trim, Ken Burns zoom, transitions, fade-in/out, and Pillow-rendered end card) into a universally playable H.264/AAC MP4.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "inputs": {
                    "type": "array",
                    "minItems": 1,
                    "description": "Ordered list of media file paths or clip spec objects ({path, duration, trim_start, trim_end, ken_burns}).",
                    "items": {
                        "oneOf": [
                            {"type": "string", "minLength": 1},
                            {
                                "type": "object",
                                "properties": {
                                    "path": {"type": "string", "minLength": 1},
                                    "duration": {"type": "number", "minimum": 0.1, "maximum": 600},
                                    "trim_start": {"type": "number", "minimum": 0},
                                    "trim_end": {"type": "number", "minimum": 0},
                                    "ken_burns": {"type": "string", "enum": _KEN_BURNS},
                                },
                                "required": ["path"],
                                "additionalProperties": False,
                            },
                        ]
                    },
                },
                "aspect_ratio": {"type": "string", "enum": _ASPECT_RATIOS},
                "width": {"type": "integer", "minimum": 16, "maximum": 7680},
                "height": {"type": "integer", "minimum": 16, "maximum": 4320},
                "fps": {"type": "number", "minimum": 1, "maximum": 120},
                "fit_mode": {"type": "string", "enum": _FIT_MODES},
                "transition": {"type": "string", "enum": _TRANSITIONS},
                "transition_duration": {"type": "number", "minimum": 0.1, "maximum": 2.0},
                "fade_in": {"type": "number", "minimum": 0, "maximum": 30},
                "fade_out": {"type": "number", "minimum": 0, "maximum": 30},
                "end_card": {
                    "type": "object",
                    "properties": {
                        "logo_path": {"type": "string"},
                        "title": {"type": "string"},
                        "subtitle": {"type": "string"},
                        "duration": {"type": "number", "minimum": 0.2, "maximum": 30},
                        "bg_color": {"type": "string"},
                        "text_color": {"type": "string"},
                        "font_path": {"type": "string"},
                    },
                    "additionalProperties": False,
                },
                "crf": {"type": "integer", "minimum": 0, "maximum": 51},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "required": ["inputs"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_trim_speed",
        "description": "Trim, speed-ramp (0.25x-4.0x with chained audio atempo), crop, rotate (0/90/180/270), flip, reverse, or mute a video or audio file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_path": {"type": "string", "minLength": 1},
                "start_seconds": {"type": "number", "minimum": 0},
                "end_seconds": {"type": "number", "minimum": 0},
                "duration_seconds": {"type": "number", "minimum": 0.05},
                "speed": {"type": "number", "minimum": 0.25, "maximum": 4.0},
                "rotate": {"type": "integer", "enum": [0, 90, 180, 270]},
                "flip": {"type": "string", "enum": ["none", "horizontal", "vertical"]},
                "reverse": {"type": "boolean"},
                "crop": {
                    "type": "object",
                    "properties": {
                        "x": {"type": "integer", "minimum": 0},
                        "y": {"type": "integer", "minimum": 0},
                        "w": {"type": "integer", "minimum": 2},
                        "h": {"type": "integer", "minimum": 2},
                    },
                    "required": ["w", "h"],
                    "additionalProperties": False,
                },
                "mute": {"type": "boolean"},
                "crf": {"type": "integer", "minimum": 0, "maximum": 51},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "required": ["media_path"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_mix_audio",
        "description": "Multi-track audio mastering and automatic sidechain ducking: mix optional video audio, voiceover, auto-looped BGM (with fade-in/out & sidechain ducking), and timed SFX tracks with optional EBU R128 loudness normalization.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "video_path": {"type": "string"},
                "voiceover_path": {"type": "string"},
                "bgm_path": {"type": "string"},
                "sfx_tracks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "minLength": 1},
                            "start_seconds": {"type": "number", "minimum": 0},
                            "volume_db": {"type": "number", "minimum": -60, "maximum": 24},
                        },
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                },
                "mute_original": {"type": "boolean"},
                "original_volume_db": {"type": "number", "minimum": -60, "maximum": 24},
                "voiceover_volume_db": {"type": "number", "minimum": -60, "maximum": 24},
                "voiceover_delay_seconds": {"type": "number", "minimum": 0},
                "bgm_volume_db": {"type": "number", "minimum": -60, "maximum": 24},
                "bgm_fade_in": {"type": "number", "minimum": 0, "maximum": 30},
                "bgm_fade_out": {"type": "number", "minimum": 0, "maximum": 30},
                "duck_bgm": {"type": "boolean"},
                "duck_amount_db": {"type": "number", "minimum": -30, "maximum": 0},
                "normalize_lufs": {"type": "number", "minimum": -36, "maximum": -5},
                "output_format": {"type": "string", "enum": ["mp4", "wav", "mp3", "m4a", "flac"]},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_burn_subtitles",
        "description": "Burn .srt/.vtt subtitles or inline caption cues into a video using cross-platform Pillow RGBA PNG overlays (supports CJK + English auto-wrapping with zero drawtext/libass dependency).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "video_path": {"type": "string", "minLength": 1},
                "subtitle_path": {"type": "string"},
                "captions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "start": {"type": "number", "minimum": 0},
                            "end": {"type": "number", "minimum": 0},
                            "text": {"type": "string", "minLength": 1},
                        },
                        "required": ["start", "end", "text"],
                        "additionalProperties": False,
                    },
                },
                "style_preset": {"type": "string", "enum": _CAPTION_STYLES},
                "font_size": {"type": "integer", "minimum": 10, "maximum": 200},
                "font_path": {"type": "string"},
                "text_color": {"type": "string"},
                "outline_color": {"type": "string"},
                "box_color": {"type": "string"},
                "position": {"type": "string", "enum": ["bottom", "center", "top"]},
                "margin_y": {"type": "number", "minimum": 0},
                "max_chars_per_line": {"type": "integer", "minimum": 6, "maximum": 120},
                "crf": {"type": "integer", "minimum": 0, "maximum": 51},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "required": ["video_path"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_overlay",
        "description": "Composite a logo, image, PiP video, and/or Pillow-rendered styled text badge or lower-third onto a video or image with position, scale, opacity, and time-window controls.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_path": {"type": "string", "minLength": 1},
                "overlay_path": {"type": "string"},
                "text": {"type": "string"},
                "subtitle_text": {"type": "string"},
                "position": {"type": "string", "enum": _POSITIONS},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "scale_ratio": {"type": "number", "minimum": 0.05, "maximum": 1.0},
                "opacity": {"type": "number", "minimum": 0.05, "maximum": 1.0},
                "margin": {"type": "integer", "minimum": 0, "maximum": 500},
                "start_seconds": {"type": "number", "minimum": 0},
                "end_seconds": {"type": "number", "minimum": 0},
                "bg_color": {"type": "string"},
                "text_color": {"type": "string"},
                "font_size": {"type": "integer", "minimum": 10, "maximum": 200},
                "crf": {"type": "integer", "minimum": 0, "maximum": 51},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "required": ["media_path"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_extract",
        "description": "Extract the audio track (wav/mp3/flac/m4a), muted video track (video_only), or PNG/JPG frames (by timestamps, num_frames, or sample_fps) from a video.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_path": {"type": "string", "minLength": 1},
                "mode": {"type": "string", "enum": ["audio", "video_only", "frames"]},
                "audio_format": {"type": "string", "enum": ["wav", "mp3", "flac", "m4a"]},
                "sample_rate": {"type": "integer", "minimum": 8000, "maximum": 192000},
                "channels": {"type": "integer", "enum": [1, 2]},
                "num_frames": {"type": "integer", "minimum": 1, "maximum": 200},
                "timestamps": {
                    "type": "array",
                    "items": {"type": "number", "minimum": 0},
                },
                "sample_fps": {"type": "number", "minimum": 0.05, "maximum": 60},
                "image_format": {"type": "string", "enum": ["png", "jpg"]},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "required": ["media_path", "mode"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_contact_sheet",
        "description": "Build a crisp labeled PNG showcase grid from either a list of images/videos or a single video (auto-sampling evenly spaced frames with timestamp labels).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "inputs": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "oneOf": [
                            {"type": "string", "minLength": 1},
                            {
                                "type": "object",
                                "properties": {
                                    "path": {"type": "string", "minLength": 1},
                                    "label": {"type": "string"},
                                    "sublabel": {"type": "string"},
                                },
                                "required": ["path"],
                                "additionalProperties": False,
                            },
                        ]
                    },
                },
                "video_path": {"type": "string"},
                "num_frames": {"type": "integer", "minimum": 1, "maximum": 64},
                "columns": {"type": "integer", "minimum": 1, "maximum": 12},
                "cell_width": {"type": "integer", "minimum": 80, "maximum": 2000},
                "cell_height": {"type": "integer", "minimum": 80, "maximum": 2000},
                "title": {"type": "string"},
                "subtitle": {"type": "string"},
                "theme": {"type": "string", "enum": ["dark", "light"]},
                "fit_mode": {"type": "string", "enum": ["contain", "cover"]},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_package_social",
        "description": "Transcode and reframe any video for a target social platform preset (tiktok_9x16, reels_9x16, youtube_1080p, youtube_4k, wechat_share, x_twitter, gif, webp_anim) with fit mode and optional max_size_mb bitrate budgeting.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_path": {"type": "string", "minLength": 1},
                "preset": {"type": "string", "enum": _SOCIAL_PRESETS},
                "fit_mode": {"type": "string", "enum": _FIT_MODES},
                "fps": {"type": "number", "minimum": 1, "maximum": 120},
                "max_size_mb": {"type": "number", "minimum": 0.1, "maximum": 2000},
                "crf": {"type": "integer", "minimum": 0, "maximum": 51},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "required": ["media_path", "preset"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_convert",
        "description": "Universal local format converter for video, audio, and image files (mp4, mov, mkv, webm, gif, webp, mp3, wav, m4a, flac, ogg, aac, png, jpg, bmp, tiff) with resizing and bitrate/quality controls.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_path": {"type": "string", "minLength": 1},
                "output_format": {"type": "string", "enum": _CONVERT_FORMATS},
                "width": {"type": "integer", "minimum": 16, "maximum": 7680},
                "height": {"type": "integer", "minimum": 16, "maximum": 4320},
                "audio_bitrate": {"type": "string"},
                "video_bitrate": {"type": "string"},
                "sample_rate": {"type": "integer", "minimum": 8000, "maximum": 192000},
                "channels": {"type": "integer", "enum": [1, 2]},
                "crf": {"type": "integer", "minimum": 0, "maximum": 51},
                "quality": {"type": "integer", "minimum": 1, "maximum": 100},
                "output_dir": {"type": "string"},
                "output_name": {"type": "string"},
            },
            "required": ["media_path", "output_format"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
    {
        "name": "media_upload",
        "description": "Upload a local media file (or http(s) URL) to a pre-signed HTTP PUT/POST upload URL with automatic retries, returning byte size, SHA-256, and HTTP status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "media_path": {"type": "string", "minLength": 1},
                "upload_url": {"type": "string", "minLength": 8},
                "method": {"type": "string", "enum": ["PUT", "POST"]},
                "content_type": {"type": "string"},
                "headers": {"type": "object"},
                "timeout_seconds": {"type": "number", "minimum": 10, "maximum": 900},
            },
            "required": ["media_path", "upload_url"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
]


class MediaComposerMCPServer:
    """Stdio JSON-RPC 2.0 MCP server for Media Composer Studio."""

    def __init__(self, config: MediaComposerConfig) -> None:
        self.config = config
        self.composer = MediaComposer(config)

    def _call_tool(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        args = arguments or {}
        if name == "media_list_presets":
            return self.composer.list_presets()
        if name == "media_doctor":
            return self.composer.doctor()
        if name == "media_probe":
            if not args.get("media_path"):
                raise ValueError("`media_path` is required for `media_probe`.")
            return self.composer.probe(
                media_path=str(args["media_path"]),
                measure_loudness=bool(args.get("measure_loudness", False)),
            )
        if name == "media_concat":
            if not args.get("inputs"):
                raise ValueError("`inputs` is required for `media_concat`.")
            return self.composer.concat(
                inputs=args["inputs"],
                aspect_ratio=args.get("aspect_ratio"),
                width=args.get("width"),
                height=args.get("height"),
                fps=args.get("fps"),
                fit_mode=str(args.get("fit_mode") or "cover"),
                transition=str(args.get("transition") or "cut"),
                transition_duration=float(args.get("transition_duration", 0.35)),
                fade_in=args.get("fade_in"),
                fade_out=args.get("fade_out"),
                end_card=args.get("end_card"),
                crf=args.get("crf"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_trim_speed":
            if not args.get("media_path"):
                raise ValueError("`media_path` is required for `media_trim_speed`.")
            return self.composer.trim_speed(
                media_path=str(args["media_path"]),
                start_seconds=args.get("start_seconds"),
                end_seconds=args.get("end_seconds"),
                duration_seconds=args.get("duration_seconds"),
                speed=args.get("speed"),
                rotate=args.get("rotate"),
                flip=str(args.get("flip") or "none"),
                reverse=bool(args.get("reverse", False)),
                crop=args.get("crop"),
                mute=bool(args.get("mute", False)),
                crf=args.get("crf"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_mix_audio":
            return self.composer.mix_audio(
                video_path=args.get("video_path"),
                voiceover_path=args.get("voiceover_path"),
                bgm_path=args.get("bgm_path"),
                sfx_tracks=args.get("sfx_tracks"),
                mute_original=bool(args.get("mute_original", False)),
                original_volume_db=float(args.get("original_volume_db", 0.0)),
                voiceover_volume_db=float(args.get("voiceover_volume_db", 0.0)),
                voiceover_delay_seconds=float(args.get("voiceover_delay_seconds", 0.0)),
                bgm_volume_db=float(args.get("bgm_volume_db", -12.0)),
                bgm_fade_in=float(args.get("bgm_fade_in", 1.0)),
                bgm_fade_out=float(args.get("bgm_fade_out", 2.0)),
                duck_bgm=args.get("duck_bgm"),
                duck_amount_db=float(args.get("duck_amount_db", -8.0)),
                normalize_lufs=args.get("normalize_lufs"),
                output_format=args.get("output_format"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_burn_subtitles":
            if not args.get("video_path"):
                raise ValueError("`video_path` is required for `media_burn_subtitles`.")
            return self.composer.burn_subtitles(
                video_path=str(args["video_path"]),
                subtitle_path=args.get("subtitle_path"),
                captions=args.get("captions"),
                style_preset=str(args.get("style_preset") or "social_bold"),
                font_size=args.get("font_size"),
                font_path=args.get("font_path"),
                text_color=args.get("text_color"),
                outline_color=args.get("outline_color"),
                box_color=args.get("box_color"),
                position=str(args.get("position") or "bottom"),
                margin_y=args.get("margin_y"),
                max_chars_per_line=args.get("max_chars_per_line"),
                crf=args.get("crf"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_overlay":
            if not args.get("media_path"):
                raise ValueError("`media_path` is required for `media_overlay`.")
            return self.composer.overlay(
                media_path=str(args["media_path"]),
                overlay_path=args.get("overlay_path"),
                text=args.get("text"),
                subtitle_text=args.get("subtitle_text"),
                position=str(args.get("position") or "bottom_right"),
                x=args.get("x"),
                y=args.get("y"),
                scale_ratio=float(args.get("scale_ratio", 0.18)),
                opacity=float(args.get("opacity", 1.0)),
                margin=int(args.get("margin", 28)),
                start_seconds=args.get("start_seconds"),
                end_seconds=args.get("end_seconds"),
                bg_color=args.get("bg_color"),
                text_color=args.get("text_color"),
                font_size=args.get("font_size"),
                crf=args.get("crf"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_extract":
            if not args.get("media_path") or not args.get("mode"):
                raise ValueError("`media_path` and `mode` are required for `media_extract`.")
            return self.composer.extract(
                media_path=str(args["media_path"]),
                mode=str(args["mode"]),
                audio_format=str(args.get("audio_format") or "wav"),
                sample_rate=args.get("sample_rate"),
                channels=args.get("channels"),
                num_frames=args.get("num_frames"),
                timestamps=args.get("timestamps"),
                sample_fps=args.get("sample_fps"),
                image_format=str(args.get("image_format") or "png"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_contact_sheet":
            return self.composer.contact_sheet(
                inputs=args.get("inputs"),
                video_path=args.get("video_path"),
                num_frames=int(args.get("num_frames", 9)),
                columns=args.get("columns"),
                cell_width=int(args.get("cell_width", 420)),
                cell_height=int(args.get("cell_height", 420)),
                title=args.get("title"),
                subtitle=args.get("subtitle"),
                theme=str(args.get("theme") or "dark"),
                fit_mode=str(args.get("fit_mode") or "contain"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_package_social":
            if not args.get("media_path") or not args.get("preset"):
                raise ValueError("`media_path` and `preset` are required for `media_package_social`.")
            return self.composer.package_social(
                media_path=str(args["media_path"]),
                preset=str(args["preset"]),
                fit_mode=args.get("fit_mode"),
                fps=args.get("fps"),
                max_size_mb=args.get("max_size_mb"),
                crf=args.get("crf"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_convert":
            if not args.get("media_path") or not args.get("output_format"):
                raise ValueError("`media_path` and `output_format` are required for `media_convert`.")
            return self.composer.convert(
                media_path=str(args["media_path"]),
                output_format=str(args["output_format"]),
                width=args.get("width"),
                height=args.get("height"),
                audio_bitrate=args.get("audio_bitrate"),
                video_bitrate=args.get("video_bitrate"),
                sample_rate=args.get("sample_rate"),
                channels=args.get("channels"),
                crf=args.get("crf"),
                quality=args.get("quality"),
                output_dir=args.get("output_dir"),
                output_name=args.get("output_name"),
            )
        if name == "media_upload":
            if not args.get("media_path") or not args.get("upload_url"):
                raise ValueError("`media_path` and `upload_url` are required for `media_upload`.")
            return self.composer.upload(
                media_path=str(args["media_path"]),
                upload_url=str(args["upload_url"]),
                method=str(args.get("method") or "PUT"),
                content_type=args.get("content_type"),
                headers=args.get("headers"),
                timeout_seconds=float(args.get("timeout_seconds", 300.0)),
            )
        raise ValueError(f"Unknown tool: {name}")

    def handle_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = msg.get("method")
        req_id = msg.get("id")
        if method == "notifications/initialized":
            return None
        if method == "initialize":
            params = msg.get("params") or {}
            pv = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": pv,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": __version__},
                    "instructions": SERVER_INSTRUCTIONS,
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}
        if method == "tools/call":
            params = msg.get("params") or {}
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            try:
                payload = self._call_tool(tool_name, tool_args)
                is_err = payload.get("ok") is False
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                        "isError": is_err,
                    },
                }
            except (MediaComposerError, ValueError, FileNotFoundError) as exc:
                err_obj: Dict[str, Any] = {"ok": False, "error": str(exc)}
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(err_obj, ensure_ascii=False, indent=2)}],
                        "isError": True,
                    },
                }
            except Exception as exc:
                err_obj = {
                    "ok": False,
                    "error": f"{exc.__class__.__name__}: {exc}",
                    "traceback": traceback.format_exc(),
                }
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(err_obj, ensure_ascii=False, indent=2)}],
                        "isError": True,
                    },
                }
        if req_id is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self, inp: TextIO = sys.stdin, out: TextIO = sys.stdout) -> int:
        for line in inp:
            raw = line.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError as exc:
                resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out.write(json.dumps(resp) + "\n")
                out.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
        return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Media Composer Studio stdio MCP server")
    parser.add_argument("--config", default=None, help="Optional JSON config file path")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    return MediaComposerMCPServer(cfg).serve_stdio()


if __name__ == "__main__":
    sys.exit(main())
