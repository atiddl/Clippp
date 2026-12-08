"""downloader.py - fetch a YouTube video to disk with yt-dlp (nothing is held in RAM)."""
from __future__ import annotations

import re
from pathlib import Path

YOUTUBE_RE = re.compile(
    r"^(https?://)?(www\.|m\.|music\.)?"
    r"(youtube\.com/(watch\?|shorts/|live/|embed/)|youtu\.be/)",
    re.IGNORECASE,
)


class DownloadFailed(RuntimeError):
    pass


def validate_url(url: str) -> str:
    url = url.strip().strip('"')
    if not YOUTUBE_RE.match(url):
        raise DownloadFailed(f"Not a recognised YouTube URL: {url!r}")
    return url if url.startswith("http") else "https://" + url


def download_video(url: str, workdir: Path, max_height: int = 720,
                   ffmpeg_dir: Path | None = None) -> tuple[Path, str]:
    """Download best video+audio (capped at max_height) into `workdir`."""
    import yt_dlp                                   # lazy: faster start, --file works without it
    from yt_dlp.utils import DownloadError

    url = validate_url(url)
    workdir.mkdir(parents=True, exist_ok=True)

    def hook(d):
        if d["status"] == "downloading":
            print(f"\r  downloading {d.get('_percent_str', '').strip()} "
                  f"{d.get('_speed_str', '').strip()}   ", end="", flush=True)
        elif d["status"] == "finished":
            print("\r  download finished, merging...                ")

    h = max_height
    # Prefer H.264 (avc1) + AAC: far cheaper to decode on a weak CPU than VP9/AV1.
    fmt = (f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/"
           f"b[height<={h}]/bv*+ba/b")
    opts = {
        "format": fmt,
        "outtmpl": str(workdir / "source.%(ext)s"),
        "merge_output_format": "mkv",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 5,
        "progress_hooks": [hook],
    }
    if ffmpeg_dir:
        opts["ffmpeg_location"] = str(ffmpeg_dir)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except DownloadError as exc:
        raise DownloadFailed(f"yt-dlp could not download the video: {exc}") from exc

    path = None
    if info.get("requested_downloads"):
        path = Path(info["requested_downloads"][0]["filepath"])
    if path is None or not path.exists():
        found = sorted(workdir.glob("source.*"))
        if not found:
            raise DownloadFailed("Download finished but no file was found.")
        path = found[0]
    return path, info.get("title", "video")
