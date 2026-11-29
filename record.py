# -*- coding: utf-8 -*-
"""录屏：把游戏画面按固定帧率存成 PNG 序列，交给 tools/encode_rec.py 合成视频。

为什么不是"直接录 MP4"
----------------------
运行时能用的编码器是环境决定的（本机没有 ffmpeg，海龟环境的 cv2 有 mp4v，
开发环境根本没有 cv2）。把编码塞进游戏，就等于让"能不能玩"取决于某个
机器上装没装 cv2——这跟音效那边"绝不依赖素材文件"是同一个道理。

所以录屏分两步：
  1) 游戏里按 F9 → 本模块只做最简单的事：定时截帧、缩放、存 PNG；
  2) 事后跑 tools/encode_rec.py → 有 cv2 就出 MP4，没有就退成 GIF，
     连编码器都没有就把 PNG 序列留着（至少还能逐帧看）。

帧率与尺寸
----------
20fps、缩到 2/3（640x360）。60fps 全尺寸的 PNG 一秒 40MB 起，录 20 秒就
写满磁盘；而看手感、看节奏，20fps 完全够用。缩放用 transform.smoothscale，
不缩的话 960x540 的 PNG 每张 60KB，缩完只要 25KB。

时间轴按**墙钟**取，不按帧号：录屏卡顿时宁可丢帧，也不要让视频比实际
慢半拍——录出来的节奏必须和玩的时候一致。
"""

import os
import time

import pygame

import config

FPS = 20
SCALE = 2.0 / 3.0
ROOT = os.path.join(config.DOCS_DIR, "rec")


class Recorder(object):
    """F9 开关的录屏器。不录时所有调用都是空操作。"""

    def __init__(self, fps=FPS, scale=SCALE, root=ROOT, enabled=True):
        self.fps = float(fps)
        self.scale = float(scale)
        self.root = root
        self.enabled = bool(enabled)
        self.recording = False
        self.dir = None
        self.frames = 0
        self._last = 0.0
        self._size = None
        self._error = ""

    # ------------------------------------------------------------ 开关
    def toggle(self):
        """F9：开录 / 收工。返回新的状态。"""
        if not self.enabled:
            return False
        if self.recording:
            self.stop()
            return False
        self.start()
        return self.recording

    def start(self):
        if not self.enabled:
            return False
        try:
            os.makedirs(self.root, exist_ok=True)
            self.dir = os.path.join(self.root, time.strftime("%Y%m%d-%H%M%S"))
            os.makedirs(self.dir, exist_ok=True)
        except Exception as exc:              # 磁盘满 / 没权限
            self._error = u"%s" % exc
            self.dir = None
            return False
        self.frames = 0
        self._last = 0.0
        self._size = None
        self.recording = True
        return True

    def stop(self):
        self.recording = False
        return self.dir

    # ------------------------------------------------------------ 截帧
    def capture(self, surface):
        """每帧调用。没在录、或者这一帧不到 1/fps 秒，直接返回。"""
        if not self.recording or surface is None:
            return False
        now = time.time()
        if now - self._last < 1.0 / self.fps:
            return False
        self._last = now
        if self._size is None:
            w, h = surface.get_size()
            self._size = (max(2, int(w * self.scale)),
                          max(2, int(h * self.scale)))
        try:
            img = pygame.transform.smoothscale(surface, self._size)
            pygame.image.save(img, os.path.join(
                self.dir, "f%05d.png" % self.frames))
        except Exception as exc:
            self._error = u"%s" % exc
            self.recording = False
            return False
        self.frames += 1
        return True

    # ------------------------------------------------------------ 提示
    @property
    def seconds(self):
        return self.frames / self.fps if self.fps else 0.0

    def draw_badge(self, surface):
        """右上角那个红点。没有它，玩家按了 F9 也不知道到底录没录上。"""
        if not self.recording:
            return
        import assets                    # 延迟导入：只有录屏时才需要
        w, h = surface.get_size()
        box = pygame.Rect(w - 132, 12, 120, 26)
        pygame.draw.rect(surface, (255, 255, 255), box)
        pygame.draw.rect(surface, (196, 62, 62), box, 2)
        pygame.draw.circle(surface, (196, 62, 62),
                           (box.left + 16, box.centery), 6)
        f, _ = assets.font(14)
        img = f.render(u"REC %4.1fs" % self.seconds, True, (60, 56, 50))
        surface.blit(img, (box.left + 30, box.centery - img.get_height() // 2))

    def summary(self):
        if self.recording:
            return u"录制中 %d 帧（%.1fs）" % (self.frames, self.seconds)
        if self.dir and self.frames:
            return u"%d 帧已存到 %s" % (self.frames, self.dir)
        return u"未在录制"
