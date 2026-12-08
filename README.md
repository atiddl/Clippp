# YTClipper

Split any YouTube video into vertical 9:16 clips — with a blurred background — straight from a simple desktop app.

![screenshot placeholder](https://i.imgur.com/placeholder.png)

---

## Install on any Windows PC (the simple way)

You need **Python 3.10+** and **FFmpeg** on your machine. Follow these four steps — you only do this once.

### Step 1 — Install Python
Download and install from https://www.python.org/downloads/  
**Important:** tick "Add Python to PATH" during setup.

### Step 2 — Install FFmpeg
Open **PowerShell** (search it in the Start menu) and run:
```
winget install --id Gyan.FFmpeg -e
```
Close and reopen PowerShell after it finishes so the PATH update takes effect.

### Step 3 — Get the app
```
git clone https://github.com/atiddl/Clippp.git
cd Clippp
pip install -r requirements.txt
```
No git? Click the green **Code → Download ZIP** button on this page, extract it, then open a terminal inside the folder and run `pip install -r requirements.txt`.

### Step 4 — Run it
```
python gui.py
```
A window opens. Paste a YouTube URL, pick your quality, and press **Start**.  
Clips land in `Videos\YTClipper\<video title>\` on your computer.

---

## Usage tips

| Option | Default | What it does |
|---|---|---|
| Quality | 720p | 720p = faster/smaller, 1080p = sharper |
| Seconds per clip | 180 | How long each clip is (3 min by default) |
| Output folder | `~/Videos/YTClipper` | Where the clips are saved |
| "Use a local video file" button | — | Skip the download, clip a file you already have |
| Stop button | — | Cancels cleanly mid-way |
| "Open output folder" button | — | Opens the folder when done |

---

## Run from the command line (optional)

```
python cli.py "https://www.youtube.com/watch?v=VIDEO_ID"
python cli.py "URL" --res 1080p --clip-length 60
python cli.py --file myvideo.mp4
```

Full options: `python cli.py --help`

---

## Build a standalone .exe (Windows)

Bundle everything into a single `.exe` so users need nothing installed:

```
pip install pyinstaller
pyinstaller --onefile --noconsole --name YTClipper --collect-all yt_dlp gui.py
```

Copy `ffmpeg.exe` and `ffprobe.exe` into the same folder as the produced `dist\YTClipper.exe`.  
Ship that folder — users just double-click `YTClipper.exe`.

> To bundle FFmpeg inside the .exe too (adds ~230 MB):
> ```
> pyinstaller --onefile --noconsole --name YTClipper --collect-all yt_dlp ^
>   --add-binary "ffmpeg.exe;." --add-binary "ffprobe.exe;." gui.py
> ```
