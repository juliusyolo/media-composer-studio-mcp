"""Core local production media assembly engine for Media Composer Studio."""

from __future__ import annotations

import contextlib
import functools
import hashlib
import math
import mimetypes
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from PIL import Image, ImageOps, features as pil_features

from .captions import (
    CaptionEntry,
    discover_fonts,
    parse_subtitle_file,
    render_caption_overlay,
    render_card_image,
    render_contact_sheet,
    render_text_badge,
)
from .config import MediaComposerConfig, resolve_output_dir, resolve_output_path
from .ffmpeg_util import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    MediaComposerError,
    build_atempo_chain,
    build_fit_chain,
    discover_ffmpeg,
    discover_ffprobe,
    get_available_encoders,
    get_binary_version,
    probe_media,
    run_ffmpeg,
)
from .presets import (
    CAPTION_STYLES,
    FIT_MODES,
    KEN_BURNS_MODES,
    POSITIONS,
    SOCIAL_PRESETS,
    TRANSITIONS,
    even_dim,
    list_presets_payload,
    resolve_dimensions,
)


def _format_timestamp(seconds: float) -> str:
    s = max(0.0, float(seconds))
    mins = int(s // 60)
    rem = s - mins * 60
    return f"{mins:02d}:{rem:05.2f}"


_URL_STAGE = threading.local()

_KNOWN_MEDIA_EXTS = {
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".gif", ".webp",
    ".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus",
    ".png", ".jpg", ".jpeg", ".bmp", ".tiff", ".tif",
    ".srt", ".vtt", ".ttf", ".otf", ".ttc",
}
_CT_TO_EXT = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "audio/aac": ".aac",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "text/vtt": ".vtt",
    "application/x-subrip": ".srt",
    "text/plain": ".srt",
}


def _is_http_url(value: Optional[str]) -> bool:
    if not value:
        return False
    return str(value).strip().lower().startswith(("http://", "https://"))


def _slug_name(text: str, max_len: int = 24) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", text).strip("_")
    return s[:max_len] or "media"


@contextlib.contextmanager
def _url_staging_scope() -> Iterator[None]:
    """Provide a temporary staging directory for http(s):// URL inputs within a composer call."""
    prev_dir = getattr(_URL_STAGE, "tmpdir", None)
    prev_cache = getattr(_URL_STAGE, "cache", None)
    if prev_dir is not None:
        yield
        return
    with tempfile.TemporaryDirectory(prefix="mcs_url_inputs_") as td:
        _URL_STAGE.tmpdir = Path(td)
        _URL_STAGE.cache = {}
        try:
            yield
        finally:
            _URL_STAGE.tmpdir = None
            _URL_STAGE.cache = None


def _download_url_to_stage(url: str, label: str, default_ext: str = ".bin") -> Path:
    cache: Optional[Dict[str, Path]] = getattr(_URL_STAGE, "cache", None)
    if cache is not None and url in cache and cache[url].is_file():
        return cache[url]
    tmpdir: Optional[Path] = getattr(_URL_STAGE, "tmpdir", None)
    if tmpdir is None:
        raise MediaComposerError(f"URL staging directory not initialized while resolving {label}.")

    last_exc: Optional[Exception] = None
    data = b""
    ctype = ""
    for attempt in range(4):
        req = urllib.request.Request(url, headers={"User-Agent": "media-composer-studio/1.0.2"})
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = resp.read()
                ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            if attempt < 3:
                time.sleep(1.5 * (attempt + 1))
    if last_exc is not None:
        raise MediaComposerError(f"Failed to download {label} URL: {last_exc}") from last_exc
    if not data:
        raise MediaComposerError(f"Downloaded {label} URL is empty.")

    url_path = Path(urllib.parse.urlparse(url).path)
    ext = url_path.suffix.lower()
    if ext not in _KNOWN_MEDIA_EXTS:
        ext = _CT_TO_EXT.get(ctype, default_ext)
    idx = len(cache) if cache is not None else 0
    dest = tmpdir / f"url_{idx:02d}_{_slug_name(url_path.stem or label)}{ext}"
    dest.write_bytes(data)
    if cache is not None:
        cache[url] = dest
    return dest


def _with_url_staging(fn: Any) -> Any:
    @functools.wraps(fn)
    def _wrapped(*args: Any, **kwargs: Any) -> Any:
        with _url_staging_scope():
            return fn(*args, **kwargs)
    return _wrapped


def _resolve_existing_file(path: str, label: str = "Input file", default_ext: str = ".bin") -> Path:
    if not path or not str(path).strip():
        raise ValueError(f"{label} path cannot be empty.")
    raw = str(path).strip()
    if _is_http_url(raw):
        return _download_url_to_stage(raw, label, default_ext=default_ext)
    p = Path(os.path.expanduser(raw)).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"{label} not found: {p}")
    return p


def _overlay_pos_expr(
    position: str,
    margin: int,
    x: Optional[int] = None,
    y: Optional[int] = None,
) -> Tuple[str, str]:
    if x is not None or y is not None:
        return (str(x if x is not None else margin), str(y if y is not None else margin))
    pos = (position or "bottom_right").lower()
    if pos not in POSITIONS:
        raise ValueError(f"Unsupported position '{position}'. Valid options: {', '.join(POSITIONS)}.")
    m = max(0, int(margin))
    mapping = {
        "top_left": (f"{m}", f"{m}"),
        "top_right": (f"W-w-{m}", f"{m}"),
        "bottom_left": (f"{m}", f"H-h-{m}"),
        "bottom_right": (f"W-w-{m}", f"H-h-{m}"),
        "center": ("(W-w)/2", "(H-h)/2"),
        "top_center": ("(W-w)/2", f"{m}"),
        "bottom_center": ("(W-w)/2", f"H-h-{m}"),
    }
    return mapping[pos]


def _overlay_pos_pixels(
    base_w: int,
    base_h: int,
    ov_w: int,
    ov_h: int,
    position: str,
    margin: int,
    x: Optional[int] = None,
    y: Optional[int] = None,
) -> Tuple[int, int]:
    if x is not None or y is not None:
        return (int(x if x is not None else margin), int(y if y is not None else margin))
    pos = (position or "bottom_right").lower()
    if pos not in POSITIONS:
        raise ValueError(f"Unsupported position '{position}'. Valid options: {', '.join(POSITIONS)}.")
    m = max(0, int(margin))
    mapping = {
        "top_left": (m, m),
        "top_right": (base_w - ov_w - m, m),
        "bottom_left": (m, base_h - ov_h - m),
        "bottom_right": (base_w - ov_w - m, base_h - ov_h - m),
        "center": ((base_w - ov_w) // 2, (base_h - ov_h) // 2),
        "top_center": ((base_w - ov_w) // 2, m),
        "bottom_center": ((base_w - ov_w) // 2, base_h - ov_h - m),
    }
    return mapping[pos]


def _enable_expr(start_seconds: Optional[float], end_seconds: Optional[float]) -> Optional[str]:
    if start_seconds is None and end_seconds is None:
        return None
    if start_seconds is not None and end_seconds is not None:
        s = max(0.0, float(start_seconds))
        e = max(s, float(end_seconds))
        return f"between(t,{s:.3f},{e:.3f})"
    if start_seconds is not None:
        return f"gte(t,{max(0.0, float(start_seconds)):.3f})"
    return f"lte(t,{max(0.0, float(end_seconds)):.3f})"  # type: ignore[arg-type]


def _audio_codec_args(
    fmt: str,
    bitrate: Optional[str] = None,
    sample_rate: Optional[int] = None,
    channels: Optional[int] = None,
) -> List[str]:
    f = fmt.lower().lstrip(".")
    args: List[str] = []
    if f == "wav":
        args.extend(["-c:a", "pcm_s16le"])
    elif f == "mp3":
        args.extend(["-c:a", "libmp3lame", "-b:a", bitrate or "192k"])
    elif f == "flac":
        args.extend(["-c:a", "flac"])
    elif f in ("m4a", "aac", "mp4", "mov"):
        args.extend(["-c:a", "aac", "-b:a", bitrate or "192k"])
    elif f == "ogg":
        args.extend(["-c:a", "libopus", "-b:a", bitrate or "160k"])
    else:
        args.extend(["-c:a", "aac", "-b:a", bitrate or "192k"])

    if sample_rate is not None:
        args.extend(["-ar", str(int(sample_rate))])
    if channels is not None:
        args.extend(["-ac", str(int(channels))])
    return args


class MediaComposer:
    """High-level local media composition engine backed by FFmpeg + Pillow."""

    def __init__(self, config: MediaComposerConfig) -> None:
        self.config = config
        self._ffmpeg_bin: Optional[str] = None
        self._ffmpeg_source: Optional[str] = None
        self._ffprobe_bin: Optional[str] = None
        self._ffprobe_source: Optional[str] = None

    def _ensure_binaries(self) -> Tuple[str, Optional[str]]:
        if self._ffmpeg_bin is None:
            self._ffmpeg_bin, self._ffmpeg_source = discover_ffmpeg(self.config.ffmpeg_bin)
            self._ffprobe_bin, self._ffprobe_source = discover_ffprobe(
                self.config.ffprobe_bin, ffmpeg_path=self._ffmpeg_bin
            )
        return self._ffmpeg_bin, self._ffprobe_bin

    # ------------------------------------------------------------------
    # 1. media_list_presets
    # ------------------------------------------------------------------
    def list_presets(self) -> Dict[str, Any]:
        return list_presets_payload()

    # ------------------------------------------------------------------
    # 2. media_doctor
    # ------------------------------------------------------------------
    def doctor(self) -> Dict[str, Any]:
        ffmpeg_ok = False
        ffmpeg_info: Dict[str, Any] = {}
        ffprobe_info: Dict[str, Any] = {}
        encoders_info: Dict[str, bool] = {}

        try:
            ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
            ffmpeg_ok = True
            ffmpeg_info = {
                "path": ffmpeg_bin,
                "source": self._ffmpeg_source,
                "version": get_binary_version(ffmpeg_bin),
            }
            ffprobe_info = {
                "path": ffprobe_bin,
                "source": self._ffprobe_source,
                "version": get_binary_version(ffprobe_bin) if ffprobe_bin else "using ffmpeg -i fallback",
            }
            avail = get_available_encoders(ffmpeg_bin)
            for enc in ("libx264", "libx265", "aac", "libmp3lame", "libopus", "flac", "gif", "libwebp", "libvpx-vp9"):
                encoders_info[enc] = enc in avail
        except Exception as exc:
            ffmpeg_info = {"error": str(exc)}

        import PIL

        has_webp = bool(pil_features.check("webp"))
        pillow_info = {
            "version": PIL.__version__,
            "freetype": bool(pil_features.check("freetype2")),
            "webp": has_webp,
            "webp_anim": has_webp,
        }
        fonts_info = discover_fonts()

        out_dir = self.config.output_dir
        out_writable = False
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            out_writable = os.access(str(out_dir), os.W_OK)
        except OSError:
            out_writable = False

        return {
            "ok": ffmpeg_ok,
            "ffmpeg": ffmpeg_info,
            "ffprobe": ffprobe_info,
            "pillow": pillow_info,
            "fonts": fonts_info,
            "encoders": encoders_info,
            "default_output_dir": str(out_dir),
            "output_dir_writable": out_writable,
            "default_fps": self.config.default_fps,
            "default_crf": self.config.default_crf,
            "notes": [
                "Subtitles, title/end cards, lower-thirds, and contact sheets render via Pillow RGBA PNGs + FFmpeg overlay (zero drawtext/libass dependency).",
                "Animated WebP uses FFmpeg libwebp when compiled in, otherwise falls back seamlessly to Pillow animated WebP.",
            ],
        }

    # ------------------------------------------------------------------
    # 3. media_probe
    # ------------------------------------------------------------------
    def probe(self, media_path: str, measure_loudness: bool = False) -> Dict[str, Any]:
        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
        with _url_staging_scope():
            resolved = _resolve_existing_file(media_path, "Media file")
            info = probe_media(
                str(resolved),
                ffmpeg_bin=ffmpeg_bin,
                ffprobe_bin=ffprobe_bin,
                measure_loudness=measure_loudness,
            )
        return {"ok": True, **info}

    # ------------------------------------------------------------------
    # 4. media_concat
    # ------------------------------------------------------------------
    @_with_url_staging
    def concat(
        self,
        inputs: Sequence[Any],
        aspect_ratio: Optional[str] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        fps: Optional[float] = None,
        fit_mode: str = "cover",
        transition: str = "cut",
        transition_duration: float = 0.35,
        fade_in: Optional[float] = None,
        fade_out: Optional[float] = None,
        end_card: Optional[Dict[str, Any]] = None,
        crf: Optional[int] = None,
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not inputs:
            raise ValueError("`inputs` must be a non-empty list of media paths or clip objects.")
        if fit_mode not in FIT_MODES:
            raise ValueError(f"Unsupported fit_mode '{fit_mode}'. Valid options: {', '.join(FIT_MODES)}.")
        if transition not in TRANSITIONS:
            raise ValueError(f"Unsupported transition '{transition}'. Valid options: {', '.join(TRANSITIONS.keys())}.")

        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
        eff_fps = float(fps if fps is not None else self.config.default_fps)
        eff_crf = int(crf if crf is not None else self.config.default_crf)
        td_req = max(0.1, min(2.0, float(transition_duration)))

        # Parse clip specs and probe every input
        clips: List[Dict[str, Any]] = []
        first_dims: Optional[Tuple[int, int]] = None
        for idx, raw in enumerate(inputs):
            if isinstance(raw, str):
                item: Dict[str, Any] = {"path": raw}
            elif isinstance(raw, dict):
                item = dict(raw)
            else:
                raise ValueError(f"Input #{idx} must be a file path string or clip object.")

            p = _resolve_existing_file(str(item.get("path") or ""), f"Clip #{idx}")
            info = probe_media(str(p), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            if not info.get("has_video"):
                raise ValueError(f"Clip #{idx} ({p.name}) has no video/image stream.")

            vinfo = info.get("video") or {}
            if first_dims is None and vinfo.get("width") and vinfo.get("height"):
                first_dims = (int(vinfo["width"]), int(vinfo["height"]))

            kb = str(item.get("ken_burns") or "none").lower()
            if kb not in KEN_BURNS_MODES:
                raise ValueError(f"Unsupported ken_burns '{kb}' on clip #{idx}. Valid: {', '.join(KEN_BURNS_MODES)}.")

            clips.append(
                {
                    "path": str(p),
                    "is_image": info["media_type"] == "image",
                    "has_audio": bool(info.get("has_audio")),
                    "src_duration": float(info.get("duration") or 0.0),
                    "duration": item.get("duration"),
                    "trim_start": item.get("trim_start"),
                    "trim_end": item.get("trim_end"),
                    "ken_burns": kb,
                }
            )

        target_w, target_h = resolve_dimensions(
            aspect_ratio=aspect_ratio,
            width=width,
            height=height,
            fallback=first_dims or (1280, 720),
        )

        out_path = resolve_output_path(
            self.config,
            ext="mp4",
            prefix="composed",
            output_dir=output_dir,
            output_name=output_name,
        )

        with tempfile.TemporaryDirectory(prefix="mcs_concat_") as tmpdir:
            tmp = Path(tmpdir)
            if end_card and isinstance(end_card, dict):
                card_path = tmp / "end_card.png"
                logo_src = end_card.get("logo_path")
                if logo_src and _is_http_url(str(logo_src)):
                    logo_src = str(_resolve_existing_file(str(logo_src), "End card logo", default_ext=".png"))
                render_card_image(
                    width=target_w,
                    height=target_h,
                    output_path=card_path,
                    title=end_card.get("title"),
                    subtitle=end_card.get("subtitle"),
                    logo_path=logo_src,
                    bg_color=str(end_card.get("bg_color") or "#0B0F19"),
                    text_color=str(end_card.get("text_color") or "#FFFFFF"),
                    font_path=end_card.get("font_path") or self.config.default_font_path,
                )
                clips.append(
                    {
                        "path": str(card_path),
                        "is_image": True,
                        "has_audio": False,
                        "src_duration": 0.0,
                        "duration": float(end_card.get("duration") or 2.0),
                        "trim_start": None,
                        "trim_end": None,
                        "ken_burns": "none",
                    }
                )

            cmd: List[str] = [ffmpeg_bin, "-y", "-hide_banner"]
            filter_parts: List[str] = []
            durations: List[float] = []

            for i, clip in enumerate(clips):
                if clip["is_image"]:
                    clip_dur = max(0.1, float(clip["duration"] if clip["duration"] is not None else 3.0))
                    durations.append(clip_dur)
                    kb = clip["ken_burns"]
                    if kb in ("zoom_in", "zoom_out"):
                        # Single-frame input (NO -loop 1!) fed into zoompan for smooth Ken Burns motion
                        cmd.extend(["-i", clip["path"]])
                        frames = max(2, int(round(clip_dur * eff_fps)))
                        up_w = even_dim(target_w * 2)
                        up_h = even_dim(target_h * 2)
                        fit_seg = build_fit_chain(f"{i}:v", f"kb_in{i}", up_w, up_h, fit_mode, prefix=f"k{i}")
                        denom = max(1, frames - 1)
                        if kb == "zoom_in":
                            z_expr = f"1.0+0.14*(on/{denom})"
                        else:
                            z_expr = f"1.14-0.14*(on/{denom})"
                        filter_parts.append(
                            f"{fit_seg};"
                            f"[kb_in{i}]zoompan=z='{z_expr}':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                            f":s={target_w}x{target_h}:fps={eff_fps:.4f},"
                            f"trim=duration={clip_dur:.4f},setpts=PTS-STARTPTS,setsar=1,settb=AVTB,format=yuv420p[v{i}]"
                        )
                    else:
                        cmd.extend(["-loop", "1", "-framerate", f"{eff_fps:.4f}", "-t", f"{clip_dur:.4f}", "-i", clip["path"]])
                        fit_seg = build_fit_chain(f"{i}:v", f"vf{i}", target_w, target_h, fit_mode, prefix=f"c{i}")
                        filter_parts.append(
                            f"{fit_seg};"
                            f"[vf{i}]fps={eff_fps:.4f},trim=duration={clip_dur:.4f},setpts=PTS-STARTPTS,"
                            f"settb=AVTB,format=yuv420p[v{i}]"
                        )
                    # Silent stereo audio matching image duration
                    filter_parts.append(
                        f"anullsrc=channel_layout=stereo:sample_rate={self.config.audio_sample_rate},"
                        f"atrim=duration={clip_dur:.4f},asetpts=PTS-STARTPTS[a{i}]"
                    )
                else:
                    src_dur = max(0.1, float(clip["src_duration"]))
                    t_start = max(0.0, float(clip["trim_start"])) if clip["trim_start"] is not None else 0.0
                    if clip["trim_end"] is not None:
                        clip_dur = max(0.1, float(clip["trim_end"]) - t_start)
                    elif clip["duration"] is not None:
                        clip_dur = max(0.1, float(clip["duration"]))
                    else:
                        clip_dur = max(0.1, src_dur - t_start)
                    if src_dur > t_start:
                        clip_dur = min(clip_dur, max(0.1, src_dur - t_start))
                    durations.append(clip_dur)

                    if t_start > 0.0:
                        cmd.extend(["-ss", f"{t_start:.4f}"])
                    cmd.extend(["-t", f"{clip_dur:.4f}", "-i", clip["path"]])

                    fit_seg = build_fit_chain(f"{i}:v", f"vf{i}", target_w, target_h, fit_mode, prefix=f"c{i}")
                    filter_parts.append(
                        f"{fit_seg};"
                        f"[vf{i}]fps={eff_fps:.4f},trim=duration={clip_dur:.4f},setpts=PTS-STARTPTS,"
                        f"settb=AVTB,format=yuv420p[v{i}]"
                    )
                    if clip["has_audio"]:
                        filter_parts.append(
                            f"[{i}:a]aformat=sample_fmts=fltp:sample_rates={self.config.audio_sample_rate}:channel_layouts=stereo,"
                            f"apad,atrim=duration={clip_dur:.4f},asetpts=PTS-STARTPTS[a{i}]"
                        )
                    else:
                        filter_parts.append(
                            f"anullsrc=channel_layout=stereo:sample_rate={self.config.audio_sample_rate},"
                            f"atrim=duration={clip_dur:.4f},asetpts=PTS-STARTPTS[a{i}]"
                        )

            n = len(clips)
            if n == 1:
                v_joined, a_joined = "v0", "a0"
                total_dur = durations[0]
            elif transition == "cut":
                pairs = "".join(f"[v{i}][a{i}]" for i in range(n))
                filter_parts.append(f"{pairs}concat=n={n}:v=1:a=1[vcat][acat]")
                v_joined, a_joined = "vcat", "acat"
                total_dur = sum(durations)
            else:
                xfade_name = TRANSITIONS[transition]["xfade"]
                cur_v, cur_a = "v0", "a0"
                running = durations[0]
                for i in range(1, n):
                    td = max(0.05, min(td_req, running * 0.45, durations[i] * 0.45))
                    offset = max(0.0, running - td)
                    nxt_v, nxt_a = f"vx{i}", f"ax{i}"
                    filter_parts.append(
                        f"[{cur_v}][v{i}]xfade=transition={xfade_name}:duration={td:.4f}:offset={offset:.4f}[{nxt_v}]"
                    )
                    filter_parts.append(
                        f"[{cur_a}][a{i}]acrossfade=d={td:.4f}:c1=tri:c2=tri[{nxt_a}]"
                    )
                    cur_v, cur_a = nxt_v, nxt_a
                    running = offset + durations[i]
                v_joined, a_joined = cur_v, cur_a
                total_dur = running

            # Optional global fade_in / fade_out
            v_post: List[str] = []
            a_post: List[str] = []
            if fade_in is not None and float(fade_in) > 0:
                fi = min(float(fade_in), total_dur * 0.45)
                v_post.append(f"fade=t=in:st=0:d={fi:.4f}")
                a_post.append(f"afade=t=in:st=0:d={fi:.4f}")
            if fade_out is not None and float(fade_out) > 0:
                fo = min(float(fade_out), total_dur * 0.45)
                st_out = max(0.0, total_dur - fo)
                v_post.append(f"fade=t=out:st={st_out:.4f}:d={fo:.4f}")
                a_post.append(f"afade=t=out:st={st_out:.4f}:d={fo:.4f}")

            if v_post:
                filter_parts.append(f"[{v_joined}]{','.join(v_post)},format=yuv420p[vout]")
                v_final = "vout"
            else:
                v_final = v_joined
            if a_post:
                filter_parts.append(f"[{a_joined}]{','.join(a_post)}[aout]")
                a_final = "aout"
            else:
                a_final = a_joined

            cmd.extend(
                [
                    "-filter_complex",
                    ";".join(filter_parts),
                    "-map",
                    f"[{v_final}]",
                    "-map",
                    f"[{a_final}]",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    str(eff_crf),
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-ar",
                    str(self.config.audio_sample_rate),
                    "-ac",
                    str(self.config.audio_channels),
                    str(out_path),
                ]
            )
            run_ffmpeg(cmd)

        out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        return {
            "ok": True,
            "output_path": str(out_path),
            "clip_count": len(clips),
            "included_end_card": bool(end_card),
            "transition": transition,
            "width": target_w,
            "height": target_h,
            "fps": eff_fps,
            "duration": out_probe["duration"],
            "file_size_bytes": out_probe["file_size_bytes"],
            "probe": out_probe,
        }

    # ------------------------------------------------------------------
    # 5. media_trim_speed
    # ------------------------------------------------------------------
    @_with_url_staging
    def trim_speed(
        self,
        media_path: str,
        start_seconds: Optional[float] = None,
        end_seconds: Optional[float] = None,
        duration_seconds: Optional[float] = None,
        speed: Optional[float] = None,
        rotate: Optional[int] = None,
        flip: str = "none",
        reverse: bool = False,
        crop: Optional[Dict[str, Any]] = None,
        mute: bool = False,
        crf: Optional[int] = None,
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        src = _resolve_existing_file(media_path, "Media file")
        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
        info = probe_media(str(src), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)

        if info["media_type"] == "image":
            raise ValueError("`media_trim_speed` requires a video or audio file, not a static image.")

        eff_speed = float(speed) if speed is not None else 1.0
        if eff_speed < 0.25 or eff_speed > 4.0:
            raise ValueError("`speed` must be between 0.25 and 4.0.")
        eff_rotate = int(rotate) if rotate is not None else 0
        if eff_rotate not in (0, 90, 180, 270):
            raise ValueError("`rotate` must be one of 0, 90, 180, 270.")
        eff_flip = (flip or "none").lower()
        if eff_flip not in ("none", "horizontal", "vertical"):
            raise ValueError("`flip` must be one of: none, horizontal, vertical.")
        eff_crf = int(crf if crf is not None else self.config.default_crf)

        ss = max(0.0, float(start_seconds)) if start_seconds is not None else None
        dur: Optional[float] = None
        if end_seconds is not None:
            end_s = float(end_seconds)
            base_s = ss or 0.0
            if end_s <= base_s:
                raise ValueError("`end_seconds` must be greater than `start_seconds`.")
            dur = end_s - base_s
        elif duration_seconds is not None:
            if float(duration_seconds) <= 0:
                raise ValueError("`duration_seconds` must be > 0.")
            dur = float(duration_seconds)

        is_audio_only = info["media_type"] == "audio"
        out_ext = src.suffix.lstrip(".").lower() if is_audio_only and src.suffix.lower() in AUDIO_EXTENSIONS else ("wav" if is_audio_only else "mp4")
        out_path = resolve_output_path(
            self.config,
            ext=out_ext,
            prefix=f"{src.stem}_edit",
            output_dir=output_dir,
            output_name=output_name,
        )

        cmd: List[str] = [ffmpeg_bin, "-y", "-hide_banner"]
        if ss is not None:
            cmd.extend(["-ss", f"{ss:.4f}"])
        if dur is not None:
            cmd.extend(["-t", f"{dur:.4f}"])
        cmd.extend(["-i", str(src)])

        vf: List[str] = []
        af: List[str] = []

        if not is_audio_only:
            if crop and isinstance(crop, dict):
                cw = even_dim(int(crop["w"]))
                ch = even_dim(int(crop["h"]))
                cx = max(0, int(crop.get("x", 0)))
                cy = max(0, int(crop.get("y", 0)))
                vf.append(f"crop={cw}:{ch}:{cx}:{cy}")
            if eff_rotate == 90:
                vf.append("transpose=1")
            elif eff_rotate == 180:
                vf.append("transpose=1,transpose=1")
            elif eff_rotate == 270:
                vf.append("transpose=2")
            if eff_flip == "horizontal":
                vf.append("hflip")
            elif eff_flip == "vertical":
                vf.append("vflip")
            if abs(eff_speed - 1.0) > 1e-4:
                vf.append(f"setpts=PTS/{eff_speed:.6f}")
            if reverse:
                vf.append("reverse")
            vf.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
            vf.append("format=yuv420p")

        has_audio = bool(info.get("has_audio")) and not mute
        if has_audio:
            if abs(eff_speed - 1.0) > 1e-4:
                af.append(build_atempo_chain(eff_speed))
            if reverse:
                af.append("areverse")

        if is_audio_only:
            if mute:
                raise ValueError("Cannot set `mute=True` on an audio-only file.")
            if af:
                cmd.extend(["-af", ",".join(af)])
            cmd.extend(_audio_codec_args(out_ext, sample_rate=self.config.audio_sample_rate, channels=self.config.audio_channels))
            cmd.append(str(out_path))
        else:
            cmd.extend(["-vf", ",".join(vf)])
            cmd.extend(["-c:v", "libx264", "-preset", "medium", "-crf", str(eff_crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart"])
            if has_audio:
                if af:
                    cmd.extend(["-af", ",".join(af)])
                cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", str(self.config.audio_sample_rate), "-ac", str(self.config.audio_channels)])
            else:
                cmd.append("-an")
            cmd.append(str(out_path))

        run_ffmpeg(cmd)
        out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        return {
            "ok": True,
            "output_path": str(out_path),
            "duration": out_probe["duration"],
            "speed": eff_speed,
            "rotate": eff_rotate,
            "flip": eff_flip,
            "reverse": bool(reverse),
            "muted": bool(mute),
            "file_size_bytes": out_probe["file_size_bytes"],
            "probe": out_probe,
        }

    # ------------------------------------------------------------------
    # 6. media_mix_audio
    # ------------------------------------------------------------------
    @_with_url_staging
    def mix_audio(
        self,
        video_path: Optional[str] = None,
        voiceover_path: Optional[str] = None,
        bgm_path: Optional[str] = None,
        sfx_tracks: Optional[Sequence[Dict[str, Any]]] = None,
        mute_original: bool = False,
        original_volume_db: float = 0.0,
        voiceover_volume_db: float = 0.0,
        voiceover_delay_seconds: float = 0.0,
        bgm_volume_db: float = -12.0,
        bgm_fade_in: float = 1.0,
        bgm_fade_out: float = 2.0,
        duck_bgm: Optional[bool] = None,
        duck_amount_db: float = -8.0,
        normalize_lufs: Optional[float] = None,
        output_format: Optional[str] = None,
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        sfx_list = list(sfx_tracks or [])
        if not any([video_path, voiceover_path, bgm_path, sfx_list]):
            raise ValueError("Provide at least one of `video_path`, `voiceover_path`, `bgm_path`, or `sfx_tracks`.")

        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()

        vid_p: Optional[Path] = _resolve_existing_file(video_path, "Video file") if video_path else None
        vo_p: Optional[Path] = _resolve_existing_file(voiceover_path, "Voiceover file") if voiceover_path else None
        bgm_p: Optional[Path] = _resolve_existing_file(bgm_path, "BGM file") if bgm_path else None

        vid_info = probe_media(str(vid_p), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin) if vid_p else None
        vo_info = probe_media(str(vo_p), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin) if vo_p else None
        bgm_info = probe_media(str(bgm_p), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin) if bgm_p else None

        sfx_resolved: List[Dict[str, Any]] = []
        for idx, sfx in enumerate(sfx_list):
            sp = _resolve_existing_file(str(sfx.get("path") or ""), f"SFX #{idx}")
            sinfo = probe_media(str(sp), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            if not sinfo.get("has_audio"):
                raise ValueError(f"SFX #{idx} ({sp.name}) has no audio stream.")
            sfx_resolved.append(
                {
                    "path": sp,
                    "duration": float(sinfo.get("duration") or 0.0),
                    "start_seconds": max(0.0, float(sfx.get("start_seconds") or 0.0)),
                    "volume_db": float(sfx.get("volume_db") or 0.0),
                }
            )

        if vo_info and not vo_info.get("has_audio"):
            raise ValueError(f"Voiceover file has no audio stream: {vo_p}")
        if bgm_info and not bgm_info.get("has_audio"):
            raise ValueError(f"BGM file has no audio stream: {bgm_p}")

        # Determine output format & whether video stream is kept
        if output_format:
            out_fmt = output_format.lower().lstrip(".")
        else:
            out_fmt = "mp4" if vid_p else "wav"

        if out_fmt == "mp4" and not vid_p:
            raise ValueError("Cannot export `mp4` without `video_path`; choose wav, mp3, m4a, or flac.")
        keep_video = bool(vid_p and out_fmt == "mp4")

        # Determine target timeline duration
        vo_delay = max(0.0, float(voiceover_delay_seconds or 0.0))
        if vid_info:
            target_dur = max(0.1, float(vid_info.get("duration") or 0.0))
        else:
            candidates: List[float] = []
            if vo_info:
                candidates.append(vo_delay + float(vo_info.get("duration") or 0.0))
            for s in sfx_resolved:
                candidates.append(s["start_seconds"] + s["duration"])
            if not candidates and bgm_info:
                candidates.append(float(bgm_info.get("duration") or 0.0))
            target_dur = max(0.1, max(candidates) if candidates else 1.0)

        should_duck = (bool(duck_bgm) if duck_bgm is not None else bool(vo_p and bgm_p)) and bool(vo_p and bgm_p)

        cmd: List[str] = [ffmpeg_bin, "-y", "-hide_banner"]
        filter_parts: List[str] = []
        mix_labels: List[str] = []
        sr = self.config.audio_sample_rate

        input_idx = 0
        vid_idx: Optional[int] = None
        if vid_p:
            vid_idx = input_idx
            cmd.extend(["-i", str(vid_p)])
            input_idx += 1
            if vid_info and vid_info.get("has_audio") and not mute_original:
                filter_parts.append(
                    f"[{vid_idx}:a]aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts=stereo,"
                    f"volume={float(original_volume_db):.2f}dB,apad,atrim=duration={target_dur:.4f},asetpts=PTS-STARTPTS[a_orig]"
                )
                mix_labels.append("a_orig")

        if vo_p:
            vo_idx = input_idx
            cmd.extend(["-i", str(vo_p)])
            input_idx += 1
            delay_ms = int(round(vo_delay * 1000))
            delay_seg = f",adelay={delay_ms}|{delay_ms}" if delay_ms > 0 else ""
            filter_parts.append(
                f"[{vo_idx}:a]aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts=stereo,"
                f"volume={float(voiceover_volume_db):.2f}dB{delay_seg},apad,atrim=duration={target_dur:.4f},asetpts=PTS-STARTPTS[vo_raw]"
            )
            if should_duck:
                filter_parts.append("[vo_raw]asplit=2[vo_mix][vo_sc]")
                mix_labels.append("vo_mix")
            else:
                mix_labels.append("vo_raw")

        if bgm_p:
            bgm_idx = input_idx
            cmd.extend(["-stream_loop", "-1", "-i", str(bgm_p)])
            input_idx += 1
            bgm_chain = [
                f"aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts=stereo",
                f"atrim=duration={target_dur:.4f}",
                "asetpts=PTS-STARTPTS",
                f"volume={float(bgm_volume_db):.2f}dB",
            ]
            fi = min(max(0.0, float(bgm_fade_in or 0.0)), target_dur * 0.45)
            fo = min(max(0.0, float(bgm_fade_out or 0.0)), target_dur * 0.45)
            if fi > 0:
                bgm_chain.append(f"afade=t=in:st=0:d={fi:.4f}")
            if fo > 0:
                bgm_chain.append(f"afade=t=out:st={max(0.0, target_dur - fo):.4f}:d={fo:.4f}")
            filter_parts.append(f"[{bgm_idx}:a]{','.join(bgm_chain)}[bgm_pre]")

            if should_duck:
                abs_duck = max(1.0, min(24.0, abs(float(duck_amount_db))))
                ratio = min(20.0, max(2.0, 10.0 ** (abs_duck / 12.0)))
                filter_parts.append(
                    f"[bgm_pre][vo_sc]sidechaincompress=threshold=0.02:ratio={ratio:.2f}:attack=20:release=350:makeup=1[bgm_mix]"
                )
                mix_labels.append("bgm_mix")
            else:
                mix_labels.append("bgm_pre")

        for k, sfx in enumerate(sfx_resolved):
            sfx_idx = input_idx
            cmd.extend(["-i", str(sfx["path"])])
            input_idx += 1
            d_ms = int(round(sfx["start_seconds"] * 1000))
            d_seg = f",adelay={d_ms}|{d_ms}" if d_ms > 0 else ""
            filter_parts.append(
                f"[{sfx_idx}:a]aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts=stereo,"
                f"volume={sfx['volume_db']:.2f}dB{d_seg},apad,atrim=duration={target_dur:.4f},asetpts=PTS-STARTPTS[sfx_{k}]"
            )
            mix_labels.append(f"sfx_{k}")

        if not mix_labels:
            filter_parts.append(
                f"anullsrc=channel_layout=stereo:sample_rate={sr},atrim=duration={target_dur:.4f},asetpts=PTS-STARTPTS[amixed]"
            )
        elif len(mix_labels) == 1:
            filter_parts.append(f"[{mix_labels[0]}]acopy[amixed]")
        else:
            inputs_str = "".join(f"[{lbl}]" for lbl in mix_labels)
            filter_parts.append(
                f"{inputs_str}amix=inputs={len(mix_labels)}:duration=first:dropout_transition=0:normalize=0,"
                f"alimiter=limit=0.95[amixed]"
            )

        if normalize_lufs is not None:
            lufs = max(-36.0, min(-5.0, float(normalize_lufs)))
            filter_parts.append(f"[amixed]loudnorm=I={lufs:.1f}:TP=-1.5:LRA=11[aout]")
        else:
            filter_parts.append("[amixed]acopy[aout]")

        prefix = f"{vid_p.stem}_mixed" if vid_p else "audio_mix"
        out_path = resolve_output_path(
            self.config,
            ext=out_fmt,
            prefix=prefix,
            output_dir=output_dir,
            output_name=output_name,
        )

        cmd.extend(["-filter_complex", ";".join(filter_parts)])
        if keep_video and vid_idx is not None:
            vcodec = ((vid_info or {}).get("video") or {}).get("codec") or ""
            vpix = ((vid_info or {}).get("video") or {}).get("pix_fmt") or ""
            cmd.extend(["-map", f"{vid_idx}:v:0", "-map", "[aout]"])
            if vcodec == "h264" and vpix == "yuv420p":
                cmd.extend(["-c:v", "copy"])
            else:
                cmd.extend(["-c:v", "libx264", "-preset", "medium", "-crf", str(self.config.default_crf), "-pix_fmt", "yuv420p"])
            cmd.extend(["-movflags", "+faststart"])
            cmd.extend(_audio_codec_args("mp4", sample_rate=sr, channels=self.config.audio_channels))
        else:
            cmd.extend(["-map", "[aout]"])
            cmd.extend(_audio_codec_args(out_fmt, sample_rate=sr, channels=self.config.audio_channels))

        cmd.append(str(out_path))
        run_ffmpeg(cmd)

        out_probe = probe_media(
            str(out_path),
            ffmpeg_bin=ffmpeg_bin,
            ffprobe_bin=ffprobe_bin,
            measure_loudness=(normalize_lufs is not None),
        )
        return {
            "ok": True,
            "output_path": str(out_path),
            "output_format": out_fmt,
            "tracks_mixed": len(mix_labels),
            "ducking_applied": should_duck,
            "normalized_lufs": normalize_lufs,
            "duration": out_probe["duration"],
            "file_size_bytes": out_probe["file_size_bytes"],
            "probe": out_probe,
        }

    # ------------------------------------------------------------------
    # 7. media_burn_subtitles
    # ------------------------------------------------------------------
    def _apply_timed_overlays_batch(
        self,
        ffmpeg_bin: str,
        in_video: Path,
        out_video: Path,
        overlays: Sequence[Tuple[Path, float, float]],
        has_audio: bool,
        crf: int,
        copy_audio: bool = True,
    ) -> None:
        cmd: List[str] = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(in_video)]
        for png_path, _s, _e in overlays:
            cmd.extend(["-i", str(png_path)])

        parts: List[str] = []
        cur = "0:v"
        for idx, (_png_path, start, end) in enumerate(overlays, start=1):
            nxt = f"v{idx}"
            parts.append(
                f"[{cur}][{idx}:v]overlay=0:0:eof_action=repeat:enable='between(t,{start:.3f},{end:.3f})'[{nxt}]"
            )
            cur = nxt

        parts.append(f"[{cur}]scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vout]")
        cmd.extend(["-filter_complex", ";".join(parts), "-map", "[vout]"])
        if has_audio:
            cmd.extend(["-map", "0:a:0"])
        cmd.extend(["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart"])
        if has_audio:
            if copy_audio:
                cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", str(self.config.audio_sample_rate), "-ac", str(self.config.audio_channels)])
            else:
                cmd.extend(["-c:a", "copy"])
        else:
            cmd.append("-an")
        cmd.append(str(out_video))
        run_ffmpeg(cmd)

    @_with_url_staging
    def burn_subtitles(
        self,
        video_path: str,
        subtitle_path: Optional[str] = None,
        captions: Optional[Sequence[Dict[str, Any]]] = None,
        style_preset: str = "social_bold",
        font_size: Optional[int] = None,
        font_path: Optional[str] = None,
        text_color: Optional[str] = None,
        outline_color: Optional[str] = None,
        box_color: Optional[str] = None,
        position: str = "bottom",
        margin_y: Optional[float] = None,
        max_chars_per_line: Optional[int] = None,
        crf: Optional[int] = None,
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        src = _resolve_existing_file(video_path, "Video file")
        if style_preset not in CAPTION_STYLES:
            raise ValueError(
                f"Unsupported style_preset '{style_preset}'. Valid options: {', '.join(CAPTION_STYLES.keys())}."
            )
        if position not in ("bottom", "center", "top"):
            raise ValueError("`position` must be one of: bottom, center, top.")

        cues: List[CaptionEntry] = []
        if subtitle_path:
            sub_resolved = _resolve_existing_file(subtitle_path, "Subtitle file", default_ext=".srt")
            cues = parse_subtitle_file(str(sub_resolved))
        elif captions:
            for idx, c in enumerate(captions):
                s = float(c["start"])
                e = float(c["end"])
                txt = str(c.get("text") or "").strip()
                if e > s and txt:
                    cues.append(CaptionEntry(start=s, end=e, text=txt))
            cues.sort(key=lambda x: (x.start, x.end))
        else:
            raise ValueError("Provide either `subtitle_path` (.srt/.vtt) or `captions` list.")

        if not cues:
            raise ValueError("No valid subtitle cues found (ensure `end > start` and non-empty text).")

        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
        info = probe_media(str(src), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        if not info.get("has_video") or info["media_type"] != "video":
            raise ValueError(f"`video_path` must be a video file: {src}")

        vinfo = info["video"] or {}
        vw = even_dim(int(vinfo.get("width") or 1280))
        vh = even_dim(int(vinfo.get("height") or 720))
        eff_crf = int(crf if crf is not None else self.config.default_crf)
        eff_font = font_path or self.config.default_font_path

        out_path = resolve_output_path(
            self.config,
            ext="mp4",
            prefix=f"{src.stem}_subtitled",
            output_dir=output_dir,
            output_name=output_name,
        )

        used_fonts: List[str] = []
        with tempfile.TemporaryDirectory(prefix="mcs_subs_") as tmpdir:
            tmp = Path(tmpdir)
            rendered: List[Tuple[Path, float, float]] = []
            for idx, cue in enumerate(cues):
                png = tmp / f"cue_{idx:04d}.png"
                meta = render_caption_overlay(
                    width=vw,
                    height=vh,
                    text=cue.text,
                    output_path=png,
                    style_preset=style_preset,
                    font_size=font_size,
                    font_path=eff_font,
                    text_color=text_color,
                    outline_color=outline_color,
                    box_color=box_color,
                    position=position,
                    margin_y=margin_y,
                    max_chars_per_line=max_chars_per_line,
                )
                if meta.get("font_path") and meta["font_path"] not in used_fonts:
                    used_fonts.append(str(meta["font_path"]))
                rendered.append((png, cue.start, cue.end))

            batch_size = 35
            if len(rendered) <= batch_size:
                self._apply_timed_overlays_batch(
                    ffmpeg_bin,
                    in_video=src,
                    out_video=out_path,
                    overlays=rendered,
                    has_audio=bool(info.get("has_audio")),
                    crf=eff_crf,
                )
            else:
                cur_in = src
                for b_idx in range(0, len(rendered), batch_size):
                    chunk = rendered[b_idx : b_idx + batch_size]
                    is_last = (b_idx + batch_size) >= len(rendered)
                    cur_out = out_path if is_last else (tmp / f"pass_{b_idx}.mp4")
                    self._apply_timed_overlays_batch(
                        ffmpeg_bin,
                        in_video=cur_in,
                        out_video=cur_out,
                        overlays=chunk,
                        has_audio=bool(info.get("has_audio")),
                        crf=eff_crf if is_last else max(10, eff_crf - 6),
                    )
                    cur_in = cur_out

        out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        return {
            "ok": True,
            "output_path": str(out_path),
            "cue_count": len(cues),
            "style_preset": style_preset,
            "position": position,
            "fonts_used": used_fonts,
            "duration": out_probe["duration"],
            "file_size_bytes": out_probe["file_size_bytes"],
            "probe": out_probe,
        }

    # ------------------------------------------------------------------
    # 8. media_overlay
    # ------------------------------------------------------------------
    @_with_url_staging
    def overlay(
        self,
        media_path: str,
        overlay_path: Optional[str] = None,
        text: Optional[str] = None,
        subtitle_text: Optional[str] = None,
        position: str = "bottom_right",
        x: Optional[int] = None,
        y: Optional[int] = None,
        scale_ratio: float = 0.18,
        opacity: float = 1.0,
        margin: int = 28,
        start_seconds: Optional[float] = None,
        end_seconds: Optional[float] = None,
        bg_color: Optional[str] = None,
        text_color: Optional[str] = None,
        font_size: Optional[int] = None,
        crf: Optional[int] = None,
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        src = _resolve_existing_file(media_path, "Base media file")
        if not overlay_path and not (text and text.strip()) and not (subtitle_text and subtitle_text.strip()):
            raise ValueError("Provide at least `overlay_path`, `text`, or `subtitle_text` for `media_overlay`.")

        eff_opacity = max(0.05, min(1.0, float(opacity)))
        eff_scale = max(0.05, min(1.0, float(scale_ratio)))
        eff_margin = max(0, int(margin))

        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
        info = probe_media(str(src), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        if not info.get("has_video"):
            raise ValueError(f"`media_path` must be a video or image file: {src}")

        ov_p = _resolve_existing_file(overlay_path, "Overlay file") if overlay_path else None
        has_text = bool((text and text.strip()) or (subtitle_text and subtitle_text.strip()))

        # Static image base -> instant lossless Pillow composite
        if info["media_type"] == "image":
            out_ext = src.suffix.lstrip(".").lower()
            if out_ext not in ("png", "jpg", "jpeg", "webp"):
                out_ext = "png"
            out_path = resolve_output_path(
                self.config,
                ext=out_ext,
                prefix=f"{src.stem}_overlay",
                output_dir=output_dir,
                output_name=output_name,
            )
            with Image.open(src) as base_raw:
                base = ImageOps.exif_transpose(base_raw).convert("RGBA")
                bw, bh = base.size

                if ov_p:
                    with Image.open(ov_p) as ov_raw:
                        ov = ImageOps.exif_transpose(ov_raw).convert("RGBA")
                        target_w = max(2, int(round(bw * eff_scale)))
                        target_h = max(2, int(round(ov.height * (target_w / max(1, ov.width)))))
                        ov = ov.resize((target_w, target_h), Image.Resampling.LANCZOS)
                        if eff_opacity < 1.0:
                            alpha = ov.getchannel("A").point(lambda a: int(round(a * eff_opacity)))
                            ov.putalpha(alpha)
                        px, py = _overlay_pos_pixels(bw, bh, ov.width, ov.height, position, eff_margin, x, y)
                        base.alpha_composite(ov, (max(0, px), max(0, py)))

                if has_text:
                    badge = render_text_badge(
                        max_width=bw,
                        text=text,
                        subtitle_text=subtitle_text,
                        bg_color=bg_color,
                        text_color=text_color,
                        font_size=font_size,
                        font_path=self.config.default_font_path,
                        opacity=eff_opacity,
                    )
                    badge_pos = "bottom_left" if (ov_p and position in ("top_left", "top_right", "bottom_right")) else position
                    bx, by = _overlay_pos_pixels(
                        bw,
                        bh,
                        badge.width,
                        badge.height,
                        badge_pos,
                        eff_margin,
                        None if ov_p else x,
                        None if ov_p else y,
                    )
                    base.alpha_composite(badge, (max(0, bx), max(0, by)))

                if out_ext in ("jpg", "jpeg"):
                    base.convert("RGB").save(out_path, format="JPEG", quality=92)
                elif out_ext == "webp":
                    base.save(out_path, format="WEBP", quality=90)
                else:
                    base.save(out_path, format="PNG")

            out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            return {
                "ok": True,
                "output_path": str(out_path),
                "media_type": "image",
                "file_size_bytes": out_probe["file_size_bytes"],
                "probe": out_probe,
            }

        # Video base -> FFmpeg overlay filter
        vinfo = info["video"] or {}
        bw = even_dim(int(vinfo.get("width") or 1280))
        bh = even_dim(int(vinfo.get("height") or 720))
        eff_crf = int(crf if crf is not None else self.config.default_crf)

        out_path = resolve_output_path(
            self.config,
            ext="mp4",
            prefix=f"{src.stem}_overlay",
            output_dir=output_dir,
            output_name=output_name,
        )
        en = _enable_expr(start_seconds, end_seconds)

        with tempfile.TemporaryDirectory(prefix="mcs_ov_") as tmpdir:
            tmp = Path(tmpdir)
            cmd: List[str] = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src)]
            parts: List[str] = []
            cur = "0:v"
            in_idx = 1

            if ov_p:
                ov_info = probe_media(str(ov_p), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
                cmd.extend(["-i", str(ov_p)])
                ov_w = even_dim(max(8, int(round(bw * eff_scale))))
                ov_filters = [f"scale={ov_w}:-2:flags=lanczos", "format=rgba"]
                if eff_opacity < 1.0:
                    ov_filters.append(f"colorchannelmixer=aa={eff_opacity:.3f}")
                parts.append(f"[{in_idx}:v]{','.join(ov_filters)}[ov_img]")
                ox, oy = _overlay_pos_expr(position, eff_margin, x, y)
                eof_act = "repeat" if ov_info["media_type"] == "image" else "pass"
                en_seg = f":enable='{en}'" if en else ""
                parts.append(f"[{cur}][ov_img]overlay=x={ox}:y={oy}:eof_action={eof_act}{en_seg}[v_ov1]")
                cur = "v_ov1"
                in_idx += 1

            if has_text:
                badge = render_text_badge(
                    max_width=bw,
                    text=text,
                    subtitle_text=subtitle_text,
                    bg_color=bg_color,
                    text_color=text_color,
                    font_size=font_size,
                    font_path=self.config.default_font_path,
                    opacity=eff_opacity,
                )
                badge_path = tmp / "badge.png"
                badge.save(badge_path, format="PNG")
                cmd.extend(["-i", str(badge_path)])
                badge_pos = "bottom_left" if (ov_p and position in ("top_left", "top_right", "bottom_right")) else position
                bx, by = _overlay_pos_expr(badge_pos, eff_margin, None if ov_p else x, None if ov_p else y)
                en_seg = f":enable='{en}'" if en else ""
                parts.append(f"[{cur}][{in_idx}:v]overlay=x={bx}:y={by}:eof_action=repeat{en_seg}[v_ov2]")
                cur = "v_ov2"
                in_idx += 1

            parts.append(f"[{cur}]scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p[vout]")
            cmd.extend(["-filter_complex", ";".join(parts), "-map", "[vout]"])
            if info.get("has_audio"):
                cmd.extend(["-map", "0:a:0"])
            cmd.extend(["-c:v", "libx264", "-preset", "medium", "-crf", str(eff_crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart"])
            if info.get("has_audio"):
                cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", str(self.config.audio_sample_rate), "-ac", str(self.config.audio_channels)])
            else:
                cmd.append("-an")
            cmd.append(str(out_path))
            run_ffmpeg(cmd)

        out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        return {
            "ok": True,
            "output_path": str(out_path),
            "media_type": "video",
            "duration": out_probe["duration"],
            "file_size_bytes": out_probe["file_size_bytes"],
            "probe": out_probe,
        }

    # ------------------------------------------------------------------
    # 9. media_extract
    # ------------------------------------------------------------------
    def _extract_single_frame(self, ffmpeg_bin: str, video_path: Path, timestamp: float, out_file: Path, image_format: str) -> None:
        cmd = [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-ss",
            f"{max(0.0, timestamp):.4f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
        ]
        if image_format == "jpg":
            cmd.extend(["-q:v", "2"])
        cmd.append(str(out_file))
        run_ffmpeg(cmd)

    @_with_url_staging
    def extract(
        self,
        media_path: str,
        mode: str,
        audio_format: str = "wav",
        sample_rate: Optional[int] = None,
        channels: Optional[int] = None,
        num_frames: Optional[int] = None,
        timestamps: Optional[Sequence[float]] = None,
        sample_fps: Optional[float] = None,
        image_format: str = "png",
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        src = _resolve_existing_file(media_path, "Media file")
        m = (mode or "").lower()
        if m not in ("audio", "video_only", "frames"):
            raise ValueError("`mode` must be one of: audio, video_only, frames.")

        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
        info = probe_media(str(src), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)

        if m == "audio":
            if not info.get("has_audio"):
                raise ValueError(f"Media file has no audio track to extract: {src}")
            afmt = (audio_format or "wav").lower().lstrip(".")
            if afmt not in ("wav", "mp3", "flac", "m4a"):
                raise ValueError("`audio_format` must be one of: wav, mp3, flac, m4a.")
            out_path = resolve_output_path(
                self.config,
                ext=afmt,
                prefix=f"{src.stem}_audio",
                output_dir=output_dir,
                output_name=output_name,
            )
            cmd = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src), "-vn"]
            cmd.extend(_audio_codec_args(afmt, sample_rate=sample_rate, channels=channels))
            cmd.append(str(out_path))
            run_ffmpeg(cmd)
            out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            return {
                "ok": True,
                "mode": "audio",
                "output_path": str(out_path),
                "duration": out_probe["duration"],
                "file_size_bytes": out_probe["file_size_bytes"],
                "probe": out_probe,
            }

        if m == "video_only":
            if not info.get("has_video") or info["media_type"] != "video":
                raise ValueError(f"Media file has no video track to extract: {src}")
            out_path = resolve_output_path(
                self.config,
                ext="mp4",
                prefix=f"{src.stem}_muted",
                output_dir=output_dir,
                output_name=output_name,
            )
            vcodec = (info.get("video") or {}).get("codec") or ""
            vpix = (info.get("video") or {}).get("pix_fmt") or ""
            cmd = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src), "-an"]
            if vcodec == "h264" and vpix == "yuv420p":
                cmd.extend(["-c:v", "copy"])
            else:
                cmd.extend(["-c:v", "libx264", "-preset", "medium", "-crf", str(self.config.default_crf), "-pix_fmt", "yuv420p"])
            cmd.extend(["-movflags", "+faststart", str(out_path)])
            run_ffmpeg(cmd)
            out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            return {
                "ok": True,
                "mode": "video_only",
                "output_path": str(out_path),
                "duration": out_probe["duration"],
                "file_size_bytes": out_probe["file_size_bytes"],
                "probe": out_probe,
            }

        # mode == "frames"
        if not info.get("has_video"):
            raise ValueError(f"Media file has no video stream to extract frames from: {src}")
        img_fmt = (image_format or "png").lower().lstrip(".")
        if img_fmt not in ("png", "jpg"):
            raise ValueError("`image_format` must be 'png' or 'jpg'.")

        out_dir = resolve_output_dir(self.config, output_dir)
        base_stem = Path(output_name).stem if output_name else f"{src.stem}_frame"
        dur = max(0.05, float(info.get("duration") or 0.05))
        safe_max = max(0.0, dur - 0.03)

        extracted_paths: List[str] = []
        used_timestamps: List[float] = []

        if timestamps:
            for idx, ts in enumerate(timestamps, start=1):
                t_clamped = max(0.0, min(safe_max, float(ts)))
                f_out = out_dir / f"{base_stem}_{idx:04d}.{img_fmt}"
                self._extract_single_frame(ffmpeg_bin, src, t_clamped, f_out, img_fmt)
                if f_out.is_file():
                    extracted_paths.append(str(f_out))
                    used_timestamps.append(round(t_clamped, 3))
        elif sample_fps is not None:
            fps_val = max(0.05, min(60.0, float(sample_fps)))
            pattern = str(out_dir / f"{base_stem}_%04d.{img_fmt}")
            cmd = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src), "-vf", f"fps={fps_val:.4f}"]
            if img_fmt == "jpg":
                cmd.extend(["-q:v", "2"])
            cmd.append(pattern)
            run_ffmpeg(cmd)
            files = sorted(out_dir.glob(f"{base_stem}_*.{img_fmt}"))
            for idx, fp in enumerate(files):
                extracted_paths.append(str(fp))
                used_timestamps.append(round(idx / fps_val, 3))
        else:
            count = int(num_frames if num_frames is not None else 8)
            count = max(1, min(200, count))
            if count == 1:
                ts_list = [min(safe_max, dur * 0.25)]
            else:
                start_t = dur * 0.05
                end_t = min(safe_max, dur * 0.95)
                if end_t <= start_t:
                    ts_list = [min(safe_max, dur * (i / max(1, count - 1))) for i in range(count)]
                else:
                    step = (end_t - start_t) / (count - 1)
                    ts_list = [start_t + i * step for i in range(count)]

            for idx, ts in enumerate(ts_list, start=1):
                f_out = out_dir / f"{base_stem}_{idx:04d}.{img_fmt}"
                self._extract_single_frame(ffmpeg_bin, src, ts, f_out, img_fmt)
                if f_out.is_file():
                    extracted_paths.append(str(f_out))
                    used_timestamps.append(round(ts, 3))

        return {
            "ok": True,
            "mode": "frames",
            "output_dir": str(out_dir),
            "output_paths": extracted_paths,
            "timestamps": used_timestamps,
            "frame_count": len(extracted_paths),
            "image_format": img_fmt,
        }

    # ------------------------------------------------------------------
    # 10. media_contact_sheet
    # ------------------------------------------------------------------
    @_with_url_staging
    def contact_sheet(
        self,
        inputs: Optional[Sequence[Any]] = None,
        video_path: Optional[str] = None,
        num_frames: int = 9,
        columns: Optional[int] = None,
        cell_width: int = 420,
        cell_height: int = 420,
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        theme: str = "dark",
        fit_mode: str = "contain",
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not inputs and not video_path:
            raise ValueError("Provide either `inputs` (list of images/videos) or `video_path`.")
        if theme not in ("dark", "light"):
            raise ValueError("`theme` must be 'dark' or 'light'.")
        if fit_mode not in ("contain", "cover"):
            raise ValueError("`fit_mode` must be 'contain' or 'cover'.")

        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()

        with tempfile.TemporaryDirectory(prefix="mcs_sheet_") as tmpdir:
            tmp = Path(tmpdir)
            prepared: List[Dict[str, Any]] = []
            auto_title = title
            auto_subtitle = subtitle

            if inputs:
                for idx, raw in enumerate(inputs):
                    if isinstance(raw, str):
                        p = _resolve_existing_file(raw, f"Input #{idx}")
                        lbl = p.stem
                        sub = ""
                    elif isinstance(raw, dict):
                        p = _resolve_existing_file(str(raw.get("path") or ""), f"Input #{idx}")
                        lbl = str(raw.get("label") or p.stem)
                        sub = str(raw.get("sublabel") or "")
                    else:
                        raise ValueError(f"Input #{idx} must be a path string or object.")

                    info = probe_media(str(p), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
                    if info["media_type"] == "image":
                        img_file = p
                    elif info["media_type"] == "video":
                        thumb = tmp / f"thumb_{idx:04d}.png"
                        ts = min(max(0.0, float(info["duration"]) * 0.25), max(0.0, float(info["duration"]) - 0.03))
                        self._extract_single_frame(ffmpeg_bin, p, ts, thumb, "png")
                        img_file = thumb
                        if not sub:
                            sub = f"Video • {_format_timestamp(float(info['duration']))}"
                    else:
                        raise ValueError(f"Input #{idx} ({p.name}) is neither an image nor a video.")

                    prepared.append({"image_path": str(img_file), "label": lbl, "sublabel": sub})
                prefix = "contact_sheet"
            else:
                vp = _resolve_existing_file(str(video_path), "Video file")
                vinfo = probe_media(str(vp), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
                if not vinfo.get("has_video"):
                    raise ValueError(f"File has no video stream: {vp}")
                vid_meta = vinfo.get("video") or {}
                if auto_title is None:
                    auto_title = vp.name
                if auto_subtitle is None:
                    w_s = vid_meta.get("width") or "?"
                    h_s = vid_meta.get("height") or "?"
                    fps_s = f"{vid_meta['fps']:.1f} fps" if vid_meta.get("fps") else ""
                    auto_subtitle = f"{w_s}x{h_s}  •  {float(vinfo['duration']):.2f}s" + (f"  •  {fps_s}" if fps_s else "")

                ext_res = self.extract(
                    media_path=str(vp),
                    mode="frames",
                    num_frames=max(1, min(64, int(num_frames))),
                    image_format="png",
                    output_dir=str(tmp),
                    output_name="frame",
                )
                for idx, (fp, ts) in enumerate(zip(ext_res["output_paths"], ext_res["timestamps"]), start=1):
                    prepared.append(
                        {
                            "image_path": fp,
                            "label": f"Frame {idx:02d}",
                            "sublabel": _format_timestamp(ts),
                        }
                    )
                prefix = f"{vp.stem}_sheet"

            out_path = resolve_output_path(
                self.config,
                ext="png",
                prefix=prefix,
                output_dir=output_dir,
                output_name=output_name,
            )
            res = render_contact_sheet(
                items=prepared,
                output_path=out_path,
                columns=columns,
                cell_width=int(cell_width),
                cell_height=int(cell_height),
                title=auto_title,
                subtitle=auto_subtitle,
                theme=theme,
                fit_mode=fit_mode,
                font_path=self.config.default_font_path,
            )
            return {"ok": True, **res}

    # ------------------------------------------------------------------
    # Animated WebP helper (FFmpeg libwebp or Pillow fallback)
    # ------------------------------------------------------------------
    def _encode_animated_webp(
        self,
        ffmpeg_bin: str,
        src: Path,
        out_path: Path,
        width: int,
        height: int,
        fps: float,
        fit_mode: str = "contain",
        quality: int = 80,
    ) -> str:
        encoders = get_available_encoders(ffmpeg_bin)
        if width > 0 and height > 0:
            vf = build_fit_chain("0:v", "vout", width, height, fit_mode, prefix="wp")
            vf_full = f"{vf};[vout]fps={fps:.4f}[vfin]"
            use_fc = True
        else:
            scale_expr = f"scale={even_dim(width)}:-2:flags=lanczos" if width > 0 else (f"scale=-2:{even_dim(height)}:flags=lanczos" if height > 0 else "scale=trunc(iw/2)*2:trunc(ih/2)*2")
            vf_full = f"fps={fps:.4f},{scale_expr}"
            use_fc = False

        if "libwebp" in encoders:
            cmd = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src)]
            if use_fc:
                cmd.extend(["-filter_complex", vf_full, "-map", "[vfin]"])
            else:
                cmd.extend(["-vf", vf_full])
            cmd.extend(["-c:v", "libwebp", "-lossless", "0", "-compression_level", "4", "-q:v", str(quality), "-loop", "0", "-an", str(out_path)])
            run_ffmpeg(cmd)
            return "ffmpeg_libwebp"

        # Seamless cross-platform Pillow animated WebP fallback (e.g. Homebrew FFmpeg without libwebp)
        with tempfile.TemporaryDirectory(prefix="mcs_webp_") as tmpdir:
            tmp = Path(tmpdir)
            pattern = str(tmp / "f_%05d.png")
            cmd = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src)]
            if use_fc:
                cmd.extend(["-filter_complex", vf_full, "-map", "[vfin]"])
            else:
                cmd.extend(["-vf", vf_full])
            cmd.extend(["-an", pattern])
            run_ffmpeg(cmd)

            frame_files = sorted(tmp.glob("f_*.png"))
            if not frame_files:
                raise MediaComposerError("No frames extracted for animated WebP encoding.")
            frames = [Image.open(fp).convert("RGBA") for fp in frame_files]
            try:
                frame_ms = max(20, int(round(1000.0 / max(1.0, fps))))
                frames[0].save(
                    out_path,
                    format="WEBP",
                    save_all=True,
                    append_images=frames[1:],
                    duration=frame_ms,
                    loop=0,
                    quality=quality,
                    method=4,
                )
            finally:
                for fr in frames:
                    fr.close()
        return "pillow_webp_fallback"

    # ------------------------------------------------------------------
    # 11. media_package_social
    # ------------------------------------------------------------------
    @_with_url_staging
    def package_social(
        self,
        media_path: str,
        preset: str,
        fit_mode: Optional[str] = None,
        fps: Optional[float] = None,
        max_size_mb: Optional[float] = None,
        crf: Optional[int] = None,
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        if preset not in SOCIAL_PRESETS:
            raise ValueError(f"Unsupported preset '{preset}'. Valid options: {', '.join(SOCIAL_PRESETS.keys())}.")
        src = _resolve_existing_file(media_path, "Media file")
        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
        info = probe_media(str(src), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        if not info.get("has_video"):
            raise ValueError(f"`media_path` must be a video or image file: {src}")

        spec = SOCIAL_PRESETS[preset]
        eff_fit = (fit_mode or spec.get("fit_mode") or "cover").lower()
        if eff_fit not in FIT_MODES:
            raise ValueError(f"Unsupported fit_mode '{eff_fit}'. Valid options: {', '.join(FIT_MODES)}.")
        eff_fps = float(fps if fps is not None else spec["fps"])
        out_ext = spec["format"]

        out_path = resolve_output_path(
            self.config,
            ext=out_ext,
            prefix=f"{src.stem}_{preset}",
            output_dir=output_dir,
            output_name=output_name,
        )

        encoder_backend = "ffmpeg"

        if preset == "gif":
            max_w = even_dim(int(spec["width"]))
            # Preserve aspect ratio downscaling if wider than max_w
            v_w = int((info.get("video") or {}).get("width") or max_w)
            target_w = min(even_dim(v_w), max_w)
            fc = (
                f"[0:v]fps={eff_fps:.4f},scale={target_w}:-2:flags=lanczos,split[s0][s1];"
                f"[s0]palettegen=stats_mode=diff[p];"
                f"[s1][p]paletteuse=dither=bayer:bayer_scale=3[vout]"
            )
            cmd = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src), "-filter_complex", fc, "-map", "[vout]", "-loop", "0", str(out_path)]
            run_ffmpeg(cmd)
        elif preset == "webp_anim":
            max_w = even_dim(int(spec["width"]))
            v_w = int((info.get("video") or {}).get("width") or max_w)
            target_w = min(even_dim(v_w), max_w)
            encoder_backend = self._encode_animated_webp(
                ffmpeg_bin=ffmpeg_bin,
                src=src,
                out_path=out_path,
                width=target_w,
                height=0,
                fps=eff_fps,
                fit_mode=eff_fit,
                quality=int(spec.get("quality", 80)),
            )
        else:
            tw = even_dim(int(spec["width"]))
            th = even_dim(int(spec["height"]))
            eff_crf = int(crf if crf is not None else spec["crf"])
            eff_max_mb = max_size_mb if max_size_mb is not None else spec.get("default_max_size_mb")
            dur = max(0.5, float(info.get("duration") or 3.0))

            fit_fc = build_fit_chain("0:v", "vfit", tw, th, eff_fit, prefix="soc")
            fc = f"{fit_fc};[vfit]fps={eff_fps:.4f},format=yuv420p[vout]"

            cmd = [ffmpeg_bin, "-y", "-hide_banner"]
            if info["media_type"] == "image":
                cmd.extend(["-loop", "1", "-t", "3.0"])
            cmd.extend(["-i", str(src), "-filter_complex", fc, "-map", "[vout]"])
            if info.get("has_audio"):
                cmd.extend(["-map", "0:a:0"])

            cmd.extend(["-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p", "-movflags", "+faststart"])

            audio_br = str(spec.get("audio_bitrate") or "192k")
            if eff_max_mb is not None and float(eff_max_mb) > 0:
                total_kbps = int((float(eff_max_mb) * 8192.0 * 0.90) / dur)
                audio_kbps = min(128, max(48, total_kbps // 5)) if info.get("has_audio") else 0
                video_kbps = max(150, total_kbps - audio_kbps)
                cmd.extend(
                    [
                        "-b:v",
                        f"{video_kbps}k",
                        "-maxrate",
                        f"{int(video_kbps * 1.2)}k",
                        "-bufsize",
                        f"{int(video_kbps * 2.0)}k",
                    ]
                )
                audio_br = f"{audio_kbps}k" if audio_kbps > 0 else audio_br
            else:
                cmd.extend(["-crf", str(eff_crf)])

            if info.get("has_audio"):
                cmd.extend(
                    [
                        "-c:a",
                        "aac",
                        "-b:a",
                        audio_br,
                        "-ar",
                        str(self.config.audio_sample_rate),
                        "-ac",
                        str(self.config.audio_channels),
                    ]
                )
            else:
                cmd.append("-an")
            cmd.append(str(out_path))
            run_ffmpeg(cmd)

        out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        return {
            "ok": True,
            "output_path": str(out_path),
            "preset": preset,
            "fit_mode": eff_fit,
            "fps": eff_fps,
            "encoder_backend": encoder_backend,
            "file_size_bytes": out_probe["file_size_bytes"],
            "file_size_mb": round(out_probe["file_size_bytes"] / (1024.0 * 1024.0), 3),
            "probe": out_probe,
        }

    # ------------------------------------------------------------------
    # 12. media_convert
    # ------------------------------------------------------------------
    @_with_url_staging
    def convert(
        self,
        media_path: str,
        output_format: str,
        width: Optional[int] = None,
        height: Optional[int] = None,
        audio_bitrate: Optional[str] = None,
        video_bitrate: Optional[str] = None,
        sample_rate: Optional[int] = None,
        channels: Optional[int] = None,
        crf: Optional[int] = None,
        quality: Optional[int] = None,
        output_dir: Optional[str] = None,
        output_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        src = _resolve_existing_file(media_path, "Media file")
        fmt = (output_format or "").lower().lstrip(".")
        valid_formats = {
            "mp4", "mov", "mkv", "webm", "gif", "webp",
            "mp3", "wav", "m4a", "flac", "ogg", "aac",
            "png", "jpg", "jpeg", "bmp", "tiff",
        }
        if fmt not in valid_formats:
            raise ValueError(f"Unsupported output_format '{output_format}'. Valid: {', '.join(sorted(valid_formats))}.")

        ffmpeg_bin, ffprobe_bin = self._ensure_binaries()
        info = probe_media(str(src), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)

        out_path = resolve_output_path(
            self.config,
            ext=fmt,
            prefix=f"{src.stem}_conv",
            output_dir=output_dir,
            output_name=output_name,
        )

        audio_targets = {"mp3", "wav", "m4a", "flac", "ogg", "aac"}
        image_targets = {"png", "jpg", "jpeg", "bmp", "tiff"}
        q_val = max(1, min(100, int(quality if quality is not None else 90)))

        # Case A: Static image -> image (fast Pillow path, supports webp/png/jpg/bmp/tiff natively!)
        if info["media_type"] == "image" and (fmt in image_targets or fmt == "webp"):
            with Image.open(src) as raw:
                im = ImageOps.exif_transpose(raw)
                if width is not None or height is not None:
                    ow, oh = im.size
                    if width is not None and height is not None:
                        nw, nh = int(width), int(height)
                    elif width is not None:
                        nw = int(width)
                        nh = max(1, int(round(oh * (nw / max(1, ow)))))
                    else:
                        nh = int(height)  # type: ignore[arg-type]
                        nw = max(1, int(round(ow * (nh / max(1, oh)))))
                    im = im.resize((nw, nh), Image.Resampling.LANCZOS)

                if fmt in ("jpg", "jpeg", "bmp"):
                    if im.mode in ("RGBA", "LA", "P"):
                        bg = Image.new("RGB", im.size, (255, 255, 255))
                        rgba = im.convert("RGBA")
                        bg.paste(rgba, mask=rgba.getchannel("A"))
                        im = bg
                    else:
                        im = im.convert("RGB")
                save_kwargs: Dict[str, Any] = {}
                pil_fmt = "JPEG" if fmt in ("jpg", "jpeg") else fmt.upper()
                if pil_fmt in ("JPEG", "WEBP"):
                    save_kwargs["quality"] = q_val
                im.save(out_path, format=pil_fmt, **save_kwargs)

            out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            return {
                "ok": True,
                "output_path": str(out_path),
                "output_format": fmt,
                "file_size_bytes": out_probe["file_size_bytes"],
                "probe": out_probe,
            }

        # Case B: Audio target
        if fmt in audio_targets:
            if not info.get("has_audio"):
                raise ValueError(f"Cannot convert to audio '{fmt}': input has no audio stream.")
            cmd = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src), "-vn"]
            cmd.extend(_audio_codec_args(fmt, bitrate=audio_bitrate, sample_rate=sample_rate, channels=channels))
            cmd.append(str(out_path))
            run_ffmpeg(cmd)
            out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            return {
                "ok": True,
                "output_path": str(out_path),
                "output_format": fmt,
                "duration": out_probe["duration"],
                "file_size_bytes": out_probe["file_size_bytes"],
                "probe": out_probe,
            }

        # Case C: Video -> single image frame
        if fmt in image_targets and info["media_type"] == "video":
            vf_parts: List[str] = []
            if width is not None and height is not None:
                vf_parts.append(f"scale={int(width)}:{int(height)}:flags=lanczos")
            elif width is not None:
                vf_parts.append(f"scale={int(width)}:-2:flags=lanczos")
            elif height is not None:
                vf_parts.append(f"scale=-2:{int(height)}:flags=lanczos")
            cmd = [ffmpeg_bin, "-y", "-hide_banner", "-i", str(src), "-frames:v", "1"]
            if vf_parts:
                cmd.extend(["-vf", ",".join(vf_parts)])
            cmd.append(str(out_path))
            run_ffmpeg(cmd)
            out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            return {
                "ok": True,
                "output_path": str(out_path),
                "output_format": fmt,
                "file_size_bytes": out_probe["file_size_bytes"],
                "probe": out_probe,
            }

        # Case D: Video -> Animated GIF or WebP
        if not info.get("has_video"):
            raise ValueError(f"Cannot convert audio-only file to visual format '{fmt}'.")

        if fmt == "gif":
            tw = even_dim(width) if width is not None else min(640, even_dim(int((info.get("video") or {}).get("width") or 640)))
            scale_s = f"scale={tw}:{even_dim(height)}:flags=lanczos" if height is not None else f"scale={tw}:-2:flags=lanczos"
            fc = f"[0:v]fps=12,{scale_s},split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer:bayer_scale=3[vout]"
            run_ffmpeg([ffmpeg_bin, "-y", "-hide_banner", "-i", str(src), "-filter_complex", fc, "-map", "[vout]", "-loop", "0", str(out_path)])
            out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            return {
                "ok": True,
                "output_path": str(out_path),
                "output_format": fmt,
                "file_size_bytes": out_probe["file_size_bytes"],
                "probe": out_probe,
            }

        if fmt == "webp":
            tw = even_dim(width) if width is not None else 0
            th = even_dim(height) if height is not None else 0
            self._encode_animated_webp(
                ffmpeg_bin=ffmpeg_bin,
                src=src,
                out_path=out_path,
                width=tw,
                height=th,
                fps=15.0,
                quality=q_val,
            )
            out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
            return {
                "ok": True,
                "output_path": str(out_path),
                "output_format": fmt,
                "file_size_bytes": out_probe["file_size_bytes"],
                "probe": out_probe,
            }

        # Case E: Video container conversion (mp4, mov, mkv, webm)
        eff_crf = int(crf if crf is not None else self.config.default_crf)
        cmd = [ffmpeg_bin, "-y", "-hide_banner"]
        if info["media_type"] == "image":
            cmd.extend(["-loop", "1", "-t", "3.0"])
        cmd.extend(["-i", str(src)])

        vf_list: List[str] = []
        if width is not None and height is not None:
            vf_list.append(f"scale={even_dim(width)}:{even_dim(height)}:flags=lanczos")
        elif width is not None:
            vf_list.append(f"scale={even_dim(width)}:-2:flags=lanczos")
        elif height is not None:
            vf_list.append(f"scale=-2:{even_dim(height)}:flags=lanczos")
        vf_list.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
        vf_list.append("format=yuv420p")
        cmd.extend(["-vf", ",".join(vf_list)])

        encoders = get_available_encoders(ffmpeg_bin)
        if fmt == "webm":
            vcodec = "libvpx-vp9" if "libvpx-vp9" in encoders else "libvpx"
            cmd.extend(["-c:v", vcodec])
            if video_bitrate:
                cmd.extend(["-b:v", video_bitrate])
            else:
                cmd.extend(["-crf", str(max(15, min(50, eff_crf + 10))), "-b:v", "0"])
            if info.get("has_audio"):
                cmd.extend(["-c:a", "libopus" if "libopus" in encoders else "libvorbis", "-b:a", audio_bitrate or "128k"])
                if sample_rate:
                    cmd.extend(["-ar", str(int(sample_rate))])
                if channels:
                    cmd.extend(["-ac", str(int(channels))])
            else:
                cmd.append("-an")
        else:
            cmd.extend(["-c:v", "libx264", "-preset", "medium", "-pix_fmt", "yuv420p"])
            if video_bitrate:
                cmd.extend(["-b:v", video_bitrate])
            else:
                cmd.extend(["-crf", str(eff_crf)])
            if fmt in ("mp4", "mov"):
                cmd.extend(["-movflags", "+faststart"])
            if info.get("has_audio"):
                cmd.extend(
                    _audio_codec_args(
                        "mp4",
                        bitrate=audio_bitrate or "192k",
                        sample_rate=sample_rate or self.config.audio_sample_rate,
                        channels=channels or self.config.audio_channels,
                    )
                )
            else:
                cmd.append("-an")

        cmd.append(str(out_path))
        run_ffmpeg(cmd)
        out_probe = probe_media(str(out_path), ffmpeg_bin=ffmpeg_bin, ffprobe_bin=ffprobe_bin)
        return {
            "ok": True,
            "output_path": str(out_path),
            "output_format": fmt,
            "duration": out_probe["duration"],
            "file_size_bytes": out_probe["file_size_bytes"],
            "probe": out_probe,
        }

    # ------------------------------------------------------------------
    # 13. media_upload (cross-environment pre-signed PUT/POST upload)
    # ------------------------------------------------------------------
    def upload(
        self,
        media_path: str,
        upload_url: str,
        method: str = "PUT",
        content_type: Optional[str] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout_seconds: float = 300.0,
    ) -> Dict[str, Any]:
        if not _is_http_url(upload_url):
            raise ValueError("`upload_url` must be an http:// or https:// URL.")
        http_method = (method or "PUT").strip().upper()
        if http_method not in {"PUT", "POST"}:
            raise ValueError("`method` must be 'PUT' or 'POST'.")

        with _url_staging_scope():
            src = _resolve_existing_file(media_path, "Media file")
            payload = src.read_bytes()
            size_bytes = len(payload)
            sha256_hex = hashlib.sha256(payload).hexdigest()
            guessed_ct, _ = mimetypes.guess_type(str(src))
            ctype = (content_type or guessed_ct or "application/octet-stream").strip()

            req_headers: Dict[str, str] = {
                "Content-Type": ctype,
                "Content-Length": str(size_bytes),
                "User-Agent": "media-composer-studio/1.0.2",
            }
            if isinstance(headers, dict):
                for k, v in headers.items():
                    if k and v is not None:
                        req_headers[str(k)] = str(v)

            last_exc: Optional[Exception] = None
            status_code = 0
            resp_body = ""
            for attempt in range(4):
                req = urllib.request.Request(
                    upload_url.strip(),
                    data=payload,
                    headers=req_headers,
                    method=http_method,
                )
                try:
                    with urllib.request.urlopen(req, timeout=max(10.0, float(timeout_seconds))) as resp:
                        status_code = int(getattr(resp, "status", 200))
                        resp_body = resp.read().decode("utf-8", errors="replace")[:4000]
                    last_exc = None
                    break
                except urllib.error.HTTPError as exc:
                    body = ""
                    try:
                        body = exc.read().decode("utf-8", errors="replace")[:1500]
                    except Exception:
                        pass
                    last_exc = MediaComposerError(f"Upload HTTP {exc.code}: {body or exc.reason}")
                    if exc.code in {408, 429, 500, 502, 503, 504} and attempt < 3:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt < 3:
                        time.sleep(1.5 * (attempt + 1))
                        continue
                    break

            if last_exc is not None:
                raise MediaComposerError(f"Failed to upload {src.name}: {last_exc}") from last_exc

            return {
                "ok": True,
                "status_code": status_code,
                "media_path": str(src),
                "file_size_bytes": size_bytes,
                "sha256": sha256_hex,
                "content_type": ctype,
                "response_body": resp_body,
            }
