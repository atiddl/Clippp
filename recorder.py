"""recorder.py - Screen recorder window for YTClipper.

Captures a user-selected region of the screen to an MP4 file, then hands
the file straight to the YTClipper pipeline.

Architecture (mirrors ScreenToGif's approach, translated to Python):
  - A transparent Tkinter overlay lets the user drag a capture region.
  - A Timer-equivalent (threading.Event loop) ticks at `interval` ms.
  - Each tick grabs the region with mss (GDI-equivalent, same as BitBlt).
  - Frames go into a queue.Queue (BlockingCollection equivalent).
  - A consumer thread encodes frames into MP4 via av (PyAV).
  - Optional cursor overlay drawn with ctypes (mirrors DrawIconEx).

Settings exposed (mirrors ScreenToGif's settings panel):
  - FPS (frames per second, converted to interval ms)
  - Region: full screen, or drag-to-select
  - Show cursor: yes / no
  - Output path
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import queue
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import mss
import mss.tools
from PIL import Image, ImageDraw

# ── DPI awareness (must run BEFORE any Tk window is created) ────────────────

def enable_dpi_awareness() -> None:
    """Make this process DPI-aware so the screen is captured pixel-for-pixel.

    On a scaled display (125 %, 150 % ...) Windows gives a DPI-*unaware* process
    a bitmap-stretched, blurry copy of the screen, and Tk's region coordinates
    stop matching the real pixels. That alone makes text look soft no matter
    which encoder settings are used.

    If the host app creates its Tk root before importing this module, call
    enable_dpi_awareness() at the very top of that app's entry script instead.
    """
    if not hasattr(ctypes, "windll"):
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)      # per-monitor aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


enable_dpi_awareness()


# ── cursor capture via ctypes (mirrors GetCursorInfo + DrawIconEx) ──────────

class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

class _CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("flags",  ctypes.c_uint),
        ("hCursor", ctypes.c_void_p),
        ("ptScreenPos", _POINT),
    ]

_CURSOR_SHOWING = 0x00000001

def _get_cursor_pos() -> tuple[int, int] | None:
    """Return (x, y) screen position of the cursor if visible, else None."""
    ci = _CURSORINFO()
    ci.cbSize = ctypes.sizeof(_CURSORINFO)
    if ctypes.windll.user32.GetCursorInfo(ctypes.byref(ci)):
        if ci.flags & _CURSOR_SHOWING:
            return ci.ptScreenPos.x, ci.ptScreenPos.y
    return None


def _draw_cursor(data: bytes, width: int, height: int,
                 region_left: int, region_top: int) -> bytes:
    """Draw a simple arrow cursor onto a BGRA frame; returns BGRA bytes.

    Frames stay as raw BGRA bytes (no PIL round-trip) unless the cursor is
    actually inside the region, which keeps the capture loop fast.
    """
    pos = _get_cursor_pos()
    if pos is None:
        return data
    cx = pos[0] - region_left
    cy = pos[1] - region_top
    if cx < 0 or cy < 0 or cx >= width or cy >= height:
        return data
    img = Image.frombuffer("RGBA", (width, height), data, "raw", "BGRA", 0, 1)
    d = ImageDraw.Draw(img)
    arrow = [(cx, cy), (cx, cy + 16), (cx + 5, cy + 11), (cx + 10, cy + 20),
             (cx + 12, cy + 19), (cx + 7, cy + 10), (cx + 13, cy + 10)]
    d.polygon(arrow, fill=(255, 255, 255, 255), outline=(0, 0, 0, 255))
    return img.tobytes("raw", "BGRA")


# ── frame data ───────────────────────────────────────────────────────────────

@dataclass
class Frame:
    data: bytes               # raw BGRA pixels, width * height * 4 bytes
    timestamp: float          # seconds since recording started


# ── capture engine (mirrors BaseCapture + ImageCapture) ──────────────────────

class ScreenCapture:
    """Grabs frames from a screen region at a fixed interval."""

    def __init__(self, region: dict, fps: int, show_cursor: bool,
                 on_frame: Callable[[Frame], None],
                 on_error: Callable[[Exception], None]) -> None:
        self.region = region          # {"left": x, "top": y, "width": w, "height": h}
        self.fps = fps
        self.interval = 1.0 / fps
        self.show_cursor = show_cursor
        self.on_frame = on_frame
        self.on_error = on_error
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.frame_count = 0
        self._start_time = 0.0

    def start(self) -> None:
        self._stop_event.clear()
        self.frame_count = 0
        self._start_time = time.perf_counter()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=3)

    def _loop(self) -> None:
        with mss.mss() as sct:
            # ensure even dimensions for libx264 compatibility
            w = self.region["width"]  + (self.region["width"]  % 2)
            h = self.region["height"] + (self.region["height"] % 2)
            mon = {
                "left":   self.region["left"],
                "top":    self.region["top"],
                "width":  w,
                "height": h,
            }
            next_tick = time.perf_counter()
            while not self._stop_event.is_set():
                now = time.perf_counter()
                if now < next_tick:
                    time.sleep(max(0, next_tick - now - 0.001))
                    continue
                next_tick += self.interval
                if next_tick < now - self.interval:   # fell behind: resync, don't burst
                    next_tick = now + self.interval
                try:
                    raw = sct.grab(mon)
                    data = raw.bgra               # independent bytes copy, BGRA
                    if self.show_cursor:
                        data = _draw_cursor(data, w, h,
                                            self.region["left"], self.region["top"])
                    ts = time.perf_counter() - self._start_time
                    self.frame_count += 1
                    self.on_frame(Frame(data, ts))
                except Exception as exc:
                    self.on_error(exc)
                    break


# ── encoder (consumer thread → MP4 via FFmpeg) ───────────────────────────────

class VideoEncoder:
    """Receives BGRA frames from a queue and encodes them to MP4 via FFmpeg.

    Quality notes:
      * CRF is the real quality knob (lower = sharper). The preset only trades
        CPU for file size, so presets stay fast to avoid dropped frames.
      * yuv420p throws away 3/4 of the colour detail, which is what makes
        coloured / anti-aliased text look smeared. yuv444p keeps it all.
      * The RGB -> YUV conversion uses the BT.709 matrix with a sharp
        (lanczos, full-chroma) scaler and tags the file as BT.709, so colours
        and edges survive and players decode them correctly.
    """

    def __init__(self, output_path: Path, width: int, height: int,
                 fps: int, crf: int = 18, preset: str = "veryfast",
                 pix_fmt: str = "yuv420p") -> None:
        self.output_path = output_path
        self.width = width
        self.height = height
        self.fps = fps
        self.crf = crf
        self.preset = preset
        self.pix_fmt = pix_fmt
        self._queue: queue.Queue[Frame | None] = queue.Queue(maxsize=64)
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen | None = None
        self._error: Exception | None = None

    def start(self, ffmpeg: Path) -> None:
        self._error = None
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        # libx264 requires width and height divisible by 2 — round up on capture
        self.width  = self.width  + (self.width  % 2)
        self.height = self.height + (self.height % 2)
        # cap the frame buffer at ~512 MB (raw 1080p BGRA frame is ~8 MB)
        frame_bytes = self.width * self.height * 4
        self._queue = queue.Queue(
            maxsize=max(16, min(256, (512 * 1024 * 1024) // frame_bytes)))
        vf = ("scale=out_color_matrix=bt709:out_range=tv:"
              "flags=lanczos+accurate_rnd+full_chroma_int,"
              f"format={self.pix_fmt}")
        cmd = [
            str(ffmpeg), "-y", "-hide_banner", "-loglevel", "error",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-s", f"{self.width}x{self.height}",
            "-pix_fmt", "bgra",
            "-r", str(self.fps),
            "-i", "pipe:0",
            "-vf", vf,
            "-vcodec", "libx264", "-preset", self.preset, "-crf", str(self.crf),
            "-colorspace", "bt709", "-color_primaries", "bt709",
            "-color_trc", "bt709",
            "-movflags", "+faststart",
            str(self.output_path),
        ]
        self._stderr_buf: list[str] = []
        import tempfile as _tf
        self._errfile = open(_tf.mktemp(suffix=".txt"), "w")
        self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                      stdout=subprocess.DEVNULL,
                                      stderr=self._errfile)
        self._thread = threading.Thread(target=self._consume, daemon=True)
        self._thread.start()

    def _consume(self) -> None:
        # Frames are placed by timestamp, so the video keeps real-time speed
        # even if the machine can't hit the target FPS: gaps are filled by
        # holding the previous frame instead of the clip playing too fast.
        written = 0
        last: bytes | None = None
        try:
            while True:
                item = self._queue.get()
                if item is None:          # sentinel
                    break
                target = int(round(item.timestamp * self.fps))
                if target < written:      # this time slot is already filled
                    continue
                if last is not None:
                    for _ in range(target - written):
                        self._proc.stdin.write(last)
                self._proc.stdin.write(item.data)
                written = target + 1
                last = item.data
        except Exception as exc:
            self._error = exc
        finally:
            try:
                self._proc.stdin.close()
            except Exception:
                pass
            self._proc.wait()

    def add_frame(self, frame: Frame) -> None:
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            pass                          # drop frame if encoder is behind

    def stop(self) -> Path:
        self._queue.put(None)             # sentinel to end consumer
        if self._thread:
            self._thread.join(timeout=30)
        try:
            self._errfile.flush()
            self._errfile.close()
            errpath = self._errfile.name
            with open(errpath) as f:
                ffmpeg_err = f.read().strip()
            if ffmpeg_err:
                raise RuntimeError(f"FFmpeg error: {ffmpeg_err[:300]}")
        except RuntimeError:
            raise
        except Exception:
            pass
        if self._error:
            raise self._error
        if not self.output_path.exists() or self.output_path.stat().st_size < 1024:
            raise RuntimeError(
                f"Output file not created or empty: {self.output_path}")
        return self.output_path


# ── region selector (transparent draggable overlay) ─────────────────────────

class RegionSelector:
    """Full-screen transparent Tk overlay — drag to select capture region.

    Returns {"left": x, "top": y, "width": w, "height": h} or None if cancelled.
    Mirrors ScreenToGif's RegionSelection overlay window.
    """

    def __init__(self) -> None:
        self.result: dict | None = None

    def select(self, master=None) -> dict | None:
        import tkinter as tk

        if master is not None:
            root = tk.Toplevel(master)
        else:
            root = tk.Tk()

        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()

        root.geometry(f"{sw}x{sh}+0+0")
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.3)
        root.overrideredirect(True)
        root.configure(bg="black")
        root.lift()
        root.focus_force()

        canvas = tk.Canvas(root, cursor="crosshair", bg="grey15",
                           highlightthickness=0)
        canvas.place(x=0, y=0, width=sw, height=sh)
        canvas.create_text(sw // 2, 50,
                           text="Drag to select the recording area.  ESC to cancel.",
                           fill="white", font=("Segoe UI", 16))

        rect_id = None
        start: list[int] = [0, 0]

        def on_press(e):
            nonlocal rect_id
            start[0], start[1] = e.x, e.y
            if rect_id:
                canvas.delete(rect_id)
            rect_id = canvas.create_rectangle(e.x, e.y, e.x, e.y,
                                               outline="#00E5FF", width=2, fill="")

        def on_drag(e):
            if rect_id:
                canvas.coords(rect_id, start[0], start[1], e.x, e.y)

        def on_release(e):
            x1, y1 = min(start[0], e.x), min(start[1], e.y)
            x2, y2 = max(start[0], e.x), max(start[1], e.y)
            w, h = x2 - x1, y2 - y1
            if w > 10 and h > 10:
                self.result = {"left": x1, "top": y1, "width": w, "height": h}
            root.destroy()

        def on_escape(e):
            root.destroy()

        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_release)
        root.bind("<Escape>", on_escape)

        if master is not None:
            root.wait_window(root)
        else:
            root.mainloop()

        return self.result


# ── recorder window ──────────────────────────────────────────────────────────

class RecorderWindow:
    """Floating control bar shown during recording."""

    def __init__(self, region: dict, fps: int, show_cursor: bool,
                 output_path: Path, ffmpeg: Path,
                 on_done: Callable[[Path], None],
                 on_cancel: Callable[[], None],
                 master=None) -> None:
        self.region = region
        self.fps = fps
        self.show_cursor = show_cursor
        self.output_path = output_path
        self.ffmpeg = ffmpeg
        self.on_done = on_done
        self.on_cancel = on_cancel
        self._master = master

        self._capture: ScreenCapture | None = None
        self._encoder: VideoEncoder | None = None
        self._recording = False
        self._frame_count = 0
        self._start_time = 0.0
        self._error: str | None = None

    def show(self) -> None:
        import tkinter as tk

        BG       = "#1e1e1e"
        BTN_REC  = "#c0392b"   # red
        BTN_STOP = "#2ecc71"   # green
        BTN_CAN  = "#555555"   # grey
        FG       = "#ffffff"
        FG_DIM   = "#aaaaaa"
        FONT     = ("Segoe UI", 11)
        FONT_BIG = ("Segoe UI", 13, "bold")
        FONT_SML = ("Segoe UI", 9)

        self._root = tk.Toplevel(self._master) if self._master else tk.Tk()
        self._root.title("YTClipper — Screen Recorder")
        self._root.attributes("-topmost", True)
        self._root.resizable(False, False)
        self._root.configure(bg=BG)
        self._root.protocol("WM_DELETE_WINDOW", self._cancel)

        def label(parent, text, font=FONT, fg=FG, **kw):
            return tk.Label(parent, text=text, font=font, fg=fg, bg=BG, **kw)

        def btn(parent, text, color, cmd, state="normal"):
            b = tk.Button(parent, text=text, font=FONT_BIG,
                          bg=color, fg=FG, activebackground=color,
                          activeforeground=FG, relief="flat",
                          cursor="hand2", padx=16, pady=10,
                          state=state, command=cmd,
                          disabledforeground="#888888")
            return b

        pad = dict(padx=10, pady=5)

        # ── title bar ──────────────────────────────────────────────────
        tk.Frame(self._root, bg="#111111", height=4).pack(fill="x")
        label(self._root, "🎥  Screen Recorder", font=("Segoe UI", 14, "bold"),
              fg="#00E5FF").pack(anchor="w", padx=16, pady=(10, 2))

        # ── region info ────────────────────────────────────────────────
        reg_text = (f"Region  {self.region['width']} × {self.region['height']} px"
                    f"   at  ({self.region['left']}, {self.region['top']})")
        label(self._root, reg_text, font=FONT_SML, fg=FG_DIM).pack(
            anchor="w", padx=16, pady=(0, 8))

        tk.Frame(self._root, bg="#333333", height=1).pack(fill="x", padx=12)

        # ── settings row ───────────────────────────────────────────────
        row = tk.Frame(self._root, bg=BG)
        row.pack(fill="x", padx=16, pady=10)

        label(row, "FPS:").pack(side="left")
        self._fps_var = tk.StringVar(value=str(self.fps))
        fps_spin = tk.Spinbox(row, from_=1, to=60, textvariable=self._fps_var,
                              width=4, font=FONT, bg="#2d2d2d", fg=FG,
                              buttonbackground="#444", relief="flat",
                              insertbackground=FG)
        fps_spin.pack(side="left", padx=(4, 20))

        self._cursor_var = tk.BooleanVar(value=self.show_cursor)
        tk.Checkbutton(row, text="Show cursor", variable=self._cursor_var,
                       font=FONT, bg=BG, fg=FG, activebackground=BG,
                       activeforeground=FG, selectcolor="#444",
                       relief="flat").pack(side="left")

        # ── quality row ────────────────────────────────────────────────
        row2 = tk.Frame(self._root, bg=BG)
        row2.pack(fill="x", padx=16, pady=(0, 6))
        label(row2, "Quality:").pack(side="left")
        self._quality_var = tk.StringVar(value="High")
        # (label -> crf, preset, pix_fmt). Lower crf = sharper. Preset only
        # affects CPU/file size, so all stay fast to avoid dropped frames.
        # Very High uses 4:4:4 chroma = sharpest text (see VideoEncoder notes).
        self._quality_map = {
            "Low":       (30, "veryfast", "yuv420p"),
            "Medium":    (24, "veryfast", "yuv420p"),
            "High":      (17, "veryfast", "yuv420p"),
            "Very High": (10, "veryfast", "yuv444p"),
        }
        self._quality_hints = {
            "Low":       "Smallest file. Small text gets soft.",
            "Medium":    "Balanced. Normal text readable, fine text soft.",
            "High":      "Sharp text, plays everywhere (phones, browsers).",
            "Very High": "Sharpest text (4:4:4), big files. Open with VLC/mpv; "
                         "some phone / Windows players can't play it.",
        }
        for q in self._quality_map:
            tk.Radiobutton(row2, text=q, variable=self._quality_var, value=q,
                           font=("Segoe UI", 10), bg=BG, fg=FG,
                           activebackground=BG, activeforeground=FG,
                           selectcolor="#444", relief="flat").pack(
                side="left", padx=(8, 0))

        self._q_hint = tk.StringVar(value=self._quality_hints["High"])
        label(self._root, "", font=FONT_SML, fg=FG_DIM,
              textvariable=self._q_hint, wraplength=380, justify="left").pack(
            anchor="w", padx=16, pady=(0, 6))
        self._quality_var.trace_add(
            "write", lambda *_: self._q_hint.set(
                self._quality_hints.get(self._quality_var.get(), "")))

        # ── status ─────────────────────────────────────────────────────
        self._status_var = tk.StringVar(value="Ready to record")
        self._status_lbl = label(self._root, "", font=("Segoe UI", 12, "bold"),
                                 fg="#00E5FF")
        self._status_lbl.pack(anchor="w", padx=16, pady=(0, 8))
        self._status_lbl.config(textvariable=self._status_var)

        # ── buttons ────────────────────────────────────────────────────
        brow = tk.Frame(self._root, bg=BG)
        brow.pack(fill="x", padx=12, pady=(0, 14))

        self._rec_btn = btn(brow, "⏺  RECORD", BTN_REC, self._start_recording)
        self._rec_btn.pack(side="left", padx=4, fill="x", expand=True)

        self._stop_btn = btn(brow, "⏹  STOP", BTN_STOP, self._stop_recording,
                             state="disabled")
        self._stop_btn.pack(side="left", padx=4, fill="x", expand=True)

        btn(brow, "✕  Cancel", BTN_CAN, self._cancel).pack(
            side="left", padx=4, fill="x", expand=True)

        # centre on screen
        self._root.update_idletasks()
        w = self._root.winfo_width()
        h = self._root.winfo_height()
        sw = self._root.winfo_screenwidth()
        sh = self._root.winfo_screenheight()
        self._root.geometry(f"+{(sw - w) // 2}+{(sh - h) // 2}")

        self._root.after(500, self._tick)

    def _tick(self) -> None:
        if self._recording:
            elapsed = time.perf_counter() - self._start_time
            m, s = divmod(int(elapsed), 60)
            self._status_var.set(
                f"Recording  {m:02d}:{s:02d}  —  {self._frame_count} frames")
        try:
            self._root.after(500, self._tick)
        except Exception:
            pass

    def _start_recording(self) -> None:
        try:
            fps = int(self._fps_var.get())
        except ValueError:
            fps = self.fps
        self.fps = fps
        self.show_cursor = self._cursor_var.get()
        crf, preset, pix_fmt = self._quality_map.get(
            self._quality_var.get(), (17, "veryfast", "yuv420p"))

        self._encoder = VideoEncoder(self.output_path,
                                     self.region["width"], self.region["height"],
                                     self.fps, crf=crf, preset=preset,
                                     pix_fmt=pix_fmt)
        self._encoder.start(self.ffmpeg)

        frame_q: queue.Queue[Frame] = queue.Queue()

        def on_frame(fr: Frame) -> None:
            self._frame_count += 1
            self._encoder.add_frame(fr)

        def on_error(exc: Exception) -> None:
            self._error = str(exc)
            self._root.after(0, self._stop_recording)

        self._capture = ScreenCapture(
            self.region, self.fps, self.show_cursor, on_frame, on_error)
        self._capture.start()
        self._recording = True
        self._start_time = time.perf_counter()
        self._frame_count = 0

        self._rec_btn.configure(state="disabled", bg="#6b1a14")
        self._stop_btn.configure(state="normal", bg="#2ecc71")
        self._status_var.set("Recording  00:00  —  0 frames")

    def _stop_recording(self) -> None:
        if not self._recording:
            return
        self._recording = False
        self._rec_btn.configure(state="normal", bg="#c0392b")
        self._stop_btn.configure(state="disabled", bg="#1a5c3a")
        self._status_var.set("Saving…")
        self._root.update()

        def finish():
            try:
                self._capture.stop()
                path = self._encoder.stop()
                self._root.after(0, lambda: self._finish(path))
            except Exception as exc:
                self._root.after(0, lambda: self._fail(str(exc)))

        threading.Thread(target=finish, daemon=True).start()

    def _finish(self, path: Path) -> None:
        self._status_var.set(f"Saved: {path.name}")
        self._root.update()
        self.on_done(path)
        self._root.after(1500, self._root.destroy)

    def _fail(self, msg: str) -> None:
        self._status_var.set(f"❌ {msg[:80]}")
        self._rec_btn.configure(state="normal", bg="#c0392b")
        self._stop_btn.configure(state="disabled", bg="#1a5c3a")
        # print full error to console for debugging
        print(f"[Recorder error] {msg}")

    def _cancel(self) -> None:
        if self._recording:
            self._stop_recording()
        else:
            try:
                self._root.destroy()
            except Exception:
                pass
            self.on_cancel()


# ── public entry point ────────────────────────────────────────────────────────

def launch_recorder(ffmpeg: Path, output_dir: Path,
                    on_done: Callable[[Path], None],
                    on_cancel: Callable[[], None],
                    fps: int = 30,
                    show_cursor: bool = True,
                    master=None) -> None:
    """
    Open the region selector, then show the recorder control bar.
    When recording stops, calls on_done(path_to_mp4).
    If the user cancels at any point, calls on_cancel().

    Pass master=root when calling from inside a Tk app so Toplevel is used
    instead of a conflicting second Tk() root.
    """
    selector = RegionSelector()
    region = selector.select(master=master)
    if region is None:
        on_cancel()
        return

    output_path = output_dir / f"recording_{int(time.time())}.mp4"
    output_dir.mkdir(parents=True, exist_ok=True)

    win = RecorderWindow(
        region=region,
        fps=fps,
        show_cursor=show_cursor,
        output_path=output_path,
        ffmpeg=ffmpeg,
        on_done=on_done,
        on_cancel=on_cancel,
        master=master,
    )
    win.show()
