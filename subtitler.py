"""subtitler.py - transcribe a clip with faster-whisper and burn styled subtitles.

Pipeline per clip:
  1. Extract mono 16kHz WAV from the clip (FFmpeg, disk only — no RAM frames).
  2. Transcribe with faster-whisper (tiny model by default; upgradeable).
  3. Build an .srt with intro/outro segments removed.
  4. Burn the .srt into the clip via FFmpeg subtitles filter (hardsub).
  5. Replace the original file.

Intro/outro detection strategy (no ML needed):
  - Any subtitle segment whose midpoint falls within the first `intro_grace`
    seconds OR the last `outro_grace` seconds of the clip is dropped.
    These defaults (3 s / 3 s) are intentionally small; the real effect is
    that music/jingle at the very start and end of a clip gets no captions.
  - For more aggressive skipping the caller can raise the grace values.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from paths import Cancelled

# ---------- SRT helpers ----------

def _fmt_ts(seconds: float) -> str:
    """Format a float seconds value as SRT timestamp  HH:MM:SS,mmm."""
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1_000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(segments, duration: float,
              intro_grace: float = 3.0,
              outro_grace: float = 3.0) -> str:
    """Convert whisper segments to an SRT string, dropping intro/outro windows."""
    lines: list[str] = []
    idx = 1
    outro_start = duration - outro_grace
    for seg in segments:
        start: float = seg.start
        end: float   = seg.end
        text: str    = seg.text.strip()
        if not text:
            continue
        midpoint = (start + end) / 2
        # Drop if the midpoint of this subtitle is in the intro or outro window
        if midpoint < intro_grace or midpoint > outro_start:
            continue
        lines.append(str(idx))
        lines.append(f"{_fmt_ts(start)} --> {_fmt_ts(end)}")
        lines.append(text)
        lines.append("")
        idx += 1
    return "\n".join(lines)


# ---------- subtitle style ----------

# Short-form vertical video style: large, centered, bold, black outline.
# These are ASS/SSA override tags embedded in a subtitles= filter.
# Fontsize 22 looks good on 720x1280; at 1080p scale up to 32.
_STYLE_720  = ("FontName=Arial,Bold=1,Fontsize=22,PrimaryColour=&H00FFFFFF,"
               "OutlineColour=&H00000000,Outline=3,Shadow=1,"
               "Alignment=2,MarginV=60")
_STYLE_1080 = ("FontName=Arial,Bold=1,Fontsize=32,PrimaryColour=&H00FFFFFF,"
               "OutlineColour=&H00000000,Outline=4,Shadow=1,"
               "Alignment=2,MarginV=90")


# ---------- main public function ----------

def add_subtitles(
    ffmpeg: Path,
    clip: Path,
    *,
    model_size: str = "tiny",
    language: str | None = None,          # None = auto-detect
    intro_grace: float = 3.0,
    outro_grace: float = 3.0,
    res: str = "720p",
    threads: int = 2,
    should_stop=None,
    log=print,
) -> None:
    """Transcribe *clip* and burn subtitles into it in-place.

    Replaces the original file only on success; leaves it untouched on error.
    """
    from faster_whisper import WhisperModel  # lazy import — heavy

    if should_stop and should_stop():
        raise Cancelled("Stopped by user.")

    log(f"  Transcribing {clip.name}...")

    # ---- Step 1: extract audio to a temp WAV ----
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "audio.wav"
        cmd_audio = [
            str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-i", str(clip),
            "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
            str(wav),
        ]
        r = subprocess.run(cmd_audio, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True)
        if r.returncode != 0:
            log(f"  [warn] Audio extraction failed for {clip.name}: {r.stderr[-300:]}")
            return

        if should_stop and should_stop():
            raise Cancelled("Stopped by user.")

        # ---- Step 2: transcribe ----
        # device="cpu", compute_type="int8" → runs everywhere without a GPU
        model = WhisperModel(model_size, device="cpu", compute_type="int8",
                             num_workers=max(1, threads // 2))
        segments_gen, info = model.transcribe(
            str(wav),
            language=language,
            beam_size=5,
            word_timestamps=False,
            vad_filter=True,          # skip silent sections automatically
            vad_parameters={"min_silence_duration_ms": 500},
        )
        segments = list(segments_gen)   # consume the generator before tmp disappears
        duration = info.duration

        if should_stop and should_stop():
            raise Cancelled("Stopped by user.")

        # ---- Step 3: build SRT ----
        srt_text = build_srt(segments, duration,
                             intro_grace=intro_grace, outro_grace=outro_grace)
        if not srt_text.strip():
            log(f"  No speech detected in {clip.name}, skipping subtitles.")
            return

        srt_path = Path(tmp) / "subs.srt"
        srt_path.write_text(srt_text, encoding="utf-8")

        log(f"  Burning subtitles into {clip.name}...")

        # ---- Step 4: burn subtitles ----
        style = _STYLE_1080 if res == "1080p" else _STYLE_720
        # Escape Windows backslashes for the FFmpeg subtitles filter path
        srt_escaped = str(srt_path).replace("\\", "/").replace(":", "\\:")
        out_tmp = clip.with_suffix(".subbed.mp4")

        cmd_burn = [
            str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-i", str(clip),
            "-vf", f"subtitles='{srt_escaped}':force_style='{style}'",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-threads", str(threads),
            "-c:a", "copy",
            "-movflags", "+faststart",
            str(out_tmp),
        ]
        r2 = subprocess.run(cmd_burn, stdin=subprocess.DEVNULL,
                            capture_output=True, text=True)
        if r2.returncode != 0:
            out_tmp.unlink(missing_ok=True)
            log(f"  [warn] Subtitle burn failed for {clip.name}: {r2.stderr[-400:]}")
            return

    # ---- Step 5: replace original ----
    clip.unlink()
    out_tmp.rename(clip)
    log(f"  Subtitles done: {clip.name}")
