# YTClipper — Architecture & Developer Reference

This document explains every file, the data flow end-to-end, and the key design decisions. It is written so that an AI assistant with no prior context can pick up the project and work on it accurately.

---

## What the app does

1. Takes a YouTube URL (or a local video file).
2. Downloads the video once and caches it.
3. Trims the intro and outro using SponsorBlock data (or manual skip values).
4. Splits the remaining video into ~179-second segments.
5. For each segment: transcribes speech with Whisper, produces word-level timestamps, renders the clip as a 9:16 vertical video with a blurred background and karaoke-style subtitles burned in.
6. Optionally mixes in a user-recorded commentary track.

Target platform: Windows. Python 3.10+. Everything runs on CPU; no GPU required.

---

## Repository layout

```
YTClipper/
├── gui.py                  # Tkinter desktop app (entry point for end users)
├── cli.py                  # Command-line entry point
├── downloader.py           # yt-dlp wrapper + download cache
├── processor.py            # Orchestration: plan clips → transcribe → render
├── subtitler.py            # Whisper wrapper + ASS subtitle builder
├── commentary.py           # Mix user voice/face-cam into finished clips
├── paths.py                # Path helpers that work frozen (PyInstaller) and unfrozen
├── requirements.txt        # pip dependencies
├── build_exe.bat           # One-command PyInstaller build script
├── fonts/
│   ├── Montserrat-ExtraBold.ttf
│   ├── NotoSansEthiopic-ExtraBold.ttf   # used for headlines with Ge'ez script
│   └── OFL.txt
└── ARCHITECTURE.md         # this file
```

Runtime directories (git-ignored):

```
temp/                       # cached source downloads  (<video-id>.1080p.mkv)
output/<video-title>/       # finished clips (clip_001.mp4 … clip_NNN.mp4)
  commentary/               # user drops recordings here (clip_001.m4a etc.)
  final/                    # commentary-mixed output
```

---

## Module responsibilities

### `gui.py`
Tkinter window. Collects user input (URL, quality, language, layout, headline, skip values). Runs the job on a background thread (`_work`) and updates the UI via a `queue.Queue`. Does not contain any video logic — it calls into `downloader.py` and `processor.py`.

Key state:
- `self.stop_flag` — set to `True` when the user clicks Stop; passed as `should_stop` lambda into every long-running function.
- `self.look` — dict of rendering options assembled from the UI controls at job start.

Language mapping (UI string → Whisper code):
```python
{"english": "en", "oromo": "om", "arabic": "ar",
 "french": "fr", "spanish": "es", "portuguese": "pt",
 "swahili": "sw", "somali": "so"}
# "auto" → None (Whisper detects)
```

### `cli.py`
`argparse`-based CLI. Accepts a URL positionally or `--file` for a local path. Thin wrapper around `downloader.download_video` + `processor.make_clips`. Downloaded source is kept by default (use `--delete-source` to remove it).

### `downloader.py`

**Cache logic**: before downloading, the function checks `workdir/` for `<video-id>.<height>p.mkv`. If found, it returns immediately without touching the network. The ID is extracted from the URL with a regex; a metadata-only yt-dlp call also resolves the title at this point.

**Download**: uses yt-dlp with format preference `avc1+m4a` (H.264 + AAC) for fast CPU decoding. Output template is `%(id)s.%(ext)s`, then renamed to `<id>.<height>p.mkv` after download.

**Cancellation**: `should_stop()` is checked inside the yt-dlp progress hook; raises `paths.Cancelled` which the GUI catches cleanly.

### `processor.py`

`make_clips(ffmpeg, ffprobe, src, out_dir, **opts)` is the main function. Steps:

1. **`probe_duration`** — calls `ffprobe -show_entries format=duration` to get the video length.
2. **`sponsorblock_trim`** — HTTP GET to `sponsor.ajay.app/api/skipSegments` for intro/outro segments. Falls back silently (404 means no one has tagged the video).
3. **`plan_clips`** — divides `(last - first)` seconds into `[(start, length), ...]` chunks. The last chunk is dropped if it is shorter than `min_length`.
4. **`load_model`** — loads the faster-whisper model once; reused across all clips.
5. Per-clip loop:
   - `transcribe(...)` → list of `Word(text, start, end)`.
   - `build_ass(...)` → writes `subs.ass` into the temp dir.
   - `render_clip(...)` → one FFmpeg call per clip.

**Language mapping**: Oromo (`om`) is not in Whisper's vocabulary; it is silently re-mapped to Somali (`so`) which shares significant vocabulary.

**Temp dir**: a `tempfile.TemporaryDirectory` holds `audio.wav`, `subs.ass`, and `fonts/` for the duration of one job. FFmpeg's working directory is set to this temp dir so `ass=subs.ass` resolves correctly.

### `subtitler.py`

**`load_model(size, threads, on_stage)`** — creates a `faster_whisper.WhisperModel` with `device="cpu"`, `compute_type="int8"`. A watcher thread shows download progress the first time the model is fetched.

Supported sizes and approximate download sizes:
| size | MB |
|------|----|
| tiny | 75 |
| base | 145 |
| small | 485 |
| medium | 1530 |

**`transcribe(ffmpeg, src, start, length, model, tmp, language, ...)`**:
1. Extracts a 16 kHz mono WAV (`audio.wav`) with FFmpeg: `-ss <start> -t <length> -ar 16000 -ac 1`.
2. Calls `model.transcribe(..., word_timestamps=True, vad_filter=True)`.
3. Returns `list[Word]` where each `Word` has `.text`, `.start` (seconds from clip start), `.end`.
4. If Whisper returns no word timing for a segment, the segment text is split evenly across its time span.

**`build_ass(words, headline, part, length, layout)`** — produces an ASS subtitle file for one clip.

ASS structure:
- **Style `Cap`** — Montserrat ExtraBold, size 100, white. Used for caption lines.
- **Style `Head`** — Montserrat ExtraBold, size 62, black text on white border. Used for headline + part number at top.
- **Progress bar** — `\p1` vector drawing, `\fscx0` → `\t(...\fscx100)` grows left-to-right over the clip duration.
- **Caption events** — one `Dialogue` event per word (not per line). The active word gets `\c&H00E5FF&` (yellow). The surrounding words stay white. Up to 3 words share a caption line, chosen by `_chunks()`.

**`_chunks(words)`**: groups words into lines of ≤3 words, breaking on pauses > 0.45 s, sentence-ending punctuation (`.?!።፧`), or > 16 characters.

**`_font(text)`**: replaces Ethiopic Unicode ranges `\u1200-\u139f` and `\u2d80-\u2ddf` with an inline `{\fnNoto Sans Ethiopic ExtraBold}...\fn{Montserrat ExtraBold}` override. This handles video titles or headlines that contain Ge'ez script without needing a separate subtitle track.

**Canvas**: `PlayResX=1080`, `PlayResY=1920`. Caption Y position is layout-dependent:
```python
CAPTION_Y = {"zoom": 1360, "fill": 1360, "fit": 1400}
```

### `commentary.py`

`add_commentary(ffmpeg, ffprobe, folder, on_stage)`:
- Looks for `folder/commentary/clip_NNN.<ext>` recordings paired with `folder/clip_NNN.mp4`.
- Audio-only recordings: sidechain-compressed mix — user voice ducks original audio.
- Video recordings (face-cam): overlaid in the top-right corner at 1/3 clip width; same audio treatment.
- Output: `folder/final/clip_NNN.mp4`.

### `paths.py`

Provides `app_dir()`, `resource_path()`, `find_tool()`, `require_ffmpeg()`.

- `app_dir()` returns the directory of the .exe when frozen (PyInstaller), or `cwd()` when running as a script.
- `resource_path(rel)` returns the path to a bundled asset, using `sys._MEIPASS` when frozen.
- `find_tool(name)` checks app dir, resource dir, script dir, then `PATH`.

---

## Data flow diagram

```
User input (URL or file)
        │
        ▼
downloader.download_video()
  ├─ cache hit → return temp/<id>.mkv immediately
  └─ cache miss → yt-dlp download → temp/<id>.mkv
        │
        ▼
processor.make_clips()
  ├─ ffprobe → duration
  ├─ SponsorBlock API → trim first/last
  ├─ plan_clips() → [(start, length), ...]
  ├─ subtitler.load_model() → WhisperModel (once)
  └─ for each clip:
       ├─ subtitler.transcribe()
       │    ├─ ffmpeg → audio.wav (16kHz mono)
       │    └─ WhisperModel.transcribe() → [Word, ...]
       ├─ subtitler.build_ass() → subs.ass
       └─ processor.render_clip()
            └─ ffmpeg -filter_complex "blur bg + overlay fg + ass subs"
                      → output/clip_NNN.mp4
        │
        ▼
(optional) commentary.add_commentary()
  └─ ffmpeg sidechain mix → output/final/clip_NNN.mp4
```

---

## FFmpeg filter graph

Built by `processor.build_filter_graph(out_w, out_h, fps, blur, darken, layout)`.

**zoom layout (default)**:
```
[0:v] fps=30, setsar=1, split=2 [b][f]
[b] scale down → boxblur → scale up → darken [bg]
[f] crop to square → scale to output width [fg]
[bg][fg] overlay center, ass=subs.ass:fontsdir=fonts, format=yuv420p [v]
```

**fill layout**: single-pass `scale + crop + ass`. No background layer.

**fit layout**: same as zoom but no square crop on the foreground; the whole original frame is scaled down and placed on the blurred background.

Audio: `loudnorm=I=-14:TP=-1.5:LRA=11` → AAC 160k 48 kHz.

---

## ASS subtitle format details

ASS (Advanced SubStation Alpha) allows per-character colour and timing. YTClipper uses it for the karaoke effect.

Each word gets its own `Dialogue` line:
```
Dialogue: 1,0:00:02.40,0:00:03.10,Cap,,0,0,0,,{\pos(540,1360)}WHITE_WORD {\c&H00E5FF&}YELLOW_WORD{\c&HFFFFFF&} WHITE_WORD
```

- `\pos(540,1360)` — centred horizontally, fixed Y.
- The active word is wrapped in `\c&H00E5FF&` (yellow) ... `\c&HFFFFFF&` (reset to white).
- The first word in a new group gets a pop-in scale animation: `\fscx80\fscy80\t(0,90,\fscx100\fscy100)`.
- Timestamps use centisecond precision: `H:MM:SS.cc`.

---

## Dependencies

| Package | Version | Purpose |
|---------|---------|---------|
| yt-dlp | ≥2024.8.6 | YouTube download |
| faster-whisper | 1.2.1 | Speech transcription (CTranslate2 backend) |
| av | 13.1.0 | Audio decoding (used internally by faster-whisper) |

Python stdlib only otherwise. No torch, no transformers, no GPU dependencies.

FFmpeg (external binary): video splitting, audio extraction, filter graph rendering.

---

## Known limitations

- **Whisper base/small hallucinate on non-English audio** — the model outputs plausible-sounding English instead of the actual language for languages with low training representation. `medium` is more reliable for non-English but takes longer. For fully accurate non-English transcription a language-specific fine-tuned model would be needed.
- **Word timestamps from Whisper are approximate** — gaps between words are padded heuristically. Segments with no word-level data fall back to even time splits.
- **No GPU path** — `compute_type="int8"` on CPU is fast enough for the base model (~30-60 s per 3-min clip on a mid-range machine), but `medium` can be slow.
- **SponsorBlock is crowd-sourced** — intro/outro data may be missing for new or obscure videos.

---

## How to extend

**Add a new layout**: add an entry to `CAPTION_Y` and `RESOLUTIONS` in `subtitler.py`/`processor.py`, then add the filter-graph branch in `build_filter_graph`.

**Add a new language**: add it to the GUI `values=` list in `gui.py` and the mapping dict in `gui.py`'s `start()` method. If Whisper does not support it natively, add a fallback in the `LANG_MAP` dict in `processor.py`.

**Swap the speech model**: change `sub_model` default in `cli.py` and `gui.py`. Any model name accepted by `faster_whisper.WhisperModel()` works, including local paths.

**Change clip length**: `--clip-length` on CLI, or `clip_len` in the GUI. The 179-second default stays inside YouTube Shorts' 3-minute limit; `processor.make_clips` enforces this automatically.
