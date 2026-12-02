# -*- coding: utf-8 -*-
"""南灯播放器 · Android / 桌面通用路径与平台适配。

安卓端所有可写数据都落在 App 私有目录，不依赖任何 Windows 路径。
桌面调试时用 android/data/ 做隔离，方便和 U 盘版互不干扰。
"""

import os
import sys
from pathlib import Path

IS_ANDROID = sys.platform == "android" or bool(os.environ.get("ANDROID_ROOT"))


def _app_dir() -> Path:
    if IS_ANDROID:
        try:
            from PySide6.QtCore import QStandardPaths

            p = Path(QStandardPaths.writableLocation(QStandardPaths.AppDataLocation))
            if str(p) and p.is_absolute():
                return p
        except Exception:
            pass
    # 桌面调试：android/data
    return Path(__file__).resolve().parents[2] / "data"


APP_DIR = _app_dir()
CONFIG_DIR = APP_DIR / "config"
DOWNLOAD_DIR = APP_DIR / "downloads"
GENERATED_DIR = CONFIG_DIR / "generated"
COOKIE_FILE = CONFIG_DIR / "cookies.txt"
SETTINGS_FILE = CONFIG_DIR / "settings.json"

for _d in (APP_DIR, CONFIG_DIR, DOWNLOAD_DIR, GENERATED_DIR):
    try:
        _d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass


def ffmpeg_path() -> str:
    """安卓端优先用随包预置的 ffmpeg（nativeLibraryDir），桌面调试用 PATH。"""
    if IS_ANDROID:
        candidates = [
            Path("/data/app") / "lib" / "libffmpeg.so",
            Path("/system/bin/ffmpeg"),
            APP_DIR / "lib" / "libffmpeg.so",
        ]
        for p in candidates:
            if p.exists():
                return str(p)
        return ""
    import shutil

    return shutil.which("ffmpeg") or ""


def curl_path() -> str:
    """安卓没有 System32\\curl.exe，交给调用方走 urllib 兜底。"""
    if IS_ANDROID:
        return ""
    root = os.environ.get("SystemRoot")
    if root:
        p = Path(root) / "System32" / "curl.exe"
        if p.exists():
            return str(p)
    return "curl"
