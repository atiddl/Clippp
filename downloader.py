"""downloader.py - fetch a YouTube video to disk with yt-dlp (nothing is held in RAM).

Downloaded videos are cached in the work dir as <id>.<height>p.mkv and are
re-used on later runs of the same URL instead of downloading again.
"""
from __future__ import annotations

import re
from pathlib import Path

from paths import Cancelled

YOUTUBE_RE = re.compile(
    r"^(https?://)?(www\.|m\.|music\.)?"
    r"(youtube\.com/(watch\?|shorts/|live/|embed/)|youtu\.be/)",
    re.IGNORECASE,
)


class DownloadFailed(RuntimeError):
    pass


def _video_id_from_url(url: str) -> str | None:
    m = (re.search(r"[?&]v=([\w-]{11})", url)
         or re.search(r"youtu\.be/([\w-]{11})", url)
         or re.search(r"(?:shorts|live|embed)/([\w-]{11})", url))
    return m.group(1) if m else None


def _cached_file(workdir: Path, video_id: str, max_height: int) -> Path | None:
    """Return an already-downloaded copy of this exact video, if present."""
    exact = list(workdir.glob(f"{video_id}.{max_height}p.mkv"))
    if exact:
        return exact[0]
    # any other height of the same video is still acceptable, though lower res
    other = sorted(workdir.glob(f"{video_id}.*p.mkv"))
    if other:
        return other[0]
    return None


def download_video(url: str, workdir: Path, max_height: int = 720,
                   ffmpeg_dir: Path | None = None,
                   on_status=None, should_stop=None) -> tuple[Path, str]:
    """Download best video+audio (capped at max_height) into `workdir`.

    If this video was already downloaded into `workdir`, it is returned
    from cache without touching the network (aside from a metadata lookup).

    on_status(text) receives human-readable progress lines;
    should_stop() returning True aborts the download (user pressed Stop).
    """
    import yt_dlp                                   # lazy: faster start, --file works without it
    from yt_dlp.utils import DownloadError

    url = validate_url(url)
    workdir.mkdir(parents=True, exist_ok=True)

    vid = _video_id_from_url(url)
    title = None

    # metadata-only lookup: cheap, gives us the ID even for odd URL forms
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True,
                               "noplaylist": True, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
        vid = vid or info.get("id")
        title = info.get("title")
    except Exception:
        pass                                          # offline/odd URL: fall through to download

    if vid:
        cached = _cached_file(workdir, vid, max_height)
        if cached:
            if on_status:
                on_status(f"already downloaded, using cache: {cached.name}")
            else:
                print(f"  already downloaded, using cache: {cached.name}")
            return cached, title or "video"

    def hook(d):
        if should_stop and should_stop():
            raise Cancelled("Stopped by user.")
        if d["status"] == "downloading":
            text = (f"downloading {d.get('_percent_str', '').strip()} "
                    f"{d.get('_speed_str', '').strip()}")
            if on_status:
                on_status(text)
            else:
                print(f"\r  {text}   ", end="", flush=True)
        elif d["status"] == "finished":
            if on_status:
                on_status("download finished, merging...")
            else:
                print("\r  download finished, merging...                ")

    h = max_height
    # Prefer H.264 (avc1) + AAC: far cheaper to decode on a weak CPU than VP9/AV1.
    fmt = (f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/"
           f"b[height<={h}]/bv*+ba/b")
    opts = {
        "format": fmt,
        "outtmpl": str(workdir / "%(id)s.%(ext)s"),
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
    except Cancelled:
        raise
    except DownloadError as exc:
        if should_stop and should_stop():
            raise Cancelled("Stopped by user.") from exc
        raise DownloadFailed(f"yt-dlp could not download the video: {exc}") from exc

    path = None
    if info.get("requested_downloads"):
        path = Path(info["requested_downloads"][0]["filepath"])
    if path is None or not path.exists():
        vid_now = vid or info.get("id")
        found = sorted(p for p in workdir.glob("*.mkv")
                       if not p.name.startswith("source.")
                       and (not vid_now or p.name.startswith(vid_now)))
        if not found:
            raise DownloadFailed("Download finished but no file was found.")
        path = found[-1]
    # normalise the name to <id>.<height>p.mkv so the cache lookup finds it
    vid = vid or info.get("id")
    if vid and not path.name.startswith(f"{vid}."):
        target = workdir / f"{vid}.{h}p.mkv"
        if not target.exists():
            path = path.rename(target)
        else:
            path = target
    return path, info.get("title", "video")


def validate_url(url: str) -> str:
    url = url.strip().strip('"')
    if not YOUTUBE_RE.match(url):
        raise DownloadFailed(f"Not a recognised YouTube URL: {url!r}")
    return url if url.startswith("http") else "https://" + url
