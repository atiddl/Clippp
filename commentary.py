"""commentary.py - mix your own voice or face-cam recording into finished clips."""
from __future__ import annotations

import subprocess
from pathlib import Path

from processor import ProcessingError

VIDEO, AUDIO = (".mp4", ".mov"), (".m4a", ".mp3", ".wav", ".aac", ".ogg")
MIX = ("[1:a]loudnorm=I=-14:TP=-1.5,aresample=48000,apad,asplit[key][voice];"
       "[0:a][key]sidechaincompress=threshold=0.02:ratio=12:release=400[low];"
       "[low][voice]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]")


def add_commentary(ffmpeg: Path, ffprobe: Path, folder: Path, on_stage=None) -> int:
    jobs = []
    for clip in sorted(folder.glob("clip_*.mp4")):
        for rec in sorted((folder / "commentary").glob(clip.stem + ".*")):
            if rec.suffix.lower() in VIDEO + AUDIO:
                jobs.append((clip, rec))
                break
    if not jobs:
        raise ProcessingError("No recordings found. Save them as commentary/clip_001.m4a "
                              "(or .mp4/.mov face-cam) inside the clips folder.")
    (folder / "final").mkdir(exist_ok=True)
    for i, (clip, rec) in enumerate(jobs):
        if on_stage:
            on_stage(f"Adding commentary {i + 1}/{len(jobs)}...", i / len(jobs))
        graph, video = MIX, ["-map", "0:v", "-c:v", "copy"]
        if rec.suffix.lower() in VIDEO:
            width = int(subprocess.run(
                [str(ffprobe), "-v", "error", "-select_streams", "v:0", "-show_entries",
                 "stream=width", "-of", "csv=p=0", str(clip)],
                capture_output=True, text=True).stdout.strip().strip(","))
            graph = (f"[1:v]scale={width // 3}:-2[cam];"
                     "[0:v][cam]overlay=W-w-W/36:H*0.23:eof_action=pass[v];" + MIX)
            video = ["-map", "[v]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
        r = subprocess.run(
            [str(ffmpeg), "-v", "error", "-nostdin", "-y", "-i", str(clip), "-i", str(rec),
             "-filter_complex", graph, *video, "-map", "[a]", "-c:a", "aac", "-b:a", "160k",
             str(folder / "final" / clip.name)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise ProcessingError("FFmpeg failed:\n" + r.stderr[-800:])
    return len(jobs)
