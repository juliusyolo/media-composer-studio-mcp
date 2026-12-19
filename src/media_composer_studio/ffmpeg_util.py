"""Cross-platform FFmpeg/FFprobe discovery, media probing, loudness analysis, and filter graph helpers."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .presets import even_dim

IMAGE_EXTENSIONS: Set[str] = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".heic",
    ".avif",
}

AUDIO_EXTENSIONS: Set[str] = {
    ".wav",
    ".mp3",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".opus",
    ".wma",
    ".aiff",
    ".aif",
}

NAMED_COLORS: Dict[str, Tuple[int, int, int, int]] = {
    "white": (255, 255, 255, 255),
    "black": (0, 0, 0, 255),
    "transparent": (0, 0, 0, 0),
    "none": (0, 0, 0, 0),
    "red": (239, 68, 68, 255),
    "green": (34, 197, 94, 255),
    "blue": (59, 130, 246, 255),
    "yellow": (250, 204, 21, 255),
    "gold": (255, 215, 0, 255),
    "cyan": (6, 182, 212, 255),
    "magenta": (236, 72, 153, 255),
    "orange": (249, 115, 22, 255),
    "gray": (107, 114, 128, 255),
    "grey": (107, 114, 128, 255),
    "navy": (11, 15, 25, 255),
}

_ENCODER_CACHE: Dict[str, Set[str]] = {}
_VERSION_CACHE: Dict[str, str] = {}


class MediaComposerError(RuntimeError):
    """Structured error raised when FFmpeg or media processing fails."""

    def __init__(
        self,
        message: str,
        cmd: Optional[List[str]] = None,
        stderr: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.cmd = cmd
        self.stderr = stderr


def _is_executable(path: Optional[str]) -> bool:
    if not path:
        return False
    if not os.path.isfile(path):
        return False
    if os.name == "nt":
        return True
    return os.access(path, os.X_OK)


def discover_ffmpeg(explicit: Optional[str] = None) -> Tuple[str, str]:
    """Locate ffmpeg binary. Prefers explicit/env/system PATH, falling back to imageio-ffmpeg."""
    if explicit and _is_executable(os.path.expanduser(explicit)):
        return os.path.expanduser(explicit), "config"

    env_val = os.environ.get("MEDIA_COMPOSER_FFMPEG_BIN") or os.environ.get("FFMPEG_BINARY")
    if env_val and _is_executable(os.path.expanduser(env_val.strip())):
        return os.path.expanduser(env_val.strip()), "env"

    which_hit = shutil.which("ffmpeg")
    if which_hit and _is_executable(which_hit):
        return which_hit, "system_path"

    if os.name != "nt":
        for candidate in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
            if _is_executable(candidate):
                return candidate, "system_path"

    try:
        import imageio_ffmpeg  # type: ignore

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and _is_executable(exe):
            return exe, "imageio_ffmpeg"
    except Exception:
        pass

    raise FileNotFoundError(
        "Could not locate `ffmpeg`. Install ffmpeg on your system PATH or ensure `imageio-ffmpeg` is installed."
    )


def discover_ffprobe(
    explicit: Optional[str] = None,
    ffmpeg_path: Optional[str] = None,
) -> Tuple[Optional[str], str]:
    """Locate ffprobe binary if available; returns (None, 'ffmpeg_fallback') if only ffmpeg exists."""
    if explicit and _is_executable(os.path.expanduser(explicit)):
        return os.path.expanduser(explicit), "config"

    env_val = os.environ.get("MEDIA_COMPOSER_FFPROBE_BIN")
    if env_val and _is_executable(os.path.expanduser(env_val.strip())):
        return os.path.expanduser(env_val.strip()), "env"

    which_hit = shutil.which("ffprobe")
    if which_hit and _is_executable(which_hit):
        return which_hit, "system_path"

    if ffmpeg_path:
        sibling_name = "ffprobe.exe" if os.name == "nt" else "ffprobe"
        sibling = Path(ffmpeg_path).resolve().parent / sibling_name
        if _is_executable(str(sibling)):
            return str(sibling), "ffmpeg_sibling"

    if os.name != "nt":
        for candidate in ("/opt/homebrew/bin/ffprobe", "/usr/local/bin/ffprobe", "/usr/bin/ffprobe"):
            if _is_executable(candidate):
                return candidate, "system_path"

    return None, "ffmpeg_fallback"


def run_ffmpeg(
    cmd: List[str],
    timeout: float = 600.0,
    check: bool = True,
) -> subprocess.CompletedProcess:
    """Execute an FFmpeg/FFprobe subprocess safely with captured UTF-8 output."""
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaComposerError(
            f"FFmpeg command timed out after {timeout:.0f}s.",
            cmd=cmd,
            stderr=str(exc),
        ) from exc
    except OSError as exc:
        raise MediaComposerError(
            f"Failed to launch FFmpeg command: {exc}",
            cmd=cmd,
        ) from exc

    if check and proc.returncode != 0:
        lines = [ln for ln in (proc.stderr or "").splitlines() if ln.strip()]
        tail = "\n".join(lines[-20:])
        raise MediaComposerError(
            f"FFmpeg exited with status {proc.returncode}:\n{tail}",
            cmd=cmd,
            stderr=proc.stderr,
        )
    return proc


def get_binary_version(binary_path: str) -> str:
    """Return the first line of `<binary> -version`."""
    if binary_path in _VERSION_CACHE:
        return _VERSION_CACHE[binary_path]
    proc = run_ffmpeg([binary_path, "-version"], timeout=15.0, check=False)
    first_line = (proc.stdout or proc.stderr or "").splitlines()
    ver = first_line[0].strip() if first_line else "unknown"
    _VERSION_CACHE[binary_path] = ver
    return ver


def get_available_encoders(ffmpeg_bin: str) -> Set[str]:
    """Query and cache available encoder names supported by `ffmpeg_bin`."""
    if ffmpeg_bin in _ENCODER_CACHE:
        return _ENCODER_CACHE[ffmpeg_bin]
    proc = run_ffmpeg([ffmpeg_bin, "-hide_banner", "-encoders"], timeout=15.0, check=False)
    encoders: Set[str] = set()
    pattern = re.compile(r"^\s*[VAS\.][F\.][S\.][X\.][B\.][D\.]\s+([A-Za-z0-9_+-]+)\s+")
    for line in (proc.stdout or "").splitlines():
        m = pattern.match(line)
        if m:
            encoders.add(m.group(1))
    _ENCODER_CACHE[ffmpeg_bin] = encoders
    return encoders


def _parse_fps(raw: Optional[str]) -> Optional[float]:
    if not raw or raw in ("0/0", "N/A"):
        return None
    if "/" in raw:
        num_s, den_s = raw.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
            if den != 0:
                return round(num / den, 4)
        except ValueError:
            return None
    try:
        return round(float(raw), 4)
    except ValueError:
        return None


def _safe_float(val: Any) -> Optional[float]:
    if val is None or val == "N/A":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> Optional[int]:
    if val is None or val == "N/A":
        return None
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return None


def _inspect_static_image(path: Path) -> Optional[Dict[str, Any]]:
    """Use Pillow to detect if path is a static (1-frame) image."""
    ext = path.suffix.lower()
    if ext not in IMAGE_EXTENSIONS and ext != ".gif":
        return None
    try:
        from PIL import Image

        with Image.open(path) as im:
            n_frames = int(getattr(im, "n_frames", 1) or 1)
            is_animated = bool(getattr(im, "is_animated", False)) or n_frames > 1
            if is_animated:
                return None
            w, h = im.size
            fmt = (im.format or ext.lstrip(".")).lower()
            return {
                "width": int(w),
                "height": int(h),
                "format": fmt,
                "mode": im.mode,
            }
    except Exception:
        return None


def _probe_with_ffmpeg_fallback(path: Path, ffmpeg_bin: str) -> Dict[str, Any]:
    """Fallback metadata parser using `ffmpeg -i` stderr when `ffprobe` is unavailable."""
    proc = run_ffmpeg([ffmpeg_bin, "-hide_banner", "-i", str(path)], timeout=30.0, check=False)
    text = proc.stderr or ""

    duration: float = 0.0
    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m_dur:
        hh, mm, ss = float(m_dur.group(1)), float(m_dur.group(2)), float(m_dur.group(3))
        duration = round(hh * 3600.0 + mm * 60.0 + ss, 4)

    bitrate: Optional[int] = None
    m_br = re.search(r"bitrate:\s*(\d+)\s*kb/s", text)
    if m_br:
        bitrate = int(m_br.group(1)) * 1000

    fmt_name = path.suffix.lstrip(".").lower() or "unknown"
    m_in = re.search(r"Input #\d+,\s*([^,]+(?:,[^,]+)*?),\s*from", text)
    if m_in:
        fmt_name = m_in.group(1).strip()

    video: Optional[Dict[str, Any]] = None
    m_v = re.search(r"Stream #\d+:\d+.*?Video:\s*([^\n]+)", text)
    if m_v:
        vinfo = m_v.group(1)
        codec = vinfo.split(",")[0].strip().split()[0]
        m_dim = re.search(r",\s*(\d{2,5})x(\d{2,5})(?:\s|,|\[|$)", vinfo)
        w = int(m_dim.group(1)) if m_dim else None
        h = int(m_dim.group(2)) if m_dim else None
        m_fps = re.search(r"(\d+(?:\.\d+)?)\s*(?:fps|tbr)", vinfo)
        fps = round(float(m_fps.group(1)), 4) if m_fps else None
        parts = [p.strip() for p in vinfo.split(",")]
        pix_fmt = parts[1].split("(")[0].strip() if len(parts) > 1 else None
        video = {
            "codec": codec,
            "width": w,
            "height": h,
            "fps": fps,
            "pix_fmt": pix_fmt,
            "bitrate": None,
            "nb_frames": None,
        }

    audio: Optional[Dict[str, Any]] = None
    m_a = re.search(r"Stream #\d+:\d+.*?Audio:\s*([^\n]+)", text)
    if m_a:
        ainfo = m_a.group(1)
        codec = ainfo.split(",")[0].strip().split()[0]
        m_sr = re.search(r"(\d+)\s*Hz", ainfo)
        sr = int(m_sr.group(1)) if m_sr else None
        channels = 1 if "mono" in ainfo else (2 if "stereo" in ainfo else None)
        ch_layout = "mono" if channels == 1 else ("stereo" if channels == 2 else None)
        m_abr = re.search(r"(\d+)\s*kb/s", ainfo)
        abr = int(m_abr.group(1)) * 1000 if m_abr else None
        audio = {
            "codec": codec,
            "sample_rate": sr,
            "channels": channels,
            "channel_layout": ch_layout,
            "bitrate": abr,
        }

    return {
        "format": {
            "format_name": fmt_name,
            "format_long_name": fmt_name,
            "duration": duration,
            "bitrate": bitrate,
        },
        "duration": duration,
        "video": video,
        "audio": audio,
    }


def measure_audio_loudness(media_path: str, ffmpeg_bin: str) -> Dict[str, Any]:
    """Measure EBU R128 loudness stats via FFmpeg loudnorm analysis pass."""
    proc = run_ffmpeg(
        [
            ffmpeg_bin,
            "-hide_banner",
            "-nostats",
            "-i",
            media_path,
            "-vn",
            "-af",
            "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-f",
            "null",
            "-",
        ],
        timeout=180.0,
        check=False,
    )
    stderr = proc.stderr or ""
    matches = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", stderr, flags=re.DOTALL)
    if not matches:
        return {"error": "Unable to parse EBU R128 loudnorm output."}
    raw = json.loads(matches[-1])

    def _num_or_str(k: str) -> Any:
        v = raw.get(k)
        try:
            return round(float(v), 2)
        except (TypeError, ValueError):
            return v

    return {
        "integrated_lufs": _num_or_str("input_i"),
        "true_peak_dbtp": _num_or_str("input_tp"),
        "loudness_range_lu": _num_or_str("input_lra"),
        "threshold_lufs": _num_or_str("input_thresh"),
        "target_offset": _num_or_str("target_offset"),
    }


def probe_media(
    media_path: str,
    ffmpeg_bin: str,
    ffprobe_bin: Optional[str] = None,
    measure_loudness: bool = False,
) -> Dict[str, Any]:
    """Inspect any video, audio, or image file and return structured metadata."""
    p = Path(os.path.expanduser(media_path)).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Media file not found: {p}")

    file_size = p.stat().st_size

    static_img = _inspect_static_image(p)
    if static_img is not None:
        return {
            "path": str(p),
            "file_size_bytes": file_size,
            "media_type": "image",
            "duration": 0.0,
            "has_video": True,
            "has_audio": False,
            "format": {
                "format_name": static_img["format"],
                "format_long_name": f"Static image ({static_img['format'].upper()})",
                "duration": 0.0,
                "bitrate": None,
            },
            "video": {
                "codec": static_img["format"],
                "width": static_img["width"],
                "height": static_img["height"],
                "fps": None,
                "pix_fmt": static_img["mode"],
                "bitrate": None,
                "nb_frames": 1,
            },
            "audio": None,
        }

    parsed: Dict[str, Any]
    if ffprobe_bin:
        proc = run_ffmpeg(
            [
                ffprobe_bin,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(p),
            ],
            timeout=30.0,
            check=True,
        )
        data = json.loads(proc.stdout or "{}")
        fmt = data.get("format") or {}
        streams = data.get("streams") or []

        vstream = next((s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")), None)
        astream = next((s for s in streams if s.get("codec_type") == "audio"), None)

        dur = _safe_float(fmt.get("duration"))
        if dur is None and vstream:
            dur = _safe_float(vstream.get("duration"))
        if dur is None and astream:
            dur = _safe_float(astream.get("duration"))
        dur = round(dur, 4) if dur is not None else 0.0

        video_info: Optional[Dict[str, Any]] = None
        if vstream:
            fps = _parse_fps(vstream.get("avg_frame_rate")) or _parse_fps(vstream.get("r_frame_rate"))
            video_info = {
                "codec": vstream.get("codec_name"),
                "width": _safe_int(vstream.get("width")),
                "height": _safe_int(vstream.get("height")),
                "fps": fps,
                "pix_fmt": vstream.get("pix_fmt"),
                "bitrate": _safe_int(vstream.get("bit_rate")),
                "nb_frames": _safe_int(vstream.get("nb_frames")),
            }

        audio_info: Optional[Dict[str, Any]] = None
        if astream:
            audio_info = {
                "codec": astream.get("codec_name"),
                "sample_rate": _safe_int(astream.get("sample_rate")),
                "channels": _safe_int(astream.get("channels")),
                "channel_layout": astream.get("channel_layout"),
                "bitrate": _safe_int(astream.get("bit_rate")),
            }

        parsed = {
            "format": {
                "format_name": fmt.get("format_name"),
                "format_long_name": fmt.get("format_long_name"),
                "duration": dur,
                "bitrate": _safe_int(fmt.get("bit_rate")),
            },
            "duration": dur,
            "video": video_info,
            "audio": audio_info,
        }
    else:
        parsed = _probe_with_ffmpeg_fallback(p, ffmpeg_bin)

    has_video = parsed["video"] is not None
    has_audio = parsed["audio"] is not None
    fmt_name_str = str((parsed["format"] or {}).get("format_name") or "").lower()

    if has_video and not has_audio and ("image2" in fmt_name_str or "_pipe" in fmt_name_str) and p.suffix.lower() in IMAGE_EXTENSIONS:
        media_type = "image"
    elif has_video:
        media_type = "video"
    elif has_audio:
        media_type = "audio"
    else:
        media_type = "unknown"

    result: Dict[str, Any] = {
        "path": str(p),
        "file_size_bytes": file_size,
        "media_type": media_type,
        "duration": parsed["duration"],
        "has_video": has_video,
        "has_audio": has_audio,
        "format": parsed["format"],
        "video": parsed["video"],
        "audio": parsed["audio"],
    }

    if measure_loudness and has_audio:
        result["loudness"] = measure_audio_loudness(str(p), ffmpeg_bin)

    return result


def build_fit_chain(
    in_label: str,
    out_label: str,
    target_w: int,
    target_h: int,
    fit_mode: str = "cover",
    prefix: str = "fit",
) -> str:
    """Build an FFmpeg filter_complex segment fitting `[in_label]` into `(target_w, target_h)` -> `[out_label]`."""
    w = even_dim(target_w)
    h = even_dim(target_h)
    mode = (fit_mode or "cover").lower()
    if mode == "cover":
        return (
            f"[{in_label}]scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={w}:{h},setsar=1[{out_label}]"
        )
    if mode == "contain":
        return (
            f"[{in_label}]scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1[{out_label}]"
        )
    if mode == "blur_bg":
        bg = f"{prefix}_bg"
        fg = f"{prefix}_fg"
        bgb = f"{prefix}_bgb"
        fgc = f"{prefix}_fgc"
        return (
            f"[{in_label}]split=2[{bg}][{fg}];"
            f"[{bg}]scale={w}:{h}:force_original_aspect_ratio=increase:flags=bilinear,"
            f"crop={w}:{h},gblur=sigma=24,eq=brightness=-0.06[{bgb}];"
            f"[{fg}]scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos[{fgc}];"
            f"[{bgb}][{fgc}]overlay=(W-w)/2:(H-h)/2,setsar=1[{out_label}]"
        )
    raise ValueError(f"Unsupported fit_mode '{fit_mode}'. Must be one of: cover, contain, blur_bg.")


def build_atempo_chain(speed: float) -> str:
    """Build chained `atempo` filters within [0.5, 2.0] for universal FFmpeg compatibility."""
    if speed < 0.25 or speed > 4.0:
        raise ValueError("`speed` must be between 0.25 and 4.0.")
    factors: List[float] = []
    rem = float(speed)
    while rem > 2.0:
        factors.append(2.0)
        rem /= 2.0
    while rem < 0.5:
        factors.append(0.5)
        rem /= 0.5
    factors.append(rem)
    return ",".join(f"atempo={f:.6f}" for f in factors)


def parse_color(
    color: Optional[str],
    default: Tuple[int, int, int, int] = (255, 255, 255, 255),
) -> Tuple[int, int, int, int]:
    """Parse CSS hex, rgb(), rgba(), or named color strings into an RGBA 0..255 tuple."""
    if color is None:
        return default
    raw = str(color).strip().lower()
    if not raw:
        return default
    if raw in NAMED_COLORS:
        return NAMED_COLORS[raw]

    if raw.startswith("#"):
        hx = raw[1:]
        if len(hx) == 3:
            r, g, b = (int(c * 2, 16) for c in hx)
            return (r, g, b, 255)
        if len(hx) == 4:
            r, g, b, a = (int(c * 2, 16) for c in hx)
            return (r, g, b, a)
        if len(hx) == 6:
            return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), 255)
        if len(hx) == 8:
            return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), int(hx[6:8], 16))

    m_rgba = re.match(r"rgba?\(\s*([0-9.]+)\s*,\s*([0-9.]+)\s*,\s*([0-9.]+)(?:\s*,\s*([0-9.]+))?\s*\)$", raw)
    if m_rgba:
        r = max(0, min(255, int(round(float(m_rgba.group(1))))))
        g = max(0, min(255, int(round(float(m_rgba.group(2))))))
        b = max(0, min(255, int(round(float(m_rgba.group(3))))))
        if m_rgba.group(4) is None:
            a = 255
        else:
            af = float(m_rgba.group(4))
            a = int(round(af * 255)) if af <= 1.0 else int(round(af))
            a = max(0, min(255, a))
        return (r, g, b, a)

    return default
