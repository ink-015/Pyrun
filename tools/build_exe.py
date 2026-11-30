# -*- coding: utf-8 -*-
"""把游戏打成可以双击运行的目录（PyInstaller，onedir）。

用法（要用**装了 PyInstaller 的那个解释器**跑，见 README「打包发行」）：

    .venv-build\\Scripts\\python.exe tools\\build_exe.py          完整版（带录屏编码，147MB）
    .venv-build\\Scripts\\python.exe tools\\build_exe.py --slim   精简版（不带 cv2，27MB）

产出：``dist\\火柴人跑酷\\火柴人跑酷.exe``，同目录下是素材、关卡与依赖库。
整个 ``dist\\火柴人跑酷`` 文件夹拷给别人就能玩，对方不需要装 Python。

为什么是 onedir 而不是 onefile：onefile 每次启动都要把几十兆解包到临时
目录（本作带 cv2，解包要两三秒），而这游戏一局才十几秒；onedir 启动是
即时的，素材也看得见、改得动。代价是"一个文件夹"而不是"一个 exe"。

源码不参与打包的搬运：``main.py`` 仍然是入口，仓库里原样保留，只是被
PyInstaller 读进去编译成字节码副本。
"""

from __future__ import print_function

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = u"火柴人跑酷"
# 输出目录可以用环境变量改（交叉验证两个版本时不必反复删 dist，
# 而删 dist 在有些环境里是被拦的）。
DIST = os.environ.get("PYRUN_DIST") or os.path.join(ROOT, "dist")
BUILD = os.path.join(ROOT, "build")

# 要带进包里的只读素材。**不要**把 save.json / docs / .venv-build 带进去：
# 存档必须由玩家自己产生，否则人人开局就是"已通关 6/6"。
DATA = (("assets", "assets"),
        ("levels", "levels"),
        # tools 只为了让 exe 里的 --selftest 能跑到 encode_rec 的排序断言；
        # 顺带让"没有 cv2 时改跑脚本"这条退路在包里也有源码可查。
        ("tools", "tools"))


def _pyinstaller_cmd(slim=False):
    args = [sys.executable, "-m", "PyInstaller",
            "--noconfirm", "--clean", "--onedir", "--console",
            "--name", NAME,
            "--distpath", DIST,
            "--workpath", BUILD,
            "--specpath", BUILD,
            # 录屏的 mp4 出口是懒加载的（import cv2 写在函数里），
            # 静态分析看不见，必须显式点名。
            "--hidden-import", "cv2",
            "--exclude-module", "tkinter",
            "--exclude-module", "matplotlib",
            "--exclude-module", "pytest"]
    if slim:
        # cv2 + numpy + openblas 占了 120MB，全部用途只有一个 F9 录屏编码。
        # 精简版把这条退路换成 PNG 序列（record.py 里本来就有），体积从
        # 147MB 掉到 27MB——交作业有大小限制时用这个。
        args += ["--exclude-module", "cv2", "--exclude-module", "numpy"]
    for src, dst in DATA:
        args += ["--add-data", "%s%s%s" % (
            os.path.join(ROOT, src), os.pathsep, dst)]
    args.append(os.path.join(ROOT, "main.py"))
    return args


def main():
    try:
        import PyInstaller                                    # noqa: F401
    except ImportError:
        print(u"找不到 PyInstaller。先建一个带它的环境：")
        print(u"  python -m venv .venv-build --system-site-packages")
        print(u"  .venv-build\\Scripts\\python -m pip install pyinstaller==4.10")
        return 2

    for src, _ in DATA:
        if not os.path.isdir(os.path.join(ROOT, src)):
            print(u"缺少素材目录：%s" % src)
            return 2

    print(u"打包中……（首次约 1~2 分钟）")
    slim = "--slim" in sys.argv[1:]
    if slim:
        print(u"精简版：不带 cv2，F9 录屏落 PNG 序列")
    code = subprocess.call(_pyinstaller_cmd(slim), cwd=ROOT)
    if code != 0:
        print(u"PyInstaller 失败，退出码 %d" % code)
        return code

    exe = os.path.join(DIST, NAME, NAME + ".exe")
    if not os.path.isfile(exe):
        print(u"没找到 %s" % exe)
        return 3

    total = 0
    for base, _dirs, files in os.walk(os.path.join(DIST, NAME)):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    print(u"完成：%s" % exe)
    print(u"体积：%.1f MB（整个文件夹一起拷走）" % (total / 1048576.0))
    print(u"验证：\"%s\" --selftest" % exe)
    return 0


if __name__ == "__main__":
    sys.exit(main())
