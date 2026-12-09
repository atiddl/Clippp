#!/usr/bin/env python3
"""cli.py - YouTube -> 9:16 blurred-background 3-minute clips (low-RAM, PyInstaller-friendly)."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from downloader import DownloadFailed, download_video
from paths import Cancelled, ToolMissing, app_dir, is_frozen, require_ffmpeg
from processor import ProcessingError, make_clips


def slugify(text: str) -> str:
    return re.sub(r"[^\w]+", "_", text).strip("_")[:60] or "video"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="YTClipper",
                                description="Split a YouTube video into vertical 9:16 clips.")
    p.add_argument("url", nargs="?", help="YouTube URL (omit to be asked)")
    p.add_argument("--file", type=Path, help="use a local video instead of downloading")
    p.add_argument("-o", "--output", type=Path, default=app_dir() / "output",
                   help="output folder (default: ./output next to the .exe)")
    p.add_argument("--res", choices=["720p", "1080p"], default="1080p",
                   help="output size: 720p=720x1280 (default, light) or 1080p=1080x1920")
    p.add_argument("--clip-length", type=int, default=179, help="seconds per clip (default 179)")
    p.add_argument("--layout", choices=["zoom", "fill", "fit"], default="zoom")
    p.add_argument("--headline", default="", help="top text (default: video title)")
    p.add_argument("--clip-titles",
                   help='per-clip titles, comma-separated: "Intro,Part 2,Outro". '
                        'Blank entries fall back to the video title.')
    p.add_argument("--cuts",
                   help='custom cut ranges, comma-separated: "1:30-4:45,10:00-15:30" '
                        '(MM:SS, HH:MM:SS or plain seconds). Overrides --clip-length.')
    p.add_argument("--language", choices=["en", "om"], help="default: auto")
    p.add_argument("--no-subs", action="store_true")
    p.add_argument("--skip-start", type=float, default=0)
    p.add_argument("--skip-end", type=float, default=0)
    p.add_argument("--min-length", type=float, default=0,
                   help="skip a final clip shorter than this many seconds (default 0 = keep)")
    p.add_argument("--threads", type=int, default=2, help="CPU threads for FFmpeg (default 2)")
    p.add_argument("--preset", default="veryfast",
                   choices=["ultrafast", "superfast", "veryfast", "faster", "fast", "medium"],
                   help="x264 speed preset (default veryfast; superfast is lighter)")
    p.add_argument("--crf", type=int, default=21, help="quality, lower = better (default 23)")
    p.add_argument("--fps", type=int, default=30, help="output fps, 0 = source fps")
    p.add_argument("--blur", type=float, default=40, help="background blur strength (default 40)")
    p.add_argument("--darken", type=float, default=0.15, help="background darkening 0-1")
    p.add_argument("--delete-source", action="store_true",
                   help="delete the cached downloaded video afterwards (default: keep it "
                        "so the same video is never downloaded twice)")
    return p.parse_args()


def run(args: argparse.Namespace) -> int:
    ffmpeg, ffprobe = require_ffmpeg()
    tmp = app_dir() / "temp"
    downloaded = False

    if args.file:
        src, title = args.file, args.file.stem
        if not src.is_file():
            raise ProcessingError(f"File not found: {src}")
    else:
        print("[1/2] Downloading (to disk)...")
        max_h = 1080 if args.res == "1080p" else 720
        src, title = download_video(args.url, tmp, max_h, ffmpeg.parent)
        downloaded = True

    out_dir = args.output / slugify(title)
    print(f"[2/2] Rendering {args.res} clips -> {out_dir}")
    try:
        from processor import parse_cuts
        cuts = parse_cuts(args.cuts) if args.cuts else None
    except ValueError as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1
    try:
        clips = make_clips(ffmpeg, ffprobe, src, out_dir, clip_length=args.clip_length,
                           min_length=args.min_length, res=args.res, fps=args.fps,
                           blur=args.blur, darken=args.darken, threads=args.threads,
                           preset=args.preset, crf=args.crf,
                           layout=args.layout, sub_language=args.language, headline=args.headline or title,
                           subtitles=not args.no_subs, url=args.url or "",
                           skip_start=args.skip_start, skip_end=args.skip_end,
                           cuts=cuts,
                           clip_titles=[t.strip() for t in args.clip_titles.split(",")] if args.clip_titles else None)
    finally:
        if downloaded and args.delete_source:
            src.unlink(missing_ok=True)
            print("Removed temporary source file.")
        elif downloaded:
            print(f"Source kept for re-use: {src}")
    print(f"Done: {len(clips)} clip(s) saved in {out_dir}")
    return 0


def main() -> int:
    args = parse_args()
    interactive = not args.url and not args.file     # e.g. exe was double-clicked
    if interactive:
        args.url = input("Paste a YouTube URL: ").strip()
    code = 0
    try:
        code = run(args)
    except (ToolMissing, DownloadFailed, ProcessingError, Cancelled) as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        code = 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        code = 130
    if interactive and is_frozen():
        input("\nPress Enter to close...")
    return code


if __name__ == "__main__":
    sys.exit(main())
