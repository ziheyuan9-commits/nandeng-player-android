#!/usr/bin/env bash
# 南灯播放器 · Android APK 一键构建脚本（在 WSL / Linux 里跑）
# 用法：bash build_android.sh
set -e

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_SRC="$APP_DIR/app"

echo "============================================"
echo " 南灯播放器 · Android APK 构建"
echo "============================================"
echo "项目目录: $APP_SRC"

cd "$APP_SRC"

# 1. 建 Python 3.11 虚拟环境（PySide6 Android wheel 只支持 3.10/3.11）
if [ ! -d .venv ]; then
  echo "[1/6] 创建 Python 3.11 虚拟环境..."
  python3.11 -m venv .venv
fi
source .venv/bin/activate

# 2. 装构建工具
echo "[2/6] 安装构建工具..."
pip install -q --upgrade pip
pip install -q buildozer cpython pyside6==6.9.1 pyside6-android-deploy==6.9.1

# 3. 下载 Android wheel（如果还没有）
mkdir -p wheels
if [ ! -f wheels/pyside6-6.9.1-6.9.1-cp311-cp311-android_aarch64.whl ]; then
  echo "[3/6] 下载 PySide6 Android wheel（约 66MB）..."
  curl -L --fail -o wheels/pyside6-6.9.1-6.9.1-cp311-cp311-android_aarch64.whl \
    "https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.9.1-6.9.1-cp311-cp311-android_aarch64.whl"
fi
if [ ! -f wheels/shiboken6-6.9.1-6.9.1-cp311-cp311-android_aarch64.whl ]; then
  echo "[3/6] 下载 Shiboken6 Android wheel..."
  curl -L --fail -o wheels/shiboken6-6.9.1-6.9.1-cp311-cp311-android_aarch64.whl \
    "https://download.qt.io/official_releases/QtForPython/shiboken6/shiboken6-6.9.1-6.9.1-cp311-cp311-android_aarch64.whl"
fi

# 4. 装运行依赖（这些要打进 APK）
echo "[4/6] 安装运行依赖..."
pip install -q yt-dlp requests charset-normalizer==2.1.1

# 5. 自动下载 Android SDK/NDK
echo "[5/6] 准备 Android SDK/NDK（首次约 2GB，耐心等）..."
python -c "
from pyside6_android_deploy import download_sdk  # noqa
" 2>/dev/null || echo "  (SDK/NDK 将在 deploy 时自动下载)"

# 6. 构建 APK
echo "[6/6] 开始构建 APK（首次可能 20-40 分钟）..."
pyside6-android-deploy --config-file pysidedeploy.spec --force --verbose

APK=$(find "$APP_SRC" -name "*.apk" -type f | head -1)
if [ -n "$APK" ]; then
  echo ""
  echo "============================================"
  echo " 构建成功！"
  echo " APK 位置: $APK"
  echo " 大小: $(du -h "$APK" | cut -f1)"
  echo "============================================"
else
  echo "构建结束但没找到 APK，请检查上面的日志。"
fi
