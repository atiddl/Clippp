"""paths.py - location helpers that work both as a script and as a PyInstaller .exe."""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


class ToolMissing(RuntimeError):
    pass


class Cancelled(RuntimeError):
    """The user pressed Stop."""


def is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def app_dir() -> Path:
    """Folder next to the .exe when frozen, otherwise the current working directory."""
    return Path(sys.executable).resolve().parent if is_frozen() else Path.cwd()


def resource_path(rel: str = ".") -> Path:
    """Path to a bundled asset (PyInstaller unpacks --add-binary files to sys._MEIPASS)."""
    base = getattr(sys, "_MEIPASS", None)
    return (Path(base) if base else Path(__file__).resolve().parent) / rel


def find_tool(name: str) -> Path | None:
    exe = f"{name}.exe" if os.name == "nt" else name
    for folder in (app_dir(), resource_path("."), Path(__file__).resolve().parent):
        candidate = folder / exe
        if candidate.is_file():
            return candidate
    found = shutil.which(name)
    return Path(found) if found else None


def require_ffmpeg() -> tuple[Path, Path]:
    ffmpeg, ffprobe = find_tool("ffmpeg"), find_tool("ffprobe")
    missing = [n for n, p in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if p is None]
    if missing:
        raise ToolMissing(
            f"Could not find {' and '.join(m + '.exe' for m in missing)}.\n\n"
            "FFmpeg is required. Fix it in one of two ways:\n"
            f"  1. Put ffmpeg.exe and ffprobe.exe in this folder:\n       {app_dir()}\n"
            "  2. Or install FFmpeg and add it to PATH (Windows: winget install Gyan.FFmpeg).\n\n"
            "Free Windows builds: https://www.gyan.dev/ffmpeg/builds/ "
            "(download 'release essentials', open the bin folder)."
        )
    return ffmpeg, ffprobe  # type: ignore[return-value]
