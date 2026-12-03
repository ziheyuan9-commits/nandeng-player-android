# -*- coding: utf-8 -*-
"""南灯播放器 · Android 版入口。

PySide6 Android wheel 已确认包含 QtWidgets / QtMultimedia / QtNetwork。
所有路径来自 backend/paths.py，不依赖任何 Windows 组件。
"""

import json
import os
import sys
import threading
from pathlib import Path

_APP = Path(__file__).resolve().parent
sys.path.insert(0, str(_APP))
sys.path.insert(0, str(_APP / "backend"))

from PySide6.QtCore import Qt, QTimer, QUrl, Signal, QObject, QStandardPaths, QEvent
from PySide6.QtGui import QFont, QColor, QPainter, QPen, QKeySequence, QGuiApplication
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QComboBox, QListWidget, QListWidgetItem, QSlider, QStackedWidget,
    QProgressBar, QMessageBox, QPlainTextEdit, QScrollArea, QFrame, QSizePolicy,
    QFileDialog, QCheckBox,
)

from backend.paths import APP_DIR, CONFIG_DIR, DOWNLOAD_DIR, SETTINGS_FILE, IS_ANDROID
from backend import video_search, video_download, cookie_util, cloud_subtitle
from player_core import create_backend

# ---------------------------------------------------------------------------
# 全局配置
# ---------------------------------------------------------------------------

DEFAULT_SETTINGS = {
    "volume": 80,
    "source": "bilibili",
    "proxy_mode": "system",
    "proxy": "",
    "download_dir": "",
    "cookie_raw": "",
    "cookie_source": "",
    "cloud_asr_provider": "openai",
    "cloud_asr_endpoint": "",
    "cloud_asr_model": "",
    "cloud_asr_key": "",
    "cloud_asr_lang": "zh",
}


def load_settings():
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return {**DEFAULT_SETTINGS, **data}
    except Exception:
        return dict(DEFAULT_SETTINGS)


def save_settings(data):
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        video_search.invalidate_settings_cache()
    except Exception:
        pass


SETTINGS = load_settings()


def tr_ms(ms):
    try:
        ms = max(0, int(ms))
    except (TypeError, ValueError):
        return "00:00"
    s, ms = divmod(ms, 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# ---------------------------------------------------------------------------
# 字幕浮层：自己解析 SRT 画在视频上（不依赖 Qt 字幕轨）
# ---------------------------------------------------------------------------

class SubtitleOverlay(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAutoFillBackground(False)
        self._lines = []
        self._text = ""
        self.set_font()

    def set_font(self):
        size = max(16, int(min(self.width(), self.height()) * 0.045)) if self.width() else 22
        f = QFont()
        f.setPointSize(size)
        f.setBold(True)
        self.setFont(f)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.set_font()

    def load_srt(self, path):
        try:
            raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
        except Exception:
            self.clear()
            return
        import re
        blocks = re.split(r"\n\s*\n", raw.strip())
        self._lines = []
        for block in blocks:
            parts = block.strip().splitlines()
            if len(parts) < 2:
                continue
            m = re.search(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})", parts[1])
            if not m:
                continue
            g = [int(x) for x in m.groups()]
            start = ((g[0] * 60 + g[1]) * 60 + g[2]) * 1000 + g[3]
            end = ((g[4] * 60 + g[5]) * 60 + g[6]) * 1000 + g[7]
            text = " ".join(p.strip() for p in parts[2:] if p.strip())
            if text:
                self._lines.append((start, end, text))
        self.update()

    def clear(self):
        self._lines = []
        self._text = ""
        self.update()

    def at(self, ms):
        text = ""
        for start, end, line in self._lines:
            if start <= ms <= end:
                text = line
                break
        if text != self._text:
            self._text = text
            self.update()

    def paintEvent(self, event):
        if not self._text:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        fm = p.fontMetrics()
        lines = self._text.split("\\N") if "\\N" in self._text else [self._text]
        width = min(self.width() - 24, max(fm.horizontalAdvance(x) for x in lines) + 28)
        height = len(lines) * fm.height() + 18
        x = (self.width() - width) // 2
        y = self.height() - height - int(self.height() * 0.06)
        p.fillRect(x, y, width, height, QColor(0, 0, 0, 170))
        p.setPen(QPen(QColor("#ffffff")))
        for i, line in enumerate(lines):
            p.drawText(x + 14, y + 14 + i * fm.height(), line)
        p.end()


# ---------------------------------------------------------------------------
# 播放页
# ---------------------------------------------------------------------------

class PlayPage(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.backend = create_backend(self)
        self.backend.positionChanged.connect(self._on_pos)
        self.backend.durationChanged.connect(self._on_dur)
        self.backend.stateChanged.connect(self._on_state)
        self.backend.errorOccurred.connect(self._on_error)
        self.backend.set_volume(SETTINGS.get("volume", 80))
        self._current = ""
        self._seeking = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 视频区
        self.video_host = QWidget()
        self.video_host.setStyleSheet("background:#000;")
        vl = QVBoxLayout(self.video_host)
        vl.setContentsMargins(0, 0, 0, 0)
        vw = self.backend.video_widget()
        if vw is not None:
            vw.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            vl.addWidget(vw)
        else:
            self.no_video = QLabel(
                "当前后端无内嵌画面\n请用系统播放器打开\n（QtMultimedia 不可用）"
            )
            self.no_video.setAlignment(Qt.AlignCenter)
            self.no_video.setStyleSheet("color:#9aa;")
            vl.addWidget(self.no_video)
        self.subtitle = SubtitleOverlay(self.video_host)
        root.addWidget(self.video_host, 1)

        # 标题
        self.title = QLabel("未播放")
        self.title.setAlignment(Qt.AlignCenter)
        self.title.setStyleSheet("font-size:15px; font-weight:bold; padding:6px;")
        root.addWidget(self.title)

        # 进度
        bar = QHBoxLayout()
        self.pos_label = QLabel("00:00")
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(0, 1000)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider.sliderReleased.connect(self._seek_done)
        self.dur_label = QLabel("00:00")
        bar.addWidget(self.pos_label)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.dur_label)
        root.addLayout(bar)

        # 控制
        ctl = QHBoxLayout()
        self.btn_play = QPushButton("▶ 播放")
        self.btn_play.setMinimumHeight(44)
        self.btn_play.clicked.connect(self.toggle)
        self.btn_stop = QPushButton("■ 停止")
        self.btn_stop.setMinimumHeight(44)
        self.btn_stop.clicked.connect(self.backend.stop)
        self.btn_sub = QPushButton("字幕：关")
        self.btn_sub.setMinimumHeight(44)
        self.btn_sub.clicked.connect(self.choose_subtitle)
        self.btn_open = QPushButton("打开文件")
        self.btn_open.setMinimumHeight(44)
        self.btn_open.clicked.connect(self.open_file)
        for b in (self.btn_play, self.btn_stop, self.btn_sub, self.btn_open):
            ctl.addWidget(b)
        root.addLayout(ctl)

        # 音量
        vol = QHBoxLayout()
        vol.addWidget(QLabel("音量"))
        self.vol_slider = QSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(SETTINGS.get("volume", 80))
        self.vol_slider.valueChanged.connect(self._on_volume)
        vol.addWidget(self.vol_slider, 1)
        root.addLayout(vol)

        self.subtitle.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.subtitle.setGeometry(self.video_host.rect())

    def play_url(self, url, title="", headers=None):
        self._current = url
        self.title.setText(title or "正在播放")
        self.subtitle.clear()
        self.backend.load(url, headers)
        self.backend.play()
        self.app.stack.setCurrentIndex(0)

    def toggle(self):
        if self.backend.is_playing():
            self.backend.pause()
        else:
            self.backend.play()

    def _seek_done(self):
        self._seeking = False
        if self.backend.duration() > 0:
            self.backend.seek(int(self.slider.value() / 1000 * self.backend.duration()))

    def _on_pos(self, ms):
        if not self._seeking and self.backend.duration() > 0:
            self.slider.setValue(int(ms / self.backend.duration() * 1000))
        self.pos_label.setText(tr_ms(ms))
        self.subtitle.at(ms)

    def _on_dur(self, ms):
        self.dur_label.setText(tr_ms(ms))

    def _on_state(self, state):
        self.btn_play.setText("⏸ 暂停" if state == "playing" else "▶ 播放")

    def _on_error(self, msg):
        QMessageBox.warning(self, "播放失败", msg)

    def _on_volume(self, value):
        SETTINGS["volume"] = value
        self.backend.set_volume(value)
        save_settings(SETTINGS)

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频", str(DOWNLOAD_DIR),
            "视频文件 (*.mp4 *.mkv *.webm *.mov *.avi *.flv *.ts *.m3u8);;所有文件 (*.*)",
        )
        if path:
            self.play_url(path, Path(path).name)

    def choose_subtitle(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择字幕", str(DOWNLOAD_DIR), "字幕 (*.srt);;所有文件 (*.*)"
        )
        if path:
            self.subtitle.load_srt(path)
            self.btn_sub.setText("字幕：开")
        else:
            self.subtitle.clear()
            self.btn_sub.setText("字幕：关")


# ---------------------------------------------------------------------------
# 搜索页
# ---------------------------------------------------------------------------

class SearchWorker(QObject):
    done = Signal(list)
    failed = Signal(str)

    def __init__(self, keyword, source, page=1):
        super().__init__()
        self.keyword, self.source, self.page = keyword, source, page

    def run(self):
        try:
            results = video_search.search(self.keyword, self.source, self.page)
            self.done.emit(results or [])
        except Exception as exc:
            self.failed.emit(str(exc))


class SearchPage(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self._thread = None
        self._results = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 0)

        top = QHBoxLayout()
        self.source_combo = QComboBox()
        for name, key in video_search.SOURCES.items():
            self.source_combo.addItem(name, key)
        idx = self.source_combo.findData(SETTINGS.get("source", "bilibili"))
        if idx >= 0:
            self.source_combo.setCurrentIndex(idx)
        self.source_combo.currentIndexChanged.connect(self._on_source)
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("输入关键词或粘贴视频链接")
        self.keyword.returnPressed.connect(self.do_search)
        self.btn_search = QPushButton("搜索")
        self.btn_search.setMinimumHeight(44)
        self.btn_search.clicked.connect(self.do_search)
        top.addWidget(self.source_combo, 1)
        top.addWidget(self.keyword, 2)
        top.addWidget(self.btn_search)
        root.addLayout(top)

        hint = QLabel("受版权保护的平台只提供官方网页入口，不解析正片")
        hint.setStyleSheet("color:#888; font-size:11px;")
        root.addWidget(hint)

        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self.on_double_click)
        root.addWidget(self.list, 1)

        bottom = QHBoxLayout()
        self.btn_parse = QPushButton("解析链接")
        self.btn_parse.setMinimumHeight(44)
        self.btn_parse.clicked.connect(self.parse_link)
        self.btn_download = QPushButton("下载选中")
        self.btn_download.setMinimumHeight(44)
        self.btn_download.clicked.connect(self.download_selected)
        bottom.addWidget(self.btn_parse)
        bottom.addWidget(self.btn_download)
        root.addLayout(bottom)

    def _on_source(self):
        SETTINGS["source"] = self.source_combo.currentData()
        save_settings(SETTINGS)

    def do_search(self):
        text = self.keyword.text().strip()
        if not text:
            return
        if text.lower().startswith(("http://", "https://")):
            self._parse(text)
            return
        self.btn_search.setEnabled(False)
        self.list.clear()
        self.list.addItem("搜索中…")
        worker = SearchWorker(text, self.source_combo.currentData())
        self._worker = worker
        worker.done.connect(self._on_results)
        worker.failed.connect(self._on_failed)
        self._thread = threading.Thread(target=worker.run, daemon=True)
        self._thread.start()

    def _on_results(self, results):
        self.btn_search.setEnabled(True)
        self.list.clear()
        self._results = results
        if not results:
            self.list.addItem("没有找到结果")
            return
        for r in results:
            item = QListWidgetItem(f"{r.get('source_label', r.get('source',''))} | {r.get('title','')}")
            item.setData(Qt.UserRole, r)
            self.list.addItem(item)

    def _on_failed(self, msg):
        self.btn_search.setEnabled(True)
        self.list.clear()
        self.list.addItem("搜索失败：" + msg[:120])

    def parse_link(self):
        text = self.keyword.text().strip()
        if text:
            self._parse(text)

    def _parse(self, url):
        self.list.clear()
        self.list.addItem("解析中…")
        try:
            r = video_search.parse_link(url)
            if r:
                self._on_results([r])
            else:
                self.list.clear()
                self.list.addItem("无法解析该链接")
        except Exception as exc:
            self.list.clear()
            self.list.addItem("解析失败：" + str(exc)[:120])

    def on_double_click(self, item):
        r = item.data(Qt.UserRole)
        if not r:
            return
        if r.get("source") in video_search.BROWSER_ONLY_SOURCES:
            QMessageBox.information(self, "需要浏览器", "该平台受版权保护，请用浏览器打开官方页面。")
            return
        self.app.play(r)

    def download_selected(self):
        item = self.list.currentItem()
        if not item or not item.data(Qt.UserRole):
            return
        self.app.download(item.data(Qt.UserRole))


# ---------------------------------------------------------------------------
# 下载页
# ---------------------------------------------------------------------------

class DownloadPage(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 0)

        self.list = QListWidget()
        root.addWidget(self.list, 1)

        info = QLabel("下载目录：" + str(DOWNLOAD_DIR))
        info.setStyleSheet("color:#888; font-size:11px;")
        root.addWidget(info)

    def add_task(self, title):
        item = QListWidgetItem(f"⏳ {title}")
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        self.list.addItem(item)
        return item

    def set_progress(self, item, pct, text=""):
        item.setText(f"⏳ {text or item.text()[2:]}  {pct}%")

    def set_done(self, item, path):
        item.setText("✅ " + Path(path).name)
        item.setData(Qt.UserRole, path)


# ---------------------------------------------------------------------------
# 设置页
# ---------------------------------------------------------------------------

class SettingsPage(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        root = QVBoxLayout(inner)
        root.setContentsMargins(16, 16, 16, 16)
        scroll.setWidget(inner)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        def section(title):
            lab = QLabel(title)
            lab.setStyleSheet("font-size:16px; font-weight:bold; margin-top:12px; color:#3a7bd5;")
            root.addWidget(lab)

        # 代理
        section("代理")
        self.proxy_mode = QComboBox()
        self.proxy_mode.addItems(["system", "off", "manual"])
        i = self.proxy_mode.findText(SETTINGS.get("proxy_mode", "system"))
        if i >= 0:
            self.proxy_mode.setCurrentIndex(i)
        root.addWidget(QLabel("模式：system 跟随手机 WiFi / off 直连 / manual 手动"))
        root.addWidget(self.proxy_mode)
        self.proxy_addr = QLineEdit(SETTINGS.get("proxy", ""))
        self.proxy_addr.setPlaceholderText("http://127.0.0.1:7897")
        root.addWidget(self.proxy_addr)

        # Cookie
        section("Cookie（解析需登录的 X / YouTube）")
        self.cookie = QPlainTextEdit(SETTINGS.get("cookie_raw", ""))
        self.cookie.setPlaceholderText("F12 → Network → 请求头里的 Cookie，整段粘贴")
        self.cookie.setMaximumHeight(100)
        root.addWidget(self.cookie)

        # 云端字幕
        section("云端自动字幕（手机端不用本地 Whisper）")
        self.asr_provider = QComboBox()
        for name in cloud_subtitle.PROVIDERS:
            self.asr_provider.addItem(cloud_subtitle.PROVIDERS[name][0], name)
        i = self.asr_provider.findData(SETTINGS.get("cloud_asr_provider", "openai"))
        if i >= 0:
            self.asr_provider.setCurrentIndex(i)
        self.asr_provider.currentIndexChanged.connect(self._fill_asr_defaults)
        root.addWidget(self.asr_provider)
        self.asr_endpoint = QLineEdit(SETTINGS.get("cloud_asr_endpoint", ""))
        self.asr_endpoint.setPlaceholderText("接口地址（自定义服务时填写）")
        root.addWidget(self.asr_endpoint)
        self.asr_model = QLineEdit(SETTINGS.get("cloud_asr_model", ""))
        self.asr_model.setPlaceholderText("模型名")
        root.addWidget(self.asr_model)
        self.asr_key = QLineEdit(SETTINGS.get("cloud_asr_key", ""))
        self.asr_key.setEchoMode(QLineEdit.Password)
        self.asr_key.setPlaceholderText("API Key")
        root.addWidget(self.asr_key)
        self._fill_asr_defaults()

        btn = QPushButton("保存设置")
        btn.setMinimumHeight(48)
        btn.setStyleSheet("background:#3a7bd5; color:white; border-radius:8px; font-size:16px;")
        btn.clicked.connect(self.save)
        root.addWidget(btn)
        root.addStretch(1)

    def _fill_asr_defaults(self):
        _, endpoint, model = cloud_subtitle.provider_info(self.asr_provider.currentData())
        if endpoint and not self.asr_endpoint.text().strip():
            self.asr_endpoint.setText(endpoint)
        if model and not self.asr_model.text().strip():
            self.asr_model.setText(model)

    def save(self):
        SETTINGS["proxy_mode"] = self.proxy_mode.currentText()
        SETTINGS["proxy"] = self.proxy_addr.text().strip()
        SETTINGS["cookie_raw"] = self.cookie.toPlainText().strip()
        SETTINGS["cloud_asr_provider"] = self.asr_provider.currentData()
        SETTINGS["cloud_asr_endpoint"] = self.asr_endpoint.text().strip()
        SETTINGS["cloud_asr_model"] = self.asr_model.text().strip()
        SETTINGS["cloud_asr_key"] = self.asr_key.text().strip()
        save_settings(SETTINGS)
        if SETTINGS["cookie_raw"]:
            cookie_util.apply_cookie_string(SETTINGS["cookie_raw"])
        else:
            cookie_util.clear_cookie()
        QMessageBox.information(self, "已保存", "设置已保存并立即生效")


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------

class MainWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("南灯播放器")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QLabel("南灯播放器  ·  手机版")
        header.setAlignment(Qt.AlignCenter)
        header.setStyleSheet("background:#111827; color:white; font-size:17px; font-weight:bold; padding:10px;")
        root.addWidget(header)

        self.stack = QStackedWidget()
        self.play_page = PlayPage(self)
        self.search_page = SearchPage(self)
        self.download_page = DownloadPage(self)
        self.settings_page = SettingsPage(self)
        for page in (self.play_page, self.search_page, self.download_page, self.settings_page):
            self.stack.addWidget(page)
        root.addWidget(self.stack, 1)

        nav = QHBoxLayout()
        nav.setContentsMargins(0, 0, 0, 0)
        nav.setSpacing(0)
        for i, name in enumerate(["播放", "搜索", "下载", "设置"]):
            btn = QPushButton(name)
            btn.setMinimumHeight(56)
            btn.setCheckable(True)
            btn.setChecked(i == 0)
            btn.setStyleSheet(
                "QPushButton{border:none;border-top:1px solid #ddd;background:#f7f7f7;font-size:15px;}"
                "QPushButton:checked{background:#3a7bd5;color:white;}"
            )
            btn.clicked.connect(lambda _, idx=i: self.switch_tab(idx))
            nav.addWidget(btn)
        root.addLayout(nav)

        # Android 上 Qt 有时不会主动弹软键盘，输入框拿到焦点后手动唤一次
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        try:
            if event.type() == QEvent.FocusIn and isinstance(
                obj, (QLineEdit, QPlainTextEdit)
            ):
                QTimer.singleShot(80, self._pop_keyboard)
        except Exception:
            pass
        return super().eventFilter(obj, event)

    def _pop_keyboard(self):
        try:
            im = QGuiApplication.inputMethod()
            if not im.isVisible():
                im.show()
        except Exception:
            pass

    def switch_tab(self, index):
        self.stack.setCurrentIndex(index)

    def play(self, result):
        try:
            resolved = video_search.resolve(result)
            if not resolved:
                QMessageBox.warning(self, "无法播放", "该平台需在浏览器中打开")
                return
            url = resolved.get("url") or result.get("url", "")
            if not url:
                QMessageBox.warning(self, "无法播放", "没有拿到可播放的直链")
                return
            headers = resolved.get("headers") or ""
            self.play_page.play_url(url, result.get("title", ""), headers)
        except Exception as exc:
            QMessageBox.warning(self, "播放失败", str(exc)[:200])

    def download(self, result):
        item = self.download_page.add_task(result.get("title", "视频"))
        self.stack.setCurrentIndex(2)

        def work():
            try:
                path = video_download.download_video(result, str(DOWNLOAD_DIR))
                if path:
                    self.download_page.set_done(item, str(path))
                else:
                    self.download_page.set_progress(item, 0, "失败：未得到文件")
            except Exception as exc:
                self.download_page.set_progress(item, 0, "失败：" + str(exc)[:40])

        threading.Thread(target=work, daemon=True).start()

    def keyPressEvent(self, event):
        # Android 返回键：不在播放页就回播放页
        if event.key() in (Qt.Key_Back, Qt.Key_Escape):
            if self.stack.currentIndex() != 0:
                self.switch_tab(0)
                return
        super().keyPressEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setFont(QFont("Noto Sans CJK SC", 11))
    win = MainWindow()
    if IS_ANDROID:
        # 不用 showFullScreen：全屏/沉浸模式会让 Android 一直压制软键盘，
        # 导致输入框点了却弹不出键盘。用普通 show()，交给主题去处理标题栏。
        win.show()
    else:
        win.resize(420, 760)
        win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
