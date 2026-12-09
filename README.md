# YTClipper

Split any YouTube video into vertical 9:16 clips — blurred background, karaoke-style subtitles — straight from a simple desktop app.

---

## Install (Windows, one-time setup)

### 1 — Python 3.10+
Download from https://www.python.org/downloads/  
**Tick "Add Python to PATH"** during setup.

### 2 — FFmpeg
```powershell
winget install --id Gyan.FFmpeg -e
```
Reopen your terminal after it finishes.

### 3 — Clone and install dependencies
```powershell
git clone https://github.com/atiddl/Clippp.git
cd Clippp
pip install -r requirements.txt
```
No git? Use **Code → Download ZIP**, extract, then run the `pip install` from inside the folder.

> First run downloads the Whisper speech model (~145 MB for `base`).

### 4 — Launch
```powershell
python gui.py
```

---

## GUI options

| Option | Default | What it does |
|---|---|---|
| Quality | 1080p | 720p = faster/smaller |
| Seconds per clip | 179 | Stays inside the YouTube Shorts 3-min limit |
| Output folder | `./output` | Created next to the script |
| Add subtitles | on | Burns karaoke captions into every clip |
| Model | base | `tiny` fastest, `medium` most accurate |
| Language | auto | Force a language if auto-detect is wrong |
| Layout | zoom | `zoom` square crop on blur, `fill` full-screen crop, `fit` whole frame on blur |
| Headline | video title | Top text shown on every clip |
| Skip start / end | 0 | Manual intro/outro trim in seconds |
| Use local file | — | Clip a file you already have instead of downloading |
| Stop | — | Cancels mid-job cleanly |

---

## CLI

```powershell
python cli.py "https://youtu.be/VIDEO_ID"
python cli.py "URL" --res 1080p --clip-length 60 --language en
python cli.py --file myvideo.mp4 --no-subs
```

```
python cli.py --help
```

---

## Build a standalone .exe

```powershell
build_exe.bat
```

Produces `dist\YTClipper.exe`. Copy `ffmpeg.exe` and `ffprobe.exe` next to it and ship that folder.

To bundle FFmpeg inside the exe (adds ~460 MB):
```powershell
pyinstaller --onefile --noconsole --name YTClipper ^
  --collect-all yt_dlp --collect-all faster_whisper --add-data "fonts;fonts" ^
  --add-binary "ffmpeg.exe;." --add-binary "ffprobe.exe;." cli.py
```

---

## Add your own commentary

1. Run the app and generate clips normally.
2. Watch a clip and record your voice (or face-cam) while it plays. Save the recording as `commentary/clip_001.m4a` inside the clips folder (match the clip number).
3. Click **"Add my commentary"** in the app. The mixed output lands in a `final/` subfolder.

Face-cam recordings (`.mp4`, `.mov`) get overlaid in the top-right corner. Audio-only recordings (`.m4a`, `.mp3`, `.wav`) are mixed in with sidechain compression so your voice ducks the original audio.

---

## Downloaded video cache

Videos are saved to `temp/<video-id>.1080p.mkv` after the first download. Running the same URL again skips the download entirely. Delete the file in `temp/` manually if you want to re-download a fresh copy.
