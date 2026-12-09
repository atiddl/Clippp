"""processor.py - render each 3-minute clip straight from the source with FFmpeg.

One short FFmpeg process per clip: `-ss` before `-i` seeks fast, `-t` limits length.
FFmpeg streams frames disk -> decoder -> filter -> encoder -> disk; Python never sees pixels.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

from paths import Cancelled, resource_path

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


def parse_cuts(text: str) -> list[tuple[float, float]]:
    """Parse a user-supplied cuts string into [(start_sec, length_sec), ...].

    Accepts comma- or newline-separated ranges.  Each range is  START-END  where
    START and END can be:
        • plain seconds          e.g.  90-270
        • MM:SS                  e.g.  1:30-4:30
        • HH:MM:SS               e.g.  0:01:30-0:04:30

    Raises ValueError with a human-readable message on bad input.
    """
    def to_sec(s: str) -> float:
        s = s.strip()
        parts = s.split(":")
        try:
            if len(parts) == 1:
                return float(parts[0])
            if len(parts) == 2:
                return int(parts[0]) * 60 + float(parts[1])
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        except ValueError:
            pass
        raise ValueError(f"Cannot parse time {s!r}. Use seconds, MM:SS or HH:MM:SS.")

    cuts: list[tuple[float, float]] = []
    for raw in re.split(r"[,\n]+", text):
        raw = raw.strip()
        if not raw:
            continue
        m = re.match(r"^([0-9:\.]+)\s*[-–]\s*([0-9:\.]+)$", raw)
        if not m:
            raise ValueError(
                f"Cannot parse cut {raw!r}. Expected format: START-END  e.g. 1:30-4:45")
        start = to_sec(m.group(1))
        end = to_sec(m.group(2))
        if end <= start:
            raise ValueError(f"Cut {raw!r}: end time must be after start time.")
        cuts.append((start, end - start))
    if not cuts:
        raise ValueError("No cuts found. Enter at least one range, e.g. 1:30-4:45.")
    return cuts


def build_filter_graph(out_w: int, out_h: int, fps: int, blur: float, darken: float,
                       layout: str) -> str:
    """zoom: big square crop on blur. fill: full-screen crop. fit: whole frame on blur."""
    head = f"[0:v]{f'fps={fps},' if fps else ''}setsar=1"
    cover = f"scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h}"
    text = "ass=subs.ass:fontsdir=fonts,format=yuv420p[v]"
    if layout == "fill":
        return f"{head},{cover},{text}"
    sw, sh = out_w // 4, out_h // 4
    crop = "crop='min(iw,ih)':ih," if layout == "zoom" else ""
    return ";".join([
        f"{head},split=2[b][f]",
        f"[b]scale={sw}:{sh}:force_original_aspect_ratio=increase,crop={sw}:{sh},"
        f"boxblur={max(1, round(blur / 4))}:2,scale={out_w}:{out_h},eq=brightness=-{darken:.3f}[bg]",
        f"[f]{crop}scale={out_w}:-2[fg]",
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,{text}",
    ])


def sponsorblock_trim(url: str, duration: float) -> tuple[float, float]:
    """(start, end) after removing intro/outro marked by SponsorBlock users, if any."""
    start, end = 0.0, duration
    m = re.search(r"(?:v=|youtu\.be/|shorts/|live/|embed/)([\w-]{11})", url)
    if not m:
        return start, end
    query = urllib.parse.urlencode({"videoID": m[1], "categories": '["intro","outro"]'})
    try:
        with urllib.request.urlopen(f"https://sponsor.ajay.app/api/skipSegments?{query}",
                                    timeout=10) as r:
            for item in json.load(r):
                a, b = item["segment"]
                if item["category"] == "intro" and b <= min(120, duration / 3):
                    start = max(start, b)
                elif item["category"] == "outro" and a >= duration / 2:
                    end = min(end, a)
    except (OSError, ValueError, KeyError):
        pass                                           # 404 = nobody has marked this video
    return start, end


def render_clip(ffmpeg: Path, src: Path, dst: Path, start: float, length: float, *,
                out_w: int, out_h: int, fps: int, blur: float, darken: float,
                threads: int, preset: str, crf: int, layout: str, workdir: Path,
                on_progress=None, should_stop=None) -> None:
    cmd = [
        str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
        "-threads", str(threads),                      # decoder threads
        "-ss", f"{start:.3f}", "-i", str(src.resolve()), "-t", f"{length:.3f}",
        "-filter_threads", "1", "-filter_complex_threads", "1",
        "-filter_complex", build_filter_graph(out_w, out_h, fps, blur, darken, layout),
        "-map", "[v]", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
        "-threads", str(threads),                      # encoder threads
        "-x264-params", "rc-lookahead=10:ref=2",       # small look-ahead = small buffers
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart",
        "-progress", "pipe:1", "-nostats", str(dst.resolve()),
    ]
    with tempfile.TemporaryFile("w+") as err:          # errors go to a file, not RAM
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err,
                                stdin=subprocess.DEVNULL, text=True, cwd=workdir)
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
               clip_length: int = 179, min_length: float = 20, res: str = "1080p",
               fps: int = 30, blur: float = 40, darken: float = 0.15,
               threads: int = 2, preset: str = "veryfast", crf: int = 21,
               log=print, on_clip=None, on_sub=None, should_stop=None,
               subtitles: bool = True, sub_model: str = "base",
               sub_language: str | None = None, layout: str = "zoom",
               headline: str = "", url: str = "",
               skip_start: float = 0, skip_end: float = 0, on_stage=None,
               cuts: list[tuple[float, float]] | None = None,
               clip_titles: list[str] | None = None) -> list[Path]:
    from subtitler import build_ass, load_model, transcribe

    # ── language resolution ────────────────────────────────────────────────
    # Standard Whisper (tiny/base/small/medium) covers all supported languages.
    # Oromo ("om") is not in Whisper's list; fall back to Somali ("so") which
    # shares significant vocabulary and gives usable results.
    LANG_MAP = {"om": "so"}
    if sub_language in LANG_MAP:
        sub_language = LANG_MAP[sub_language]
        log(f"Language set to: {sub_language}")

    out_w, out_h = RESOLUTIONS[res]
    if 179 < clip_length <= 180:
        clip_length = 179                              # stay safely inside the Shorts limit
    duration = probe_duration(ffprobe, src)
    if cuts:
        # User-defined cuts: validate against actual duration, then use directly.
        # SponsorBlock / skip_start / skip_end are ignored when cuts are explicit.
        bad = [(s, l) for s, l in cuts if s + l > duration + 1]
        if bad:
            raise ProcessingError(
                f"Cut starting at {bad[0][0]:.0f}s extends past the video length "
                f"({duration:.0f}s). Check your cut times.")
        # Clamp any tiny overrun at the very end
        plan = [(s, min(l, duration - s)) for s, l in cuts]
        log(f"Using {len(plan)} custom cut(s).")
    else:
        if on_stage:
            on_stage("Checking for intro/outro...", 0)
        first, last = sponsorblock_trim(url, duration)
        first, last = max(first, skip_start), min(last, duration - skip_end)
        log(f"Using {first:.0f}s to {last:.0f}s of {duration:.0f}s (intro/outro removed).")
        total = last - first
        plan = plan_clips(total, clip_length, min_length if total > min_length else 0)
        # plan offsets are relative to `first`; convert to absolute source positions
        plan = [(first + offset, length) for offset, length in plan]
    if not plan:
        raise ProcessingError("Nothing left to clip. Check your skip/cut values.")
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        model = load_model(sub_model, threads, on_stage) if subtitles else None
    except Exception as exc:
        raise ProcessingError(
            f"Could not load the speech model '{sub_model}'.\n\n{exc}"
        ) from exc
    made = []
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        shutil.copytree(resource_path("fonts"), tmp / "fonts")
        for i, (start, length) in enumerate(plan, 1):
            if should_stop and should_stop():
                raise Cancelled("Stopped by user.")
            words = []
            def step(name, frac, base, span, i=i):
                if on_stage:
                    on_stage(f"Clip {i}/{len(plan)}: {name} {frac * 100:.0f}%",
                             (i - 1 + base + span * frac) / len(plan))
            split = 0.4 if model else 0.0
            if model:
                step("listening", 0, 0, split)
                if on_sub:
                    on_sub(i, len(plan))
                words = transcribe(ffmpeg, src, start, length, model, tmp,
                                   sub_language, should_stop,
                                   lambda f: step("listening", f, 0, split))
            if model and not words:
                log(f"No speech recognised in clip {i}.")
            part = f"PART {i}/{len(plan)}" if len(plan) > 1 else ""
            # per-clip title overrides the global headline; fall back to video title
            clip_head = (clip_titles[i - 1].strip()
                         if clip_titles and i - 1 < len(clip_titles) and clip_titles[i - 1].strip()
                         else headline)
            (tmp / "subs.ass").write_text(
                build_ass(words, clip_head, part, length, layout), encoding="utf-8")
            log(f"Clip {i}/{len(plan)} rendering...")
            dst = out_dir / f"clip_{i:03d}.mp4"
            render_clip(ffmpeg, src, dst, start, length, out_w=out_w, out_h=out_h, fps=fps,
                        blur=blur, darken=darken, threads=threads, preset=preset, crf=crf,
                        layout=layout, workdir=tmp,
                        on_progress=lambda f, i=i: (step("rendering", f, split, 1 - split),
                                    on_clip and on_clip(i, len(plan), f)),
                        should_stop=should_stop)
            made.append(dst)
    return made
