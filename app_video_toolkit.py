"""实战项目 6：视频下载工坊（公开视频下载 + M3U8 下载/无损转 MP4 跨平台桌面软件）

运行方式：
  1) 核心冒烟测试：
     uv run --directory /Users/liang/Documents/python-lab python 06_project_video_toolkit/app_video_toolkit.py --smoke-test
  2) 启动图形界面：
     uv run --directory /Users/liang/Documents/python-lab python 06_project_video_toolkit/app_video_toolkit.py
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from video_downloader_core import (
    DownloadCancelledError,
    convert_m3u8_to_mp4,
    download_with_ytdlp,
    find_ffmpeg_executable,
    inspect_m3u8_source,
    is_url,
    run_core_self_tests,
    sanitize_filename,
)


def open_folder_in_system(path: Path) -> None:
    """跨平台打开输出文件夹（macOS / Windows / Linux）。"""
    target = path if path.is_dir() else path.parent
    if not target.exists():
        return
    if sys.platform == "win32":
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["open", str(target)], check=False)
    else:
        subprocess.run(["xdg-open", str(target)], check=False)


def _check_yt_dlp_available() -> bool:
    try:
        import yt_dlp  # noqa: F401

        return True
    except ImportError:
        return False


QUALITY_OPTIONS: list[tuple[str, str]] = [
    ("最高画质（自动合并 MP4）", "best"),
    ("1080P（MP4）", "1080p"),
    ("720P（MP4）", "720p"),
    ("仅提取音频（MP3）", "audio_mp3"),
]

M3U8_MODES: list[tuple[str, str]] = [
    ("FFmpeg 无损重封装 -c copy（极速推荐，支持在线/本地）", "ffmpeg_copy"),
    ("yt-dlp 多线程并发下载转 MP4（仅在线 M3U8，速度更快）", "ytdlp_fast"),
    ("FFmpeg 兼容重编码 H.264+AAC（仅当无损版无法播放时选）", "ffmpeg_reencode"),
]


class VideoToolkitApp:
    """双标签页跨平台桌面应用：公开视频下载 + M3U8 下载与转 MP4。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("视频下载工坊 · Video & M3U8 Toolkit")
        self.root.geometry("820x640")
        self.root.minsize(720, 560)

        self._worker_thread: threading.Thread | None = None
        self._cancel_event = threading.Event()
        default_dir = Path.home() / "Downloads"
        if not default_dir.exists():
            default_dir = Path.home()
        self.output_dir_var = tk.StringVar(value=str(default_dir))

        self._build_header()
        self._build_notebook()
        self._build_progress_and_log()

    def _build_header(self) -> None:
        header = ttk.Frame(self.root, padding=(14, 10, 14, 6))
        header.pack(fill=tk.X)

        has_ytdlp = _check_yt_dlp_available()
        ffmpeg_path = find_ffmpeg_executable()
        status_parts = [
            f"yt-dlp: {'已就绪' if has_ytdlp else '未安装'}",
            f"FFmpeg: {'已内置/就绪' if ffmpeg_path else '未找到'}",
        ]
        status_color = "#1b7a3d" if (has_ytdlp and ffmpeg_path) else "#b35900"

        ttk.Label(
            header,
            text="视频下载工坊（公开非 DRM 视频 & M3U8 转 MP4）",
            font=("", 14, "bold"),
        ).pack(side=tk.LEFT)

        tk.Label(
            header,
            text=" | ".join(status_parts),
            fg=status_color,
            font=("", 11),
        ).pack(side=tk.RIGHT)

        # 公共输出目录行
        dir_frame = ttk.Frame(self.root, padding=(14, 2, 14, 6))
        dir_frame.pack(fill=tk.X)
        ttk.Label(dir_frame, text="保存文件夹：").pack(side=tk.LEFT)
        ttk.Entry(dir_frame, textvariable=self.output_dir_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=6
        )
        ttk.Button(dir_frame, text="选择...", command=self._choose_output_dir, width=8).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(
            dir_frame,
            text="打开目录",
            command=lambda: open_folder_in_system(Path(self.output_dir_var.get())),
            width=9,
        ).pack(side=tk.LEFT)

    def _build_notebook(self) -> None:
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.X, padx=14, pady=4)

        self._build_video_tab()
        self._build_m3u8_tab()

    def _build_video_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  公开视频下载（B站 / 常见网站）  ")

        # 第 1 行：URL
        row1 = ttk.Frame(tab)
        row1.pack(fill=tk.X, pady=4)
        ttk.Label(row1, text="视频链接：", width=12).pack(side=tk.LEFT)
        self.video_url_var = tk.StringVar()
        ttk.Entry(row1, textvariable=self.video_url_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

        # 第 2 行：画质 + 并发线程 + 合集勾选
        row2 = ttk.Frame(tab)
        row2.pack(fill=tk.X, pady=6)
        ttk.Label(row2, text="清晰度/格式：", width=12).pack(side=tk.LEFT)
        self.quality_label_var = tk.StringVar(value=QUALITY_OPTIONS[0][0])
        ttk.Combobox(
            row2,
            textvariable=self.quality_label_var,
            values=[label for label, _ in QUALITY_OPTIONS],
            state="readonly",
            width=26,
        ).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(row2, text="并发分片：").pack(side=tk.LEFT)
        self.threads_var = tk.IntVar(value=8)
        ttk.Spinbox(row2, from_=1, to=16, textvariable=self.threads_var, width=5).pack(
            side=tk.LEFT, padx=(0, 14)
        )

        self.playlist_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            row2, text="下载整个合集 / 多P列表", variable=self.playlist_var
        ).pack(side=tk.LEFT)

        # 第 3 行：可选 Referer
        row3 = ttk.Frame(tab)
        row3.pack(fill=tk.X, pady=4)
        ttk.Label(row3, text="Referer(可选)：", width=12).pack(side=tk.LEFT)
        self.video_referer_var = tk.StringVar()
        ttk.Entry(row3, textvariable=self.video_referer_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

        # 动作按钮
        btn_row = ttk.Frame(tab)
        btn_row.pack(fill=tk.X, pady=(10, 2))
        self.video_start_btn = ttk.Button(
            btn_row, text="开始下载视频", command=self.on_start_video_download, width=18
        )
        self.video_start_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.video_cancel_btn = ttk.Button(
            btn_row, text="取消任务", command=self.on_cancel, width=12, state=tk.DISABLED
        )
        self.video_cancel_btn.pack(side=tk.LEFT)

    def _build_m3u8_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(tab, text="  M3U8 下载 & 无损转 MP4  ")

        # 第 1 行：M3U8 链接或本地文件
        row1 = ttk.Frame(tab)
        row1.pack(fill=tk.X, pady=4)
        ttk.Label(row1, text="M3U8 来源：", width=12).pack(side=tk.LEFT)
        self.m3u8_source_var = tk.StringVar()
        ttk.Entry(row1, textvariable=self.m3u8_source_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6)
        )
        ttk.Button(
            row1, text="选择本地 .m3u8", command=self._choose_local_m3u8, width=14
        ).pack(side=tk.LEFT)

        # 第 2 行：输出文件名 + 转换模式
        row2 = ttk.Frame(tab)
        row2.pack(fill=tk.X, pady=6)
        ttk.Label(row2, text="输出文件名：", width=12).pack(side=tk.LEFT)
        self.m3u8_name_var = tk.StringVar(value="video_from_m3u8")
        ttk.Entry(row2, textvariable=self.m3u8_name_var, width=24).pack(
            side=tk.LEFT, padx=(0, 10)
        )
        ttk.Label(row2, text=".mp4").pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(row2, text="模式：").pack(side=tk.LEFT)
        self.m3u8_mode_var = tk.StringVar(value=M3U8_MODES[0][0])
        ttk.Combobox(
            row2,
            textvariable=self.m3u8_mode_var,
            values=[label for label, _ in M3U8_MODES],
            state="readonly",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        # 第 3 行：可选 Referer
        row3 = ttk.Frame(tab)
        row3.pack(fill=tk.X, pady=4)
        ttk.Label(row3, text="Referer(可选)：", width=12).pack(side=tk.LEFT)
        self.m3u8_referer_var = tk.StringVar()
        ttk.Entry(row3, textvariable=self.m3u8_referer_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True
        )

        # 动作按钮
        btn_row = ttk.Frame(tab)
        btn_row.pack(fill=tk.X, pady=(10, 2))
        self.m3u8_inspect_btn = ttk.Button(
            btn_row, text="解析清单信息", command=self.on_inspect_m3u8, width=14
        )
        self.m3u8_inspect_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.m3u8_start_btn = ttk.Button(
            btn_row, text="开始下载 / 转 MP4", command=self.on_start_m3u8, width=18
        )
        self.m3u8_start_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.m3u8_cancel_btn = ttk.Button(
            btn_row, text="取消任务", command=self.on_cancel, width=12, state=tk.DISABLED
        )
        self.m3u8_cancel_btn.pack(side=tk.LEFT)

    def _build_progress_and_log(self) -> None:
        prog_frame = ttk.Frame(self.root, padding=(14, 6, 14, 2))
        prog_frame.pack(fill=tk.X)

        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_bar = ttk.Progressbar(
            prog_frame, variable=self.progress_var, maximum=100.0
        )
        self.progress_bar.pack(fill=tk.X)

        self.status_var = tk.StringVar(
            value="就绪：仅用于公开、无 DRM、合法授权的视频与标准 M3U8 流。"
        )
        ttk.Label(prog_frame, textvariable=self.status_var).pack(anchor="w", pady=(4, 0))

        log_frame = ttk.Frame(self.root, padding=(14, 4, 14, 12))
        log_frame.pack(fill=tk.BOTH, expand=True)

        self.log_box = ScrolledText(log_frame, wrap=tk.WORD, height=14, font=("Menlo", 11))
        self.log_box.pack(fill=tk.BOTH, expand=True)
        self._append_log("欢迎使用视频下载工坊！你可以下载公开网页视频，或把在线/本地 .m3u8 无损转成 .mp4。")

    def _choose_output_dir(self) -> None:
        chosen = filedialog.askdirectory(
            title="选择视频保存文件夹", initialdir=self.output_dir_var.get()
        )
        if chosen:
            self.output_dir_var.set(chosen)

    def _choose_local_m3u8(self) -> None:
        chosen = filedialog.askopenfilename(
            title="选择本地 .m3u8 清单文件",
            filetypes=[("HLS Playlist", "*.m3u8 *.m3u"), ("All files", "*.*")],
        )
        if chosen:
            self.m3u8_source_var.set(chosen)
            stem = Path(chosen).stem
            if stem:
                self.m3u8_name_var.set(sanitize_filename(stem, fallback="video_from_m3u8"))

    def _append_log(self, msg: str) -> None:
        def _do() -> None:
            self.log_box.insert(tk.END, msg + "\n")
            self.log_box.see(tk.END)

        self.root.after(0, _do)

    def _set_progress(self, percent: float, status_text: str) -> None:
        def _do() -> None:
            self.progress_var.set(max(0.0, min(100.0, percent)))
            self.status_var.set(status_text)

        self.root.after(0, _do)

    def _set_busy(self, busy: bool) -> None:
        def _do() -> None:
            run_state = tk.DISABLED if busy else tk.NORMAL
            cancel_state = tk.NORMAL if busy else tk.DISABLED
            self.video_start_btn.config(state=run_state)
            self.m3u8_start_btn.config(state=run_state)
            self.m3u8_inspect_btn.config(state=run_state)
            self.video_cancel_btn.config(state=cancel_state)
            self.m3u8_cancel_btn.config(state=cancel_state)

        self.root.after(0, _do)

    def _run_in_background(self, target) -> None:
        if self._worker_thread is not None and self._worker_thread.is_alive():
            messagebox.showinfo("提示", "当前有任务正在运行，请等待完成或先点击取消。")
            return
        self._cancel_event.clear()
        self._set_busy(True)
        self._worker_thread = threading.Thread(target=target, daemon=True)
        self._worker_thread.start()

    def on_cancel(self) -> None:
        self._cancel_event.set()
        self._append_log("[操作] 正在请求取消任务...")

    def on_start_video_download(self) -> None:
        url = self.video_url_var.get().strip()
        if not url:
            messagebox.showwarning("提示", "请先粘贴视频链接。")
            return
        out_dir = Path(self.output_dir_var.get().strip() or Path.home() / "Downloads")
        quality_map = dict(QUALITY_OPTIONS)
        quality_key = quality_map.get(self.quality_label_var.get(), "best")
        referer = self.video_referer_var.get().strip()
        threads = int(self.threads_var.get() or 8)
        playlist = bool(self.playlist_var.get())

        def _task() -> None:
            try:
                self._set_progress(0.0, "正在解析视频信息...")
                self._append_log("\n" + "=" * 56)
                result = download_with_ytdlp(
                    url,
                    out_dir,
                    quality=quality_key,
                    referer=referer,
                    concurrent_fragments=threads,
                    download_playlist=playlist,
                    log_cb=self._append_log,
                    progress_cb=self._set_progress,
                    cancel_event=self._cancel_event,
                )
                self._set_progress(100.0, "下载完成！")
                self._append_log(f"[成功] 保存位置：{result or out_dir}")
                self.root.after(
                    0,
                    lambda: messagebox.showinfo(
                        "下载完成", f"视频已保存至：\n{result or out_dir}"
                    ),
                )
            except DownloadCancelledError as err:
                self._set_progress(0.0, str(err))
                self._append_log(f"[已取消] {err}")
            except Exception as err:
                self._set_progress(0.0, "下载失败")
                self._append_log(f"[失败] {err}")
                self.root.after(
                    0, lambda e=str(err): messagebox.showerror("下载失败", e)
                )
            finally:
                self._set_busy(False)

        self._run_in_background(_task)

    def on_inspect_m3u8(self) -> None:
        source = self.m3u8_source_var.get().strip()
        referer = self.m3u8_referer_var.get().strip()
        if not source:
            messagebox.showwarning("提示", "请先输入 .m3u8 链接或选择本地 .m3u8 文件。")
            return

        def _task() -> None:
            try:
                self._set_progress(10.0, "正在解析 M3U8 清单...")
                info = inspect_m3u8_source(source, referer=referer)
                self._append_log("\n" + "-" * 56)
                self._append_log(info.format_summary())
                self._set_progress(100.0, "清单解析完成")
            except Exception as err:
                self._set_progress(0.0, "清单解析失败")
                self._append_log(f"[解析失败] {err}")
                self.root.after(
                    0, lambda e=str(err): messagebox.showerror("解析失败", e)
                )
            finally:
                self._set_busy(False)

        self._run_in_background(_task)

    def on_start_m3u8(self) -> None:
        source = self.m3u8_source_var.get().strip()
        if not source:
            messagebox.showwarning("提示", "请先输入 .m3u8 链接或选择本地 .m3u8 文件。")
            return

        out_dir = Path(self.output_dir_var.get().strip() or Path.home() / "Downloads")
        stem = sanitize_filename(self.m3u8_name_var.get().strip(), fallback="video_from_m3u8")
        mode_map = dict(M3U8_MODES)
        mode = mode_map.get(self.m3u8_mode_var.get(), "ffmpeg_copy")
        referer = self.m3u8_referer_var.get().strip()

        if mode == "ytdlp_fast" and not is_url(source):
            messagebox.showinfo(
                "提示", "本地 .m3u8 文件请使用 FFmpeg 无损重封装模式（yt-dlp 多线程仅用于在线链接）。"
            )
            return

        def _task() -> None:
            try:
                self._append_log("\n" + "=" * 56)
                if mode == "ytdlp_fast":
                    self._set_progress(0.0, "正在用 yt-dlp 多线程下载 M3U8...")
                    result = download_with_ytdlp(
                        source,
                        out_dir,
                        quality="best",
                        referer=referer,
                        concurrent_fragments=8,
                        custom_stem=stem,
                        log_cb=self._append_log,
                        progress_cb=self._set_progress,
                        cancel_event=self._cancel_event,
                    )
                else:
                    self._set_progress(15.0, "正在用 FFmpeg 合并并封装 MP4...")
                    out_mp4 = out_dir / f"{stem}.mp4"
                    result = convert_m3u8_to_mp4(
                        source,
                        out_mp4,
                        referer=referer,
                        reencode=(mode == "ffmpeg_reencode"),
                        log_cb=self._append_log,
                        cancel_event=self._cancel_event,
                    )

                self._set_progress(100.0, "MP4 转换/下载完成！")
                self._append_log(f"[成功] 输出文件：{result}")
                self.root.after(
                    0,
                    lambda: messagebox.showinfo(
                        "完成", f"MP4 已生成：\n{result}"
                    ),
                )
            except DownloadCancelledError as err:
                self._set_progress(0.0, str(err))
                self._append_log(f"[已取消] {err}")
            except Exception as err:
                self._set_progress(0.0, "转换失败")
                self._append_log(f"[失败] {err}")
                self.root.after(
                    0, lambda e=str(err): messagebox.showerror("转换失败", e)
                )
            finally:
                self._set_busy(False)

        self._run_in_background(_task)


def run_smoke_test() -> None:
    """运行无界面冒烟测试，验证核心模块与界面模块导入无误。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    run_core_self_tests()
    assert len(QUALITY_OPTIONS) == 4
    assert len(M3U8_MODES) == 3
    print("[通过] app_video_toolkit 界面模块与核心引擎冒烟测试全部通过！")


def main() -> None:
    parser = argparse.ArgumentParser(description="视频下载工坊（公开视频 & M3U8 转 MP4）")
    parser.add_argument("--smoke-test", action="store_true", help="运行无界面冒烟测试")
    args = parser.parse_args()

    if args.smoke_test:
        run_smoke_test()
        return

    root = tk.Tk()
    VideoToolkitApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
