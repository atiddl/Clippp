"""subtitler.py - word-level karaoke subtitles burned into each clip.

Pipeline per clip:
  1. Extract mono 16kHz WAV (FFmpeg, disk only).
  2. Transcribe with faster-whisper, word_timestamps=True.
  3. Group words into chunks of ≤ WORDS_PER_CHUNK.
  4. For each chunk emit one ASS event per word:
       - active word  → yellow  {\\c&H00FFFF&}word{\\r}
       - other words  → white   default colour
     The event spans only that word's duration, so the highlight moves
     exactly as the person speaks — karaoke-style.
  5. Burn the .ass into the clip via FFmpeg ass= filter.
  6. Replace the original file.

Intro/outro skip: any word whose midpoint falls inside the first
`intro_grace` seconds or the last `outro_grace` seconds is silently dropped.
"""
from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List

from paths import Cancelled

# ── tunables ────────────────────────────────────────────────────────────────
WORDS_PER_CHUNK = 3          # max words visible at once
# ASS colours are &HAABBGGRR  (alpha, blue, green, red)
COL_WHITE  = "&H00FFFFFF"    # all words default
COL_YELLOW = "&H0000FFFF"    # active word highlight  (yellow in BGR = 00 FF FF)
COL_OUTLINE = "&H00000000"   # black outline


# ── ASS helpers ─────────────────────────────────────────────────────────────

def _ass_ts(seconds: float) -> str:
    """ASS timestamp  H:MM:SS.cc  (centiseconds)."""
    cs = round(seconds * 100)
    h, cs  = divmod(cs, 360_000)
    m, cs  = divmod(cs, 6_000)
    s, cs  = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_header(font_size: int, margin_v: int) -> str:
    """Minimal ASS header with one style called Default."""
    return (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "Collisions: Normal\n"
        "PlayResX: 720\n"
        "PlayResY: 1280\n\n"
        "[V4+ Styles]\n"
        "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,"
        "OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,"
        "ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
        "Alignment,MarginL,MarginR,MarginV,Encoding\n"
        f"Style: Default,Arial,{font_size},{COL_WHITE},{COL_WHITE},"
        f"{COL_OUTLINE},&H00000000,"
        f"1,0,0,0,100,100,0,0,1,3,1,2,10,10,{margin_v},1\n\n"
        "[Events]\n"
        "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
    )


# ── word dataclass ───────────────────────────────────────────────────────────

@dataclass
class Word:
    text: str
    start: float
    end: float


# ── core builders ────────────────────────────────────────────────────────────

def _collect_words(segments, duration: float,
                   intro_grace: float, outro_grace: float) -> List[Word]:
    """Flatten all words from whisper segments, drop intro/outro, clean text."""
    outro_start = duration - outro_grace
    words: List[Word] = []
    for seg in segments:
        ws = getattr(seg, "words", None) or []
        for w in ws:
            text = w.word.strip()
            if not text:
                continue
            mid = (w.start + w.end) / 2
            if mid < intro_grace or mid > outro_start:
                continue
            words.append(Word(text=text, start=w.start,
                              end=max(w.end, w.start + 0.05)))
    return words


def _chunk_words(words: List[Word], chunk_size: int) -> List[List[Word]]:
    """Split flat word list into groups of ≤ chunk_size."""
    return [words[i:i + chunk_size] for i in range(0, len(words), chunk_size)]


def _build_ass(chunks: List[List[Word]], font_size: int, margin_v: int) -> str:
    """
    For each chunk, emit one ASS Dialogue line per word.
    The active word is coloured yellow; the rest stay white (default colour).
    Each line's Start/End = that word's exact timestamps → perfect sync.
    """
    header = _ass_header(font_size, margin_v)
    events: list[str] = []

    for chunk in chunks:
        # Chunk display window: from first word start to last word end
        chunk_start = chunk[0].start
        chunk_end   = chunk[-1].end
        texts = [w.text for w in chunk]

        for active_idx, active_word in enumerate(chunk):
            # Build the display line: highlight active word in yellow
            parts = []
            for j, word in enumerate(chunk):
                if j == active_idx:
                    parts.append(
                        f"{{\\c{COL_YELLOW}}}{word.text}{{\\c{COL_WHITE}}}"
                    )
                else:
                    parts.append(word.text)
            line_text = " ".join(parts)

            # This event is visible only during the active word's duration
            t_start = _ass_ts(active_word.start)
            t_end   = _ass_ts(active_word.end)

            events.append(
                f"Dialogue: 0,{t_start},{t_end},Default,,0,0,0,,{line_text}"
            )

    return header + "\n".join(events) + "\n"


# ── public entry point ───────────────────────────────────────────────────────

def add_subtitles(
    ffmpeg: Path,
    clip: Path,
    *,
    model_size: str = "tiny",
    language: str | None = None,
    intro_grace: float = 3.0,
    outro_grace: float = 3.0,
    res: str = "720p",
    threads: int = 2,
    should_stop=None,
    log=print,
) -> None:
    """Transcribe *clip* and burn word-level karaoke subtitles in-place."""
    from faster_whisper import WhisperModel

    if should_stop and should_stop():
        raise Cancelled("Stopped by user.")

    font_size = 32 if res == "1080p" else 22
    margin_v  = 90 if res == "1080p" else 60

    log(f"  Transcribing {clip.name}...")

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        # ── 1. extract audio ──────────────────────────────────────────────
        wav = tmp / "audio.wav"
        r = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
             "-i", str(clip),
             "-vn", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )
        if r.returncode != 0:
            log(f"  [warn] Audio extraction failed: {r.stderr[-300:]}")
            return

        if should_stop and should_stop():
            raise Cancelled("Stopped by user.")

        # ── 2. transcribe with word timestamps ───────────────────────────
        model = WhisperModel(model_size, device="cpu", compute_type="int8",
                             num_workers=max(1, threads // 2))
        segments_gen, info = model.transcribe(
            str(wav),
            language=language,
            beam_size=5,
            word_timestamps=True,          # ← essential for karaoke
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
        )
        segments = list(segments_gen)
        duration = info.duration

        if should_stop and should_stop():
            raise Cancelled("Stopped by user.")

        # ── 3. collect + filter words ─────────────────────────────────────
        words = _collect_words(segments, duration, intro_grace, outro_grace)
        if not words:
            log(f"  No speech detected in {clip.name}, skipping subtitles.")
            return

        # ── 4. build ASS ──────────────────────────────────────────────────
        chunks   = _chunk_words(words, WORDS_PER_CHUNK)
        ass_text = _build_ass(chunks, font_size, margin_v)

        ass_path = tmp / "subs.ass"
        ass_path.write_text(ass_text, encoding="utf-8")

        log(f"  Burning subtitles into {clip.name}...")

        # ── 5. burn with FFmpeg ass= filter ──────────────────────────────
        # ass= accepts the file path; on Windows forward-slashes work fine
        ass_escaped = str(ass_path).replace("\\", "/").replace(":", "\\:")
        out_tmp = clip.with_suffix(".subbed.mp4")

        r2 = subprocess.run(
            [str(ffmpeg), "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
             "-i", str(clip),
             "-vf", f"ass='{ass_escaped}'",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
             "-threads", str(threads),
             "-c:a", "copy",
             "-movflags", "+faststart",
             str(out_tmp)],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )
        if r2.returncode != 0:
            out_tmp.unlink(missing_ok=True)
            log(f"  [warn] Subtitle burn failed: {r2.stderr[-500:]}")
            return

    # ── 6. replace original ───────────────────────────────────────────────
    clip.unlink()
    out_tmp.rename(clip)
    log(f"  Subtitles done: {clip.name}")
