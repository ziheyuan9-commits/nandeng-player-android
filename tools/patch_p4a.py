# -*- coding: utf-8 -*-
"""修补 p4a 的 Qt 库加载顺序。

背景：p4a 生成的 qt_libs 数组顺序不可靠，实测 libQt6MultimediaWidgets 被排在
第一位加载，此时 Qt6Core 尚未初始化 JavaVM，导致
QJniEnvironment::getJniEnv() 空指针 SIGSEGV（App 启动即闪退）。

做法：把 Qt6Core 强制插到 c++_shared 之后（数组第一项 Qt 库），并把原循环里的
Core 去掉，避免重复加载。
"""

import io
import sys
from pathlib import Path

MARK = "Qt6Core_{{ arch }}</item>"

OLD_HEAD = "<item>{{ arch }};c++_shared</item>"
NEW_HEAD = (
    "<item>{{ arch }};c++_shared</item>\n"
    "        <item>{{ arch }};Qt6Core_{{ arch }}</item>"
)

OLD_LOOP = "{%- for qt_lib in qt_libs %}"
NEW_LOOP = '{%- for qt_lib in qt_libs if qt_lib != "Core" %}'


def patch(path: Path) -> int:
    text = io.open(path, encoding="utf-8").read()

    if MARK in text:
        print(f"[skip] 已修补过: {path}")
        return 0

    if OLD_HEAD not in text:
        print(f"[error] 找不到模板锚点 c++_shared: {path}")
        return 2

    text = text.replace(OLD_HEAD, NEW_HEAD, 1)

    if OLD_LOOP in text:
        text = text.replace(OLD_LOOP, NEW_LOOP, 1)
    else:
        # 循环写法变了也不致命：Core 重复加载是安全的
        print("[warn] 未找到循环锚点，Core 可能会被加载两次（不影响运行）")

    io.open(path, "w", encoding="utf-8").write(text)
    print(f"[ok] 已修补: {path}")
    return 0


def main() -> int:
    targets = list(sys.argv[1:])
    if not targets:
        # 默认在 buildozer 的 p4a 目录里找
        base = Path(".buildozer/android/platform/python-for-android/pythonforandroid")
        targets = [str(p) for p in base.rglob("libs.tmpl.xml")]

    if not targets:
        print("[error] 没找到 libs.tmpl.xml")
        return 1

    rc = 0
    for t in targets:
        rc = max(rc, patch(Path(t)))
    return rc


if __name__ == "__main__":
    sys.exit(main())
