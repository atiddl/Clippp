"""subtitler.py - transcription plus the on-screen text (captions, headline, progress bar)."""
from __future__ import annotations

import re
import subprocess
import textwrap
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from paths import Cancelled

FONT = "Montserrat ExtraBold"
ETH_FONT = "Noto Sans Ethiopic ExtraBold"
SIZE = 100                      # on a 1080x1920 canvas; libass scales it for 720p
YELLOW, WHITE = "&H00E5FF&", "&HFFFFFF&"
CAPTION_Y = {"zoom": 1360, "fill": 1360, "fit": 1400}


@dataclass
class Word:
    text: str
    start: float
    end: float


def load_model(size: str, threads: int, on_stage=None):
    from faster_whisper import WhisperModel
    from huggingface_hub.constants import HF_HUB_CACHE
    repo = size if "/" in size else f"Systran/faster-whisper-{size}"
    folder = Path(HF_HUB_CACHE) / ("models--" + repo.replace("/", "--"))
    total = {"tiny": 75, "base": 145, "small": 485, "medium": 1530}.get(size, 500)
    done, began = threading.Event(), time.time()

    def watch():                      # shows the first-time download is still moving
        while not done.wait(1):
            try:
                mb = sum(f.stat().st_size for f in folder.rglob("*")
                         if f.is_file() and not f.is_symlink()) / 1e6
            except OSError:
                continue
            on_stage(f"Speech model: {mb:.0f} of ~{total} MB, {time.time() - began:.0f}s",
                     min(mb / total, 0.99))

    if on_stage:
        threading.Thread(target=watch, daemon=True).start()
    try:
        return WhisperModel(size, device="cpu", compute_type="int8", cpu_threads=threads)
    finally:
        done.set()


def transcribe(ffmpeg: Path, src: Path, start: float, length: float, model, tmp: Path,
               language=None, should_stop=None, on_progress=None) -> list[Word]:
    wav = tmp / "audio.wav"
    r = subprocess.run(
        [str(ffmpeg), "-v", "error", "-nostdin", "-y", "-ss", f"{start:.3f}", "-t", f"{length:.3f}",
         "-i", str(src), "-vn", "-ar", "16000", "-ac", "1", str(wav)],
        capture_output=True, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        return []
    segments, _ = model.transcribe(str(wav), language=language, word_timestamps=True,
                                   vad_filter=True, beam_size=5,
                                   condition_on_previous_text=False)
    words = []
    for seg in segments:
        if should_stop and should_stop():
            raise Cancelled("Stopped by user.")
        if on_progress:
            on_progress(min(seg.end / length, 1.0))
        found = [Word(w.word.strip(), w.start, w.end) for w in seg.words or [] if w.word.strip()]
        if not found:                 # no word timing: spread the sentence over its time span
            parts = seg.text.split()
            gap = (seg.end - seg.start) / max(1, len(parts))
            found = [Word(t, seg.start + k * gap, seg.start + (k + 1) * gap)
                     for k, t in enumerate(parts)]
        words += found
    return words


def _chunks(words: list[Word]):
    """Up to 3 words / 16 letters; break on pauses and sentence ends."""
    group: list[Word] = []
    for w in words:
        if group and (len(group) == 3 or w.start - group[-1].end > 0.45
                      or group[-1].text[-1] in ".?!።፧"
                      or len(" ".join(x.text for x in group + [w])) > 16):
            yield group
            group = []
        group.append(w)
    if group:
        yield group


def _clean(text: str) -> str:
    return text.replace("\\", "").replace("{", "").replace("}", "").upper()


def _font(text: str) -> str:
    """Montserrat has no Ethiopic letters, so switch font for Ge'ez script
    (video titles/headlines may contain it even though we don't transcribe it)."""
    return re.sub(r"([\u1200-\u139f\u2d80-\u2ddf]+)",
                  lambda m: f"{{\\fn{ETH_FONT}}}{m[1]}{{\\fn{FONT}}}", text)


def _ts(s: float) -> str:
    cs = round(s * 100)
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def build_ass(words: list[Word], headline: str, part: str, length: float, layout: str) -> str:
    out = [
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n",
        "[V4+ Styles]\nFormat: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,"
        "BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,"
        "Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding",
        f"Style: Cap,{FONT},{SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,"
        "0,0,0,0,100,100,0,0,1,9,4,5,90,90,0,1",
        f"Style: Head,{FONT},62,&H00000000,&H00000000,&H00FFFFFF,&H00FFFFFF,"
        "0,0,0,0,100,100,0,0,3,14,0,2,90,90,0,1\n",
        "[Events]\nFormat: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text",
    ]

    def event(a, b, style, text, layer=0):
        out.append(f"Dialogue: {layer},{_ts(a)},{_ts(b)},{style},,0,0,0,,{text}")

    title = textwrap.wrap(_clean(headline), 24, max_lines=2, placeholder="...")
    if title or part:
        lines = title + ([part] if part else [])
        event(0, length, "Head", r"{\pos(540,390)}" + r"\N".join(map(_font, lines)))
    # progress bar growing left to right
    bar_y = {"zoom": 1500, "fill": 1908, "fit": 1908}[layout]
    event(0, length, "Cap",
          rf"{{\an7\pos(0,{bar_y})\bord0\shad0\1c{YELLOW}\fscx0\t(0,{int(length * 1000)},\fscx100)\p1}}"
          "m 0 0 l 1080 0 1080 12 0 12")

    groups = list(_chunks(words))
    for g, group in enumerate(groups):
        limit = groups[g + 1][0].start if g + 1 < len(groups) else length
        for i, word in enumerate(group):
            end = group[i + 1].start if i + 1 < len(group) else min(word.end + 0.25, limit)
            if end <= word.start:
                continue
            pop = r"\fscx80\fscy80\t(0,90,\fscx100\fscy100)" if i == 0 else ""
            text = " ".join(
                f"{{\\c{YELLOW}}}{_font(_clean(x.text))}{{\\c{WHITE}}}" if j == i else _font(_clean(x.text))
                for j, x in enumerate(group))
            event(word.start, end, "Cap", f"{{\\pos(540,{CAPTION_Y[layout]}){pop}}}{text}", 1)
    return "\n".join(out) + "\n"
