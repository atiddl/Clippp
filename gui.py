#!/usr/bin/env python3
"""gui.py - YTClipper simple desktop UI: paste a YouTube URL, press Start."""
from __future__ import annotations

import os
import queue
import re
import threading
import webbrowser
from pathlib import Path
from tkinter import BOTH, END, LEFT, RIGHT, X, StringVar, Text, filedialog, ttk

from cli import slugify
from commentary import add_commentary
from downloader import DownloadFailed, download_video
from paths import Cancelled, ToolMissing, require_ffmpeg
from processor import ProcessingError, make_clips

APP_NAME = "YTClipper"


def default_output_dir() -> Path:
    videos = Path.home() / "Videos"
    base = videos if videos.is_dir() else Path.home()
    return base / "YTClipper"


class App:
    def __init__(self, root) -> None:
        self.root = root
        root.title(APP_NAME)
        root.minsize(560, 420)
        root.geometry("700x480")

        self.q: queue.Queue = queue.Queue()
        self.stop_flag = False
        self.worker: threading.Thread | None = None
        self.last_out_dir: Path | None = None

        outer = ttk.Frame(root, padding=16)
        outer.pack(fill=BOTH, expand=True)

        ttk.Label(outer, text="Paste a YouTube URL and press Start.",
                 font=("Segoe UI", 13, "bold")).pack(anchor="w")

        urlrow = ttk.Frame(outer)
        urlrow.pack(fill=X, pady=(12, 4))
        ttk.Label(urlrow, text="YouTube URL:", width=12).pack(side=LEFT)
        self.url_var = StringVar()
        self.url_entry = ttk.Entry(urlrow, textvariable=self.url_var, font=("Segoe UI", 11))
        self.url_entry.pack(side=LEFT, fill=X, expand=True, padx=(0, 6))
        self.url_entry.bind("<Return>", lambda _e: self.start())
        ttk.Button(urlrow, text="Paste", command=self.paste_url).pack(side=LEFT)

        optrow = ttk.Frame(outer)
        optrow.pack(fill=X, pady=(0, 4))
        ttk.Label(optrow, text="Quality:", width=12).pack(side=LEFT)
        self.res_var = StringVar(value="1080p")
        ttk.Combobox(optrow, textvariable=self.res_var, values=("720p", "1080p"),
                     state="readonly", width=7).pack(side=LEFT, padx=(0, 16))
        ttk.Label(optrow, text="Seconds per clip:").pack(side=LEFT)
        self.clip_len_var = StringVar(value="179")
        ttk.Spinbox(optrow, from_=15, to=3600, increment=15, textvariable=self.clip_len_var,
                    width=6).pack(side=LEFT, padx=(6, 16))
        ttk.Label(optrow, text="Output:").pack(side=LEFT)
        self.out_var = StringVar(value=str(default_output_dir()))
        ttk.Entry(optrow, textvariable=self.out_var, width=28).pack(side=LEFT, padx=6)
        ttk.Button(optrow, text="...", width=3, command=self.browse_output).pack(side=LEFT)

        subrow = ttk.Frame(outer)
        subrow.pack(fill=X, pady=(0, 8))
        import tkinter as _tk
        self.sub_var = _tk.BooleanVar(value=True)
        ttk.Checkbutton(subrow, text="Add subtitles automatically",
                        variable=self.sub_var,
                        command=self._on_sub_toggle).pack(side=LEFT)
        ttk.Label(subrow, text="   Model:").pack(side=LEFT)
        self.sub_model_var = StringVar(value="base")
        self.sub_model_cb = ttk.Combobox(
            subrow, textvariable=self.sub_model_var,
            values=("tiny", "base", "small", "medium"),
            state="readonly", width=7)
        self.sub_model_cb.pack(side=LEFT, padx=(4, 16))
        ttk.Label(subrow, text="Language:").pack(side=LEFT)
        self.lang_var = StringVar(value="auto")
        ttk.Combobox(subrow, textvariable=self.lang_var,
                     values=("auto", "english", "oromo", "arabic",
                             "french", "spanish", "portuguese", "swahili", "somali"),
                     state="readonly", width=10).pack(side=LEFT, padx=4)

        look = ttk.Frame(outer)
        look.pack(fill=X, pady=(0, 8))
        self.layout_var = StringVar(value="zoom")
        self.head_var, self.skip_a, self.skip_b = StringVar(), StringVar(value="0"), StringVar(value="0")
        ttk.Label(look, text="Layout:").pack(side=LEFT)
        ttk.Combobox(look, textvariable=self.layout_var, values=("zoom", "fill", "fit"),
                     state="readonly", width=5).pack(side=LEFT, padx=(4, 10))
        ttk.Label(look, text="Headline:").pack(side=LEFT)
        ttk.Entry(look, textvariable=self.head_var, width=24).pack(side=LEFT, fill=X, expand=True, padx=4)
        for label, var in (("Skip start (s):", self.skip_a), ("Skip end (s):", self.skip_b)):
            ttk.Label(look, text=label).pack(side=LEFT)
            ttk.Entry(look, textvariable=var, width=4).pack(side=LEFT, padx=4)

        # ── Custom cuts & per-clip titles ───────────────────────────────
        # A single wrapper frame holds both expandable sections in the
        # correct order so pack(before=) is never needed.
        import tkinter as _tk2
        self.expandable = ttk.Frame(outer)
        self.expandable.pack(fill=X)

        self.use_cuts_var = _tk2.BooleanVar(value=False)
        cutsrow = ttk.Frame(self.expandable)
        cutsrow.pack(fill=X, pady=(0, 2))
        ttk.Checkbutton(cutsrow, text="Custom cuts (overrides seconds-per-clip)",
                        variable=self.use_cuts_var,
                        command=self._on_cuts_toggle).pack(side=LEFT)

        self.cuts_frame = ttk.Frame(self.expandable)
        # starts hidden; _on_cuts_toggle shows/hides it
        ttk.Label(self.cuts_frame,
                  text='One cut per line or comma-separated:  START-END  '
                       '(MM:SS, HH:MM:SS, or plain seconds)\n'
                       'Example:  0:30-4:45, 10:00-15:30',
                  font=("Segoe UI", 8), foreground="#555").pack(anchor="w")
        self.cuts_text = Text(self.cuts_frame, height=3, wrap="word",
                              font=("Consolas", 9))
        self.cuts_text.pack(fill=X)

        self.use_titles_var = _tk2.BooleanVar(value=False)
        titlesrow = ttk.Frame(self.expandable)
        titlesrow.pack(fill=X, pady=(0, 2))
        ttk.Checkbutton(titlesrow, text="Custom title per clip (leave blank to use video title)",
                        variable=self.use_titles_var,
                        command=self._on_titles_toggle).pack(side=LEFT)

        self.titles_frame = ttk.Frame(self.expandable)
        ttk.Label(self.titles_frame,
                  text="One title per line. Line 1 = clip 1, line 2 = clip 2, etc.\n"
                       "Leave a line blank to use the video title for that clip.",
                  font=("Segoe UI", 8), foreground="#555").pack(anchor="w")
        self.titles_text = Text(self.titles_frame, height=3, wrap="word",
                                font=("Consolas", 9))
        self.titles_text.pack(fill=X)
        self.status_var = StringVar(value="Ready.")
        self.status_lbl = ttk.Label(outer, textvariable=self.status_var, font=("Segoe UI", 10))
        self.status_lbl.pack(anchor="w")

        self.bar = ttk.Progressbar(outer, mode="determinate", maximum=100)
        self.bar.pack(fill=X, pady=(8, 8))

        self.log = Text(outer, height=8, wrap="word", state="disabled",
                        font=("Consolas", 9))
        self.log.pack(fill=BOTH, expand=True)

        btnrow = ttk.Frame(outer)
        btnrow.pack(fill=X, pady=(10, 0))
        self.start_btn = ttk.Button(btnrow, text="Start", command=self.start)
        self.start_btn.pack(side=LEFT)
        self.stop_btn = ttk.Button(btnrow, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side=LEFT, padx=8)
        self.open_btn = ttk.Button(btnrow, text="Open output folder",
                                   command=self.open_output, state="disabled")
        self.open_btn.pack(side=LEFT)
        self.file_btn = ttk.Button(btnrow, text="Use a local video file...",
                                   command=self.use_local_file)
        self.file_btn.pack(side=RIGHT)

        ttk.Button(btnrow, text="Add my commentary", command=self.commentary).pack(side=LEFT, padx=8)
        ttk.Button(btnrow, text="🎥 Record screen", command=self.record_screen).pack(side=LEFT, padx=8)

        # ── second button row ──────────────────────────────────────────
        btnrow2 = ttk.Frame(outer)
        btnrow2.pack(fill=X, pady=(4, 0))
        ttk.Button(btnrow2, text="⬇ Download only", command=self.download_only).pack(side=LEFT)
        ttk.Button(btnrow2, text="📝 Transcribe only", command=self.transcribe_only).pack(side=LEFT, padx=8)

        self.root.after(100, self._drain_queue)
        self.log_line(f"Clips are saved to: {self.out_var.get()}")

    # ---------- UI helpers ----------

    def log_line(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert(END, text.rstrip() + "\n")
        self.log.see(END)
        self.log.configure(state="disabled")

    def paste_url(self) -> None:
        try:
            clip = self.root.clipboard_get()
        except Exception:
            return
        self.url_var.set(clip.strip())

    def browse_output(self) -> None:
        folder = filedialog.askdirectory(initialdir=self.out_var.get() or str(Path.home()))
        if folder:
            self.out_var.set(folder)

    def _on_sub_toggle(self) -> None:
        state = "readonly" if self.sub_var.get() else "disabled"
        self.sub_model_cb.configure(state=state)

    def _on_cuts_toggle(self) -> None:
        if self.use_cuts_var.get():
            self.cuts_frame.pack(fill=X, pady=(0, 4))
        else:
            self.cuts_frame.pack_forget()
        self._resize()

    def _on_titles_toggle(self) -> None:
        if self.use_titles_var.get():
            self.titles_frame.pack(fill=X, pady=(0, 4))
        else:
            self.titles_frame.pack_forget()
        self._resize()

    def _resize(self) -> None:
        extra = (160 if self.use_cuts_var.get() else 0) + \
                (160 if self.use_titles_var.get() else 0)
        self.root.geometry(f"700x{480 + extra}")

    def use_local_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose a video", filetypes=[("Videos", "*.mp4 *.mkv *.webm *.mov *.avi"), ("All files", "*.*")])
        if path:
            self.url_var.set(path)
            self.log_line(f"Using local file: {path}")

    def record_screen(self) -> None:
        from recorder import launch_recorder
        from paths import require_ffmpeg
        try:
            ffmpeg, _ = require_ffmpeg()
        except Exception as exc:
            self.status_var.set(str(exc))
            return
        rec_dir = Path(self.out_var.get()) / "_recordings"

        def on_done(path: Path) -> None:
            self.url_var.set(str(path))
            self.status_var.set(f"Recording ready: {path.name}  —  press Start to clip it.")
            self.log_line(f"Recorded: {path}")

        def on_cancel() -> None:
            self.status_var.set("Recording cancelled.")

        launch_recorder(ffmpeg, rec_dir, on_done, on_cancel, master=self.root)

    def open_output(self) -> None:
        folder = str(self.last_out_dir or self.out_var.get())
        try:
            os.startfile(folder)  # noqa: S606 - Windows-only convenience
        except OSError:
            webbrowser.open(folder)

    # ---------- job control ----------

    def start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        target = self.url_var.get().strip().strip('"')
        if not target:
            self.status_var.set("Please paste a YouTube URL (or choose a local file) first.")
            return
        try:
            clip_len = int(self.clip_len_var.get())
        except ValueError:
            self.status_var.set("Seconds per clip must be a number.")
            return
        try:
            self.look = dict(sub_language={"english": "en",
                                           "oromo": "om", "arabic": "ar",
                                           "french": "fr", "spanish": "es",
                                           "portuguese": "pt", "swahili": "sw",
                                           "somali": "so"}.get(self.lang_var.get()),
                             layout=self.layout_var.get(), headline=self.head_var.get().strip(),
                             skip_start=float(self.skip_a.get() or 0),
                             skip_end=float(self.skip_b.get() or 0))
        except ValueError:
            self.status_var.set("Skip values must be numbers.")
            return
        # parse custom cuts (if enabled)
        self._cuts = None
        if self.use_cuts_var.get():
            raw = self.cuts_text.get("1.0", END).strip()
            if not raw:
                self.status_var.set("Enter at least one cut range, e.g.  1:30-4:45")
                return
            try:
                from processor import parse_cuts
                self._cuts = parse_cuts(raw)
            except ValueError as exc:
                self.status_var.set(str(exc))
                return
        # per-clip titles (if enabled)
        self._clip_titles = None
        if self.use_titles_var.get():
            raw_titles = self.titles_text.get("1.0", END)
            # split by newline; keep blank lines as empty strings (fall back to video title)
            self._clip_titles = [line.rstrip() for line in raw_titles.splitlines()]
        self.stop_flag = False
        self.bar["value"] = 0
        self.start_btn.configure(state="disabled")
        self.file_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.open_btn.configure(state="disabled")
        self.status_var.set("Starting...")
        self.worker = threading.Thread(
            target=self._work, args=(target, clip_len, self.res_var.get(),
                                      Path(self.out_var.get()),
                                      self.sub_var.get(),
                                      self.sub_model_var.get(),
                                      self._cuts,
                                      self._clip_titles), daemon=True)
        self.worker.start()

    def commentary(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        folder = filedialog.askdirectory(title="Choose the folder with your clips",
                                         initialdir=str(self.last_out_dir or self.out_var.get()))
        if not folder:
            return

        def work():
            try:
                n = add_commentary(*require_ffmpeg(), Path(folder),
                                   lambda t, f: self.q.put(("stage", t, f)))
                self.q.put(("done", n, str(Path(folder) / "final")))
            except (ToolMissing, ProcessingError) as exc:
                self.q.put(("failed", str(exc)))

        self.start_btn.configure(state="disabled")
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def stop(self) -> None:
        self.stop_flag = True
        self.status_var.set("Stopping (this can take a few seconds)...")

    def _work(self, target: str, clip_len: int, res: str, out_base: Path,
              do_subtitles: bool = False, sub_model: str = "tiny",
              cuts=None, clip_titles=None) -> None:
        def send(*msg):
            self.q.put(msg)
        try:
            ffmpeg, ffprobe = require_ffmpeg()
            tmp = out_base / "_temp"
            is_file = Path(target).is_file()

            if is_file:
                src, title = Path(target), Path(target).stem
                send("log", f"Using local file: {src.name}")
            else:
                send("status", "Downloading video...")
                send("bar", 0)
                def dl_status(text):
                    send("status", text[:80])
                    found = re.search(r"([\d.]+)%", text)
                    if found:
                        send("bar", float(found[1]))
                max_h = 1080 if res == "1080p" else 720
                src, title = download_video(target, tmp, max_h, ffmpeg.parent,
                                             on_status=dl_status,
                                             should_stop=lambda: self.stop_flag)

            out_dir = out_base / slugify(title)
            send("log", f"Saving clips to: {out_dir}")
            send("status", "Rendering clips...")

            def clip_progress(i, n, frac):
                send("clip", i, n, frac)

            def sub_progress(i, n):
                send("status", f"Transcribing clip {i} of {n}...")
                send("log", f"Transcribing clip {i} of {n}...")

            clips = make_clips(ffmpeg, ffprobe, src, out_dir,
                               clip_length=clip_len, res=res,
                               log=lambda m: send("log", m),
                               on_stage=lambda t, f: send("stage", t, f),
                               on_sub=sub_progress if do_subtitles else None,
                               should_stop=lambda: self.stop_flag,
                               subtitles=do_subtitles,
                               sub_model=sub_model,
                               url="" if is_file else target,
                               cuts=cuts,
                               clip_titles=clip_titles,
                               **{**self.look, "headline": self.look["headline"] or title})

            if not is_file:
                send("log", f"Source kept for re-use: {src}")
            (out_dir / "commentary").mkdir(exist_ok=True)
            send("log", "To add your voice: record while watching, save as commentary/clip_001.m4a, "
                        "then press 'Add my commentary'.")
            send("done", len(clips), str(out_dir))
        except Cancelled:
            send("cancelled")
        except (ToolMissing, DownloadFailed, ProcessingError) as exc:
            send("failed", str(exc))
        except Exception:
            import traceback
            send("failed", "Unexpected error:\n" + traceback.format_exc()[-1500:])

    # ---------- download only ----------

    def download_only(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        target = self.url_var.get().strip().strip('"')
        if not target:
            self.status_var.set("Please paste a YouTube URL first.")
            return
        if Path(target).is_file():
            self.status_var.set("Already a local file — nothing to download.")
            return
        self.stop_flag = False
        self.bar["value"] = 0
        self.start_btn.configure(state="disabled")
        self.file_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_var.set("Downloading…")

        def work():
            try:
                ffmpeg, _ = require_ffmpeg()
                tmp = Path(self.out_var.get()) / "_temp"
                max_h = 1080 if self.res_var.get() == "1080p" else 720

                def dl_status(text):
                    self.q.put(("status", text[:80]))
                    found = re.search(r"([\d.]+)%", text)
                    if found:
                        self.q.put(("bar", float(found[1])))

                src, title = download_video(target, tmp, max_h, ffmpeg.parent,
                                            on_status=dl_status,
                                            should_stop=lambda: self.stop_flag)
                self.q.put(("log", f"Downloaded: {src}"))
                self.q.put(("log", f"Title: {title}"))
                self.q.put(("done_dl", str(src)))
            except Cancelled:
                self.q.put(("cancelled",))
            except (ToolMissing, DownloadFailed) as exc:
                self.q.put(("failed", str(exc)))
            except Exception:
                import traceback
                self.q.put(("failed", traceback.format_exc()[-1000:]))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    # ---------- transcribe only ----------

    def transcribe_only(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        target = self.url_var.get().strip().strip('"')
        if not target:
            self.status_var.set("Please paste a YouTube URL or choose a local file first.")
            return
        self.stop_flag = False
        self.bar["value"] = 0
        self.start_btn.configure(state="disabled")
        self.file_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.status_var.set("Preparing transcription…")

        lang_map = {"english": "en", "oromo": "om", "arabic": "ar",
                    "french": "fr", "spanish": "es", "portuguese": "pt",
                    "swahili": "sw", "somali": "so"}
        language = lang_map.get(self.lang_var.get())
        model_size = self.sub_model_var.get()

        def work():
            try:
                ffmpeg, ffprobe = require_ffmpeg()
                is_file = Path(target).is_file()

                if is_file:
                    src = Path(target)
                    self.q.put(("log", f"Using local file: {src.name}"))
                else:
                    self.q.put(("status", "Downloading for transcription…"))
                    tmp = Path(self.out_var.get()) / "_temp"
                    max_h = 720  # low res is fine for audio

                    def dl_status(text):
                        self.q.put(("status", text[:80]))
                        found = re.search(r"([\d.]+)%", text)
                        if found:
                            self.q.put(("bar", float(found[1])))

                    src, _ = download_video(target, tmp, max_h, ffmpeg.parent,
                                            on_status=dl_status,
                                            should_stop=lambda: self.stop_flag)

                self.q.put(("status", "Loading speech model…"))
                self.q.put(("bar", 10))

                from subtitler import load_model, transcribe
                import tempfile, shutil
                from paths import resource_path

                model = load_model(model_size, 2)

                # probe duration to split into chunks the same way processor does
                import json, subprocess
                res = subprocess.run(
                    [str(ffprobe), "-v", "error", "-show_entries", "format=duration",
                     "-of", "json", str(src)],
                    capture_output=True, text=True, stdin=subprocess.DEVNULL)
                duration = float(json.loads(res.stdout)["format"]["duration"])

                self.q.put(("status", "Transcribing…"))
                with tempfile.TemporaryDirectory() as tmp_dir:
                    tmp_path = Path(tmp_dir)
                    shutil.copytree(resource_path("fonts"), tmp_path / "fonts",
                                    dirs_exist_ok=True)
                    # transcribe in 10-min chunks to avoid RAM spikes
                    chunk = 600.0
                    all_words = []
                    pos = 0.0
                    chunk_num = 0
                    total_chunks = max(1, int(duration / chunk) + 1)
                    while pos < duration and not self.stop_flag:
                        chunk_num += 1
                        length = min(chunk, duration - pos)
                        self.q.put(("status",
                                    f"Transcribing {chunk_num}/{total_chunks}…"))
                        self.q.put(("bar", (pos / duration) * 90))
                        words = transcribe(ffmpeg, src, pos, length, model,
                                           tmp_path, language,
                                           lambda: self.stop_flag)
                        # adjust timestamps to be absolute
                        for w in words:
                            w.start += pos
                            w.end   += pos
                        all_words.extend(words)
                        pos += chunk

                if self.stop_flag:
                    self.q.put(("cancelled",))
                    return

                self.q.put(("bar", 100))
                self.q.put(("transcript", all_words))
            except Cancelled:
                self.q.put(("cancelled",))
            except Exception:
                import traceback
                self.q.put(("failed", traceback.format_exc()[-1500:]))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _show_transcript_window(self, words) -> None:
        import tkinter as tk

        win = tk.Toplevel(self.root)
        win.title("Transcript")
        win.geometry("700x560")
        win.minsize(500, 400)

        try:
            ttk.Style().theme_use("vista")
        except Exception:
            pass

        # toolbar
        bar = ttk.Frame(win)
        bar.pack(fill=X, padx=10, pady=(10, 4))
        ttk.Label(bar, text=f"{len(words)} words transcribed",
                  font=("Segoe UI", 10)).pack(side=LEFT)

        def copy_all():
            text = transcript_box.get("1.0", END).strip()
            win.clipboard_clear()
            win.clipboard_append(text)
            copy_btn.configure(text="✓ Copied!")
            win.after(1500, lambda: copy_btn.configure(text="📋 Copy all"))

        copy_btn = ttk.Button(bar, text="📋 Copy all", command=copy_all)
        copy_btn.pack(side=RIGHT)

        ttk.Label(bar, text="  Format:").pack(side=RIGHT)
        fmt_var = StringVar(value="text")
        fmt_cb = ttk.Combobox(bar, textvariable=fmt_var,
                              values=("text", "timestamps"),
                              state="readonly", width=11)
        fmt_cb.pack(side=RIGHT, padx=(0, 4))

        # transcript text box
        transcript_box = Text(win, wrap="word", font=("Segoe UI", 11),
                              padx=10, pady=8)
        sb = ttk.Scrollbar(win, command=transcript_box.yview)
        transcript_box.configure(yscrollcommand=sb.set)
        sb.pack(side=RIGHT, fill="y")
        transcript_box.pack(fill=BOTH, expand=True, padx=(10, 0), pady=(0, 10))

        def render(fmt):
            transcript_box.configure(state="normal")
            transcript_box.delete("1.0", END)
            if fmt == "timestamps":
                for w in words:
                    m_s, s_s = divmod(w.start, 60)
                    m_e, s_e = divmod(w.end,   60)
                    transcript_box.insert(END,
                        f"[{int(m_s):02d}:{s_s:05.2f} → {int(m_e):02d}:{s_e:05.2f}]  {w.text}\n")
            else:
                # plain text — group into sentences by punctuation
                text = " ".join(w.text.strip() for w in words if w.text.strip())
                transcript_box.insert(END, text)
            transcript_box.configure(state="disabled")

        fmt_var.trace_add("write", lambda *_: render(fmt_var.get()))
        render("text")

    # ---------- queue pump (runs on the Tk thread) ----------

    def _drain_queue(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self.log_line(str(msg[1]))
                elif kind == "status":
                    self.status_var.set(str(msg[1]))
                elif kind == "stage":
                    self.status_var.set(msg[1])
                    self.bar["value"] = msg[2] * 100
                elif kind == "bar":
                    self.bar["value"] = float(msg[1])
                elif kind == "clip":
                    _, i, n, frac = msg
                    done = (i - 1 + frac) / n
                    self.bar["value"] = done * 100
                    self.status_var.set(f"Clip {i} of {n} - {frac * 100:.0f}%")
                elif kind == "done":
                    self.log_line("Finished.")
                    self.status_var.set(f"Done - {msg[1]} clip(s) saved.")
                    self.bar["value"] = 100
                    self.last_out_dir = Path(msg[2])
                    self._finish()
                elif kind == "done_dl":
                    self.log_line("Download complete.")
                    self.status_var.set(f"Downloaded: {Path(msg[1]).name}")
                    self.bar["value"] = 100
                    self._finish()
                elif kind == "transcript":
                    self.status_var.set("Transcription done.")
                    self.bar["value"] = 100
                    self._finish()
                    self._show_transcript_window(msg[1])
                elif kind == "cancelled":
                    self.status_var.set("Cancelled.")
                    self.log_line("Cancelled by user.")
                    self._finish()
                elif kind == "failed":
                    self.log_line(str(msg[1]))
                    self.status_var.set("Failed - see log below.")
                    self._finish()
        except queue.Empty:
            pass
        self.root.after(100, self._drain_queue)

    def _finish(self) -> None:
        self.start_btn.configure(state="normal")
        self.file_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.open_btn.configure(state="normal")


def main() -> None:
    import tkinter as tk
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista")
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
