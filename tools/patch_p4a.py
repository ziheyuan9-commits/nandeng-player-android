# -*- coding: utf-8 -*-
"""修补 p4a 的 Qt 库加载列表。

背景（实测两轮 adb 崩溃栈确认）：
1. p4a 生成的 qt_libs 顺序不可靠，libQt6MultimediaWidgets 会被排在第一位。
2. 更致命的是：Qt 的 JavaVM 要等 QApplication 建立后才存在，而 QtLoader 在
   启动阶段就 System.load 所有 qt_libs。libQt6Multimedia 的 JNI_OnLoad 此时
   调 QJniEnvironment::getJniEnv() 必然空指针 → SIGSEGV，App 秒退。

修复：
- Qt6Core 强制排到 c++_shared 之后（第一项 Qt 库）。
- Multimedia / MultimediaWidgets 以及多媒体插件全部从启动加载列表里剔除，
  改为 Python 侧 QApplication 建好之后按需 dlopen（player_core._qtmm_load）。
- .so 文件仍然打进 APK，只是不在启动时加载。
"""

import io
import sys
from pathlib import Path

CORE_MARK = "Qt6Core_{{ arch }}</item>"

OLD_HEAD = "<item>{{ arch }};c++_shared</item>"
NEW_HEAD = (
    "<item>{{ arch }};c++_shared</item>\n"
    "        <item>{{ arch }};Qt6Core_{{ arch }}</item>"
)

OLD_LOOP = "{%- for qt_lib in qt_libs %}"
NEW_LOOP = (
    '{%- for qt_lib in qt_libs if qt_lib != "Core" '
    'and qt_lib != "Multimedia" and qt_lib != "MultimediaWidgets" %}'
)

OLD_PLUGIN_LOOP = "{%- for load_local_lib in load_local_libs %}"
NEW_PLUGIN_LOOP = (
    '{%- for load_local_lib in load_local_libs if "multimedia" not in load_local_lib %}'
)


def patch(path: Path) -> int:
    text = io.open(path, encoding="utf-8").read()
    changed = False

    if CORE_MARK not in text:
        if OLD_HEAD not in text:
            print(f"[error] 找不到 c++_shared 锚点: {path}")
            return 2
        text = text.replace(OLD_HEAD, NEW_HEAD, 1)
        changed = True

    if NEW_LOOP not in text:
        if OLD_LOOP in text:
            text = text.replace(OLD_LOOP, NEW_LOOP)
            changed = True
        else:
            print("[warn] 未找到 qt_libs 循环锚点")

    if NEW_PLUGIN_LOOP not in text:
        if OLD_PLUGIN_LOOP in text:
            text = text.replace(OLD_PLUGIN_LOOP, NEW_PLUGIN_LOOP, 1)
            changed = True
        else:
            print("[warn] 未找到 load_local_libs 循环锚点")

    if changed:
        io.open(path, "w", encoding="utf-8").write(text)
        print(f"[ok] 已修补: {path}")
    else:
        print(f"[skip] 已是最新: {path}")
    return 0


PY_OLD = "3.14.2"
PY_NEW = "3.11.9"


def patch_python_version(root: Path) -> int:
    """把 p4a 的 Python 版本降到 3.11.9。

    PySide6 6.9.3 的 Android wheel 是 cp311 编的，libshiboken6.abi3.so 里写死了
    DT_NEEDED: libpython3.11.so。p4a develop 分支默认用 3.14.2，装到手机上直接
    UnsatisfiedLinkError（libpython3.11.so not found）。版本必须对齐 3.11。
    """
    targets = [
        root / "pythonforandroid/recipes/python3/__init__.py",
        root / "pythonforandroid/recipes/hostpython3/__init__.py",
    ]
    rc = 0
    for p in targets:
        if not p.exists():
            print(f"[error] 找不到 {p}")
            rc = 2
            continue
        s = io.open(p, encoding="utf-8").read()
        if PY_NEW in s:
            print(f"[skip] 已是 {PY_NEW}: {p.parent.name}")
            continue
        n = s.count(PY_OLD)
        io.open(p, "w", encoding="utf-8").write(s.replace(PY_OLD, PY_NEW))
        print(f"[ok] {p.parent.name}: {PY_OLD} -> {PY_NEW}（{n} 处）")
    return rc


def main() -> int:
    args = sys.argv[1:]
    if args and Path(args[0]).is_dir():
        root = Path(args[0])
        rc = patch(root / "pythonforandroid/bootstraps/qt/build/templates/libs.tmpl.xml")
        return max(rc, patch_python_version(root))

    targets = args or [
        str(p)
        for p in Path(
            ".buildozer/android/platform/python-for-android/pythonforandroid"
        ).rglob("libs.tmpl.xml")
    ]

    if not targets:
        print("[error] 没找到 libs.tmpl.xml")
        return 1

    rc = 0
    for t in targets:
        rc = max(rc, patch(Path(t)))
    return rc


if __name__ == "__main__":
    sys.exit(main())
