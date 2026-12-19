"""Command-line interface for Media Composer Studio."""

from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from .composer import MediaComposer
from .config import load_config


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="media-composer-studio",
        description="100% local, zero-GPU cross-platform production media assembly CLI (FFmpeg + Pillow)",
    )
    parser.add_argument("--config", default=None, help="Optional JSON config file path")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("presets", help="List built-in social export presets, aspect ratios, caption styles & transitions")
    sub.add_parser("doctor", help="Check FFmpeg, FFprobe, Pillow, system CJK/Latin fonts & encoders")

    p_probe = sub.add_parser("probe", help="Inspect media file metadata and optional loudness")
    p_probe.add_argument("media_path")
    p_probe.add_argument("--loudness", action="store_true")

    p_concat = sub.add_parser("concat", help="Concatenate video clips and/or images")
    p_concat.add_argument("inputs", nargs="+")
    p_concat.add_argument("--aspect-ratio", default=None)
    p_concat.add_argument("--transition", default="cut")
    p_concat.add_argument("--transition-duration", type=float, default=0.35)
    p_concat.add_argument("--fps", type=float, default=None)
    p_concat.add_argument("--fit-mode", default="cover")
    p_concat.add_argument("--output-dir", default=None)
    p_concat.add_argument("--output-name", default=None)

    p_trim = sub.add_parser("trim", help="Trim, speed-ramp, rotate, flip, reverse, or mute media")
    p_trim.add_argument("media_path")
    p_trim.add_argument("--start", type=float, default=None)
    p_trim.add_argument("--end", type=float, default=None)
    p_trim.add_argument("--duration", type=float, default=None)
    p_trim.add_argument("--speed", type=float, default=None)
    p_trim.add_argument("--rotate", type=int, default=None)
    p_trim.add_argument("--flip", default="none")
    p_trim.add_argument("--reverse", action="store_true")
    p_trim.add_argument("--mute", action="store_true")
    p_trim.add_argument("--output-dir", default=None)
    p_trim.add_argument("--output-name", default=None)

    p_mix = sub.add_parser("mix-audio", help="Multi-track audio mix with auto sidechain ducking")
    p_mix.add_argument("--video", default=None)
    p_mix.add_argument("--voiceover", default=None)
    p_mix.add_argument("--bgm", default=None)
    p_mix.add_argument("--bgm-db", type=float, default=-12.0)
    p_mix.add_argument("--normalize-lufs", type=float, default=None)
    p_mix.add_argument("--format", default=None)
    p_mix.add_argument("--output-dir", default=None)
    p_mix.add_argument("--output-name", default=None)

    p_sub = sub.add_parser("burn-subtitles", help="Burn SRT/VTT subtitles via Pillow RGBA overlays")
    p_sub.add_argument("video_path")
    p_sub.add_argument("subtitle_path")
    p_sub.add_argument("--style", default="social_bold")
    p_sub.add_argument("--position", default="bottom")
    p_sub.add_argument("--font-size", type=int, default=None)
    p_sub.add_argument("--output-dir", default=None)
    p_sub.add_argument("--output-name", default=None)

    p_ov = sub.add_parser("overlay", help="Composite image/logo and/or styled text badge onto media")
    p_ov.add_argument("media_path")
    p_ov.add_argument("--overlay", default=None)
    p_ov.add_argument("--text", default=None)
    p_ov.add_argument("--subtitle-text", default=None)
    p_ov.add_argument("--position", default="bottom_right")
    p_ov.add_argument("--output-dir", default=None)
    p_ov.add_argument("--output-name", default=None)

    p_ext = sub.add_parser("extract", help="Extract audio, muted video, or frames")
    p_ext.add_argument("media_path")
    p_ext.add_argument("--mode", required=True, choices=["audio", "video_only", "frames"])
    p_ext.add_argument("--audio-format", default="wav")
    p_ext.add_argument("--num-frames", type=int, default=None)
    p_ext.add_argument("--output-dir", default=None)
    p_ext.add_argument("--output-name", default=None)

    p_sheet = sub.add_parser("contact-sheet", help="Create a labeled PNG contact sheet grid")
    p_sheet.add_argument("inputs", nargs="*")
    p_sheet.add_argument("--video", default=None)
    p_sheet.add_argument("--num-frames", type=int, default=9)
    p_sheet.add_argument("--title", default=None)
    p_sheet.add_argument("--theme", default="dark", choices=["dark", "light"])
    p_sheet.add_argument("--output-dir", default=None)
    p_sheet.add_argument("--output-name", default=None)

    p_soc = sub.add_parser("package-social", help="Transcode and reframe video for a social preset")
    p_soc.add_argument("media_path")
    p_soc.add_argument("--preset", required=True)
    p_soc.add_argument("--fit-mode", default=None)
    p_soc.add_argument("--max-size-mb", type=float, default=None)
    p_soc.add_argument("--output-dir", default=None)
    p_soc.add_argument("--output-name", default=None)

    p_conv = sub.add_parser("convert", help="Convert video, audio, or image format")
    p_conv.add_argument("media_path")
    p_conv.add_argument("--format", required=True)
    p_conv.add_argument("--width", type=int, default=None)
    p_conv.add_argument("--height", type=int, default=None)
    p_conv.add_argument("--output-dir", default=None)
    p_conv.add_argument("--output-name", default=None)

    args = parser.parse_args(argv)
    composer = MediaComposer(load_config(args.config))

    if args.cmd == "presets":
        res = composer.list_presets()
    elif args.cmd == "doctor":
        res = composer.doctor()
    elif args.cmd == "probe":
        res = composer.probe(args.media_path, measure_loudness=args.loudness)
    elif args.cmd == "concat":
        res = composer.concat(
            inputs=args.inputs,
            aspect_ratio=args.aspect_ratio,
            transition=args.transition,
            transition_duration=args.transition_duration,
            fps=args.fps,
            fit_mode=args.fit_mode,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    elif args.cmd == "trim":
        res = composer.trim_speed(
            media_path=args.media_path,
            start_seconds=args.start,
            end_seconds=args.end,
            duration_seconds=args.duration,
            speed=args.speed,
            rotate=args.rotate,
            flip=args.flip,
            reverse=args.reverse,
            mute=args.mute,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    elif args.cmd == "mix-audio":
        res = composer.mix_audio(
            video_path=args.video,
            voiceover_path=args.voiceover,
            bgm_path=args.bgm,
            bgm_volume_db=args.bgm_db,
            normalize_lufs=args.normalize_lufs,
            output_format=args.format,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    elif args.cmd == "burn-subtitles":
        res = composer.burn_subtitles(
            video_path=args.video_path,
            subtitle_path=args.subtitle_path,
            style_preset=args.style,
            position=args.position,
            font_size=args.font_size,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    elif args.cmd == "overlay":
        res = composer.overlay(
            media_path=args.media_path,
            overlay_path=args.overlay,
            text=args.text,
            subtitle_text=args.subtitle_text,
            position=args.position,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    elif args.cmd == "extract":
        res = composer.extract(
            media_path=args.media_path,
            mode=args.mode,
            audio_format=args.audio_format,
            num_frames=args.num_frames,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    elif args.cmd == "contact-sheet":
        res = composer.contact_sheet(
            inputs=args.inputs or None,
            video_path=args.video,
            num_frames=args.num_frames,
            title=args.title,
            theme=args.theme,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    elif args.cmd == "package-social":
        res = composer.package_social(
            media_path=args.media_path,
            preset=args.preset,
            fit_mode=args.fit_mode,
            max_size_mb=args.max_size_mb,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    elif args.cmd == "convert":
        res = composer.convert(
            media_path=args.media_path,
            output_format=args.format,
            width=args.width,
            height=args.height,
            output_dir=args.output_dir,
            output_name=args.output_name,
        )
    else:
        raise ValueError(f"Unknown command: {args.cmd}")

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
