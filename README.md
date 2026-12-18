# 视频下载工坊（Video & M3U8 Toolkit）

跨平台桌面小工具（支持 **macOS `.app`** 与 **Windows `.exe`**），内置 `yt-dlp` 与 `FFmpeg`，开箱即用、无需额外安装命令行依赖。

> **合规声明**：本软件仅用于下载和转换**公开可访问、无 DRM 加密、具有合法授权或个人学习备份权限**的视频及标准 `.m3u8`（HLS）流，不提供任何绕过 DRM 加密、付费墙或访问控制的功能。

## 直接下载使用（给朋友）

前往 **[Releases 页面](https://github.com/suzhaxigua/video/releases)**，点击最新版下方的 Assets 直接下载（**无需登录 GitHub**）：

- **Windows 用户**：下载 `Video-Toolkit.exe`，双击即可运行。
  - 若弹出 Windows SmartScreen“未知发布者”提示，点击 **更多信息 → 仍要运行**。
- **macOS 用户**：下载 `Video-Toolkit-macOS.zip`，解压得到 `Video-Toolkit.app`。
  - 首次打开未签名 App 时，若提示“无法验证开发者”或“已损坏”，在终端执行一次：
    ```bash
    xattr -cr ~/Downloads/Video-Toolkit.app
    ```
    或在 **系统设置 → 隐私与安全性** 底部点击「仍要打开」。

## 核心功能

1. **公开视频下载（B 站 / 常见公开网站）**
   - 支持选择 `最高画质 MP4`、`1080P`、`720P` 或 `仅提取音频 MP3`
   - 支持多线程分片下载（默认 8 线程）、合集/多 P 选项与可选 `Referer`
   - 后台线程运行，支持实时进度条与随时取消任务
2. **M3U8 下载 & 无损转 MP4**
   - 同时支持 **在线 `.m3u8` 链接** 与 **本地 `.m3u8` 文件**
   - 一键 **解析清单信息**：查看分片数、估算总时长、多清晰度主清单及加密标记
   - 默认采用 FFmpeg **无损重封装（`-c copy`）**，极速零画质损失；同时提供 `yt-dlp` 多线程下载模式与 `H.264 + AAC` 兼容重编码模式

## 从源码运行

```bash
pip install -r requirements.txt
python app_video_toolkit.py
```

## 发布新版本（自动打包 Windows `.exe` + macOS `.app`）

```bash
git tag v1.0.1
git push origin main --tags
```

推送 `v*` 标签后，GitHub Actions 会自动在云端构建 Windows `.exe` 和 macOS `.app.zip` 并发布到 Releases 页面。
