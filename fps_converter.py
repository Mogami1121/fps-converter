"""60fps Frame Interpolation Converter (FFmpeg minterpolate)."""
from __future__ import annotations

import collections
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

LOG_PATH = Path(__file__).resolve().parent / "last_run.log"

APP_TITLE = "FPS Converter - 60fps Frame Interpolation"
TARGET_FPS_DEFAULT = 60

QUALITY_PRESETS = {
    "high (mci + aobmc, slow)": {
        "mi_mode": "mci",
        "mc_mode": "aobmc",
        "me_mode": "bidir",
        "vsbmc": "1",
    },
    "medium (mci + obmc)": {
        "mi_mode": "mci",
        "mc_mode": "obmc",
        "me_mode": "bidir",
        "vsbmc": "1",
    },
    "fast (blend)": {
        "mi_mode": "blend",
    },
    "fastest (dup)": {
        "mi_mode": "dup",
    },
}

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def refresh_path_from_registry() -> None:
    """On Windows, merge Machine+User PATH from the registry into os.environ.

    winget appends to the registry PATH but pre-existing shells keep their
    stale copy. Refreshing here makes ffmpeg/ffprobe visible to this process
    even if the user did not restart their shell after installing FFmpeg.
    """
    if os.name != "nt":
        return
    try:
        import winreg
    except ImportError:
        return

    def read(hive: int, sub: str) -> str:
        try:
            with winreg.OpenKey(hive, sub) as k:
                val, _ = winreg.QueryValueEx(k, "Path")
                return val or ""
        except OSError:
            return ""

    machine = read(
        winreg.HKEY_LOCAL_MACHINE,
        r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
    )
    user = read(winreg.HKEY_CURRENT_USER, "Environment")
    current = os.environ.get("PATH", "")

    seen: set[str] = set()
    merged: list[str] = []
    for chunk in (machine, user, current):
        for entry in chunk.split(";"):
            entry = entry.strip()
            if not entry:
                continue
            key = os.path.expandvars(entry).lower()
            if key in seen:
                continue
            seen.add(key)
            merged.append(os.path.expandvars(entry))
    os.environ["PATH"] = ";".join(merged)


@dataclass
class ProbeResult:
    fps: float
    duration: float
    width: int
    height: int


def find_executable(name: str) -> str | None:
    """Return path to ffmpeg/ffprobe — PATH first, then alongside this script."""
    found = shutil.which(name)
    if found:
        return found
    script_dir = Path(__file__).resolve().parent
    candidates = [
        script_dir / f"{name}.exe",
        script_dir / "bin" / f"{name}.exe",
        script_dir / "ffmpeg" / "bin" / f"{name}.exe",
    ]
    for cand in candidates:
        if cand.exists():
            return str(cand)
    return None


def probe_video(ffprobe: str, path: str) -> ProbeResult:
    """Inspect the video for fps/duration/resolution."""
    cmd = [
        ffprobe,
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=avg_frame_rate,r_frame_rate,width,height:format=duration",
        "-of", "json",
        path,
    ]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        creationflags=CREATE_NO_WINDOW,
        check=True,
    )
    data = json.loads(proc.stdout)
    stream = data["streams"][0]
    fmt = data.get("format", {})

    def parse_rate(rate: str) -> float:
        if "/" in rate:
            num, den = rate.split("/")
            den_f = float(den)
            if den_f == 0:
                return 0.0
            return float(num) / den_f
        return float(rate)

    fps = parse_rate(stream.get("avg_frame_rate") or "0/1")
    if fps <= 0:
        fps = parse_rate(stream.get("r_frame_rate") or "0/1")

    duration = float(fmt.get("duration") or 0.0)
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    return ProbeResult(fps=fps, duration=duration, width=width, height=height)


def build_ffmpeg_command(
    ffmpeg: str,
    input_path: str,
    output_path: str,
    target_fps: int,
    preset_name: str,
) -> list[str]:
    opts = QUALITY_PRESETS[preset_name]
    parts = [f"fps={target_fps}"] + [f"{k}={v}" for k, v in opts.items()]
    vf = "minterpolate=" + ":".join(parts)
    return [
        ffmpeg,
        "-y",
        "-fflags", "+genpts+discardcorrupt",
        "-ignore_editlist", "1",
        "-i", input_path,
        "-vf", vf,
        "-r", str(target_fps),
        "-fps_mode", "cfr",
        "-c:v", "libx264",
        "-preset", "medium",
        "-crf", "18",
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
        "-c:a", "aac",
        "-b:a", "192k",
        output_path,
    ]


_TIME_RE = re.compile(r"time=(\d+):(\d{2}):(\d{2})\.(\d+)")


def parse_time(line: str) -> float | None:
    m = _TIME_RE.search(line)
    if not m:
        return None
    h, mn, s, frac = m.groups()
    return int(h) * 3600 + int(mn) * 60 + int(s) + float(f"0.{frac}")


class FPSConverterApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        root.title(APP_TITLE)
        root.geometry("680x440")
        root.minsize(620, 400)

        self.ffmpeg = find_executable("ffmpeg")
        self.ffprobe = find_executable("ffprobe")

        self.input_var = tk.StringVar()
        self.output_var = tk.StringVar()
        self.target_fps_var = tk.IntVar(value=TARGET_FPS_DEFAULT)
        self.quality_var = tk.StringVar(value=list(QUALITY_PRESETS.keys())[1])
        self.info_var = tk.StringVar(value="入力ファイルを選択してください。")
        self.status_var = tk.StringVar(value="待機中")

        self.proc: subprocess.Popen[str] | None = None
        self.worker: threading.Thread | None = None
        self.cancel_flag = threading.Event()
        self.event_q: queue.Queue = queue.Queue()
        self.total_duration = 0.0

        self._build_ui()
        self._poll_events()

        if not self.ffmpeg or not self.ffprobe:
            messagebox.showwarning(
                "FFmpegが見つかりません",
                "ffmpeg / ffprobe が PATH またはスクリプトと同じフォルダで見つかりません。\n"
                "README.md の手順に従って FFmpeg をインストールしてください。",
            )

    def _build_ui(self) -> None:
        pad = {"padx": 8, "pady": 4}

        frm = ttk.Frame(self.root)
        frm.pack(fill="both", expand=True, padx=10, pady=10)

        # Input
        ttk.Label(frm, text="入力動画:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(frm, textvariable=self.input_var).grid(row=0, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="参照...", command=self._choose_input).grid(row=0, column=2, **pad)

        # Output
        ttk.Label(frm, text="出力先:").grid(row=1, column=0, sticky="w", **pad)
        ttk.Entry(frm, textvariable=self.output_var).grid(row=1, column=1, sticky="ew", **pad)
        ttk.Button(frm, text="参照...", command=self._choose_output).grid(row=1, column=2, **pad)

        # Info
        info_frame = ttk.LabelFrame(frm, text="入力情報")
        info_frame.grid(row=2, column=0, columnspan=3, sticky="ew", **pad)
        ttk.Label(info_frame, textvariable=self.info_var, anchor="w", justify="left").pack(
            fill="x", padx=8, pady=6
        )

        # Settings
        settings = ttk.LabelFrame(frm, text="変換設定")
        settings.grid(row=3, column=0, columnspan=3, sticky="ew", **pad)

        ttk.Label(settings, text="目標FPS:").grid(row=0, column=0, sticky="w", **pad)
        fps_spin = ttk.Spinbox(
            settings, from_=24, to=240, increment=1, textvariable=self.target_fps_var, width=8
        )
        fps_spin.grid(row=0, column=1, sticky="w", **pad)

        ttk.Label(settings, text="品質:").grid(row=0, column=2, sticky="w", **pad)
        quality_combo = ttk.Combobox(
            settings,
            textvariable=self.quality_var,
            values=list(QUALITY_PRESETS.keys()),
            state="readonly",
            width=28,
        )
        quality_combo.grid(row=0, column=3, sticky="w", **pad)

        # Progress
        self.progress = ttk.Progressbar(frm, mode="determinate", maximum=100)
        self.progress.grid(row=4, column=0, columnspan=3, sticky="ew", **pad)
        ttk.Label(frm, textvariable=self.status_var, anchor="w").grid(
            row=5, column=0, columnspan=3, sticky="ew", **pad
        )

        # Buttons
        btn_frame = ttk.Frame(frm)
        btn_frame.grid(row=6, column=0, columnspan=3, sticky="e", **pad)
        self.start_btn = ttk.Button(btn_frame, text="変換開始", command=self._start)
        self.start_btn.pack(side="left", padx=4)
        self.cancel_btn = ttk.Button(btn_frame, text="中止", command=self._cancel, state="disabled")
        self.cancel_btn.pack(side="left", padx=4)
        ttk.Button(btn_frame, text="終了", command=self._on_close).pack(side="left", padx=4)

        frm.columnconfigure(1, weight=1)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _choose_input(self) -> None:
        path = filedialog.askopenfilename(
            title="入力動画を選択",
            filetypes=[
                ("動画ファイル", "*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.wmv *.flv *.ts"),
                ("すべてのファイル", "*.*"),
            ],
        )
        if not path:
            return
        self.input_var.set(path)
        # auto-suggest output
        p = Path(path)
        suggested = p.with_name(f"{p.stem}_60fps{p.suffix or '.mp4'}")
        self.output_var.set(str(suggested))
        self._probe_async(path)

    def _choose_output(self) -> None:
        initial = self.output_var.get() or self.input_var.get() or ""
        initial_dir = str(Path(initial).parent) if initial else ""
        initial_file = Path(initial).name if initial else "output_60fps.mp4"
        path = filedialog.asksaveasfilename(
            title="出力先を選択",
            initialdir=initial_dir,
            initialfile=initial_file,
            defaultextension=".mp4",
            filetypes=[("MP4", "*.mp4"), ("MKV", "*.mkv"), ("すべて", "*.*")],
        )
        if path:
            self.output_var.set(path)

    def _probe_async(self, path: str) -> None:
        if not self.ffprobe:
            self.info_var.set("ffprobe が見つかりません。")
            return
        self.info_var.set("情報を取得中...")

        def run() -> None:
            try:
                result = probe_video(self.ffprobe, path)
                self.event_q.put(("probe", result))
            except Exception as e:  # noqa: BLE001
                self.event_q.put(("probe_error", str(e)))

        threading.Thread(target=run, daemon=True).start()

    def _on_probe(self, result: ProbeResult) -> None:
        self.total_duration = result.duration
        mins = int(result.duration // 60)
        secs = result.duration - mins * 60
        self.info_var.set(
            f"解像度: {result.width}x{result.height}   "
            f"FPS: {result.fps:.3f}   "
            f"長さ: {mins}分 {secs:.1f}秒"
        )
        if result.fps >= self.target_fps_var.get():
            self.status_var.set(
                f"注意: 入力 {result.fps:.2f}fps は目標 {self.target_fps_var.get()}fps 以上です。"
            )

    def _start(self) -> None:
        if self.worker and self.worker.is_alive():
            return
        if not self.ffmpeg or not self.ffprobe:
            messagebox.showerror("エラー", "FFmpeg / ffprobe が見つかりません。")
            return
        input_path = self.input_var.get().strip()
        output_path = self.output_var.get().strip()
        if not input_path or not Path(input_path).is_file():
            messagebox.showerror("エラー", "入力ファイルを正しく指定してください。")
            return
        if not output_path:
            messagebox.showerror("エラー", "出力先を指定してください。")
            return
        if Path(input_path).resolve() == Path(output_path).resolve():
            messagebox.showerror("エラー", "入力と出力に同じファイルは指定できません。")
            return
        if Path(output_path).exists():
            if not messagebox.askyesno("確認", "出力ファイルが既に存在します。上書きしますか？"):
                return

        target_fps = int(self.target_fps_var.get())
        cmd = build_ffmpeg_command(
            self.ffmpeg, input_path, output_path, target_fps, self.quality_var.get()
        )

        self.cancel_flag.clear()
        self.progress["value"] = 0
        self.status_var.set("変換を開始しています...")
        self.start_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")

        self.worker = threading.Thread(
            target=self._run_ffmpeg, args=(cmd, output_path), daemon=True
        )
        self.worker.start()

    def _run_ffmpeg(self, cmd: list[str], output_path: str) -> None:
        try:
            log_file = LOG_PATH.open("w", encoding="utf-8", errors="replace")
        except OSError as e:
            self.event_q.put(("error", f"ログファイルを開けません: {e}"))
            return

        log_file.write("=== command ===\n")
        log_file.write(" ".join(f'"{a}"' if " " in a else a for a in cmd) + "\n\n")
        log_file.write("=== ffmpeg output ===\n")
        log_file.flush()

        recent: collections.deque[str] = collections.deque(maxlen=40)

        try:
            self.proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as e:  # noqa: BLE001
            log_file.close()
            self.event_q.put(("error", f"FFmpegの起動に失敗: {e}"))
            return

        assert self.proc.stdout is not None
        # ffmpeg writes progress to stderr using '\r' (carriage return), not '\n'.
        # Read byte-by-byte and split on both CR and LF so progress updates flow.
        buf = bytearray()
        while True:
            if self.cancel_flag.is_set():
                self.proc.terminate()
                break
            chunk = self.proc.stdout.read(1)
            if not chunk:
                break
            b = chunk[0]
            if b in (0x0A, 0x0D):  # LF or CR
                if buf:
                    line = buf.decode("utf-8", errors="replace")
                    buf.clear()
                    log_file.write(line + "\n")
                    log_file.flush()
                    recent.append(line)
                    t = parse_time(line)
                    if t is not None and self.total_duration > 0:
                        pct = min(100.0, (t / self.total_duration) * 100.0)
                        self.event_q.put(("progress", pct, t))
            else:
                buf.append(b)
        if buf:
            line = buf.decode("utf-8", errors="replace")
            log_file.write(line + "\n")
            recent.append(line)

        rc = self.proc.wait()
        log_file.write(f"\n=== exit code: {rc} ===\n")
        log_file.close()
        self.proc = None
        if self.cancel_flag.is_set():
            self.event_q.put(("cancelled", output_path))
        elif rc == 0:
            self.event_q.put(("done", output_path))
        else:
            tail = "\n".join(line for line in recent if line.strip())[-1500:]
            msg = (
                f"FFmpegが異常終了しました (exit={rc})\n\n"
                f"ログ: {LOG_PATH}\n\n"
                f"--- 末尾の出力 ---\n{tail}"
            )
            self.event_q.put(("error", msg))

    def _cancel(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.cancel_flag.set()
            self.status_var.set("中止しています...")

    def _poll_events(self) -> None:
        try:
            while True:
                evt = self.event_q.get_nowait()
                kind = evt[0]
                if kind == "probe":
                    self._on_probe(evt[1])
                elif kind == "probe_error":
                    self.info_var.set(f"情報取得に失敗: {evt[1]}")
                elif kind == "progress":
                    pct, t = evt[1], evt[2]
                    self.progress["value"] = pct
                    self.status_var.set(f"変換中... {pct:.1f}%   ({t:.1f}s / {self.total_duration:.1f}s)")
                elif kind == "done":
                    self.progress["value"] = 100
                    self.status_var.set("完了しました。")
                    self.start_btn.config(state="normal")
                    self.cancel_btn.config(state="disabled")
                    if messagebox.askyesno("完了", f"変換が完了しました:\n{evt[1]}\n\nフォルダを開きますか？"):
                        self._open_folder(evt[1])
                elif kind == "cancelled":
                    self.status_var.set("中止しました。")
                    self.start_btn.config(state="normal")
                    self.cancel_btn.config(state="disabled")
                    # remove partial file
                    try:
                        p = Path(evt[1])
                        if p.exists():
                            p.unlink()
                    except OSError:
                        pass
                elif kind == "error":
                    self.status_var.set("エラー")
                    self.start_btn.config(state="normal")
                    self.cancel_btn.config(state="disabled")
                    messagebox.showerror("エラー", evt[1])
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _open_folder(self, path: str) -> None:
        folder = str(Path(path).parent)
        try:
            if os.name == "nt":
                subprocess.run(["explorer", "/select,", path], check=False)
            else:
                subprocess.run(["xdg-open", folder], check=False)
        except OSError:
            pass

    def _on_close(self) -> None:
        if self.proc and self.proc.poll() is None:
            if not messagebox.askyesno("確認", "変換中です。中止して終了しますか？"):
                return
            self.cancel_flag.set()
            try:
                self.proc.terminate()
            except OSError:
                pass
        self.root.destroy()


def main() -> int:
    refresh_path_from_registry()
    root = tk.Tk()
    try:
        # Better default theme on Windows
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except tk.TclError:
        pass
    FPSConverterApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
