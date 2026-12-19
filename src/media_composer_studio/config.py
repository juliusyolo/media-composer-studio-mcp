"""Cross-platform configuration loader and output path utilities for Media Composer Studio."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional


def _clean_env_val(raw: Optional[str]) -> Optional[str]:
    if raw is None:
        return None
    s = raw.strip()
    if not s or (s.startswith("{{") and s.endswith("}}")):
        return None
    return s


def _default_output_dir() -> Path:
    return Path.home() / "media-composer-outputs"


def _parse_int(value: Any, default: int) -> int:
    if value is None:
        return default
    cleaned = _clean_env_val(str(value))
    if cleaned is None:
        return default
    try:
        return int(float(cleaned))
    except ValueError:
        return default


def _parse_float(value: Any, default: float) -> float:
    if value is None:
        return default
    cleaned = _clean_env_val(str(value))
    if cleaned is None:
        return default
    try:
        return float(cleaned)
    except ValueError:
        return default


@dataclass
class MediaComposerConfig:
    """Runtime settings for Media Composer Studio."""

    output_dir: Path = field(default_factory=_default_output_dir)
    default_fps: float = 24.0
    default_crf: int = 18
    default_font_path: Optional[str] = None
    ffmpeg_bin: Optional[str] = None
    ffprobe_bin: Optional[str] = None
    audio_sample_rate: int = 48000
    audio_channels: int = 2

    def validate(self) -> "MediaComposerConfig":
        if self.default_fps <= 0 or self.default_fps > 120:
            raise ValueError("`default_fps` must be between 1 and 120.")
        if self.default_crf < 0 or self.default_crf > 51:
            raise ValueError("`default_crf` must be between 0 and 51.")
        if self.audio_sample_rate < 8000 or self.audio_sample_rate > 192000:
            raise ValueError("`audio_sample_rate` must be between 8000 and 192000.")
        if self.audio_channels not in (1, 2):
            raise ValueError("`audio_channels` must be 1 or 2.")
        return self


def load_config(config_path: Optional[str] = None) -> MediaComposerConfig:
    """Load config from optional JSON file + environment variable overrides."""
    cfg = MediaComposerConfig()

    chosen_file: Optional[Path] = None
    explicit_cfg = _clean_env_val(config_path)
    if explicit_cfg:
        chosen_file = Path(os.path.expanduser(explicit_cfg)).resolve()
        if not chosen_file.is_file():
            raise FileNotFoundError(f"Config file not found: {chosen_file}")
    else:
        env_cfg = _clean_env_val(os.environ.get("MEDIA_COMPOSER_CONFIG"))
        if env_cfg:
            chosen_file = Path(os.path.expanduser(env_cfg)).resolve()
            if not chosen_file.is_file():
                raise FileNotFoundError(f"Config file not found: {chosen_file}")
        else:
            user_cfg = Path.home() / ".media-composer-studio" / "config.json"
            if user_cfg.is_file():
                chosen_file = user_cfg

    if chosen_file:
        data = json.loads(chosen_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Config file must be a JSON object: {chosen_file}")
        if data.get("output_dir"):
            cfg.output_dir = Path(os.path.expanduser(str(data["output_dir"]))).resolve()
        if "default_fps" in data:
            cfg.default_fps = _parse_float(data["default_fps"], cfg.default_fps)
        if "default_crf" in data:
            cfg.default_crf = _parse_int(data["default_crf"], cfg.default_crf)
        if data.get("default_font_path"):
            cfg.default_font_path = os.path.expanduser(str(data["default_font_path"]))
        if data.get("ffmpeg_bin"):
            cfg.ffmpeg_bin = os.path.expanduser(str(data["ffmpeg_bin"]))
        if data.get("ffprobe_bin"):
            cfg.ffprobe_bin = os.path.expanduser(str(data["ffprobe_bin"]))

    out_env = _clean_env_val(os.environ.get("MEDIA_COMPOSER_OUTPUT_DIR"))
    if out_env:
        cfg.output_dir = Path(os.path.expanduser(out_env)).resolve()

    fps_env = _clean_env_val(os.environ.get("MEDIA_COMPOSER_DEFAULT_FPS"))
    if fps_env:
        cfg.default_fps = _parse_float(fps_env, cfg.default_fps)

    crf_env = _clean_env_val(os.environ.get("MEDIA_COMPOSER_DEFAULT_CRF"))
    if crf_env:
        cfg.default_crf = _parse_int(crf_env, cfg.default_crf)

    font_env = _clean_env_val(os.environ.get("MEDIA_COMPOSER_FONT_PATH"))
    if font_env:
        cfg.default_font_path = os.path.expanduser(font_env)

    ffmpeg_env = _clean_env_val(os.environ.get("MEDIA_COMPOSER_FFMPEG_BIN"))
    if ffmpeg_env:
        cfg.ffmpeg_bin = os.path.expanduser(ffmpeg_env)

    ffprobe_env = _clean_env_val(os.environ.get("MEDIA_COMPOSER_FFPROBE_BIN"))
    if ffprobe_env:
        cfg.ffprobe_bin = os.path.expanduser(ffprobe_env)

    return cfg.validate()


def _sanitize_stem(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._")
    return cleaned or "media_output"


def resolve_output_dir(config: MediaComposerConfig, output_dir: Optional[str] = None) -> Path:
    """Resolve and create target output directory."""
    if output_dir and str(output_dir).strip():
        target = Path(os.path.expanduser(str(output_dir).strip())).resolve()
    else:
        target = Path(os.path.expanduser(str(config.output_dir))).resolve()
    target.mkdir(parents=True, exist_ok=True)
    return target


def resolve_output_path(
    config: MediaComposerConfig,
    ext: str,
    prefix: str,
    output_dir: Optional[str] = None,
    output_name: Optional[str] = None,
) -> Path:
    """Build an absolute output file path, creating parent directories automatically."""
    norm_ext = ext.lstrip(".").lower()
    out_dir = resolve_output_dir(config, output_dir)
    if output_name and str(output_name).strip():
        raw_name = str(output_name).strip()
        # Allow passing a basename (strip any directory traversal)
        base_name = Path(raw_name).name
        p = Path(base_name)
        if p.suffix.lower().lstrip(".") == norm_ext:
            stem = _sanitize_stem(p.stem)
        else:
            stem = _sanitize_stem(base_name)
        return out_dir / f"{stem}.{norm_ext}"

    ts = time.strftime("%Y%m%d_%H%M%S")
    ms = int((time.time() % 1.0) * 1000)
    stem = f"{_sanitize_stem(prefix)}_{ts}_{ms:03d}"
    return out_dir / f"{stem}.{norm_ext}"
