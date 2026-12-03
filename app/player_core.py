# -*- coding: utf-8 -*-
"""南灯播放器 · Android 播放内核抽象层。

按优先级探测可用后端：
    1. QtMultimedia（QMediaPlayer + QVideoWidget）—— 如果 Android wheel 带了这个模块
    2. Android 原生 MediaPlayer（JNI）—— 通过 Qt 的 QJniObject 调用
    3. 系统播放器 Intent —— 兜底，交给别的 App 播

上层 UI 只认这一套统一接口：
    load(path_or_url, headers=None) / play() / pause() / stop() / seek(ms)
    position() / duration() / set_volume(0-100) / is_playing()
    信号：positionChanged / durationChanged / stateChanged / errorOccurred
"""

from pathlib import Path

from PySide6.QtCore import QObject, Signal, QUrl, QTimer

from backend.paths import IS_ANDROID


class PlayerBackend(QObject):
    """所有后端共用的接口与信号。"""

    positionChanged = Signal(int)      # 毫秒
    durationChanged = Signal(int)      # 毫秒
    stateChanged = Signal(str)         # stopped / playing / paused
    errorOccurred = Signal(str)
    mediaLoaded = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._url = ""
        self._headers = {}

    def load(self, path_or_url, headers=None):
        self._url = str(path_or_url)
        self._headers = headers or {}

    def play(self):
        pass

    def pause(self):
        pass

    def stop(self):
        pass

    def seek(self, ms):
        pass

    def position(self):
        return 0

    def duration(self):
        return 0

    def set_volume(self, value):
        pass

    def is_playing(self):
        return False

    def video_widget(self):
        """返回可嵌进界面的 QWidget，没有画面输出时返回 None。"""
        return None

    def backend_name(self):
        return "none"


# ---------------------------------------------------------------------------
# 后端 1：QtMultimedia
# ---------------------------------------------------------------------------
# Android 上 QtMultimedia 的 JNI_OnLoad 会去取 JavaVM，而 JavaVM 要等
# QApplication 建立之后才存在。所以这里绝对不能模块级 import，必须延迟到
# create_backend() 被调用时（那时 QApplication 已经构造完毕）。
QMediaPlayer = None
QAudioOutput = None
QVideoWidget = None
_QTMM = None


def _qtmm_load():
    """延迟加载 QtMultimedia，返回是否可用。"""
    global _QTMM, QMediaPlayer, QAudioOutput, QVideoWidget
    if _QTMM is not None:
        return _QTMM
    try:
        from PySide6.QtMultimedia import QMediaPlayer as _MP, QAudioOutput as _AO
        from PySide6.QtMultimediaWidgets import QVideoWidget as _VW

        QMediaPlayer, QAudioOutput, QVideoWidget = _MP, _AO, _VW
        _QTMM = True
    except Exception as exc:
        print(f"[player_core] QtMultimedia 不可用: {exc}")
        _QTMM = False
    return _QTMM


HAVE_QTMM = True  # 结构上始终定义该类，真实可用性由 _qtmm_load() 判断

if HAVE_QTMM:

    class QtMultimediaBackend(PlayerBackend):
        def __init__(self, parent=None):
            super().__init__(parent)
            if not _qtmm_load():
                raise RuntimeError("QtMultimedia 不可用")
            self._player = QMediaPlayer(self)

            self._audio = QAudioOutput(self)
            self._player.setAudioOutput(self._audio)
            self._video = QVideoWidget()
            self._player.setVideoOutput(self._video)
            self._player.positionChanged.connect(self.positionChanged.emit)
            self._player.durationChanged.connect(self.durationChanged.emit)
            self._player.errorOccurred.connect(self._on_error)
            self._player.playbackStateChanged.connect(self._on_state)

        def _on_error(self, *_args):
            self.errorOccurred.emit(self._player.errorString() or "播放出错")

        def _on_state(self, state):
            if state == QMediaPlayer.PlayingState:
                self.stateChanged.emit("playing")
            elif state == QMediaPlayer.PausedState:
                self.stateChanged.emit("paused")
            else:
                self.stateChanged.emit("stopped")

        def load(self, path_or_url, headers=None):
            super().load(path_or_url, headers)
            qurl = QUrl.fromLocalFile(self._url) if Path(self._url).exists() else QUrl(self._url)
            self._player.setSource(qurl)
            self.mediaLoaded.emit()

        def play(self):
            self._player.play()

        def pause(self):
            self._player.pause()

        def stop(self):
            self._player.stop()

        def seek(self, ms):
            self._player.setPosition(int(ms))

        def position(self):
            return int(self._player.position())

        def duration(self):
            return int(self._player.duration())

        def set_volume(self, value):
            self._audio.setVolume(max(0, min(100, int(value))) / 100.0)

        def is_playing(self):
            return self._player.playbackState() == QMediaPlayer.PlayingState

        def video_widget(self):
            return self._video

        def backend_name(self):
            return "QtMultimedia"


# ---------------------------------------------------------------------------
# 后端 2：Android 原生 MediaPlayer（JNI 兜底）
# ---------------------------------------------------------------------------
class AndroidNativeBackend(PlayerBackend):
    """用 Qt 的 QJniObject 调 android.media.MediaPlayer。

    没有内嵌画面，用系统全屏播放界面（Android 原生 VideoView），
    但播放控制、进度、音轨这些接口仍然可用。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._media = None
        self._poll = QTimer(self)
        self._poll.setInterval(400)
        self._poll.timeout.connect(self._tick)
        self._playing = False

    def _ensure_media(self):
        if self._media is not None:
            return True
        try:
            from PySide6.QtCore import QJniObject

            self._media = QJniObject("android.media.MediaPlayer")
            return self._media.isValid()
        except Exception as exc:
            self.errorOccurred.emit("无法创建 Android 播放器：" + str(exc))
            return False

    def load(self, path_or_url, headers=None):
        super().load(path_or_url, headers)
        if not self._ensure_media():
            return
        try:
            self._media.callMethod("reset")
            self._media.callMethod("setDataSource", "(Ljava/lang/String;)V", self._url)
            self._media.callMethod("prepareAsync")
            self.mediaLoaded.emit()
        except Exception as exc:
            self.errorOccurred.emit("加载媒体失败：" + str(exc))

    def play(self):
        if self._ensure_media():
            self._media.callMethod("start")
            self._playing = True
            self._poll.start()
            self.stateChanged.emit("playing")

    def pause(self):
        if self._media is not None:
            self._media.callMethod("pause")
            self._playing = False
            self.stateChanged.emit("paused")

    def stop(self):
        if self._media is not None:
            self._media.callMethod("stop")
            self._playing = False
            self._poll.stop()
            self.stateChanged.emit("stopped")

    def seek(self, ms):
        if self._media is not None:
            self._media.callMethod("seekTo", "(I)V", int(ms))

    def position(self):
        if self._media is None:
            return 0
        try:
            return int(self._media.callMethod("getCurrentPosition", "()I"))
        except Exception:
            return 0

    def duration(self):
        if self._media is None:
            return 0
        try:
            return int(self._media.callMethod("getDuration", "()I"))
        except Exception:
            return 0

    def set_volume(self, value):
        if self._media is None:
            return
        try:
            vol = max(0, min(100, int(value))) / 100.0
            self._media.callMethod("setVolume", "(FF)V", vol, vol)
        except Exception:
            pass

    def is_playing(self):
        return self._playing

    def backend_name(self):
        return "AndroidMediaPlayer"

    def _tick(self):
        pos, dur = self.position(), self.duration()
        if pos > 0:
            self.positionChanged.emit(pos)
        if dur > 0:
            self.durationChanged.emit(dur)


# ---------------------------------------------------------------------------
# 后端 3：系统 Intent 兜底
# ---------------------------------------------------------------------------
class SystemIntentBackend(PlayerBackend):
    """最后兜底：调用系统播放器 / 浏览器打开链接。"""

    def load(self, path_or_url, headers=None):
        super().load(path_or_url, headers)
        self.mediaLoaded.emit()

    def play(self):
        try:
            from PySide6.QtCore import QJniObject, QUrl

            activity = QJniObject.callStaticObjectMethod(
                "org/qtproject/qt/android/QtNative",
                "activity",
                "()Landroid/app/Activity;",
            )
            intent = QJniObject("android.content.Intent", "(Ljava/lang/String;)V", "android.intent.action.VIEW")
            uri = QJniObject.callStaticObjectMethod(
                "android.net.Uri", "parse", "(Ljava/lang/String;)Landroid/net/Uri;", self._url
            )
            intent.callObjectMethod(
                "setDataAndType", "(Landroid/net/Uri;Ljava/lang/String;)Landroid/content/Intent;",
                uri.object(), "video/*",
            )
            activity.callMethod("startActivity", "(Landroid/content/Intent;)V", intent.object())
        except Exception as exc:
            self.errorOccurred.emit("无法调用系统播放器：" + str(exc))

    def backend_name(self):
        return "SystemIntent"


def create_backend(parent=None):
    """按可用性创建播放后端。"""
    if IS_ANDROID:
        if _qtmm_load():
            return QtMultimediaBackend(parent)
        return AndroidNativeBackend(parent)
    # 桌面调试：优先 QtMultimedia，没有就用 Intent 兜底（桌面上会报错，仅用于跑 UI）
    if _qtmm_load():
        return QtMultimediaBackend(parent)
    return SystemIntentBackend(parent)
