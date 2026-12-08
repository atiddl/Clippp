"""downloader.py - fetch a YouTube video with yt-dlp."""
from __future__ import annotations

import re
from pathlib import Path

import yt_dlp
from yt_dlp.utils import DownloadError

YOUTUBE_RE = re.compile(
    r"^(https?://)?(www\.|m\.|music\.)?"
    r"(youtube\.com/(watch\?|shorts/|live/|embed/)|youtu\.be/)",
    re.IGNORECASE,
)


class DownloadFailed(RuntimeError):
    """Raised when the URL is invalid or the download fails."""


def validate_url(url: str) -> str:
    url = url.strip()
    if not YOUTUBE_RE.match(url):
        raise DownloadFailed(f"Not a recognised YouTube URL: {url!r}")
    if not url.startswith("http"):
        url = "https://" + url
    return url


def download_video(url: str, workdir: Path, max_height: int = 1080) -> tuple[Path, str]:
    """Download best video+audio into `workdir`.

    Returns (path_to_file, video_title).
    """
    url = validate_url(url)
    workdir.mkdir(parents=True, exist_ok=True)

    def hook(d):
        if d["status"] == "downloading":
            pct = d.get("_percent_str", "").strip()
            speed = d.get("_speed_str", "").strip()
            print(f"\r  downloading {pct} {speed}   ", end="", flush=True)
        elif d["status"] == "finished":
            print("\r  download finished, merging...            ")

    # Best video up to max_height + best audio; fall back to best single file.
    fmt = (
        f"bv*[height<={max_height}]+ba/b[height<={max_height}]/bv*+ba/b"
        if max_height
        else "bv*+ba/b"
    )
    opts = {
        "format": fmt,
        "outtmpl": str(workdir / "source.%(ext)s"),
        "merge_output_format": "mkv",  # mkv accepts any codec combo (vp9/av1 + opus)
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [hook],
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except DownloadError as exc:
        raise DownloadFailed(f"yt-dlp could not download the video: {exc}") from exc

    path = None
    if info.get("requested_downloads"):
        path = Path(info["requested_downloads"][0]["filepath"])
    if path is None or not path.exists():
        candidates = sorted(workdir.glob("source.*"))
        if not candidates:
            raise DownloadFailed("Download finished but no file was found.")
        path = candidates[0]
    return path, info.get("title", "video")
