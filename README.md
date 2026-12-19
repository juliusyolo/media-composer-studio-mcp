# Media Composer Studio MCP

100% local, zero-GPU cross-platform MCP service (macOS / Linux / Windows) for production video, audio, and image assembly. Connects seamlessly with **Colab Video Studio**, **Colab Image Studio**, **Colab Voice Studio**, **Colab Music & SFX Studio**, and **Colab Vision & Enhance Studio** to turn raw AI clips, voiceovers, BGM, SFX, and SRT/VTT subtitles into broadcast-ready social and commercial deliverables.

## Cross-Platform Reliability Architecture

- **Zero `drawtext` / `libass` dependency**: Styled subtitles, title/end cards, lower-thirds, and labeled contact sheets render with Pillow into transparent RGBA PNGs and composite via FFmpeg's universal `overlay` filter — works cleanly on Homebrew macOS FFmpeg, Linux distro FFmpeg, Windows builds, and bundled `imageio-ffmpeg`.
- **Automatic CJK + English Typography**: Discovers CJK and Latin fonts across macOS (`PingFang` / `STHeiti` / `Hiragino` / `Arial Bold`), Linux (`NotoSansCJK` / `DejaVuSans`), and Windows (`Microsoft YaHei` / `Arial Bold`), with optional `font_path` override and pixel-accurate word/CJK line wrapping.
- **Zero-Setup FFmpeg Fallback**: Prefers system `ffmpeg`/`ffprobe` in `PATH` when installed and falls back automatically to bundled `imageio-ffmpeg`.
- **Universal H.264/AAC Playback**: Exports even-dimension `libx264` (`yuv420p` + `+faststart`) and stereo `48 kHz` AAC MP4s, auto-synthesizing silent stereo `anullsrc` for silent video clips so `concat`/`xfade`/`acrossfade`/`amix` never fail.

## All 12 MCP Tools

| Tool | Risk | Capabilities |
|---|---|---|
| `media_list_presets` | `read` | Social export presets, aspect ratios, caption styles, and transitions |
| `media_doctor` | `read` | Inspect FFmpeg/FFprobe binaries, Pillow, system CJK/Latin fonts & encoders |
| `media_probe` | `read` | Inspect video/audio/image streams & optional EBU R128 loudness stats |
| `media_concat` | `write` | Stitch clips & images (Ken Burns zoom, transitions, fade-in/out, Pillow end cards) |
| `media_trim_speed` | `write` | Trim, speed-ramp (`0.25x`–`4.0x` chained `atempo`), crop, rotate, flip, reverse, mute |
| `media_mix_audio` | `write` | Multi-track audio mastering (original + VO + looped BGM + SFX + sidechain ducking + EBU R128 `loudnorm`) |
| `media_burn_subtitles` | `write` | CJK+EN `.srt`/`.vtt` or inline cue burn-in via Pillow RGBA overlays (`social_bold`, `cinema_clean`, `karaoke_box`, `minimal`) |
| `media_overlay` | `write` | Composite logo/image/PiP video and/or styled text badges & lower-thirds |
| `media_extract` | `write` | Extract audio (`wav`/`mp3`/`flac`/`m4a`), muted video, or PNG/JPG frames |
| `media_contact_sheet` | `write` | Labeled dark/light PNG showcase grids from media lists or video keyframes |
| `media_package_social` | `write` | Export for `tiktok_9x16`, `reels_9x16`, `youtube_1080p`, `youtube_4k`, `wechat_share`, `x_twitter`, `gif`, `webp_anim` |
| `media_convert` | `write` | Universal video, audio, and image format converter |

## Quick Start

```bash
# Run MCP stdio server directly via uvx (zero local clone needed)
uvx --from git+https://github.com/juliusyolo/media-composer-studio-mcp@v1.0.0 media-composer-studio-mcp

# Or use the CLI directly
uvx --from git+https://github.com/juliusyolo/media-composer-studio-mcp@v1.0.0 media-composer-studio doctor
```

## Development & Tests

```bash
uv venv .venv && uv pip install --python .venv/bin/python -e .
.venv/bin/python -m unittest discover -s tests -v
```
