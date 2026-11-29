# -*- coding: utf-8 -*-
"""录屏：F9 开录、再按 F9 收工，直接落一个 mp4（环境没有 cv2 就落 PNG 序列）。

为什么不再逐帧存 PNG
--------------------
第一版是"每帧 smoothscale + pygame.image.save"。实测在交付环境（pygame
1.9.6）存一张 640x360 的 PNG 要 13~21ms，而一帧的预算只有 16.6ms——录屏
期间明显掉帧，玩家能感觉到一顿一顿的；更麻烦的是掉帧的后果：55 秒的关卡
只录到 409 帧，按 20fps 一放就是 20 秒，看着像开了倍速。

现在换了个写法：缩放后的画面用 tostring 取成 RGB 字节（0.4ms），交给
cv2.VideoWriter 直接写进 mp4（0.6ms）。缩放 1.9ms + 取字节 0.4ms + 转色
0.3ms + 写入 0.6ms ≈ 3ms 一帧，占一帧预算的 1/5，看不出来。顺带的好处是
F9 一停视频就已经在那儿了，不用再手动跑一遍编码脚本——这正是"找不到
录制的视频"的原因：PNG 序列躺在目录里，人以为没录上。

没有 cv2 的环境（开发用的 3.11 就没装）退回老路：存 PNG 序列，事后跑
tools/encode_rec.py 合成。能不能"录得不卡"取决于环境有没有编码器；但
"能不能录下来"永远成立，这跟音效那边"绝不依赖素材文件"是同一个道理。

帧率与尺寸
----------
20fps、缩到 2/3（640x360）。60fps 全尺寸的 mp4 一是体积大，二是缩放和
编码的活儿翻三倍；看手感、看节奏，20fps 完全够用。

时间轴按**墙钟**取，不按帧号：每一帧代表 1/20 秒的真实时间，所以只要抓得
够快，视频节奏就和玩的时候一致。抓不过来时会丢帧，而丢帧在固定 20fps 的
视频里表现为"变快"——这也正是上面那 409 帧的由来。现在一帧只要 3ms，
丢帧基本不会发生。
"""

import os
import time

import pygame

import config

FPS = 20
SCALE = 2.0 / 3.0
ROOT = os.path.join(config.DOCS_DIR, "rec")

# cv2 / numpy 只探测一次：没有就永远走 PNG 退路，别每帧都试一遍 import。
_CODEC = []


def _codec():
    """返回 (cv2, numpy)；没有就 (None, None)。懒加载：不录屏不付这个钱。"""
    if not _CODEC:
        try:
            import cv2
            import numpy
            _CODEC.extend([cv2, numpy])
        except Exception:
            _CODEC.extend([None, None])
    return _CODEC[0], _CODEC[1]


class Recorder(object):
    """F9 开关的录屏器。不录时所有调用都是空操作。"""

    def __init__(self, fps=FPS, scale=SCALE, root=ROOT, enabled=True):
        self.fps = float(fps)
        self.scale = float(scale)
        self.root = root
        self.enabled = bool(enabled)
        self.recording = False
        self.mode = None          # "mp4" / "png"
        self.path = None          # mp4 文件，或者 PNG 序列所在目录
        self.frames = 0
        self._stamp = None
        self._writer = None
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
        if self.recording:                    # 连按两次 F9 不该开出两个文件
            return False
        try:
            os.makedirs(self.root, exist_ok=True)
        except Exception as exc:              # 磁盘满 / 没权限
            self._error = u"%s" % exc
            return False
        self._stamp = time.strftime("%Y%m%d-%H%M%S")
        cv2, _ = _codec()
        # 先假定能直接出 mp4；等第一帧知道画面尺寸了再真开 writer（见
        # _open_writer），开不出来就地退成 PNG，不用玩家再按一次 F9。
        self.mode = "mp4" if cv2 is not None else "png"
        self.path = (os.path.join(self.root, self._stamp + ".mp4")
                     if self.mode == "mp4" else
                     os.path.join(self.root, self._stamp))
        self.frames = 0
        self._writer = None
        self._last = 0.0
        self._size = None
        self._error = ""
        if self.mode == "png":
            try:
                os.makedirs(self.path, exist_ok=True)
            except Exception as exc:
                self._error = u"%s" % exc
                self.path = None
                return False
        self.recording = True
        return True

    def stop(self):
        """收工。mp4 必须 release 才写得出文件尾，所以这里不能省。"""
        self.recording = False
        if self._writer is not None:
            try:
                self._writer.release()
            except Exception as exc:
                self._error = u"%s" % exc
            self._writer = None
        return self.path

    # ------------------------------------------------------------ 截帧
    def _shrink(self, surface):
        """缩到 2/3。smoothscale 只吃 24/32 位，8 位画面只能退成邻近采样。"""
        if self._size is None:
            w, h = surface.get_size()
            self._size = (max(2, int(w * self.scale)),
                          max(2, int(h * self.scale)))
        try:
            return pygame.transform.smoothscale(surface, self._size)
        except Exception:
            return pygame.transform.scale(surface, self._size)

    def _open_writer(self):
        """第一帧才知道画面尺寸，所以 writer 是懒开的。开不出来退成 PNG。"""
        cv2, numpy = _codec()
        if cv2 is None:
            return False
        try:
            w, h = self._size
            fourcc = cv2.VideoWriter_fourcc(*"mp4v")
            writer = cv2.VideoWriter(self.path, fourcc, self.fps, (w, h))
            if not writer.isOpened():
                writer.release()
                raise IOError(u"VideoWriter 打不开 %dx%d" % (w, h))
        except Exception as exc:
            self._error = u"%s" % exc
            self._fallback_png()
            return self.mode == "png"
        self._writer = writer
        return True

    def _fallback_png(self):
        """mp4 这条路断了（没编码器/盘满/路径非法）就退成 PNG 序列。"""
        self.mode = "png"
        self._writer = None
        self.path = os.path.join(self.root, self._stamp)
        try:
            os.makedirs(self.path, exist_ok=True)
        except Exception as exc:
            self._error = u"%s" % exc
            self.recording = False
            self.path = None

    def capture(self, surface):
        """每帧调用。没在录、或者这一帧不到 1/fps 秒，直接返回。"""
        if not self.recording or surface is None:
            return False
        now = time.time()
        if now - self._last < 1.0 / self.fps:
            return False
        self._last = now
        img = self._shrink(surface)
        if self.mode == "mp4":
            if self._writer is None:
                self._open_writer()           # 可能把 mode 就地改成 png
            if self.mode == "mp4":
                if self._writer is None:
                    return False
                if self._write_mp4(img):
                    self.frames += 1
                    return True
                if self.mode == "mp4":        # 写失败且没退成 PNG
                    return False
        return self._write_png(img)

    def _write_mp4(self, img):
        cv2, numpy = _codec()
        try:
            buf = pygame.image.tostring(img, "RGB")
            arr = numpy.frombuffer(buf, numpy.uint8).reshape(
                (self._size[1], self._size[0], 3))
            self._writer.write(cv2.cvtColor(arr, cv2.COLOR_RGB2BGR))
            return True
        except Exception as exc:
            self._error = u"%s" % exc
            self._fallback_png()
            return False

    def _write_png(self, img):
        if self.mode != "png" or not self.path:
            return False
        try:
            pygame.image.save(img, os.path.join(
                self.path, "f%05d.png" % self.frames))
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

    def describe(self):
        """收工后给玩家看的一句话：存哪儿了、多长、多大。"""
        if not self.path or not self.frames:
            return u"没有录到画面"
        name = os.path.basename(self.path)
        try:
            size = os.path.getsize(self.path)
            # 不足 1MB 就报 KB：短录屏报"0.0 MB"等于没说
            size = (u"，%.0f KB" % (size / 1024.0) if size < 1048576
                    else u"，%.1f MB" % (size / 1048576.0))
        except OSError:
            size = u""
        if self.mode == "mp4":
            return u"%s（%d 帧 / %.1fs%s）" % (name, self.frames,
                                              self.seconds, size)
        return u"%s/ 目录，%d 帧 / %.1fs，跑 tools/encode_rec.py 合成视频" % (
            name, self.frames, self.seconds)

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
        if self.path and self.frames:
            return self.describe()
        return u"未在录制"
