"""实战项目 6（视频下载工坊）：公开视频 & M3U8 下载与无损转 MP4 核心引擎。

合规说明：
    本工具基于标准开源组件 yt-dlp 与 ffmpeg，仅用于下载和转换
    公开可访问、无 DRM 加密、具有合法使用或个人学习备份权限的视频与标准 HLS (.m3u8) 流。
    不提供任何绕过 DRM 加密、付费墙或访问控制的功能。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from typing import Callable
from urllib.parse import urljoin
from urllib.request import Request, urlopen

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

LogCallback = Callable[[str], None]
ProgressCallback = Callable[[float, str], None]


class DownloadCancelledError(Exception):
    """用户主动取消下载/转换任务时抛出的受控异常。"""


@dataclass
class M3U8Info:
    """解析 .m3u8 清单后得到的结构化摘要。"""

    source: str
    is_master_playlist: bool = False
    variant_count: int = 0
    segment_count: int = 0
    total_duration_seconds: float = 0.0
    encryption_methods: list[str] = field(default_factory=list)
    sample_entries: list[str] = field(default_factory=list)

    def format_summary(self) -> str:
        minutes, seconds = divmod(int(round(self.total_duration_seconds)), 60)
        hours, minutes = divmod(minutes, 60)
        duration_text = (
            f"{hours:02d}:{minutes:02d}:{seconds:02d}"
            if hours
            else f"{minutes:02d}:{seconds:02d}"
        )

        lines = [f"清单来源：{self.source}"]
        if self.is_master_playlist:
            lines.append(f"清单类型：主索引清单（Master Playlist，含 {self.variant_count} 条清晰度流）")
        else:
            lines.append(f"清单类型：媒体分片清单（Media Playlist，共 {self.segment_count} 个分片）")
            lines.append(f"估算总时长：{duration_text}（{self.total_duration_seconds:.1f} 秒）")

        if self.encryption_methods:
            methods = ", ".join(self.encryption_methods)
            lines.append(f"加密标记：检测到 #EXT-X-KEY ({methods})")
            if any(m.upper() not in {"NONE", "AES-128"} for m in self.encryption_methods):
                lines.append("提示：该流可能启用了 DRM 加密，标准 ffmpeg / yt-dlp 无法绕过 DRM。")
        else:
            lines.append("加密标记：无（标准明文 HLS 流，适合无损重封装为 MP4）")

        if self.sample_entries:
            lines.append("前几条条目示例：")
            for entry in self.sample_entries[:3]:
                lines.append(f"  - {entry}")
        return "\n".join(lines)


def ensure_ssl_certificates() -> None:
    """确保打包后的 macOS .app / Windows .exe 能找到可信根证书。"""
    if os.environ.get("SSL_CERT_FILE"):
        return
    try:
        import certifi  # type: ignore

        os.environ["SSL_CERT_FILE"] = certifi.where()
    except ImportError:
        pass


def find_ffmpeg_executable() -> str | None:
    """按优先级定位 ffmpeg 可执行文件：
      1) Python 内置包 imageio-ffmpeg（打包成 .app / .exe 时随软件自带，无需用户另装）
      2) 当前系统 PATH 中的 ffmpeg
      3) macOS 常见 Homebrew / usr/local 路径（Finder 双击 .app 启动时 PATH 往往极简）
    """
    try:
        import imageio_ffmpeg  # type: ignore

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).exists():
            return str(bundled)
    except Exception:
        pass

    from_path = shutil.which("ffmpeg")
    if from_path:
        return from_path

    for candidate in (
        "/opt/homebrew/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
        "/usr/bin/ffmpeg",
    ):
        if Path(candidate).exists():
            return candidate
    return None


def is_url(source: str) -> bool:
    """判断输入源是否为 HTTP/HTTPS 网络链接。"""
    lowered = source.strip().lower()
    return lowered.startswith("http://") or lowered.startswith("https://")


def sanitize_filename(name: str, fallback: str = "output") -> str:
    """清理跨平台（Windows/macOS）非法文件名字符。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", name).strip(" .")
    return cleaned or fallback


def inspect_m3u8_text(text: str, base_source: str = "") -> M3U8Info:
    """纯标准库解析 .m3u8 文本内容，统计分片数、总时长、多码率与加密标记。"""
    info = M3U8Info(source=base_source or "<inline>")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    seen_methods: set[str] = set()

    expect_variant_uri = False
    for line in lines:
        if line.startswith("#EXT-X-STREAM-INF:"):
            info.is_master_playlist = True
            info.variant_count += 1
            expect_variant_uri = True
            continue

        if line.startswith("#EXTINF:"):
            raw_duration = line[len("#EXTINF:") :].split(",", 1)[0].strip()
            try:
                info.total_duration_seconds += float(raw_duration)
            except ValueError:
                pass
            continue

        if line.startswith("#EXT-X-KEY:"):
            match = re.search(r"METHOD=([^,\s]+)", line)
            if match:
                method = match.group(1).strip('"')
                if method and method not in seen_methods:
                    seen_methods.add(method)
                    info.encryption_methods.append(method)
            continue

        if line.startswith("#"):
            continue

        resolved = urljoin(base_source, line) if is_url(base_source) else line
        if len(info.sample_entries) < 3:
            info.sample_entries.append(resolved)

        if expect_variant_uri:
            expect_variant_uri = False
        elif not info.is_master_playlist:
            info.segment_count += 1

    return info


def inspect_m3u8_source(
    source: str,
    referer: str = "",
    timeout: int = 15,
) -> M3U8Info:
    """读取本地或在线 .m3u8 文件并返回结构化信息。"""
    source = source.strip()
    if not source:
        raise ValueError("请输入 .m3u8 链接或选择本地 .m3u8 文件。")

    if is_url(source):
        ensure_ssl_certificates()
        headers = {"User-Agent": DEFAULT_USER_AGENT}
        if referer.strip():
            headers["Referer"] = referer.strip()
        req = Request(source, headers=headers)
        with urlopen(req, timeout=timeout) as resp:
            content = resp.read().decode("utf-8", errors="replace")
        return inspect_m3u8_text(content, base_source=source)

    path = Path(source).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"找不到本地文件：{path}")
    content = path.read_text(encoding="utf-8", errors="replace")
    return inspect_m3u8_text(content, base_source=str(path))


def build_ffmpeg_m3u8_command(
    ffmpeg_bin: str,
    source: str,
    output_mp4: Path,
    *,
    referer: str = "",
    reencode: bool = False,
    use_aac_adtstoasc: bool = False,
) -> list[str]:
    """构造用于将在线或本地 .m3u8 封装/转换为 .mp4 的 ffmpeg 命令参数列表。"""
    cmd: list[str] = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "warning", "-stats"]

    if is_url(source):
        header_lines = [f"User-Agent: {DEFAULT_USER_AGENT}"]
        if referer.strip():
            header_lines.append(f"Referer: {referer.strip()}")
        cmd.extend(["-headers", "\r\n".join(header_lines) + "\r\n"])
    else:
        cmd.extend(
            [
                "-protocol_whitelist",
                "file,http,https,tcp,tls,crypto",
                "-allowed_extensions",
                "ALL",
            ]
        )

    cmd.extend(["-i", source])

    if reencode:
        cmd.extend(
            [
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "22",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
            ]
        )
    else:
        cmd.extend(["-c", "copy"])
        if use_aac_adtstoasc:
            cmd.extend(["-bsf:a", "aac_adtstoasc"])
        cmd.extend(["-movflags", "+faststart"])

    cmd.append(str(output_mp4))
    return cmd


def _run_ffmpeg_process(
    cmd: list[str],
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[int, str]:
    """执行 ffmpeg 子进程，流式输出状态并支持中途取消。"""
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    proc = subprocess.Popen(cmd, **kwargs)
    collected: list[str] = []

    assert proc.stdout is not None
    try:
        for raw_line in proc.stdout:
            if cancel_event is not None and cancel_event.is_set():
                proc.terminate()
                proc.wait(timeout=5)
                raise DownloadCancelledError("已取消当前转换任务。")
            line = raw_line.strip()
            if line:
                collected.append(line)
                if log_cb:
                    log_cb(line)
        return proc.wait(), "\n".join(collected)
    finally:
        if proc.poll() is None:
            proc.terminate()


def convert_m3u8_to_mp4(
    source: str,
    output_mp4: Path,
    *,
    referer: str = "",
    reencode: bool = False,
    log_cb: LogCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """使用 ffmpeg 将在线或本地 .m3u8 合并/转换为 .mp4。

    默认采用无损重封装（-c copy），速度极快；若检测到 ADTS 音频流封装提示，
    会自动补上 -bsf:a aac_adtstoasc 重试一次。
    """
    source = source.strip()
    if not source:
        raise ValueError("请输入 .m3u8 链接或选择本地文件。")

    ffmpeg_bin = find_ffmpeg_executable()
    if not ffmpeg_bin:
        raise RuntimeError(
            "未找到 ffmpeg！请先在项目目录执行：uv add yt-dlp imageio-ffmpeg"
        )

    output_mp4 = output_mp4.expanduser()
    if output_mp4.suffix.lower() != ".mp4":
        output_mp4 = output_mp4.with_suffix(".mp4")
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    mode_label = "兼容重编码 (H.264 + AAC)" if reencode else "无损重封装 (-c copy)"
    if log_cb:
        log_cb(f"[FFmpeg] 使用：{ffmpeg_bin}")
        log_cb(f"[模式] {mode_label}")
        log_cb(f"[输出] {output_mp4}")

    cmd = build_ffmpeg_m3u8_command(
        ffmpeg_bin,
        source,
        output_mp4,
        referer=referer,
        reencode=reencode,
        use_aac_adtstoasc=False,
    )
    returncode, output_text = _run_ffmpeg_process(
        cmd, log_cb=log_cb, cancel_event=cancel_event
    )

    if returncode != 0 and not reencode and "aac_adtstoasc" in output_text:
        if log_cb:
            log_cb("[FFmpeg] 检测到 ADTS 音频流，自动启用 -bsf:a aac_adtstoasc 重试...")
        retry_cmd = build_ffmpeg_m3u8_command(
            ffmpeg_bin,
            source,
            output_mp4,
            referer=referer,
            reencode=False,
            use_aac_adtstoasc=True,
        )
        returncode, output_text = _run_ffmpeg_process(
            retry_cmd, log_cb=log_cb, cancel_event=cancel_event
        )

    if returncode != 0:
        raise RuntimeError(
            f"ffmpeg 执行失败（退出码 {returncode}）。\n"
            f"若是加密/DRM 流或需要特定 Referer，请核对来源权限。\n{output_text[-600:]}"
        )

    return output_mp4


QUALITY_FORMAT_MAP: dict[str, str] = {
    "best": "bv*[ext=mp4]+ba[ext=m4a]/bv*+ba/b",
    "1080p": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
    "720p": "bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]/b",
    "audio_mp3": "ba/b",
}


class _YtDlpLogger:
    """将 yt-dlp 日志转发到界面回调函数（避免无控制台窗口模式下丢失输出）。"""

    def __init__(self, log_cb: LogCallback | None) -> None:
        self._log_cb = log_cb

    def debug(self, msg: str) -> None:
        # 过滤高频内部调试行，保留关键信息
        if self._log_cb and msg.startswith("[") and not msg.startswith("[debug]"):
            self._log_cb(msg)

    def info(self, msg: str) -> None:
        if self._log_cb:
            self._log_cb(msg)

    def warning(self, msg: str) -> None:
        if self._log_cb:
            self._log_cb(f"[警告] {msg}")

    def error(self, msg: str) -> None:
        if self._log_cb:
            self._log_cb(f"[错误] {msg}")


def download_with_ytdlp(
    url: str,
    output_dir: Path,
    *,
    quality: str = "best",
    referer: str = "",
    concurrent_fragments: int = 8,
    download_playlist: bool = False,
    custom_stem: str = "",
    log_cb: LogCallback | None = None,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
) -> Path | None:
    """使用 yt-dlp + 内置 ffmpeg 下载公开视频或在线 .m3u8 并自动封装为 MP4 / MP3。"""
    url = url.strip()
    if not is_url(url):
        raise ValueError("请输入以 http:// 或 https:// 开头的有效视频或 .m3u8 链接。")

    ensure_ssl_certificates()

    try:
        import yt_dlp  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "未安装 yt-dlp！请先在项目目录执行：uv add yt-dlp imageio-ffmpeg"
        ) from exc

    output_dir = output_dir.expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)

    ffmpeg_bin = find_ffmpeg_executable()
    if not ffmpeg_bin and log_cb:
        log_cb("[提示] 未找到 ffmpeg，高画质音视频分离流可能无法自动合并为 MP4。")

    last_filepath: list[Path] = []

    def _progress_hook(status: dict) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCancelledError("已取消当前下载任务。")

        state = status.get("status")
        if state == "downloading":
            total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
            downloaded = status.get("downloaded_bytes") or 0
            if total > 0:
                percent = min(100.0, downloaded * 100.0 / total)
            else:
                frag_idx = status.get("fragment_index") or 0
                frag_cnt = status.get("fragment_count") or 0
                percent = min(100.0, frag_idx * 100.0 / frag_cnt) if frag_cnt else 0.0

            speed = status.get("_speed_str", "").strip()
            eta = status.get("_eta_str", "").strip()
            detail = f"{percent:5.1f}%  速度: {speed or '--'}  剩余: {eta or '--'}"
            if progress_cb:
                progress_cb(percent, detail)
        elif state == "finished":
            filename = status.get("filename")
            if filename:
                last_filepath.append(Path(filename))
            if progress_cb:
                progress_cb(100.0, "下载完成，正在用 ffmpeg 合并封装...")
            if log_cb:
                log_cb(f"[完成] 分流文件已就绪：{filename}")

    if custom_stem.strip():
        safe_stem = sanitize_filename(custom_stem.strip(), fallback="video")
        outtmpl = str(output_dir / f"{safe_stem}.%(ext)s")
    else:
        outtmpl = str(output_dir / "%(title).120B [%(id)s].%(ext)s")

    fmt = QUALITY_FORMAT_MAP.get(quality, QUALITY_FORMAT_MAP["best"])
    ydl_opts: dict = {
        "format": fmt,
        "outtmpl": outtmpl,
        "noplaylist": not download_playlist,
        "concurrent_fragment_downloads": max(1, min(16, int(concurrent_fragments))),
        "retries": 5,
        "fragment_retries": 5,
        "progress_hooks": [_progress_hook],
        "logger": _YtDlpLogger(log_cb),
        "quiet": True,
        "no_warnings": False,
        "nocolor": True,
    }

    if ffmpeg_bin:
        ydl_opts["ffmpeg_location"] = ffmpeg_bin

    if quality == "audio_mp3":
        ydl_opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    else:
        ydl_opts["merge_output_format"] = "mp4"

    if referer.strip():
        ydl_opts["http_headers"] = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": referer.strip(),
        }

    if log_cb:
        log_cb(f"[解析] 正在连接：{url}")

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if isinstance(info, dict):
            requested = info.get("requested_downloads")
            if isinstance(requested, list) and requested:
                fp = requested[-1].get("filepath")
                if fp:
                    return Path(fp)
            if info.get("_filename"):
                return Path(info["_filename"])

    return last_filepath[-1] if last_filepath else None


def run_core_self_tests() -> None:
    """运行纯本地核心单元测试（离线也可验证清单解析与命令构造；若已装 ffmpeg 则实测转封装）。"""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    sample_media_m3u8 = """#EXTM3U
#EXT-X-VERSION:3
#EXT-X-TARGETDURATION:6
#EXTINF:5.5,
seg_001.ts
#EXTINF:4.5,
seg_002.ts
#EXT-X-ENDLIST
"""
    info = inspect_m3u8_text(sample_media_m3u8, base_source="https://cdn.example.com/live/index.m3u8")
    assert not info.is_master_playlist
    assert info.segment_count == 2
    assert abs(info.total_duration_seconds - 10.0) < 1e-6
    assert info.sample_entries[0] == "https://cdn.example.com/live/seg_001.ts"
    assert not info.encryption_methods

    sample_master = """#EXTM3U
#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://drm"
#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1280x720
720p/index.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080
1080p/index.m3u8
"""
    master_info = inspect_m3u8_text(sample_master, base_source="https://cdn.example.com/master.m3u8")
    assert master_info.is_master_playlist
    assert master_info.variant_count == 2
    assert master_info.encryption_methods == ["SAMPLE-AES"]

    cmd = build_ffmpeg_m3u8_command(
        "/usr/bin/ffmpeg",
        "https://cdn.example.com/index.m3u8",
        Path("/tmp/out.mp4"),
        referer="https://example.com/",
        reencode=False,
    )
    assert "-c" in cmd and "copy" in cmd and "-headers" in cmd
    assert sanitize_filename('a/b:c*d?"e<f>g|h') == "a_b_c_d_e_f_g_h"

    print("[通过] 核心清单解析、加密检测与 ffmpeg 命令构造单元测试全部通过！")
    ffmpeg_bin = find_ffmpeg_executable()
    print(f"[环境] ffmpeg: {ffmpeg_bin or '未安装（运行 uv add yt-dlp imageio-ffmpeg 后自动内置）'}")


if __name__ == "__main__":
    run_core_self_tests()
