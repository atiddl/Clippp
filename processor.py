"""processor.py - render each 3-minute clip straight from the source with FFmpeg.

One short FFmpeg process per clip: `-ss` before `-i` seeks fast, `-t` limits length.
FFmpeg streams frames disk -> decoder -> filter -> encoder -> disk; Python never sees pixels.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from paths import Cancelled

RESOLUTIONS = {"720p": (720, 1280), "1080p": (1080, 1920)}


class ProcessingError(RuntimeError):
    pass


def probe_duration(ffprobe: Path, path: Path) -> float:
    res = subprocess.run(
        [str(ffprobe), "-v", "error", "-show_entries", "format=duration",
         "-of", "json", str(path)],
        capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if res.returncode != 0:
        raise ProcessingError(f"ffprobe failed: {res.stderr.strip()}")
    try:
        return float(json.loads(res.stdout)["format"]["duration"])
    except (KeyError, ValueError) as exc:
        raise ProcessingError("Could not read the video duration.") from exc


def plan_clips(duration: float, clip_length: int, min_length: float) -> list[tuple[float, float]]:
    """Return [(start, length), ...]. A short final clip is kept unless < min_length."""
    clips, start = [], 0.0
    while duration - start > 1.0:                      # ignore sub-second leftovers
        length = min(clip_length, duration - start)
        if length < clip_length and length < min_length:
            break
        clips.append((start, length))
        start += clip_length
    return clips


def build_filter_graph(out_w: int, out_h: int, fps: int, blur: float, darken: float) -> str:
    """Lightweight blurred-background layout (see README for the math)."""
    k = 4                                              # blur on a 1/4-size copy
    sw, sh = out_w // k, out_h // k
    radius = max(1, round(blur / k))                   # default blur 40 -> boxblur=10:2
    fps_f = f"fps={fps}," if fps else ""
    return ";".join([
        f"[0:v]{fps_f}setsar=1,split=2[bg_in][fg_in]",
        f"[bg_in]scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=fast_bilinear,"
        f"crop={sw}:{sh},boxblur={radius}:2,scale={out_w}:{out_h}:flags=bilinear,"
        f"eq=brightness=-{darken:.3f}[bg]",
        f"[fg_in]scale={out_w}:-2[fg]",
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]",
    ])


def render_clip(ffmpeg: Path, src: Path, dst: Path, start: float, length: float, *,
                out_w: int, out_h: int, fps: int, blur: float, darken: float,
                threads: int, preset: str, crf: int,
                on_progress=None, should_stop=None) -> None:
    cmd = [
        str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
        "-threads", str(threads),                      # decoder threads
        "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{length:.3f}",
        "-filter_threads", "1", "-filter_complex_threads", "1",
        "-filter_complex", build_filter_graph(out_w, out_h, fps, blur, darken),
        "-map", "[v]", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-threads", str(threads),                      # encoder threads
        "-x264-params", "rc-lookahead=10:ref=2",       # small look-ahead = small buffers
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100",
        "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats", str(dst),
    ]
    with tempfile.TemporaryFile("w+") as err:          # errors go to a file, not RAM
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err,
                                stdin=subprocess.DEVNULL, text=True)
        stopped = False
        try:
            for line in proc.stdout:
                if line.startswith("out_time_us="):
                    try:
                        done = int(line.split("=")[1]) / 1_000_000
                        frac = min(done / length, 1.0)
                        if on_progress:
                            on_progress(frac)
                        else:
                            print(f"\r    {frac * 100:5.1f}%", end="", flush=True)
                    except ValueError:
                        pass
                if should_stop and should_stop():
                    stopped = True
                    break
        finally:
            if stopped:
                proc.terminate()
            proc.wait()
        if stopped:
            dst.unlink(missing_ok=True)
            raise Cancelled("Stopped by user.")
        print("\r    100.0%" if not on_progress and proc.returncode == 0 else "")
        if proc.returncode != 0:
            err.seek(0)
            dst.unlink(missing_ok=True)                # never leave a half-written clip
            raise ProcessingError("FFmpeg failed:\n" + err.read()[-1500:])


def make_clips(ffmpeg: Path, ffprobe: Path, src: Path, out_dir: Path, *,
               clip_length: int = 180, min_length: float = 0, res: str = "720p",
               fps: int = 30, blur: float = 40, darken: float = 0.15,
               threads: int = 2, preset: str = "veryfast", crf: int = 23,
               log=print, on_clip=None, on_sub=None, should_stop=None,
               subtitles: bool = False, sub_model: str = "tiny",
               sub_language: str | None = None,
               intro_grace: float = 3.0, outro_grace: float = 3.0) -> list[Path]:
    out_w, out_h = RESOLUTIONS[res]
    plan = plan_clips(probe_duration(ffprobe, src), clip_length, min_length)
    if not plan:
        raise ProcessingError("Video is too short to produce any clip.")
    out_dir.mkdir(parents=True, exist_ok=True)
    made = []
    for i, (start, length) in enumerate(plan, 1):
        if should_stop and should_stop():
            raise Cancelled("Stopped by user.")
        log(f"Clip {i}/{len(plan)}  [{int(start // 60):02d}:{int(start % 60):02d} + {length:.0f}s]  rendering...")
        dst = out_dir / f"clip_{i:03d}.mp4"
        render_clip(ffmpeg, src, dst, start, length, out_w=out_w, out_h=out_h, fps=fps,
                    blur=blur, darken=darken, threads=threads, preset=preset, crf=crf,
                    on_progress=(lambda f, i=i, n=len(plan): on_clip(i, n, f))
                    if on_clip else None,
                    should_stop=should_stop)
        if on_clip:
            on_clip(i, len(plan), 1.0)

        if subtitles and dst.exists():
            if should_stop and should_stop():
                raise Cancelled("Stopped by user.")
            if on_sub:
                on_sub(i, len(plan))
            from subtitler import add_subtitles
            add_subtitles(ffmpeg, dst, model_size=sub_model, language=sub_language,
                          intro_grace=intro_grace, outro_grace=outro_grace,
                          res=res, threads=threads, should_stop=should_stop, log=log)

        made.append(dst)
    return made
