# YTClipper - YouTube -> vertical 9:16 clips (low-RAM)

    python cli.py "https://www.youtube.com/watch?v=VIDEO_ID"
    python cli.py URL --res 1080p --threads 4 --min-length 60
    python cli.py --file myvideo.mp4            # skip the download

Clips land in `output/<video title>/clip_001.mp4 ...` (next to the .exe, or the current folder).
The temporary download is deleted afterwards unless you pass `--keep-source`.

## Run from Python
1. `pip install -r requirements.txt`
2. FFmpeg + ffprobe on PATH, or `ffmpeg.exe`/`ffprobe.exe` in the project folder.

## Build the Windows .exe
Run these on **Windows** (PyInstaller builds for the OS it runs on):

    python -m venv .venv
    .venv\Scripts\activate
    pip install -r requirements.txt pyinstaller
    pyinstaller --onefile --name YTClipper --collect-all yt_dlp cli.py

(or just double-click `build_exe.bat`). Result: `dist\YTClipper.exe`.
Copy `ffmpeg.exe` and `ffprobe.exe` into the same folder as the .exe.

Optional - bundle FFmpeg inside the .exe (adds ~100 MB, slower start):

    pyinstaller --onefile --name YTClipper --collect-all yt_dlp --add-binary "ffmpeg.exe;." --add-binary "ffprobe.exe;." cli.py

Faster start-up alternative: replace `--onefile` with `--onedir` and ship the whole `dist\YTClipper` folder.
