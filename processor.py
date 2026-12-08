"""processor.py - 9:16 blurred-background layout + 180 s segmenting via FFmpeg."""
from __future__ import annotations

import json
import shutil
import subprocess
from collections import deque
from pathlib import Path

OUT_W, OUT_H = 1080, 1920


class ProcessingError(RuntimeError):
    pass


def check_ffmpeg() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if shutil.which(t) is None]
    if missing:
        raise ProcessingError(
            f"{', '.join(missing)} not found on PATH. Install FFmpeg:\n"
            "  Windows: winget install Gyan.FFmpeg   macOS: brew install ffmpeg\n"
            "  Ubuntu/Debian: sudo apt install ffmpeg"
        )


def probe(path: Path) -> dict:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json",
           "-show_format", "-show_streams", str(path)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise ProcessingError(f"ffprobe failed on {path}: {res.stderr.strip()}")
    data = json.loads(res.stdout)
    streams = data.get("streams", [])
    video = next((s for s in streams if s["codec_type"] == "video"), None)
    if video is None:
        raise ProcessingError("No video stream found in file.")
    return {
        "duration": float(data["format"].get("duration", 0) or 0),
        "has_audio": any(s["codec_type"] == "audio" for s in streams),
        "width": video.get("width"),
        "height": video.get("height"),
    }


def build_filter_graph(fps: int = 30, blur: float = 40.0, darken: float = 0.15,
                       out_w: int = OUT_W, out_h: int = OUT_H) -> str:
    """Return the filter_complex string (see README for the math).

    The blur is computed on a 1/4-size copy (270x480) and upscaled; this is
    ~10x faster than blurring 1080x1920 and gives an equally smooth result.
    `blur` is expressed in output-resolution pixels (sigma).
    """
    k = 4
    sw, sh = out_w // k, out_h // k
    fps_f = f"fps={fps}," if fps else ""
    return ";".join([
        f"[0:v]{fps_f}setsar=1,split=2[bg_in][fg_in]",
        # Background: cover-scale, center-crop, blur, upscale, darken
        f"[bg_in]scale={sw}:{sh}:force_original_aspect_ratio=increase,"
        f"crop={sw}:{sh},gblur=sigma={blur / k:.2f}:steps=2,"
        f"scale={out_w}:{out_h},eq=brightness=-{darken:.3f}[bg]",
        # Foreground: fit to full width, height auto (forced even for x264)
        f"[fg_in]scale={out_w}:-2[fg]",
        # Center it: x = (W-w)/2, y = (H-h)/2
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]",
    ])


def make_clips(src: Path, out_dir: Path, clip_length: int = 180, min_length: float = 0,
               fps: int = 30, blur: float = 40.0, darken: float = 0.15,
               crf: int = 20, preset: str = "veryfast") -> list[Path]:
    """Render the vertical video and split it into `clip_length`-second files."""
    check_ffmpeg()
    info = probe(src)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("clip_*.mp4"):
        old.unlink()

    cmd = ["ffmpeg", "-hide_banner", "-y", "-i", str(src),
           "-filter_complex", build_filter_graph(fps, blur, darken),
           "-map", "[v]"]
    if info["has_audio"]:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += [
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-sc_threshold", "0",
        # Huge GOP so the ONLY keyframes are the forced ones below; otherwise x264's
        # default 250-frame GOP adds stray keyframes and the segmenter cuts late.
        "-g", "100000", "-keyint_min", "100000",
        # Force a keyframe exactly at every clip boundary so cuts are frame-accurate
        "-force_key_frames", f"expr:gte(t,n_forced*{clip_length})",
        "-f", "segment", "-segment_time", str(clip_length),
        # keyframes are clip_length apart, so a small tolerance is safe; it absorbs
        # B-frame dts/pts offsets that otherwise push the cut to the next keyframe
        "-segment_time_delta", "0.25",
        "-segment_start_number", "1", "-reset_timestamps", "1",
        "-segment_format", "mp4", "-segment_format_options", "movflags=+faststart",
        "-progress", "pipe:1", "-nostats",
        str(out_dir / "clip_%03d.mp4"),
    ]

    total = info["duration"] or 1
    tail: deque[str] = deque(maxlen=25)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("out_time_us="):
            try:
                done = int(line.split("=")[1]) / 1_000_000
                print(f"\r  encoding {min(done / total, 1) * 100:5.1f}%", end="", flush=True)
            except ValueError:
                pass
        elif "=" not in line:
            tail.append(line)
    proc.wait()
    print()
    if proc.returncode != 0:
        raise ProcessingError("FFmpeg failed:\n" + "\n".join(tail))

    clips = sorted(out_dir.glob("clip_*.mp4"))
    # Handle the short remainder: keep by default, drop if below --min-length
    if clips and min_length > 0:
        last_dur = probe(clips[-1])["duration"]
        if last_dur < min_length:
            print(f"  dropping short final clip ({last_dur:.1f}s < {min_length}s)")
            clips.pop().unlink()
    return clips
