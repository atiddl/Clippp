#!/usr/bin/env python3
"""cli.py - YouTube -> 9:16 blurred-background 3-minute clips."""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

from downloader import DownloadFailed, download_video
from processor import ProcessingError, check_ffmpeg, make_clips


def slugify(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")[:60] or "video"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Split a YouTube video into vertical 9:16 clips "
                                            "with a blurred-background layout.")
    p.add_argument("url", help="YouTube URL")
    p.add_argument("-o", "--output", type=Path, default=Path("clips"), help="output root folder")
    p.add_argument("--workdir", type=Path, default=Path(".clipper_tmp"),
                   help="where the full-length download is stored")
    p.add_argument("--clip-length", type=int, default=180, help="seconds per clip (default 180)")
    p.add_argument("--min-length", type=float, default=0,
                   help="drop a final clip shorter than this many seconds (default 0 = keep it)")
    p.add_argument("--fps", type=int, default=30, help="output fps; 0 = keep source fps")
    p.add_argument("--max-height", type=int, default=1080, help="max source height to download")
    p.add_argument("--blur", type=float, default=40, help="background blur sigma (default 40)")
    p.add_argument("--darken", type=float, default=0.15, help="background darkening 0-1 (default 0.15)")
    p.add_argument("--crf", type=int, default=20, help="x264 quality, lower = better (default 20)")
    p.add_argument("--preset", default="veryfast", help="x264 preset (default veryfast)")
    p.add_argument("--cleanup", action="store_true", help="delete the full-length download when done")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    try:
        check_ffmpeg()
        print("[1/2] Downloading...")
        src, title = download_video(args.url, args.workdir, args.max_height)
        out_dir = args.output / slugify(title)
        print(f"[2/2] Rendering 1080x1920 clips -> {out_dir}")
        clips = make_clips(src, out_dir, args.clip_length, args.min_length,
                           args.fps, args.blur, args.darken, args.crf, args.preset)
    except (DownloadFailed, ProcessingError) as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130

    if args.cleanup:
        shutil.rmtree(args.workdir, ignore_errors=True)
        print("Removed temporary download.")
    print(f"Done: {len(clips)} clip(s) in {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
