#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

if command -v uv >/dev/null 2>&1 && [ -f "$APP_DIR/../pyproject.toml" ]; then
  RUNNER=(uv run --directory "$APP_DIR/..")
else
  RUNNER=()
fi

echo "1) 运行核心冒烟测试..."
"${RUNNER[@]}" python "$APP_DIR/app_video_toolkit.py" --smoke-test

echo "2) 使用 PyInstaller 打包 macOS 独立 .app（内置 FFmpeg 与 yt-dlp）..."
"${RUNNER[@]}" pyinstaller \
  --noconfirm \
  --windowed \
  --paths "$APP_DIR" \
  --distpath "$APP_DIR/dist" \
  --workpath "$APP_DIR/build" \
  --specpath "$APP_DIR" \
  --collect-all imageio_ffmpeg \
  --collect-submodules yt_dlp \
  --collect-data certifi \
  --name "Video-Toolkit" \
  "$APP_DIR/app_video_toolkit.py"

echo "3) 生成可分享压缩包..."
ditto -c -k --sequesterRsrc --keepParent \
  "$APP_DIR/dist/Video-Toolkit.app" \
  "$APP_DIR/dist/Video-Toolkit-macOS.zip"

echo "打包完成："
echo "  App: $APP_DIR/dist/Video-Toolkit.app"
echo "  Zip: $APP_DIR/dist/Video-Toolkit-macOS.zip"
