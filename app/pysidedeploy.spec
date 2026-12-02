[app]
title = 南灯播放器
project_dir = .
input_file = main.py
project_file = None
exec_directory = .

[python]
python_path = python3
android_packages = buildozer,cpython

[qt]
modules = Core,Gui,Widgets,Network,Multimedia,MultimediaWidgets
plugins =

[android]
wheel_pyside = wheels/pyside6-6.9.3-6.9.3-cp311-cp311-android_aarch64.whl
wheel_shiboken = wheels/shiboken6-6.9.3-6.9.3-cp311-cp311-android_aarch64.whl
plugins =

[buildozer]
mode = debug
recipe_dir =
jars_dir =
ndk_path = /home/runner/.pyside6_android_deploy/android-ndk/android-ndk-r27c
sdk_path = /home/runner/.pyside6_android_deploy/android-sdk
local_libs =
arch = aarch64
