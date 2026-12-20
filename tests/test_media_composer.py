"""Comprehensive unit and real FFmpeg + Pillow end-to-end tests for Media Composer Studio MCP."""

from __future__ import annotations

import json
import math
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from typing import Any, Dict

from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from media_composer_studio import __version__  # noqa: E402
from media_composer_studio.captions import parse_srt_or_vtt, wrap_text, load_font  # noqa: E402
from media_composer_studio.config import MediaComposerConfig  # noqa: E402
from media_composer_studio.ffmpeg_util import (  # noqa: E402
    build_atempo_chain,
    discover_ffmpeg,
    parse_color,
    run_ffmpeg,
)
from media_composer_studio.mcp_server import MediaComposerMCPServer, TOOL_DEFINITIONS  # noqa: E402
from media_composer_studio.presets import resolve_dimensions  # noqa: E402


def _strip_descriptions(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_descriptions(v) for k, v in obj.items() if k != "description"}
    if isinstance(obj, list):
        return [_strip_descriptions(x) for x in obj]
    return obj


def _assert_all_objects_no_additional_props(schema: Any, path: str = "root") -> None:
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            assert schema.get("additionalProperties") is False, f"{path} missing additionalProperties: false"
        for k, v in schema.items():
            _assert_all_objects_no_additional_props(v, f"{path}.{k}")
    elif isinstance(schema, list):
        for idx, item in enumerate(schema):
            _assert_all_objects_no_additional_props(item, f"{path}[{idx}]")


def _make_tone_wav(path: Path, freq_hz: float, duration_s: float, amplitude: float = 0.45, sample_rate: int = 48000) -> Path:
    n_samples = int(duration_s * sample_rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_samples):
            val = int(max(-1.0, min(1.0, amplitude * math.sin(2.0 * math.pi * freq_hz * i / sample_rate))) * 32767)
            frames.extend(struct.pack("<hh", val, val))
        wf.writeframes(bytes(frames))
    return path


def _make_test_image(path: Path, size: tuple, color: tuple, badge: str = "") -> Path:
    im = Image.new("RGBA", size, color)
    draw = ImageDraw.Draw(im)
    w, h = size
    draw.rectangle([w // 6, h // 6, w * 5 // 6, h * 5 // 6], outline=(255, 255, 255, 230), width=4)
    if badge:
        draw.ellipse([w // 3, h // 3, w * 2 // 3, h * 2 // 3], fill=(250, 204, 21, 230))
    im.save(path, format="PNG")
    return path


def _make_test_video(ffmpeg_bin: str, path: Path, color: str, duration_s: float, size: str = "320x180", with_audio: bool = True, freq: int = 440, animated: bool = False) -> Path:
    src_expr = f"testsrc2=s={size}:r=24:d={duration_s:.2f}" if animated else f"color=c={color}:s={size}:r=24:d={duration_s:.2f}"
    cmd = [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-f",
        "lavfi",
        "-i",
        src_expr,
    ]
    if with_audio:
        cmd.extend(["-f", "lavfi", "-i", f"sine=f={freq}:r=48000:d={duration_s:.2f}"])
    cmd.extend(["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"])
    if with_audio:
        cmd.extend(["-c:a", "aac", "-ar", "48000", "-ac", "2"])
    else:
        cmd.append("-an")
    cmd.append(str(path))
    run_ffmpeg(cmd)
    return path


class MediaComposerUnitTests(unittest.TestCase):
    def test_resolve_dimensions_always_even(self) -> None:
        self.assertEqual(resolve_dimensions(aspect_ratio="9:16"), (1080, 1920))
        self.assertEqual(resolve_dimensions(aspect_ratio="16:9", width=641), (640, 360))
        self.assertEqual(resolve_dimensions(width=333, height=199), (332, 198))
        with self.assertRaises(ValueError):
            resolve_dimensions(aspect_ratio="99:1")

    def test_atempo_chain_bounds(self) -> None:
        self.assertEqual(build_atempo_chain(0.25), "atempo=0.500000,atempo=0.500000")
        self.assertEqual(build_atempo_chain(4.0), "atempo=2.000000,atempo=2.000000")
        self.assertEqual(build_atempo_chain(1.5), "atempo=1.500000")
        self.assertEqual(build_atempo_chain(3.0), "atempo=2.000000,atempo=1.500000")
        with self.assertRaises(ValueError):
            build_atempo_chain(0.1)
        with self.assertRaises(ValueError):
            build_atempo_chain(5.0)

    def test_parse_color(self) -> None:
        self.assertEqual(parse_color("#FF8800"), (255, 136, 0, 255))
        self.assertEqual(parse_color("#0F8"), (0, 255, 136, 255))
        self.assertEqual(parse_color("rgba(10, 20, 30, 0.5)"), (10, 20, 30, 128))
        self.assertEqual(parse_color("rgba(10, 20, 30, 200)"), (10, 20, 30, 200))
        self.assertEqual(parse_color("transparent"), (0, 0, 0, 0))

    def test_srt_and_vtt_parsing(self) -> None:
        srt = (
            "1\n"
            "00:00:00,200 --> 00:00:01,500\n"
            "Hello Media Composer!\n"
            "\n"
            "2\n"
            "00:00:01,600 --> 00:00:02,800\n"
            "你好，欢迎使用跨平台剪辑工作台！\n"
        )
        cues = parse_srt_or_vtt(srt)
        self.assertEqual(len(cues), 2)
        self.assertAlmostEqual(cues[0].start, 0.2)
        self.assertAlmostEqual(cues[1].end, 2.8)
        self.assertIn("跨平台", cues[1].text)

        vtt = (
            "WEBVTT\n\n"
            "NOTE skip this comment\n\n"
            "00:00.500 --> 00:02.000 align:middle\n"
            "<b>Bold</b> &amp; clean\n"
        )
        vcues = parse_srt_or_vtt(vtt)
        self.assertEqual(len(vcues), 1)
        self.assertEqual(vcues[0].text, "Bold & clean")

    def test_cjk_english_wrapping(self) -> None:
        font, _ = load_font(28, text="测试中文和English混合长字幕自动换行")
        lines = wrap_text(
            "这是一段超长的中英文混合字幕 Media Composer Studio automatically wraps long lines cleanly.",
            font=font,
            max_width_px=260,
        )
        self.assertGreaterEqual(len(lines), 2)

    def test_manifest_strict_parity_with_mcp_tools(self) -> None:
        manifest = json.loads((ROOT / "manifest.avemo.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schemaVersion"], "1")
        self.assertEqual(manifest["slug"], "media-composer-studio")
        self.assertEqual(manifest["version"], __version__)
        self.assertLessEqual(len(manifest["summary"]), 240)
        self.assertLessEqual(len(manifest["tags"]), 10)

        m_actions = manifest["actions"]
        self.assertEqual(len(TOOL_DEFINITIONS), 12)
        self.assertEqual([a["name"] for a in m_actions], [t["name"] for t in TOOL_DEFINITIONS])

        read_tools = {"media_list_presets", "media_doctor", "media_probe"}
        for action, tool in zip(m_actions, TOOL_DEFINITIONS):
            expected_risk = "read" if action["name"] in read_tools else "write"
            self.assertEqual(action["risk"], expected_risk, action["name"])
            _assert_all_objects_no_additional_props(action["inputSchema"], f"manifest.{action['name']}")
            _assert_all_objects_no_additional_props(tool["inputSchema"], f"mcp.{tool['name']}")
            self.assertEqual(
                _strip_descriptions(action["inputSchema"]),
                _strip_descriptions(tool["inputSchema"]),
                f"Schema mismatch on {action['name']}",
            )


class MediaComposerEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="mcs_e2e_")
        cls.base = Path(cls.tmp.name)
        cls.out_dir = cls.base / "outputs"
        cls.cfg = MediaComposerConfig(output_dir=cls.out_dir, default_fps=24.0, default_crf=23).validate()
        cls.server = MediaComposerMCPServer(cls.cfg)
        cls.ffmpeg_bin, _ = discover_ffmpeg()

        # Real synthetic fixtures (clip_a uses animated testsrc2 for genuine inter-frame motion)
        cls.clip_a = _make_test_video(cls.ffmpeg_bin, cls.base / "clip_a.mp4", "navy", 2.0, "320x180", with_audio=True, freq=440, animated=True)
        cls.clip_b_silent = _make_test_video(cls.ffmpeg_bin, cls.base / "clip_b_silent.mp4", "teal", 1.8, "320x180", with_audio=False)
        cls.still_img = _make_test_image(cls.base / "photo.png", (360, 240), (40, 80, 140, 255), badge="1")
        cls.logo_img = _make_test_image(cls.base / "logo.png", (120, 120), (220, 50, 90, 230), badge="L")
        cls.vo_wav = _make_tone_wav(cls.base / "vo.wav", 660.0, 1.2, amplitude=0.55)
        cls.bgm_wav = _make_tone_wav(cls.base / "bgm.wav", 220.0, 0.9, amplitude=0.35)
        cls.sfx_wav = _make_tone_wav(cls.base / "sfx.wav", 880.0, 0.35, amplitude=0.60)
        cls.srt_path = cls.base / "captions.srt"
        cls.srt_path.write_text(
            "1\n00:00:00,100 --> 00:00:00,900\nMedia Composer Studio 本地极速出片\n\n"
            "2\n00:00:01,000 --> 00:00:01,900\n日本語・한국어・English captions without drawtext!\n",
            encoding="utf-8",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def _call(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        resp = self.server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        assert resp is not None
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertFalse(resp["result"].get("isError"), f"{name} failed: {payload}")
        self.assertTrue(payload.get("ok"), f"{name} returned ok=False: {payload}")
        return payload

    def test_00_protocol_handshake(self) -> None:
        init = self.server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
        assert init is not None
        self.assertEqual(init["result"]["serverInfo"]["name"], "media-composer-studio-mcp")
        tl = self.server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        assert tl is not None
        self.assertEqual(len(tl["result"]["tools"]), 12)
        ping = self.server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        assert ping is not None
        self.assertEqual(ping["result"], {})

    def test_01_list_presets_and_doctor(self) -> None:
        presets = self._call("media_list_presets", {})
        self.assertIn("tiktok_9x16", presets["social_presets"])
        self.assertIn("webp_anim", presets["social_presets"])
        self.assertIn("social_bold", presets["caption_styles"])
        self.assertIn("crossfade", presets["transitions"])

        doc = self._call("media_doctor", {})
        self.assertTrue(doc["ffmpeg"]["path"])
        self.assertTrue(doc["pillow"]["version"])
        self.assertTrue(doc["encoders"].get("libx264"))
        self.assertTrue(doc["fonts"]["preferred_latin"] or doc["fonts"]["preferred_cjk"])

    def test_02_probe_video_audio_image_and_loudness(self) -> None:
        pv = self._call("media_probe", {"media_path": str(self.clip_a), "measure_loudness": True})
        self.assertEqual(pv["media_type"], "video")
        self.assertEqual(pv["video"]["width"], 320)
        self.assertEqual(pv["video"]["height"], 180)
        self.assertTrue(pv["has_audio"])
        self.assertIn("loudness", pv)
        self.assertIn("integrated_lufs", pv["loudness"])

        pa = self._call("media_probe", {"media_path": str(self.vo_wav)})
        self.assertEqual(pa["media_type"], "audio")
        self.assertAlmostEqual(pa["duration"], 1.2, delta=0.1)

        pi = self._call("media_probe", {"media_path": str(self.still_img)})
        self.assertEqual(pi["media_type"], "image")
        self.assertEqual(pi["video"]["width"], 360)
        self.assertEqual(pi["video"]["height"], 240)

    def test_03_concat_crossfade_silent_image_ken_burns_end_card(self) -> None:
        res = self._call(
            "media_concat",
            {
                "inputs": [
                    {"path": str(self.clip_a), "trim_start": 0.2, "trim_end": 1.6},
                    str(self.clip_b_silent),
                    {"path": str(self.still_img), "duration": 1.2, "ken_burns": "zoom_in"},
                ],
                "width": 320,
                "height": 180,
                "fps": 24,
                "fit_mode": "blur_bg",
                "transition": "crossfade",
                "transition_duration": 0.3,
                "fade_in": 0.2,
                "fade_out": 0.2,
                "end_card": {
                    "logo_path": str(self.logo_img),
                    "title": "Media Composer 剪辑完成",
                    "subtitle": "Built 100% Locally • Zero GPU",
                    "duration": 1.2,
                    "bg_color": "#0B0F19",
                    "text_color": "#FFFFFF",
                },
                "output_name": "concat_full",
            },
        )
        out = Path(res["output_path"])
        self.assertTrue(out.is_file())
        self.assertEqual(res["clip_count"], 4)
        self.assertTrue(res["included_end_card"])
        self.assertEqual(res["probe"]["video"]["codec"], "h264")
        self.assertEqual(res["probe"]["video"]["pix_fmt"], "yuv420p")
        self.assertTrue(res["probe"]["has_audio"])
        # Expected approx duration: (1.4 + 1.8 + 1.2 + 1.2) - 3 * 0.3 = 4.7s
        self.assertGreater(res["duration"], 4.0)
        self.assertLess(res["duration"], 5.5)

    def test_04_trim_speed_video_and_audio(self) -> None:
        res = self._call(
            "media_trim_speed",
            {
                "media_path": str(self.clip_a),
                "start_seconds": 0.2,
                "duration_seconds": 1.5,
                "speed": 2.5,
                "rotate": 90,
                "flip": "horizontal",
                "crop": {"x": 20, "y": 10, "w": 240, "h": 140},
                "reverse": True,
                "output_name": "trim_speed_vid",
            },
        )
        self.assertTrue(Path(res["output_path"]).is_file())
        # Rotated 90 deg: 240x140 -> 140x240
        self.assertEqual(res["probe"]["video"]["width"], 140)
        self.assertEqual(res["probe"]["video"]["height"], 240)
        self.assertAlmostEqual(res["duration"], 1.5 / 2.5, delta=0.2)

        # Audio-only slow down (0.3x tests chained atempo)
        res_a = self._call(
            "media_trim_speed",
            {
                "media_path": str(self.sfx_wav),
                "speed": 0.3,
                "output_name": "slow_audio",
            },
        )
        self.assertTrue(Path(res_a["output_path"]).is_file())
        self.assertGreater(res_a["duration"], 0.9)

    def test_05_mix_audio_multitrack_ducking_and_loudnorm(self) -> None:
        # 4-track video mix (original + VO + looped BGM w/ sidechain ducking + SFX + EBU R128 loudnorm)
        res = self._call(
            "media_mix_audio",
            {
                "video_path": str(self.clip_a),
                "voiceover_path": str(self.vo_wav),
                "voiceover_delay_seconds": 0.3,
                "bgm_path": str(self.bgm_wav),
                "bgm_volume_db": -10.0,
                "bgm_fade_in": 0.3,
                "bgm_fade_out": 0.3,
                "duck_bgm": True,
                "duck_amount_db": -10.0,
                "sfx_tracks": [{"path": str(self.sfx_wav), "start_seconds": 0.8, "volume_db": -3.0}],
                "normalize_lufs": -14.0,
                "output_name": "mastered_mix",
            },
        )
        self.assertTrue(Path(res["output_path"]).is_file())
        self.assertTrue(res["ducking_applied"])
        self.assertEqual(res["tracks_mixed"], 4)
        self.assertEqual(res["probe"]["media_type"], "video")
        self.assertIn("loudness", res["probe"])

        # Silent video + VO + BGM
        res_silent = self._call(
            "media_mix_audio",
            {
                "video_path": str(self.clip_b_silent),
                "voiceover_path": str(self.vo_wav),
                "bgm_path": str(self.bgm_wav),
                "output_name": "silent_vid_mixed",
            },
        )
        self.assertTrue(res_silent["probe"]["has_audio"])

        # Audio-only MP3 export
        res_mp3 = self._call(
            "media_mix_audio",
            {
                "voiceover_path": str(self.vo_wav),
                "bgm_path": str(self.bgm_wav),
                "output_format": "mp3",
                "output_name": "podcast_mix",
            },
        )
        self.assertTrue(Path(res_mp3["output_path"]).is_file())
        self.assertEqual(res_mp3["output_format"], "mp3")

    def test_06_burn_subtitles_cjk_and_inline(self) -> None:
        res_srt = self._call(
            "media_burn_subtitles",
            {
                "video_path": str(self.clip_a),
                "subtitle_path": str(self.srt_path),
                "style_preset": "social_bold",
                "position": "bottom",
                "output_name": "subtitled_srt",
            },
        )
        sub_path = Path(res_srt["output_path"])
        self.assertTrue(sub_path.is_file())
        self.assertEqual(res_srt["cue_count"], 2)

        # Verify pixels actually changed at t=0.5s (proving Pillow captions rendered visibly!)
        f_orig = self._call("media_extract", {"media_path": str(self.clip_a), "mode": "frames", "timestamps": [0.5], "output_name": "chk_orig"})
        f_sub = self._call("media_extract", {"media_path": str(sub_path), "mode": "frames", "timestamps": [0.5], "output_name": "chk_sub"})
        with Image.open(f_orig["output_paths"][0]).convert("RGB") as im1, Image.open(f_sub["output_paths"][0]).convert("RGB") as im2:
            diff = ImageChops.difference(im1, im2)
            self.assertIsNotNone(diff.getbbox(), "Subtitled frame did not differ from original frame!")

        # Inline cues with karaoke_box
        res_inline = self._call(
            "media_burn_subtitles",
            {
                "video_path": str(self.clip_b_silent),
                "captions": [{"start": 0.1, "end": 1.4, "text": "Karaoke Box 字幕特效"}],
                "style_preset": "karaoke_box",
                "position": "center",
                "output_name": "subtitled_inline",
            },
        )
        self.assertTrue(Path(res_inline["output_path"]).is_file())

    def test_07_overlay_video_and_image(self) -> None:
        res_v = self._call(
            "media_overlay",
            {
                "media_path": str(self.clip_a),
                "overlay_path": str(self.logo_img),
                "text": "MEDIA COMPOSER",
                "subtitle_text": "本地后期工作台 • 0 GPU",
                "position": "top_right",
                "scale_ratio": 0.2,
                "opacity": 0.85,
                "start_seconds": 0.1,
                "end_seconds": 1.8,
                "output_name": "video_overlay",
            },
        )
        self.assertTrue(Path(res_v["output_path"]).is_file())
        self.assertEqual(res_v["media_type"], "video")

        res_i = self._call(
            "media_overlay",
            {
                "media_path": str(self.still_img),
                "overlay_path": str(self.logo_img),
                "text": "HERO CARD",
                "subtitle_text": "Studio Watermark",
                "position": "bottom_right",
                "output_name": "image_overlay",
            },
        )
        self.assertTrue(Path(res_i["output_path"]).is_file())
        self.assertEqual(res_i["media_type"], "image")

    def test_08_extract_audio_video_only_and_frames(self) -> None:
        ext_a = self._call(
            "media_extract",
            {
                "media_path": str(self.clip_a),
                "mode": "audio",
                "audio_format": "wav",
                "sample_rate": 16000,
                "channels": 1,
                "output_name": "extracted_16k",
            },
        )
        self.assertTrue(Path(ext_a["output_path"]).is_file())
        self.assertEqual(ext_a["probe"]["audio"]["sample_rate"], 16000)
        self.assertEqual(ext_a["probe"]["audio"]["channels"], 1)

        ext_v = self._call(
            "media_extract",
            {"media_path": str(self.clip_a), "mode": "video_only", "output_name": "muted_only"},
        )
        self.assertTrue(Path(ext_v["output_path"]).is_file())
        self.assertFalse(ext_v["probe"]["has_audio"])

        ext_f = self._call(
            "media_extract",
            {"media_path": str(self.clip_a), "mode": "frames", "num_frames": 4, "image_format": "jpg", "output_name": "sample"},
        )
        self.assertEqual(ext_f["frame_count"], 4)
        for fp in ext_f["output_paths"]:
            self.assertTrue(Path(fp).is_file())

    def test_09_contact_sheet_inputs_and_video(self) -> None:
        sheet1 = self._call(
            "media_contact_sheet",
            {
                "inputs": [
                    {"path": str(self.still_img), "label": "Shot 01 封面", "sublabel": "PNG 360x240"},
                    {"path": str(self.logo_img), "label": "Brand Logo", "sublabel": "RGBA"},
                    {"path": str(self.clip_a), "label": "Clip A"},
                ],
                "title": "Production Review Sheet",
                "subtitle": "3 Assets • Dark Theme",
                "theme": "dark",
                "cell_width": 240,
                "cell_height": 180,
                "output_name": "sheet_assets",
            },
        )
        self.assertTrue(Path(sheet1["output_path"]).is_file())
        self.assertEqual(sheet1["item_count"], 3)
        self.assertEqual(sheet1["columns"], 3)

        sheet2 = self._call(
            "media_contact_sheet",
            {
                "video_path": str(self.clip_a),
                "num_frames": 6,
                "theme": "light",
                "cell_width": 220,
                "cell_height": 140,
                "output_name": "sheet_video",
            },
        )
        self.assertTrue(Path(sheet2["output_path"]).is_file())
        self.assertEqual(sheet2["item_count"], 6)
        with Image.open(sheet2["output_path"]) as im:
            self.assertEqual(im.size, (sheet2["width"], sheet2["height"]))

    def test_10_package_social_mp4_gif_and_webp_anim(self) -> None:
        tk = self._call(
            "media_package_social",
            {
                "media_path": str(self.clip_a),
                "preset": "tiktok_9x16",
                "fit_mode": "blur_bg",
                "output_name": "pkg_tiktok",
            },
        )
        self.assertTrue(Path(tk["output_path"]).is_file())
        self.assertEqual(tk["probe"]["video"]["width"], 1080)
        self.assertEqual(tk["probe"]["video"]["height"], 1920)

        wc = self._call(
            "media_package_social",
            {
                "media_path": str(self.clip_a),
                "preset": "wechat_share",
                "max_size_mb": 1.0,
                "output_name": "pkg_wechat",
            },
        )
        self.assertTrue(Path(wc["output_path"]).is_file())
        self.assertLessEqual(wc["file_size_mb"], 1.0)

        gif = self._call(
            "media_package_social",
            {"media_path": str(self.clip_a), "preset": "gif", "fps": 6, "output_name": "pkg_gif"},
        )
        gif_p = Path(gif["output_path"])
        self.assertTrue(gif_p.is_file())
        with Image.open(gif_p) as im:
            self.assertGreater(getattr(im, "n_frames", 1), 1)

        wp = self._call(
            "media_package_social",
            {"media_path": str(self.clip_a), "preset": "webp_anim", "fps": 6, "output_name": "pkg_webp"},
        )
        wp_p = Path(wp["output_path"])
        self.assertTrue(wp_p.is_file())
        with Image.open(wp_p) as im:
            self.assertEqual(im.format, "WEBP")
            self.assertGreater(getattr(im, "n_frames", 1), 1)

    def test_11_convert_universal(self) -> None:
        c_mp3 = self._call(
            "media_convert",
            {"media_path": str(self.clip_a), "output_format": "mp3", "audio_bitrate": "128k", "output_name": "conv_mp3"},
        )
        self.assertTrue(Path(c_mp3["output_path"]).is_file())
        self.assertEqual(c_mp3["probe"]["media_type"], "audio")

        c_mov = self._call(
            "media_convert",
            {"media_path": str(self.clip_a), "output_format": "mov", "width": 240, "output_name": "conv_mov"},
        )
        self.assertTrue(Path(c_mov["output_path"]).is_file())
        self.assertEqual(c_mov["probe"]["video"]["width"], 240)

        c_jpg = self._call(
            "media_convert",
            {"media_path": str(self.still_img), "output_format": "jpg", "width": 180, "quality": 85, "output_name": "conv_jpg"},
        )
        self.assertTrue(Path(c_jpg["output_path"]).is_file())
        self.assertEqual(c_jpg["probe"]["video"]["width"], 180)

        c_webp = self._call(
            "media_convert",
            {"media_path": str(self.still_img), "output_format": "webp", "quality": 80, "output_name": "conv_webp"},
        )
        self.assertTrue(Path(c_webp["output_path"]).is_file())

    def test_12_ffmpeg_fallback_probe_without_ffprobe(self) -> None:
        from media_composer_studio.ffmpeg_util import probe_media

        info = probe_media(str(self.clip_a), ffmpeg_bin=self.ffmpeg_bin, ffprobe_bin=None)
        self.assertEqual(info["media_type"], "video")
        self.assertEqual(info["video"]["width"], 320)
        self.assertEqual(info["video"]["height"], 180)
        self.assertTrue(info["has_audio"])
        self.assertAlmostEqual(info["duration"], 2.0, delta=0.15)


if __name__ == "__main__":
    unittest.main()
