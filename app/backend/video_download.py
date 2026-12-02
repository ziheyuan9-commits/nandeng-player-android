# -*- coding: utf-8 -*-
"""把联网搜索到的视频保存到本地。

分派规则：
- 哔哩哔哩：直链 mp4/flv，带 Referer（防盗链）；分段视频用 ffmpeg 拼接
- YouTube：交给 yt-dlp，音视频分离时由 ffmpeg 合并
- 互联网档案馆：直链下载，按需走系统代理
- 通用网页：只有网页链接，不支持下载

所有网络请求都显式指定代理，不依赖环境变量里的失效代理。
"""

import os
import re
import sys
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from paths import APP_DIR, DOWNLOAD_DIR, IS_ANDROID, curl_path, ffmpeg_path as _android_ffmpeg_path  # noqa: E402

# 桌面调试时借用 U 盘版自带的 ffmpeg；安卓端走 paths.ffmpeg_path()
FFMPEG_EXE = Path(__file__).resolve().parents[2] / "runtime" / "ffmpeg" / "ffmpeg.exe"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

CHUNK = 256 * 1024
PROGRESS_INTERVAL = 0.25


class DownloadCancelled(Exception):
    """用户主动取消下载。"""


def ffmpeg_path():
    """安卓用随包预置的 ffmpeg，桌面用 U 盘版或系统 PATH。"""
    if IS_ANDROID:
        return _android_ffmpeg_path()
    if FFMPEG_EXE.is_file():
        return str(FFMPEG_EXE)
    return shutil.which("ffmpeg") or ""


def safe_filename(title, ext=""):
    """把标题变成 Windows 合法文件名，并补上扩展名。"""
    name = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", title or "")
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > 90:
        name = name[:90].rstrip(" .")
    if not name:
        name = "video"
    if ext and not name.lower().endswith(ext.lower()):
        name += ext
    return name


def unique_path(folder, filename):
    """同名文件自动加 (1)、(2)，不覆盖已有文件。"""
    folder = Path(folder)
    path = folder / filename
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(1, 1000):
        candidate = folder / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    return folder / f"{stem}-{os.getpid()}{suffix}"


def _open_url(url, headers=None, proxy=""):
    request = urllib.request.Request(url, headers=dict(headers or {}))
    handler = urllib.request.ProxyHandler(
        {"http": proxy, "https": proxy} if proxy else {}
    )
    return urllib.request.build_opener(handler).open(request, timeout=30)


def download_stream(url, target, headers=None, proxy="", progress=None, cancel=None):
    """流式下载到 target，返回文件路径。

    先用 urllib（有 Content-Length，进度精确）；代理下 Python 的 TLS 握手
    偶尔会被中断（archive.org 尤其明显），这时自动改用系统 curl 兜底。
    """
    target = Path(target)
    try:
        return _stream_urllib(url, target, headers, proxy, progress, cancel)
    except DownloadCancelled:
        raise
    except Exception:
        return _stream_curl(url, target, headers, proxy, progress, cancel)


def _stream_urllib(url, target, headers, proxy, progress, cancel):
    temp = target.with_name(target.name + ".part")
    done = 0
    total = 0
    last_emit = 0.0
    try:
        with _open_url(url, headers, proxy) as response:
            ctype = (response.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                raise RuntimeError("服务器返回的是网页而不是视频文件")
            total = int(response.headers.get("Content-Length") or 0)
            with open(temp, "wb") as fp:
                while True:
                    if cancel and cancel():
                        raise DownloadCancelled()
                    chunk = response.read(CHUNK)
                    if not chunk:
                        break
                    fp.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if progress and now - last_emit >= PROGRESS_INTERVAL:
                        last_emit = now
                        progress(done, total)
        if done == 0:
            raise RuntimeError("服务器没有返回任何数据")
        if progress:
            progress(done, total or done)
        os.replace(temp, target)
        return target
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def _curl_exe():
    exe = curl_path()
    if not exe:
        raise RuntimeError("下载失败，且当前环境没有 curl 兜底")
    return exe


def _stream_curl(url, target, headers, proxy, progress, cancel):
    """curl 兜底：拿不到总大小，用已下载字节做不确定进度。"""
    temp = target.with_name(target.name + ".part")
    args = [_curl_exe(), "-sSLf", "--http1.1", "-o", str(temp)]
    if proxy:
        args += ["-x", proxy]
    for name, value in (headers or {}).items():
        lower = name.lower()
        if lower == "user-agent":
            args += ["-A", value]
        elif lower == "referer":
            args += ["-e", value]
        else:
            args += ["-H", f"{name}: {value}"]
    args.append(url)

    try:
        if temp.exists():
            temp.unlink()
    except OSError:
        pass

    try:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        while proc.poll() is None:
            if cancel and cancel():
                proc.kill()
                proc.wait()
                raise DownloadCancelled()
            if progress and temp.exists():
                progress(temp.stat().st_size, 0)
            time.sleep(0.3)
        if proc.returncode != 0:
            detail = (proc.stderr.read().decode("utf-8", "replace") or "").strip()[:160]
            raise RuntimeError(
                "下载失败：" + (detail or f"curl 退出码 {proc.returncode}")
            )
        if not temp.is_file() or temp.stat().st_size == 0:
            raise RuntimeError("下载失败：没有收到数据")
        size = temp.stat().st_size
        os.replace(temp, target)
        if progress:
            progress(size, 0)
        return target
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise


def _concat_parts(parts, target):
    """用 ffmpeg 把分段视频无损拼接（B 站老视频 / 番剧可能是多段）。"""
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError("缺少 ffmpeg，无法合并分段视频")
    list_file = target.with_name(target.name + ".concat.txt")
    with open(list_file, "w", encoding="utf-8") as fp:
        for part in parts:
            path = str(part).replace("\\", "/").replace("'", "'\\''")
            fp.write(f"file '{path}'\n")
    try:
        proc = subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-f", "concat", "-safe", "0",
                "-i", str(list_file), "-c", "copy", str(target),
            ],
            capture_output=True,
            timeout=3600,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    finally:
        try:
            list_file.unlink()
        except OSError:
            pass
    if proc.returncode != 0 or not target.is_file():
        detail = proc.stderr.decode("utf-8", "replace").strip()[:200]
        raise RuntimeError("合并分段视频失败：" + (detail or f"退出码 {proc.returncode}"))
    return target


# ---------- 各来源 ----------

def _download_bilibili(result, folder, progress, cancel, quality=None):
    from video_search import bilibili_parts

    try:
        qn = int(quality) if quality is not None else 80
    except (TypeError, ValueError):
        qn = 80
    title, urls, _actual = bilibili_parts(result["id"], qn)
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://www.bilibili.com/",
        "Accept": "*/*",
    }
    first_path = urllib.parse.urlparse(urls[0]).path.lower()
    ext = ".flv" if first_path.endswith(".flv") else ".mp4"

    if len(urls) == 1:
        target = unique_path(folder, safe_filename(title, ext))
        return download_stream(urls[0], target, headers, "", progress, cancel)

    # 多段：逐段落盘后用 ffmpeg 拼接，进度按已完成段数粗估
    parts = []
    try:
        for index, url in enumerate(urls, 1):
            part = folder / f".ndl-{index:02d}{ext}"
            download_stream(url, part, headers, "", None, cancel)
            if progress:
                progress(index, len(urls))
            parts.append(part)
        merged = unique_path(folder, safe_filename(title, ".mp4"))
        return _concat_parts(parts, merged)
    finally:
        for part in parts:
            try:
                part.unlink()
            except OSError:
                pass


def _youtube_format(quality=None):
    """按目标清晰度拼 yt-dlp 格式串，始终优先 H.264 + AAC。"""
    avc = "bestvideo[vcodec^=avc1]+bestaudio[acodec^=mp4a]"
    fallback = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
    try:
        height = int(quality)
    except (TypeError, ValueError):
        return avc + "/" + fallback
    if height <= 0:
        return avc + "/" + fallback
    return (
        f"{avc.replace('bestvideo[', f'bestvideo[height<={height}][')}"
        f"/bestvideo[height<={height}]+bestaudio/best[height<={height}]/best"
    )


def _download_youtube(result, folder, progress, cancel, quality=None):
    import yt_dlp
    from video_search import detect_proxy

    proxy = detect_proxy()
    ffmpeg = ffmpeg_path()

    def hook(data):
        if cancel and cancel():
            raise DownloadCancelled()
        if progress is None:
            return
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            progress(data.get("downloaded_bytes") or 0, total)
        elif status == "finished":
            size = data.get("total_bytes") or data.get("downloaded_bytes") or 0
            progress(size, size)

    options = {
        "outtmpl": str(Path(folder) / "%(title).80s.%(ext)s"),
        # 优先级：H.264（剪辑软件 / 老设备兼容性最好），再按用户选的清晰度收窄
        "format": _youtube_format(quality),
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "windowsfilenames": True,
        "retries": 3,
        "progress_hooks": [hook],
    }
    if proxy:
        options["proxy"] = proxy
    if ffmpeg:
        options["ffmpeg_location"] = ffmpeg
    try:
        from cookie_util import ytdlp_cookie_options

        options.update(ytdlp_cookie_options())
    except ImportError:
        pass

    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(result["url"], download=True) or {}
        for entry in info.get("requested_downloads") or []:
            filepath = entry.get("filepath")
            if filepath and Path(filepath).is_file():
                return Path(filepath)
        guess = Path(ydl.prepare_filename(info))
        for candidate in (guess, guess.with_suffix(".mp4"), guess.with_suffix(".mkv")):
            if candidate.is_file():
                return candidate
    raise RuntimeError("下载完成但没找到输出文件")


def _download_archive(result, folder, progress, cancel, quality=None):
    from video_search import resolve_archive

    info = resolve_archive(result["id"], prefer=quality or "small")
    url = info.get("url") or ""
    if not url:
        raise RuntimeError("该条目里没有可下载的视频文件")
    suffix = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).suffix
    if not suffix or len(suffix) > 6:
        suffix = ".mp4"
    title = info.get("title") or result.get("title") or result.get("id")
    target = unique_path(folder, safe_filename(title, suffix))
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    return download_stream(
        url, target, headers, info.get("proxy", ""), progress, cancel
    )


# ---------- 统一入口 ----------

def _download_direct(result, folder, progress=None, cancel=None):
    """下载媒体直链：按 URL 后缀定扩展名，带基础 UA。"""
    url = result["url"]
    suffix = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).suffix
    if not suffix or suffix.lower() not in (
        ".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".ts",
        ".m4v", ".wmv", ".mpg", ".mpeg",
    ):
        suffix = ".mp4"
    title = result.get("title") or "video"
    target = unique_path(folder, safe_filename(title, suffix))
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    return download_stream(
        url, target, headers, result.get("proxy", ""), progress, cancel
    )


def download_video(result, folder, progress=None, cancel=None, quality=None):
    """按来源下载视频，返回本地文件 Path。quality 由调用方按来源解释。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    source = result.get("source")
    if source == "bilibili":
        return _download_bilibili(result, folder, progress, cancel, quality)
    if source == "youtube":
        return _download_youtube(result, folder, progress, cancel, quality)
    if source == "archive":
        return _download_archive(result, folder, progress, cancel, quality)
    if source == "generic":
        # X 等源解析时已缓存直链，直接流式下载，不再请求平台
        if result.get("_direct_url"):
            return _download_direct(
                {**result, "url": result["_direct_url"]}, folder, progress, cancel
            )
        return _download_youtube(result, folder, progress, cancel, quality)
    if source == "direct":
        return _download_direct(result, folder, progress, cancel)
    raise RuntimeError("该来源只提供网页链接，没有可下载的视频文件")
