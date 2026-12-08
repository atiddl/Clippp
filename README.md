# YouTube -> Vertical 9:16 Clipper

Downloads a YouTube video, lays the 16:9 footage over a blurred, zoomed copy of itself
(1080x1920) and cuts it into 180-second clips: `clip_001.mp4`, `clip_002.mp4`, ...

## Setup
1. Python 3.9+
2. FFmpeg (must include `ffprobe`):
   - Windows: `winget install Gyan.FFmpeg`
   - macOS: `brew install ffmpeg`
   - Ubuntu/Debian: `sudo apt install ffmpeg`
3. `pip install -r requirements.txt`

## Usage
    python cli.py "https://www.youtube.com/watch?v=VIDEO_ID"
    python cli.py URL -o out --min-length 60 --cleanup
    python cli.py URL --clip-length 90 --fps 0 --blur 60

| Flag | Meaning |
|---|---|
| `--clip-length N` | seconds per clip (default 180) |
| `--min-length N` | drop the final clip if shorter than N s (default 0 = keep it) |
| `--fps N` | output fps (default 30, 0 = source) |
| `--blur`, `--darken` | background look |
| `--max-height N` | cap download resolution (default 1080) |
| `--cleanup` | delete the full-length download afterwards |

Output goes to `clips/<video_title>/`.

## The filter_complex
    [0:v]fps=30,setsar=1,split=2[bg_in][fg_in];
    [bg_in]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,
           gblur=sigma=10:steps=2,scale=1080:1920,eq=brightness=-0.150[bg];
    [fg_in]scale=1080:-2[fg];
    [bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]
