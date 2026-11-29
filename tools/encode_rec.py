# -*- coding: utf-8 -*-
"""把录屏的 PNG 序列合成视频。

用法：
    python tools/encode_rec.py docs/rec/20261129-231500
    python tools/encode_rec.py docs/rec/20261129-231500 --fps 20 --keep

优先级：cv2（MP4，体积小、能直接发） > PIL（GIF，慢、体积大、色阶差）
> 什么都不做（PNG 序列留着逐帧看）。编码器是环境给的，不能假定都有：
本机开发环境没有 cv2，海龟环境有 cv2 4.5.5 + mp4v。

为什么不自己做 MP4：MP4 要 H.264 编码器，纯 Python 写一个不现实；
GIF 虽然能纯 Python 写，但 640x360 的抖动 GIF 看动作会糊成一片。
"""

import os
import re
import sys

FRAME_RE = re.compile(r"^f(\d+)\.png$")


def collect(folder):
    """按帧号排序，而不是按文件名——补零到五位虽然能排对，但一旦超过
    99999 帧（1.4 小时）字典序就乱了，按数字排永远对。"""
    names = [n for n in os.listdir(folder) if FRAME_RE.match(n)]
    names.sort(key=lambda n: int(FRAME_RE.match(n).group(1)))
    return [os.path.join(folder, n) for n in names]


def try_cv2(frames, out_mp4, fps):
    try:
        import cv2
        import numpy as np
    except Exception as exc:
        return None, u"没有 cv2（%s）" % exc
    first = cv2.imread(frames[0])
    if first is None:
        return None, u"读不出第一帧"
    h, w = first.shape[:2]
    # mp4v 是 OpenCV 自带的那颗 MPEG-4 编码器；avc1 要额外的 openh264 dll，
    # 缺了会先报错再回退，日志里一片红，不如一开始就用 mp4v。
    writer = cv2.VideoWriter(out_mp4, cv2.VideoWriter_fourcc(*"mp4v"),
                             fps, (w, h))
    if not writer.isOpened():
        return None, u"VideoWriter 打不开（%dx%d）" % (w, h)
    written = 0
    for path in frames:
        img = cv2.imread(path)
        if img is None:
            continue
        if img.shape[:2] != (h, w):
            img = cv2.resize(img, (w, h))
        writer.write(img)
        written += 1
    writer.release()
    if written == 0:
        return None, u"一帧都没写进去"
    return out_mp4, u"%d 帧 -> %s（%.1f MB）" % (
        written, os.path.basename(out_mp4),
        os.path.getsize(out_mp4) / 1048576.0)


def try_pil(frames, out_gif, fps, scale=0.5):
    try:
        from PIL import Image
    except Exception as exc:
        return None, u"没有 PIL（%s）" % exc
    images = []
    for path in frames:
        img = Image.open(path).convert("RGB")
        if scale != 1.0:
            img = img.resize((max(2, int(img.width * scale)),
                              max(2, int(img.height * scale))),
                             Image.BILINEAR)
        # 抖动关掉：跑酷画面里大片是纸色和黑线，抖动只会让线边缘爬满噪点，
        # 文件还大一倍。
        images.append(img.convert("P", palette=Image.ADAPTIVE, colors=128))
    if not images:
        return None, u"没有可用帧"
    images[0].save(out_gif, save_all=True, append_images=images[1:],
                   duration=int(1000.0 / fps), loop=0, optimize=True)
    return out_gif, u"%d 帧 -> %s（%.1f MB）" % (
        len(images), os.path.basename(out_gif),
        os.path.getsize(out_gif) / 1048576.0)


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        return 2
    folder = args[0]
    if not os.path.isdir(folder):
        print(u"目录不存在：%s" % folder)
        return 2
    fps = 20.0
    for a in argv[1:]:
        if a.startswith("--fps="):
            fps = float(a.split("=", 1)[1])
    frames = collect(folder)
    if not frames:
        print(u"这个目录里没有 f*.png：%s" % folder)
        return 2
    print(u"帧数   : %d（%.1f 秒 @ %.0ffps）"
          % (len(frames), len(frames) / fps, fps))

    base = folder.rstrip("\\/")
    out, msg = try_cv2(frames, base + ".mp4", fps)
    if out is None:
        print(u"MP4    : 跳过（%s）" % msg)
        out, msg = try_pil(frames, base + ".gif", fps)
        if out is None:
            print(u"GIF    : 跳过（%s）" % msg)
            print(u"结果   : 编码器都没有，PNG 序列原样保留，可逐帧查看")
            return 1
        print(u"GIF    : %s" % msg)
    else:
        print(u"MP4    : %s" % msg)

    if "--keep" not in argv:
        for path in frames:
            try:
                os.remove(path)
            except OSError:
                pass
        print(u"清理   : 已删除 %d 张 PNG（保留视频）" % len(frames))
    else:
        print(u"清理   : --keep，PNG 保留")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
