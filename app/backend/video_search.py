# -*- coding: utf-8 -*-
"""联网视频搜索与播放地址解析。

来源：
- B 站：公开搜索/信息/播放接口 + 访客 cookie
- YouTube：yt-dlp（网络可达时）
- 互联网档案馆：公开 metadata API，公共领域资源直链
- Netflix：JustWatch 公开 GraphQL 查片单，只给官方网页链接（不播放、不下载）
- 通用网页：Bing RSS（返回网页链接，可交给浏览器打开）

只读取平台公开接口，不存储任何用户隐私数据。
"""

import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from paths import APP_DIR, SETTINGS_FILE, IS_ANDROID, curl_path  # noqa: E402

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://www.bilibili.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

SOURCES = {
    "哔哩哔哩": "bilibili",
    "爱奇艺": "iqiyi",
    "优酷": "youku",
    "芒果 TV": "mgtv",
    "YouTube": "youtube",
    "互联网档案馆": "archive",
    "Netflix 片单": "netflix",
    "通用网页": "web",
}

# 这几家的正片都受版权/DRM 限制，只能跳官方网页播放，不能在播放器内解析流。
# 统一走「双击交给浏览器」分支，右键下载禁用。
BROWSER_ONLY_SOURCES = ("web", "netflix", "iqiyi", "youku", "mgtv")

# 链接解析：这些扩展名视为可直接交给 mpv 播放的媒体直链
DIRECT_VIDEO_EXTS = (
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".ts",
    ".m4v", ".wmv", ".mpg", ".mpeg", ".m3u8",
)


settings_cache = None


def _settings():
    """读取本地设置（只取搜索相关字段，不依赖界面模块）。"""
    global settings_cache
    if settings_cache is None:
        try:
            settings_cache = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except Exception:
            settings_cache = {}
    return settings_cache


def invalidate_settings_cache():
    """UI 改了 settings.json 后调用，让后续读取立即生效。"""
    global settings_cache
    settings_cache = None


def detect_proxy():
    """返回当前代理地址（空字符串表示直连）。

    由 settings.json 的 "proxy_mode" 决定：
      - "off"     强制直连
      - "manual"  用 "proxy" 字段指定的地址
      - "system" / 未设置  读 Windows 系统代理（Clash / v2ray 写入注册表）
    """
    settings = _settings()
    mode = str(settings.get("proxy_mode", "system") or "system").strip().lower()
    if mode == "off":
        return ""
    manual = str(settings.get("proxy", "") or "").strip()
    if mode == "manual":
        if not manual:
            return ""
        return manual if "://" in manual else "http://" + manual
    if os.name != "nt":
        # Android / Linux：读系统代理（手机 WiFi 里设的代理），读不到就直连
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtNetwork import QNetworkProxy, QNetworkProxyFactory

            for pxy in QNetworkProxyFactory.systemProxyForUrl(
                QUrl("https://www.youtube.com")
            ):
                if pxy.type() == QNetworkProxy.HttpProxy and pxy.hostName():
                    host, port = pxy.hostName(), pxy.port()
                    return f"http://{host}:{port}" if port else f"http://{host}"
        except Exception:
            pass
        return ""
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
        )
        try:
            enabled = int(winreg.QueryValueEx(key, "ProxyEnable")[0])
            server = str(winreg.QueryValueEx(key, "ProxyServer")[0])
        finally:
            winreg.CloseKey(key)
    except Exception:
        return ""
    if not enabled:
        return ""
    server = server.strip()
    if not server:
        return ""
    if "=" in server:  # 形如 http=127.0.0.1:7897;https=127.0.0.1:7897
        parts = {}
        for chunk in server.split(";"):
            if "=" in chunk:
                name, value = chunk.split("=", 1)
                parts[name.strip().lower()] = value.strip()
        server = parts.get("https") or parts.get("http") or ""
    if not server:
        return ""
    return server if "://" in server else "http://" + server


def _request(url, timeout=15, extra_headers=None, proxy=""):
    headers = dict(HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    request = urllib.request.Request(url, headers=headers)
    # 显式指定代理（空字典 = 直连），避免被系统里失效的环境变量代理拖住
    handler = urllib.request.ProxyHandler(
        {"http": proxy, "https": proxy} if proxy else {}
    )
    opener = urllib.request.build_opener(handler)
    with opener.open(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def _curl_get(url, timeout=25, proxy=""):
    """用系统 curl 兜底：部分代理下 Python 的 TLS 握手会被中断。"""
    import subprocess

    exe = curl_path()
    if not exe:
        raise RuntimeError("网络请求失败，且当前环境没有 curl 兜底")
    args = [
        exe, "-sS", "--http1.1",
        "--max-time", str(timeout), "-A", USER_AGENT,
    ]
    if proxy:
        args += ["-x", proxy]
    args.append(url)
    last_error = ""
    for attempt in range(3):
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                timeout=timeout + 5,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception as exc:
            last_error = str(exc)[:100]
            continue
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", "replace")
        last_error = (proc.stderr.decode("utf-8", "replace").strip() or str(proc.returncode))[:120]
    raise RuntimeError("网络请求失败：" + last_error)


def _http_get(url, timeout=20, proxy=""):
    """先走 urllib，失败一律改用系统 curl 兜底。

    代理链路下 archive.org 时不时会 TLS 握手失败或被直接掐断
    （RemoteDisconnected），所以不再只匹配 SSL 关键词，任何异常都重试一次。
    """
    try:
        return _request(url, timeout=timeout, proxy=proxy)
    except Exception:
        return _curl_get(url, timeout=timeout, proxy=proxy)


def _clean_title(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    return html.unescape(text).strip()


def _fmt_count(value):
    """把播放量数字压成中文习惯的短串：92082 -> 9.2万。"""
    try:
        num = int(float(value))
    except (TypeError, ValueError):
        return ""
    if num < 0:
        return ""
    if num < 10000:
        return str(num)
    if num < 100000000:
        return f"{num / 10000:.1f}万".replace(".0万", "万")
    return f"{num / 100000000:.1f}亿".replace(".0亿", "亿")


# ---------- 封面图 ----------

def _curl_get_bytes(url, timeout=15, proxy="", headers=None):
    """用系统 curl 取二进制（图片），自动跟随重定向。"""
    import subprocess

    exe = curl_path()
    if not exe:
        raise RuntimeError("图片请求失败，且当前环境没有 curl 兜底")
    args = [
        exe, "-sSL", "--http1.1", "--max-time", str(timeout), "-A", USER_AGENT,
    ]
    if proxy:
        args += ["-x", proxy]
    for name, value in (headers or {}).items():
        lower = name.lower()
        if lower == "user-agent":
            continue
        if lower == "referer":
            args += ["-e", value]
            continue
        args += ["-H", f"{name}: {value}"]
    args.append(url)
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout + 5,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except Exception:
        return b""
    return proc.stdout if proc.returncode == 0 else b""


def fetch_cover(url, source="", timeout=12):
    """下载搜索结果封面，返回图片二进制（失败返回空 bytes）。

    B 站封面直连并带 Referer（防盗链）；YouTube / 档案馆按需走系统代理。
    Netflix 海报走 JustWatch 图片 CDN，通常直连可达，直连失败再退代理。
    便携环境里的 Qt 带 qwebp / qjpeg 插件，webp 与 jpg 都能直接解码。
    """
    url = (url or "").strip()
    if not url:
        return b""
    if url.startswith("//"):
        url = "https:" + url
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "image/avif,image/webp,image/apng,image/jpeg,image/png,*/*;q=0.8",
    }
    if source == "bilibili":
        headers["Referer"] = "https://www.bilibili.com/"

    def _fetch(proxy):
        request = urllib.request.Request(url, headers=headers)
        handler = urllib.request.ProxyHandler(
            {"http": proxy, "https": proxy} if proxy else {}
        )
        opener = urllib.request.build_opener(handler)
        try:
            with opener.open(request, timeout=timeout) as response:
                data = response.read()
            if data:
                return data
        except Exception:
            pass
        return _curl_get_bytes(url, timeout=timeout, proxy=proxy, headers=headers)

    if source in ("bilibili", "web", "iqiyi", "youku", "mgtv", "direct"):
        return _fetch("")
    if source in ("netflix", "generic"):
        return _fetch("") or _fetch(detect_proxy())
    return _fetch(detect_proxy())


# ---------- B 站 ----------

_bili_cookie = None


def _bili_cookies():
    """访问首页获取访客 cookie（buvid3），B 站接口需要。"""
    global _bili_cookie
    if _bili_cookie:
        return _bili_cookie
    try:
        request = urllib.request.Request("https://www.bilibili.com/", headers=HEADERS)
        with urllib.request.urlopen(request, timeout=12) as response:
            raw = response.headers.get("Set-Cookie", "")
        match = re.search(r"buvid3=([^;]+)", raw)
        _bili_cookie = "buvid3=" + match.group(1) if match else ""
    except Exception:
        _bili_cookie = ""
    return _bili_cookie


def _bili_api(url, timeout=15):
    cookie = _bili_cookies()
    headers = {"Cookie": cookie} if cookie else {}
    data = json.loads(_request(url, timeout=timeout, extra_headers=headers))
    return data


def search_bilibili(keyword, page=1):
    """搜索 B 站视频，返回统一结果列表。"""
    query = urllib.parse.urlencode(
        {"search_type": "video", "keyword": keyword, "page": page}
    )
    data = _bili_api("https://api.bilibili.com/x/web-interface/search/type?" + query)
    if data.get("code") != 0:
        raise RuntimeError(data.get("message") or "B 站搜索失败")
    rows = (data.get("data") or {}).get("result") or []

    results = []
    for row in rows:
        bvid = row.get("bvid")
        if not bvid:
            continue
        cover = row.get("pic") or ""
        if cover.startswith("//"):
            cover = "https:" + cover
        results.append({
            "source": "bilibili",
            "source_name": "哔哩哔哩",
            "id": bvid,
            "title": _clean_title(row.get("title")),
            "author": row.get("author") or "",
            "duration": row.get("duration") or "",
            "stats": "  ".join(x for x in (
                f"▶ {_fmt_count(row.get('play'))}播放" if row.get("play") else "",
                f"{_fmt_count(row.get('video_review'))}弹幕" if row.get("video_review") else "",
            ) if x),
            "cover": cover,
            "url": f"https://www.bilibili.com/video/{bvid}",
            "description": _clean_title(row.get("description")),
        })
    return results


def resolve_bilibili(bvid):
    """把 B 站视频解析成 mpv 可播放的直链。"""
    view = _bili_api(
        "https://api.bilibili.com/x/web-interface/view?bvid=" + urllib.parse.quote(bvid)
    )
    if view.get("code") != 0:
        raise RuntimeError(view.get("message") or "无法读取视频信息")
    info = view.get("data") or {}
    cid = info.get("cid")
    if not cid:
        raise RuntimeError("视频没有可用的 cid")

    play = _bili_api(
        "https://api.bilibili.com/x/player/playurl?"
        + urllib.parse.urlencode({
            "bvid": bvid,
            "cid": cid,
            "qn": 64,
            "fnval": 0,
        })
    )
    if play.get("code") != 0:
        raise RuntimeError(play.get("message") or "无法获取播放地址")
    durl = (play.get("data") or {}).get("durl") or []
    if not durl:
        raise RuntimeError("该视频没有可播放的流地址")
    return {
        "url": durl[0].get("url"),
        "headers": "Referer: https://www.bilibili.com/",
        "title": info.get("title") or bvid,
    }


def _bilibili_ids(bvid):
    """返回 (视频信息, cid)，多个接口都要先查一次基础信息。"""
    view = _bili_api(
        "https://api.bilibili.com/x/web-interface/view?bvid=" + urllib.parse.quote(bvid)
    )
    if view.get("code") != 0:
        raise RuntimeError(view.get("message") or "无法读取视频信息")
    info = view.get("data") or {}
    cid = info.get("cid")
    if not cid:
        raise RuntimeError("视频没有可用的 cid")
    return info, cid


def _bilibili_playurl(bvid, cid, qn):
    play = _bili_api(
        "https://api.bilibili.com/x/player/playurl?"
        + urllib.parse.urlencode({
            "bvid": bvid,
            "cid": cid,
            "qn": qn,
            "fnval": 0,
            "fourk": 1,
        })
    )
    if play.get("code") != 0:
        raise RuntimeError(play.get("message") or "无法获取播放地址")
    return play.get("data") or {}


def bilibili_qualities(bvid):
    """查询该视频当前账号可选的清晰度，返回 [(qn, 名称), ...]（从高到低）。"""
    info, cid = _bilibili_ids(bvid)
    data = _bilibili_playurl(bvid, cid, 127)
    qns = data.get("accept_quality") or []
    descs = data.get("accept_description") or []
    rows = []
    for index, qn in enumerate(qns):
        try:
            value = int(qn)
        except (TypeError, ValueError):
            continue
        name = descs[index] if index < len(descs) else f"{value}"
        name = re.sub(r"^(流畅|清晰|高清|超高清)\s*", "", str(name)).strip() or str(value)
        rows.append((value, name))
    if not rows:
        rows = [(80, "1080P"), (64, "720P"), (32, "480P"), (16, "360P")]
    return rows


def bilibili_parts(bvid, qn=80):
    """返回 (标题, [分段直链], 实际清晰度)，供下载使用。"""
    info, cid = _bilibili_ids(bvid)
    data = _bilibili_playurl(bvid, cid, qn)
    durl = data.get("durl") or []
    urls = [str(part.get("url")) for part in durl if part.get("url")]
    if not urls:
        raise RuntimeError("该视频没有可下载的流地址")
    try:
        actual = int(data.get("quality") or qn)
    except (TypeError, ValueError):
        actual = qn
    return info.get("title") or bvid, urls, actual


# ---------- YouTube ----------

def _youtube_available(timeout=6):
    """探测 YouTube 是否可达（走代理），避免 yt-dlp 长时间卡住。"""
    try:
        _request("https://www.youtube.com/robots.txt", timeout=timeout, proxy=detect_proxy())
        return True
    except Exception:
        return False


def search_youtube(keyword, limit=20):
    """用 yt-dlp 搜索 YouTube，返回统一结果列表。"""
    proxy = detect_proxy()
    if not _youtube_available():
        raise RuntimeError("当前网络无法访问 YouTube，请检查网络或代理设置")
    try:
        import yt_dlp
    except ImportError:
        raise RuntimeError("未安装 yt-dlp 解析组件")

    options = {
        "quiet": True,
        "extract_flat": True,
        "skip_download": True,
        "no_warnings": True,
        "playlistend": limit,
        "socket_timeout": 10,
        "retries": 0,
        "fragment_retries": 0,
    }
    if proxy:
        options["proxy"] = proxy
    options.update(_cookie_opts())
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info("ytsearch" + str(limit) + ":" + keyword, download=False)
    except Exception as exc:
        message = str(exc)
        if "Temporary failure" in message or "timed out" in message or "Unable to download" in message:
            raise RuntimeError("当前网络无法访问 YouTube，请检查网络连接")
        raise RuntimeError(message[:180])

    results = []
    for entry in (info or {}).get("entries") or []:
        if not entry:
            continue
        video_id = entry.get("id") or ""
        thumbs = entry.get("thumbnails") or []
        cover = ""
        if thumbs:
            best = max(
                thumbs,
                key=lambda t: (t.get("width") or 0) * (t.get("height") or 0),
            )
            cover = best.get("url") or thumbs[0].get("url", "")
        results.append({
            "source": "youtube",
            "source_name": "YouTube",
            "id": video_id,
            "title": entry.get("title") or video_id,
            "author": entry.get("uploader") or "",
            "duration": str(entry.get("duration") or ""),
            "stats": (
                f"▶ {_fmt_count(entry.get('view_count'))}次观看"
                if entry.get("view_count") else ""
            ),
            "cover": cover,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "description": "",
        })
    return results


def resolve_youtube(url):
    """解析 YouTube 视频为直链。"""
    proxy = detect_proxy()
    if not _youtube_available():
        raise RuntimeError("当前网络无法访问 YouTube，请检查网络或代理设置")
    try:
        import yt_dlp
    except ImportError:
        raise RuntimeError("未安装 yt-dlp 解析组件")
    options = {
        "quiet": True,
        "skip_download": True,
        "no_warnings": True,
        # YouTube 现在多数只有 DASH 分流，取「视频流 + 音频流」两条
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        "socket_timeout": 10,
        "retries": 1,
    }
    if proxy:
        options["proxy"] = proxy
    options.update(_cookie_opts())
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        message = str(exc)
        if "format is not available" in message:
            raise RuntimeError("该视频没有可播放的清晰度，换一个试试")
        raise RuntimeError(message[:180])

    video_url = info.get("url") or ""
    audio_url = ""
    for fmt in info.get("requested_formats") or []:
        if fmt.get("vcodec") not in (None, "none") and not video_url:
            video_url = fmt.get("url") or ""
        elif fmt.get("acodec") not in (None, "none"):
            audio_url = fmt.get("url") or ""
    # 单流格式（音视频在一起）时 requested_formats 为空，audio_url 留空即可
    if not video_url:
        raise RuntimeError("无法取得视频流地址")
    return {
        "url": video_url,
        "audio": audio_url,
        "headers": "",
        "proxy": proxy,
        "title": info.get("title") or url,
    }


# ---------- 国内平台入口（爱奇艺 / 优酷 / 芒果 TV） ----------
# 三家正片都有版权保护，播放器内只能发现、不能解析流，全部跳官方网页播放。
# 爱奇艺有公开搜索接口能拿片单详情；优酷/芒果的搜索接口有反爬，
# 退而求其次做成「输入片名 -> 打开官方搜索页」的入口卡片。

IQIYI_SEARCH_API = "https://search.video.iqiyi.com/o"


def search_iqiyi(keyword, limit=20):
    """用爱奇艺公开搜索接口拿片单（标题/封面/年份/集数/官方链接）。"""
    params = {
        "key": keyword,
        "pn": 0,
        "np": max(1, min(50, int(limit))),
        "if": "html5",  # 关键：不加这个参数接口只返回空结果
    }
    url = IQIYI_SEARCH_API + "?" + urllib.parse.urlencode(params)
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://so.iqiyi.com/",
        "Accept": "application/json, text/plain, */*",
    }
    # 国内站直连优先，失败再试系统代理
    try:
        text = _request(url, timeout=20, extra_headers=headers, proxy="")
    except Exception:
        try:
            text = _request(
                url, timeout=20, extra_headers=headers, proxy=detect_proxy()
            )
        except Exception:
            return []
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    docs = ((data.get("data") or {}).get("docinfos")) or []
    results = []
    for doc in docs:
        album = doc.get("albumDocInfo") or {}
        title = _clean_title(str(album.get("albumTitle") or ""))
        official = str(album.get("albumLink") or "").strip()
        if not title or not official.startswith("http"):
            continue
        if official.startswith("http://"):
            official = "https://" + official[len("http://"):]
        cover = str(album.get("albumImg") or album.get("albumVImage") or "").strip()
        if cover.startswith("http://"):
            cover = "https://" + cover[len("http://"):]
        year = str(album.get("releaseDate") or "")[:4]
        channel = str(album.get("channel") or "").split(",")[0]
        episodes = album.get("itemTotalNumber")
        meta = " · ".join(
            x for x in (year, channel, f"{episodes}集" if episodes else "") if x
        )
        score = album.get("score")
        results.append({
            "source": "iqiyi",
            "source_name": "爱奇艺",
            "id": str(album.get("albumId") or official),
            "title": title,
            "author": meta or "爱奇艺",
            "duration": "",
            "stats": f"★ {score}分" if isinstance(score, (int, float)) and score else "",
            "cover": cover,
            "url": official,
            "description": "爱奇艺官方页面（需爱奇艺账号，正片受版权保护无法在播放器内播放）",
        })
    return results


def _search_platform_entry(keyword, source, source_name, search_url):
    """生成一个跳官方搜索页的入口卡片（用于有反爬、拿不到片单的平台）。"""
    text = (keyword or "").strip()
    if not text:
        return []
    return [{
        "source": source,
        "source_name": source_name,
        "id": search_url,
        "title": f"在{source_name}搜索「{text}」",
        "author": f"{source_name} · 官方搜索页",
        "duration": "",
        "cover": "",
        "url": search_url,
        "description": (
            f"双击用浏览器打开{source_name}搜索结果（正片受版权保护，"
            "需在官方网页/App 内播放）"
        ),
    }]


def search_youku(keyword, limit=20):
    """优酷搜索页有反爬，返回跳官方搜索页的入口卡片。"""
    url = "https://so.youku.com/search_video/q_" + urllib.parse.quote(keyword)
    return _search_platform_entry(keyword, "youku", "优酷", url)


def search_mgtv(keyword, limit=20):
    """芒果 TV 搜索接口有反爬，返回跳官方搜索页的入口卡片。"""
    url = "https://so.mgtv.com/so?q=" + urllib.parse.quote(keyword)
    return _search_platform_entry(keyword, "mgtv", "芒果 TV", url)


# ---------- Netflix 片单（JustWatch 公开 GraphQL） ----------
# 只做「这片在 Netflix 上」的发现和跳转：拿官方 netflix.com 链接交给浏览器，
# 不解析视频流、不下载。Netflix 正片有 Widevine DRM，第三方播放器本来就播不了。

JUSTWATCH_API = "https://apis.justwatch.com/graphql"
JUSTWATCH_IMAGES = "https://images.justwatch.com"

_JW_QUERY = """query SearchNetflix(
  $filter: TitleFilter!, $country: Country!, $language: Language!,
  $first: Int!, $profile: PosterProfile, $formatPoster: ImageFormat,
  $offerFilter: OfferFilter!
) {
  popularTitles(country: $country, filter: $filter, first: $first, sortBy: POPULAR) {
    edges { node {
      id objectType
      content(country: $country, language: $language) {
        title originalReleaseYear runtime shortDescription fullPath
        posterUrl(profile: $profile, format: $formatPoster)
        genres { shortName }
        scoring { imdbScore tmdbScore }
      }
      offers(country: $country, platform: WEB, filter: $offerFilter) {
        monetizationType standardWebURL package { clearName shortName }
      }
    } }
  }
}"""


def _jw_country():
    """JustWatch 的地区代码；用户可在设置里改 netflix_region。"""
    return str(_settings().get("netflix_region") or "US").strip().upper()[:2]


def search_netflix(keyword, limit=20):
    """搜 Netflix 片单，返回带官方链接的统一结果结构。"""
    country = _jw_country()
    language = "zh-CN" if country in ("CN", "HK", "TW", "SG") else "en"
    body = {
        "operationName": "SearchNetflix",
        "variables": {
            "filter": {
                "searchQuery": keyword,
                "packages": ["nfx"],  # JustWatch 里 Netflix 的 provider id
                "includeTitlesWithoutUrl": True,
            },
            "country": country,
            "language": language,
            "first": max(1, min(50, int(limit))),
            "profile": "S718",
            "formatPoster": "JPG",
            "offerFilter": {"bestOnly": True},
        },
        "query": _JW_QUERY,
    }
    # JustWatch 通常直连可达；先直连，失败再试系统代理（代理未必对境外站都通）
    try:
        text = _jw_post(body, proxy="")
    except Exception:
        try:
            text = _jw_post(body, proxy=detect_proxy())
        except Exception:
            return []
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    if data.get("errors"):
        return []

    results = []
    try:
        edges = data["data"]["popularTitles"]["edges"]
    except (KeyError, TypeError):
        return []
    for edge in edges:
        node = edge.get("node") or {}
        content = node.get("content") or {}
        offers = node.get("offers") or []
        # 只保留真正有 Netflix 订阅链接的条目
        official = next(
            (
                o.get("standardWebURL") for o in offers
                if "netflix.com/title/" in str(o.get("standardWebURL") or "")
            ),
            "",
        )
        if not official:
            continue
        poster = str(content.get("posterUrl") or "")
        if poster.startswith("/"):
            poster = JUSTWATCH_IMAGES + poster
        year = content.get("originalReleaseYear") or ""
        runtime = content.get("runtime") or ""
        genres = "/".join(
            str(g.get("shortName")) for g in (content.get("genres") or []) if g.get("shortName")
        )
        score = (content.get("scoring") or {}).get("imdbScore")
        meta = " · ".join(x for x in (str(year), f"{runtime}分钟" if runtime else "", genres) if x)
        title = _clean_title(str(content.get("title") or ""))
        if not title:
            continue
        results.append({
            "source": "netflix",
            "source_name": "Netflix",
            "id": str(node.get("id") or official),
            "title": title,
            "author": meta or "Netflix 片单",
            "duration": "",
            "stats": f"★ IMDb {score}" if isinstance(score, (int, float)) else "",
            "cover": poster,
            "url": official,
            "description": _clean_title(str(content.get("shortDescription") or "")),
        })
    return results


def _jw_post(body, proxy="", timeout=20):
    """JustWatch 要 POST JSON；urllib 失败时用系统 curl 兜底。"""
    payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        JUSTWATCH_API, data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    handler = urllib.request.ProxyHandler(
        {"http": proxy, "https": proxy} if proxy else {}
    )
    opener = urllib.request.build_opener(handler)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.read().decode("utf-8", errors="replace")
    except Exception:
        pass
    # curl 兜底：走代理时 Python 的 TLS 握手偶尔会被掐断
    import subprocess

    curl = curl_path()
    if not curl:
        raise RuntimeError("JustWatch 请求失败，且当前环境没有 curl 兜底")
    args = [
        curl, "-sS", "--http1.1", "--max-time", str(timeout),
        "-H", "Content-Type: application/json",
        "-A", USER_AGENT,
        "--data-binary", "@-",
    ]
    if proxy:
        args += ["-x", proxy]
    args.append(JUSTWATCH_API)
    proc = subprocess.run(
        args, input=payload, capture_output=True, timeout=timeout + 5,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if proc.returncode != 0:
        raise RuntimeError("JustWatch 请求失败")
    return proc.stdout.decode("utf-8", "replace")


# ---------- 通用网页搜索 ----------

def search_web(keyword):
    """用 Bing RSS 搜索视频页面，返回网页链接结果。"""
    query = urllib.parse.urlencode({"q": keyword + " 视频", "format": "rss"})
    xml = _request("https://cn.bing.com/search?" + query, timeout=15)
    items = re.findall(r"<item>(.*?)</item>", xml, re.DOTALL)
    results = []
    for item in items:
        title = re.search(r"<title>(.*?)</title>", item, re.DOTALL)
        link = re.search(r"<link>(.*?)</link>", item, re.DOTALL)
        desc = re.search(r"<description>(.*?)</description>", item, re.DOTALL)
        if not (title and link):
            continue
        url = html.unescape(link.group(1).strip())
        results.append({
            "source": "web",
            "source_name": "网页",
            "id": url,
            "title": _clean_title(title.group(1)),
            "author": urllib.parse.urlparse(url).netloc,
            "duration": "",
            "cover": "",
            "url": url,
            "description": _clean_title(desc.group(1)) if desc else "",
        })
    return results


# ---------- 互联网档案馆（archive.org） ----------
# 公共领域电影、纪录片、大学公开课等，可直接取到 mp4 直链播放。

ARCHIVE_VIDEO_EXTS = (".mp4", ".webm", ".mkv", ".ogv", ".avi")


def _archive_query(keyword, rows):
    query = f"({keyword}) AND mediatype:(movies)"
    params = [
        ("q", query),
        ("fl[]", "identifier"),
        ("fl[]", "title"),
        ("fl[]", "year"),
        ("fl[]", "downloads"),
        ("rows", str(rows)),
        ("page", "1"),
        ("output", "json"),
    ]
    return "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(params)


def search_archive(keyword, limit=20):
    """搜索 archive.org 的影片条目。"""
    proxy = detect_proxy()
    raw = _http_get(_archive_query(keyword, limit), timeout=25, proxy=proxy)
    data = json.loads(raw)
    docs = (data.get("response") or {}).get("docs") or []

    results = []
    for doc in docs:
        identifier = doc.get("identifier")
        if not identifier:
            continue
        title = doc.get("title")
        if isinstance(title, list):
            title = title[0] if title else identifier
        results.append({
            "source": "archive",
            "source_name": "互联网档案馆",
            "id": identifier,
            "title": html.unescape(str(title or identifier)),
            "author": (doc.get("year") or "").__str__(),
            "duration": "",
            "stats": (
                f"↓ {_fmt_count(doc.get('downloads'))}次下载"
                if doc.get("downloads") else ""
            ),
            "cover": f"https://archive.org/services/img/{identifier}",
            "url": f"https://archive.org/details/{identifier}",
            "description": "",
        })
    return results


def resolve_archive(identifier, prefer="small"):
    """取条目里的视频直链；prefer="original" 时优先原始大文件。"""
    proxy = detect_proxy()
    raw = _http_get(
        "https://archive.org/metadata/" + urllib.parse.quote(identifier),
        timeout=25,
        proxy=proxy,
    )
    data = json.loads(raw)
    meta = data.get("metadata") or {}
    files = data.get("files") or []

    candidates = []
    for item in files:
        name = str(item.get("name") or "")
        lower = name.lower()
        if not lower.endswith(ARCHIVE_VIDEO_EXTS):
            continue
        if "thumb" in lower or lower.endswith(".gif"):
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if size <= 0:  # 档案馆里常有 0 字节的占位文件，别选它
            continue
        candidates.append((size, name))
    if not candidates:
        raise RuntimeError("该条目里没有可播放的视频文件")

    # 默认优先 mp4 且优先 archive.org 生成的小体积衍生版（512kb / access），
    # 避免为了一个几百 MB 的原片在代理下缓冲太久；prefer="original" 则反之。
    def score(item):
        size, name = item
        lower = name.lower()
        is_mp4 = 0 if lower.endswith(".mp4") else 1
        derivative = 0 if any(k in lower for k in ("512kb", "access", "_small")) else 1
        if prefer == "original":
            return (is_mp4, -size)
        return (is_mp4, derivative, size)

    candidates.sort(key=score)
    name = candidates[0][1]
    title = meta.get("title")
    if isinstance(title, list):
        title = title[0] if title else identifier
    return {
        "url": f"https://archive.org/download/{identifier}/{urllib.parse.quote(name)}",
        "headers": "",
        "proxy": proxy,
        "title": html.unescape(str(title or identifier)),
    }


# ---------- 统一入口 ----------

def search(keyword, source="bilibili", page=1):
    if source == "bilibili":
        return search_bilibili(keyword, page)
    if source == "iqiyi":
        return search_iqiyi(keyword)
    if source == "youku":
        return search_youku(keyword)
    if source == "mgtv":
        return search_mgtv(keyword)
    if source == "youtube":
        return search_youtube(keyword)
    if source == "archive":
        return search_archive(keyword)
    if source == "netflix":
        return search_netflix(keyword)
    if source == "web":
        return search_web(keyword)
    raise RuntimeError("未知搜索来源：" + str(source))


def resolve(result):
    """把搜索结果解析为可播放地址；网页结果返回 None。"""
    source = result.get("source")
    # X 等源解析时已缓存直链，直接用，避免二次请求抖动
    if result.get("_resolved"):
        return result["_resolved"]
    if source == "bilibili":
        return resolve_bilibili(result["id"])
    if source == "youtube":
        return resolve_youtube(result["url"])
    if source == "archive":
        return resolve_archive(result["id"])
    if source == "generic":
        return resolve_generic(result["url"])
    if source == "direct":
        # 直链本身即可播放，原样交给 mpv
        return {
            "url": result["url"],
            "headers": result.get("headers", ""),
            "proxy": result.get("proxy", ""),
            "title": result.get("title") or "在线视频",
        }
    # netflix / web 都只有网页链接，交给浏览器打开
    return None


YOUTUBE_QUALITIES = [
    ("best", "最佳画质"),
    (1080, "1080P"),
    (720, "720P"),
    (480, "480P"),
    (360, "360P"),
]


def qualities(result):
    """返回可选的下载清晰度 [(value, 名称), ...]，网页结果没有。"""
    source = result.get("source")
    if source == "bilibili":
        return bilibili_qualities(result["id"])
    if source == "youtube":
        return list(YOUTUBE_QUALITIES)
    if source == "archive":
        return [("small", "小体积版（推荐）"), ("original", "原始文件（大）")]
    if source == "generic":
        if result.get("_direct_url"):
            return [("best", "最高画质")]
        return list(YOUTUBE_QUALITIES)
    if source == "direct":
        # 直链本身就是某个清晰度的成品，没有二次选择
        return []
    return []


# ---------- 通用链接解析 ----------
# 把用户粘贴的单个视频链接归一化成搜索结果同结构，之后播放/下载/封面全走现成链路。
# 只解析用户自己给出的链接，不内置任何站点片源库；能否解析取决于 yt-dlp / 直链规则。

_BILI_BV_RE = re.compile(r"BV[0-9A-Za-z]{10}")
_YT_ID_RE = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/)([0-9A-Za-z_-]{11})")
_ARCHIVE_ID_RE = re.compile(r"archive\.org/details/([^/?#]+)")


def _cookie_opts():
    """读取 cookie 配置，合并进 yt-dlp options。"""
    from cookie_util import ytdlp_cookie_options

    return ytdlp_cookie_options()


def _ytdlp_meta(url, proxy=""):
    """用 yt-dlp 只取元信息（不下载），返回 info dict。"""
    try:
        import yt_dlp
    except ImportError:
        raise RuntimeError("未安装 yt-dlp 解析组件")
    options = {
        "quiet": True,
        "skip_download": True,
        "no_warnings": True,
        "socket_timeout": 12,
        "retries": 1,
        "noplaylist": True,
    }
    if proxy:
        options["proxy"] = proxy
    options.update(_cookie_opts())
    with yt_dlp.YoutubeDL(options) as ydl:
        return ydl.extract_info(url, download=False) or {}


def parse_link(url):
    """解析一个视频链接，返回与搜索结果同结构的 dict。

    支持：B 站 / YouTube / 互联网档案馆 / 媒体直链 / yt-dlp 可解析的其它站点。
    不认识的网页返回 source="web"，由调用方交给浏览器打开。
    """
    url = (url or "").strip()
    if not url:
        raise RuntimeError("请输入视频链接")
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    lower = url.lower()
    path = urllib.parse.urlparse(url).path.lower()

    # B 站：视频页链接
    if "bilibili.com" in lower or "b23.tv" in lower:
        match = _BILI_BV_RE.search(url)
        if match:
            bvid = match.group(0)
            info = _bili_api(
                "https://api.bilibili.com/x/web-interface/view?bvid=" + urllib.parse.quote(bvid)
            )
            if info.get("code") != 0:
                raise RuntimeError(info.get("message") or "无法读取 B 站视频信息")
            data = info.get("data") or {}
            cover = data.get("pic") or ""
            if cover.startswith("//"):
                cover = "https:" + cover
            return {
                "source": "bilibili",
                "source_name": "哔哩哔哩",
                "id": bvid,
                "title": _clean_title(data.get("title") or bvid),
                "author": (data.get("owner") or {}).get("name") or "",
                "duration": str(data.get("duration") or ""),
                "stats": "",
                "cover": cover,
                "url": f"https://www.bilibili.com/video/{bvid}",
                "description": "",
            }
        # 短链 / 其它 B 站页面：交给 yt-dlp 兜底
        return _parse_generic(url)

    # X / 推特
    if "x.com" in lower or "twitter.com" in lower:
        return _parse_x(url)

    # YouTube
    if "youtube.com" in lower or "youtu.be" in lower:
        match = _YT_ID_RE.search(url)
        proxy = detect_proxy()
        try:
            info = _ytdlp_meta(url, proxy)
        except Exception:
            if match:
                # 网络暂时不可达时也给出结果，双击时 resolve 会再报具体错误
                vid = match.group(1)
                return {
                    "source": "youtube", "source_name": "YouTube", "id": vid,
                    "title": vid, "author": "", "duration": "", "stats": "",
                    "cover": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    "url": url, "description": "",
                }
            raise
        vid = info.get("id") or (match.group(1) if match else "")
        thumbs = info.get("thumbnails") or []
        cover = ""
        if thumbs:
            best = max(
                thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0)
            )
            cover = best.get("url") or thumbs[0].get("url", "")
        return {
            "source": "youtube",
            "source_name": "YouTube",
            "id": vid,
            "title": _clean_title(info.get("title") or vid or url),
            "author": info.get("uploader") or "",
            "duration": str(info.get("duration") or ""),
            "stats": (
                f"▶ {_fmt_count(info.get('view_count'))}次观看"
                if info.get("view_count") else ""
            ),
            "cover": cover,
            "url": info.get("webpage_url") or url,
            "description": "",
        }

    # 互联网档案馆条目页
    match = _ARCHIVE_ID_RE.search(url)
    if match:
        identifier = match.group(1)
        raw = _http_get(
            "https://archive.org/metadata/" + urllib.parse.quote(identifier),
            timeout=25, proxy=detect_proxy(),
        )
        meta = (json.loads(raw).get("metadata") or {})
        title = meta.get("title")
        if isinstance(title, list):
            title = title[0] if title else identifier
        return {
            "source": "archive",
            "source_name": "互联网档案馆",
            "id": identifier,
            "title": _clean_title(html.unescape(str(title or identifier))),
            "author": str(meta.get("creator") or ""),
            "duration": "",
            "stats": "",
            "cover": f"https://archive.org/services/img/{urllib.parse.quote(identifier)}",
            "url": url,
            "description": "",
        }

    # 媒体直链
    if path.endswith(DIRECT_VIDEO_EXTS) or "m3u8" in path:
        name = urllib.parse.unquote(urllib.parse.urlparse(url).path.rsplit("/", 1)[-1])
        return {
            "source": "direct",
            "source_name": "视频直链",
            "id": "",
            "title": _clean_title(name) or "在线视频",
            "author": "", "duration": "", "stats": "", "cover": "",
            "url": url, "description": "",
        }

    # 其它站点：yt-dlp 通用解析
    return _parse_generic(url)


def _parse_x(url):
    """解析 X / 推特公开推文视频。

    X 的视频通常是音视频合一的 mp4，没有 YouTube 那种 DASH 分流。
    这里一次请求就把最佳直链和格式列表缓存进结果，播放/下载都不用再请求，
    规避 X 偶发的 IncompleteRead 抖动。
    """
    proxy = detect_proxy()
    # X 的元数据接口经常返回不完整 JSON，重试几次
    info = None
    last_error = ""
    for attempt in range(3):
        try:
            info = _ytdlp_meta(url, proxy)
            if info and (info.get("formats") or info.get("url")):
                break
            info = None
        except Exception as exc:
            last_error = str(exc)
        if attempt < 2:
            time.sleep(0.6 * (attempt + 1))
    if not info:
        raise RuntimeError(
            "无法解析该推文：" + (last_error[:120] if last_error else "可能需登录或受保护")
        )

    # 从格式里挑一个音视频合一的 mp4，优先分辨率高的
    candidates = []       # 音视频合一
    video_only = []       # 只有视频轨（可能需要另挂音轨）
    for fmt in info.get("formats") or []:
        if not isinstance(fmt, dict) or not fmt.get("url"):
            continue
        vcodec = fmt.get("vcodec")
        acodec = fmt.get("acodec")
        if vcodec in (None, "none"):
            continue  # 跳过纯音频轨
        width = int(fmt.get("width") or 0)
        height = int(fmt.get("height") or 0)
        entry = (height * width, height, fmt)
        if acodec not in (None, "none"):
            candidates.append(entry)
        else:
            video_only.append(entry)
    # 优先合一格式；实在没有就用最高的视频轨
    pool = candidates if candidates else video_only
    pool.sort(key=lambda x: x[0], reverse=True)

    direct_url = ""
    play_info = None
    if pool:
        best = pool[0][2]
        direct_url = best.get("url") or ""
        play_info = {
            "url": direct_url,
            "audio": "",  # X 的 mp4 通常音视频合一，无需挂音轨
            "headers": "",
            "proxy": proxy,
            "title": info.get("title") or url,
        }
    elif info.get("url"):
        direct_url = info.get("url")
        play_info = {
            "url": direct_url, "audio": "", "headers": "",
            "proxy": proxy, "title": info.get("title") or url,
        }
    if not direct_url:
        raise RuntimeError("这条推文没有可播放的视频流")

    cover = info.get("thumbnail") or ""
    return {
        "source": "generic",
        "source_name": "X",
        "id": str(info.get("id") or ""),
        "title": _clean_title(info.get("title") or url),
        "author": info.get("uploader") or "",
        "duration": str(info.get("duration") or ""),
        "stats": (
            f"▶ {_fmt_count(info.get('view_count'))}次观看"
            if info.get("view_count") else ""
        ),
        "cover": cover,
        "url": info.get("webpage_url") or url,
        "description": "",
        # 缓存：播放/下载直接用，不再请求 X
        "_resolved": play_info,
        "_direct_url": direct_url,
    }


def _parse_generic(url):
    """yt-dlp 兜底解析，失败则标记为网页链接交给浏览器。"""
    try:
        info = _ytdlp_meta(url, detect_proxy())
    except Exception as exc:
        raise RuntimeError("无法解析该链接：" + str(exc)[:140])
    if not info or not info.get("url") and not info.get("formats"):
        return {
            "source": "web", "source_name": "网页链接", "id": "",
            "title": _clean_title(info.get("title") or url) if info else url,
            "author": "", "duration": "", "stats": "", "cover": "",
            "url": url, "description": "",
        }
    name = info.get("title") or url
    return {
        "source": "generic",
        "source_name": "在线视频",
        "id": str(info.get("id") or ""),
        "title": _clean_title(name),
        "author": info.get("uploader") or "",
        "duration": str(info.get("duration") or ""),
        "stats": (
            f"▶ {_fmt_count(info.get('view_count'))}次观看"
            if info.get("view_count") else ""
        ),
        "cover": info.get("thumbnail") or "",
        "url": info.get("webpage_url") or url,
        "description": "",
    }


def resolve_generic(url):
    """yt-dlp 通用站点解析为 mpv 可播直链（音视频分流返回 audio）。"""
    try:
        import yt_dlp
    except ImportError:
        raise RuntimeError("未安装 yt-dlp 解析组件")
    proxy = detect_proxy()
    options = {
        "quiet": True,
        "skip_download": True,
        "no_warnings": True,
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        "socket_timeout": 12,
        "retries": 1,
    }
    if proxy:
        options["proxy"] = proxy
    options.update(_cookie_opts())
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False) or {}

    video_url = info.get("url") or ""
    audio_url = ""
    for fmt in info.get("requested_formats") or []:
        if fmt.get("vcodec") not in (None, "none") and not video_url:
            video_url = fmt.get("url") or ""
        elif fmt.get("acodec") not in (None, "none"):
            audio_url = fmt.get("url") or ""
    if not video_url:
        raise RuntimeError("无法取得视频流地址")
    return {
        "url": video_url,
        "audio": audio_url,
        "headers": "",
        "proxy": proxy,
        "title": info.get("title") or url,
    }
