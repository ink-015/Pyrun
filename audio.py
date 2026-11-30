# -*- coding: utf-8 -*-
"""音效：运行时合成，不读文件。

为什么不用 wav：`assets/audio/` 从 M0 起就是空目录，一直没往里放东西。
一个 0.2 秒的 22050Hz 单声道 wav 大约 9KB，十七个音效加两条循环音就近 200KB，而合成
只要几十行。更要紧的是——一旦音效变成文件，就有了"文件丢了/路径错了/
海龟环境里没打包进去"这一整类问题，而它们全都表现为"没声音"，很难分清
是素材没找到还是音频设备没打开。

三条硬约束（都吃过教训）：

1. **没有音频设备也必须能玩。** 海龟环境、远程桌面、CI 机器上
   `pygame.mixer.init()` 会失败。这里把失败吸收成 ``available = False``，
   之后每次 ``play()`` 直接返回 False，调用方不需要 try。
2. **合成不能拖慢启动。** 每个音效在**第一次播放时**才生成并缓存。
   十七个音效全在启动时算要 200ms 以上，正好卡在"按下开始游戏"的体感上。
   唯一的例外是循环音：它们几十毫秒级的合成放在关卡加载里做（`prewarm`），
   因为"走到刺轮旁边"那一刻不该有任何停顿。
3. **同一个音效不能叠成噪音。** 连着吃五枚金币时五个音同时响会爆音，
   所以同名音效有 40ms 的节流；不同音效之间不节流（跳跃与金币要同时响）。

音色是"纸面手绘"的：以正弦为主，少量噪声与方波做撞击，一次性音效全部短促
（最长 0.6s）。这里只做音效：背景音乐是和声走向的东西，合成不划算，用文件
（见 music.py）；刺轮的持续嗡鸣和滑翔风一样，是循环音表（_LOOPS）里的事。
"""

import array
import math
import time

import pygame

import config

# 22050 单声道足够了：音效最高才 1.5kHz，采样率翻倍只增加合成时间。
SAMPLE_RATE = 22050
CHANNELS = 12
# 同名音效的最小间隔。金币连吃时 40ms 大约相当于"三个音叠在一起"，
# 再多就听不出个数了，会糊成一段噪音。
SAME_SFX_GAP = 0.040

# 音效表：名字 -> 生成函数。函数在首次播放时才调用，返回值是 array('h')。
# 每个函数保持"纯计算"，不碰 pygame，方便自检直接验样本长度与峰值。
_SYNTH = {}
# 循环音单独一张表。它们和一次性音效的验收标准不一样：不要求首尾收到 0
# （恰恰相反，要首尾接得上），长度也远长于 0.6 秒。混在一张表里，那个
# "每个音效 0.02~0.6 秒、首尾接近 0"的检查就得为它们开一堆例外。
_LOOPS = {}


def _synth(name):
    def deco(fn):
        _SYNTH[name] = fn
        return fn
    return deco


def _loop(name):
    def deco(fn):
        _LOOPS[name] = fn
        return fn
    return deco


def _envelope(t, dur, attack=0.004, decay=6.0, release=0.010):
    """指数衰减包络，带 4ms 淡入 + 10ms 淡出。

    没有淡入的话，波形从 0 突然跳到峰值，扬声器会"啪"一声——这是所有
    程序合成音效最常见也最烦人的问题。淡出同样必须有：指数衰减到
    0.25 秒时还剩三成幅度，直接截断就是第二个"啪"。

    琶音（_seq）里每个音各自做一遍淡出，接缝处才是干净的。
    """
    a = 1.0 if attack <= 0.0 else min(1.0, t / attack)
    r = 1.0
    if release > 0.0:
        r = min(1.0, max(0.0, (dur - t) / release))
    return a * r * math.exp(-decay * t)


def _sweep(f0, f1, dur, amp=0.5, decay=8.0, wave="sine", attack=0.004,
           noise=0.0):
    """扫频音：频率从 f0 线性走到 f1。

    用相位累加而不是 sin(2*pi*f*t)：后者在频率变化时相位会跳，
    听起来是"咔"的一下断成两截。
    """
    n = int(SAMPLE_RATE * dur)
    out = array.array("h", [0]) * n
    phase = 0.0
    rnd = 1103515245
    for i in range(n):
        t = i / float(SAMPLE_RATE)
        f = f0 + (f1 - f0) * (t / dur if dur > 0 else 1.0)
        phase += 2.0 * math.pi * f / SAMPLE_RATE
        if wave == "square":
            v = 1.0 if math.sin(phase) >= 0.0 else -1.0
        elif wave == "tri":
            v = 2.0 / math.pi * math.asin(math.sin(phase))
        else:
            v = math.sin(phase)
        if noise > 0.0:
            rnd = (rnd * 1103515245 + 12345) & 0x7FFFFFFF
            v = (1.0 - noise) * v + noise * ((rnd / 1073741823.0) - 1.0)
        out[i] = int(max(-1.0, min(1.0, v * amp * _envelope(t, dur, attack, decay))) * 32767)
    return out


def _seq(notes, dur_each, amp=0.4, decay=9.0, wave="sine"):
    """把几个音高首尾接起来（琶音）。notes 是频率列表。"""
    out = array.array("h")
    for f in notes:
        out.extend(_sweep(f, f, dur_each, amp=amp, decay=decay, wave=wave))
    return out


def _shift(layer, sec):
    """在波形前面垫一段静音，用来把两声"咔嗒"错开。

    _mix 只能让所有层从 0 时刻同时开始；要做出"机械一下一下动"的节奏，
    必须能把后一声往后推。垫静音比给 _sweep 加起始时间参数简单得多。
    """
    return array.array("h", [0]) * int(SAMPLE_RATE * sec) + layer


def _mix(*layers):
    """几条等长（或不等长）波形直接相加，超出的部分按最长的那条算。

    叠加会抬高峰值，所以这里最后统一压一次：只有确实超过 32767 才缩放，
    没超就原样返回——否则两条安静的音叠起来会被无谓地压小一半。
    """
    n = max(len(layer) for layer in layers)
    out = array.array("h", [0]) * n
    for layer in layers:
        for i, v in enumerate(layer):
            out[i] += v
    peak = max(abs(v) for v in out) if n else 0
    if peak > 32767:
        k = 32767.0 / peak
        for i in range(n):
            out[i] = int(out[i] * k)
    return out


# ---------------------------------------------------------------- 音效定义
# 音量都留了余量（amp 0.35~0.5）：mixer 的全局音量再乘一次，
# 单个音效就顶到 1.0 的话，玩家把音量拉满会削波。

@_synth("jump")
def _s_jump():
    # 上扫 380→620：向上跳的音高走向要跟着动作，往下扫会听成"掉下去"。
    return _sweep(380.0, 620.0, 0.10, amp=0.34, decay=13.0)


@_synth("land")
def _s_land():
    # 低频短促 + 一点噪声：落地是"闷响"，不是"叮"。
    return _sweep(190.0, 78.0, 0.075, amp=0.40, decay=20.0, noise=0.25)


@_synth("coin")
def _s_coin():
    # 两段高音（B5→E6）：这是所有游戏里金币音的通用语言，改了就认不出。
    return _seq([988.0, 1319.0], 0.052, amp=0.26, decay=11.0)


@_synth("dash")
def _s_dash():
    # 纯噪声快速衰减 = 一阵风。不掺音高，冲刺是"位移"不是"音阶"。
    return _sweep(900.0, 900.0, 0.13, amp=0.30, decay=18.0, noise=1.0)


@_synth("stomp")
def _s_stomp():
    # 方波低扫：踩在怪头上的"噗"。
    return _sweep(240.0, 90.0, 0.10, amp=0.36, decay=17.0, wave="square")


@_synth("bounce")
def _s_bounce():
    # 三角波上扫：弹跳板是"被弹上去"，音高必须向上。
    # 用三角波而不是方波，是因为它比跳跃音更"厚"一点，听得出是机关弹的。
    return _sweep(260.0, 760.0, 0.12, amp=0.32, decay=13.0, wave="tri")


@_synth("glide")
def _s_glide():
    # 噪声 + 轻微下扫 = 布面张开的一阵风。音量压得比别的低：
    # 滑翔会持续几秒，开场音太响会盖住落点判断。
    return _sweep(760.0, 420.0, 0.18, amp=0.20, decay=9.0, noise=0.6)


@_synth("rock_warn")
def _s_rock_warn():
    # 落石预警：石头在头顶裂开的那一声"咔"。
    # 两层叠：先 60ms 的"咔"（纯噪声、极快衰减）说明"哪一块"，再挂一条
    # 0.26 秒的低频松动声说明"它要下来了"。只有低频的话，在 BGM 和脚步
    # 声里根本听不见；只有那声"咔"又太像踩到树枝，听不出是头顶的事。
    #
    # 松动声别再拖长：落到地面还有近一秒，拖到 0.42 秒就等于把"落地"的
    # 时间感提前了，玩家会以为石头已经砸下来了。
    crack = _sweep(1500.0, 380.0, 0.06, amp=0.14, decay=26.0, noise=1.0)
    loose = _sweep(120.0, 62.0, 0.26, amp=0.14, decay=9.0, noise=0.5)
    return _mix(crack, loose)


@_synth("rock_land")
def _s_rock_land():
    # 落石砸地："咚"。
    # 四层：25ms 的撞击（给"砸"的那一下）、极低频主体（重量感）、
    # 240→110Hz 的"胸腔层"（笔记本小喇叭放不出 48Hz，全靠这一层才听得见）、
    # 最后一小段碎石噪声（说明它碎在你脚边）。
    # 它必须是全游戏最沉、最响的一个音：要压过上面那声"咔"
    # （试玩反馈："第一声轻一些，第二声重一些"），也要在 BGM 的低频下听得出来。
    hit = _sweep(700.0, 250.0, 0.025, amp=0.22, decay=32.0, noise=0.5)
    body = _sweep(110.0, 48.0, 0.32, amp=0.42, decay=7.5, noise=0.10)
    chest = _sweep(240.0, 108.0, 0.20, amp=0.20, decay=8.0, noise=0.15)
    grit = _sweep(380.0, 200.0, 0.10, amp=0.09, decay=13.0, noise=0.7)
    return _mix(hit, body, chest, grit)


@_synth("spike_warn")
def _s_spike_warn():
    # 天花板的刺在顶上抖："咔哒、咔哒、咔哒"三下。
    # 三声而不是一声：这个机关要玩家"别停在这儿"，一声轻响在跑动中太容易
    # 错过；三声连成一小串，像棘轮在滑，才够得上"它已经在动了"。
    tick = _sweep(2400.0, 1500.0, 0.035, amp=0.20, decay=38.0, noise=0.85)
    tick2 = _sweep(2100.0, 1300.0, 0.035, amp=0.16, decay=38.0, noise=0.85)
    tick3 = _sweep(1900.0, 1200.0, 0.032, amp=0.12, decay=40.0, noise=0.85)
    return _mix(tick, _shift(tick2, 0.070), _shift(tick3, 0.140))


@_synth("spike_hit")
def _s_spike_hit():
    # 刺头钉进地面："锃"。
    # 金属味来自两个**不成谐波比**的衰减音（1400 与 2100，比值 1.5 而不是
    # 2.0）：石头和木头的碰撞不会这样叠，一听就是铁。
    impact = _sweep(1200.0, 500.0, 0.030, amp=0.16, decay=32.0, noise=0.7)
    ring = _sweep(1400.0, 1380.0, 0.16, amp=0.13, decay=11.0)
    ring2 = _sweep(2100.0, 2060.0, 0.10, amp=0.07, decay=16.0)
    body = _sweep(140.0, 80.0, 0.12, amp=0.12, decay=10.0, noise=0.2)
    return _mix(impact, ring, ring2, body)


@_synth("hammer_whoosh")
def _s_hammer_whoosh():
    # 带刺铁球扫过最低点："呼——"。
    # attack 特意放到 70ms：这东西是"从远处扫过来、再扫回去"，不是"啪"
    # 一下；起音太硬会听成"撞上什么了"，反而误导玩家。
    return _sweep(420.0, 130.0, 0.28, amp=0.21, decay=3.4, attack=0.07,
                  noise=0.62)


@_synth("wall_rise")
def _s_wall_rise():
    # 突墙从地里长出来："咕——咚"。
    # 前 0.14 秒是石屑摩擦的上冲（频率往上走，像被顶出来），后面一记闷响
    # 表示"立住了"。没有这一声，玩家第一次遇到只会觉得莫名其妙被一堵墙
    # 挡住，而不知道是自己触发的。
    scrape = _sweep(90.0, 170.0, 0.14, amp=0.20, decay=4.0, attack=0.02,
                    noise=0.55)
    stop = _sweep(120.0, 70.0, 0.14, amp=0.18, decay=12.0, noise=0.35)
    return _mix(scrape, _shift(stop, 0.10))


@_synth("death")
def _s_death():
    # 长一点的下扫（0.38s），压得比死亡定格（0.45s）短一点点：
    # 音效还没放完人就重生了，会显得很赶；完全盖住又太吵。
    return _sweep(430.0, 72.0, 0.38, amp=0.42, decay=4.2, wave="square",
                  noise=0.15)


@_synth("camp")
def _s_camp():
    # 大三和弦上行：C5-E5-G5。点篝火是"存档"，要给一个明确的"完成"感。
    return _seq([523.0, 659.0, 784.0], 0.085, amp=0.30, decay=9.0)


@_synth("goal")
def _s_goal():
    # 四个音，最后落在高八度 C：结束感来自"回到主音"。
    return _seq([523.0, 659.0, 784.0, 1046.0], 0.115, amp=0.32, decay=6.5)


@_synth("ui")
def _s_ui():
    # 界面点击/移动光标。极短，不能抢戏。
    return _sweep(1400.0, 1400.0, 0.035, amp=0.18, decay=30.0)


# ---------------------------------------------------------------- 循环音
# 和上面那些一次性音效不同：循环音的验收标准是"接得上自己"。
# 首尾收到 0 在这里反而是错的——那会在每圈的接缝处留下 200ms 的静音。

# 风垫在所有音效下面，峰值压到满量程的 19% 左右。
# 再响一点，滑翔那几秒里金币声、落地声全部被盖住。
WIND_LOOP_PEAK = 6200
WIND_LOOP_DUR = 1.6            # 秒。太短会听出"周期性"，太长白白吃内存
WIND_LOOP_FADE = 0.12          # 接缝交叉淡化的长度


def _seam_loop(raw, n, nf, peak_target):
    """把 raw 收成一圈 n 个样本，多出来的 nf 个尾巴叠回开头。

    循环音的全部难点就在这十几行。不叠的话，结尾的波形值和开头的对不上，
    每转一圈就"咔"一声——比不播还糟，而且这种周期性爆音最容易被当成
    "游戏卡了"。叠加区做线性交叉：开头权重从 1 降到 0，尾巴从 0 升到 1，
    两边的相位差在这 120ms 里被抹平。

    归一化也在这里：一阶低通会把幅度压得很小（RMS 只有 0.14 上下），
    不归一化就得让调用方猜音量。固定峰值之后，响度就只剩 self.volume
    与每帧的 gain 两个旋钮。
    """
    peak = max(abs(v) for v in raw) or 1.0
    k = (peak_target / 32767.0) / peak
    out = array.array("h", [0]) * n
    for i in range(nf):
        f = i / float(nf)
        out[i] = int((raw[n + i] * (1.0 - f) + raw[i] * f) * k * 32767.0)
    for i in range(nf, n):
        out[i] = int(raw[i] * k * 32767.0)
    return out


@_loop("wind")
def _l_wind():
    """滑翔风：低通噪声 + 慢速起伏，首尾交叉淡化成无缝的一圈。

    为什么不用 _sweep：风没有音高走向，它是"一片"持续的噪声。所以要自己
    做三步——① 一阶低通把白噪声压成"呼呼"而不是"沙沙"（系数越小越闷）；
    ② 2 个周期的慢 LFO 让它起伏，听着像伞面在气流里抖；③ 多生成 120ms
    的尾巴叠回开头，让结尾的波形正好接上开头的波形。

    第 ③ 步是循环音的全部难点：不做的话每 1.6 秒"咔"一下，比不播还糟，
    而且这种周期性爆音最容易被当成"游戏卡了"。
    """
    n = int(SAMPLE_RATE * WIND_LOOP_DUR)
    nf = int(SAMPLE_RATE * WIND_LOOP_FADE)
    total = n + nf
    raw = []
    rnd = 20250101
    lp = 0.0
    for i in range(total):
        t = i / float(SAMPLE_RATE)
        rnd = (rnd * 1103515245 + 12345) & 0x7FFFFFFF
        lp += 0.12 * (((rnd / 1073741823.0) - 1.0) - lp)
        # 2 个整周期的起伏：相位在 t=DUR 与 t=0 相同，接缝处不会突然变响
        lfo = 0.72 + 0.28 * math.sin(2.0 * math.pi * 2.0 * t / WIND_LOOP_DUR)
        raw.append(lp * lfo)
    return _seam_loop(raw, n, nf, WIND_LOOP_PEAK)


# 旋转刺轮（M10.5）。它不是"某一下"的声音，是"这里有个东西一直在转"，
# 所以只能做成循环音，并且**随距离渐强**——不动的音源如果在 480px 处
# 硬开，就是"走到某一步声音突然从无到有"。
#
# 一圈里放 3 次掠臂，脉冲落点与画面同相：转速 1.6 rad/s、四臂，每 0.982 秒
# 掠过一条臂。不按整次数取长度的话，每圈都会有一点相位漂移，听久了像
# 卡带在跑偏。
SAW_PASS_SEC = 2.0 * math.pi / (config.ROTOR_ARMS
                                * abs(config.ROTOR_SPIN) * config.ROTOR_SPEED)
SAW_PASSES = 3
SAW_LOOP_DUR = SAW_PASS_SEC * SAW_PASSES
SAW_LOOP_FADE = 0.10
# 比风响一点：风是"我在飞"，刺轮是"小心别跳"。但仍然压在一半以下，
# 它要垫在金币声、落地声、BGM 底下。
SAW_LOOP_PEAK = 5600


@_loop("saw")
def _l_saw():
    """旋转刺轮：被切成一片片的空气，加一条很轻的金属边。

    三层：
    ① 带通噪声（快低通减去慢低通）——刀片切空气是"呼"不是"沙"；
    ② 掠臂脉冲 sin²：每过一次臂幅度抬一下。用 sin² 而不是方波，是因为
       包络在两端正好为 0，脉冲之间自然接得上，不会"哒哒"地响；
    ③ 1900Hz 的金属分音，压到 0.10：只有它能把"铁在转"和"风在吹"
       分开，再响一点就成了一只蚊子。
    """
    n = int(SAMPLE_RATE * SAW_LOOP_DUR)
    nf = int(SAMPLE_RATE * SAW_LOOP_FADE)
    total = n + nf
    raw = []
    rnd = 20250202
    fast = 0.0
    fast2 = 0.0
    slow = 0.0
    for i in range(total):
        t = i / float(SAMPLE_RATE)
        rnd = (rnd * 1103515245 + 12345) & 0x7FFFFFFF
        white = (rnd / 1073741823.0) - 1.0
        # 两级一阶低通串起来（-12dB/oct）：一级的话 4kHz 以上还剩三成
        # 能量，听感是"水管漏气"而不是"刀片切风"。
        fast += 0.42 * (white - fast)
        fast2 += 0.42 * (fast - fast2)
        slow += 0.05 * (white - slow)     # 约 180Hz，留作相减
        air = fast2 - slow                # 相减即带通，低沉的"哄"被削掉
        pos = (t / SAW_PASS_SEC) % 1.0
        pulse = math.sin(math.pi * pos) ** 2
        metal = math.sin(2.0 * math.pi * 1900.0 * t)
        raw.append(air * (0.55 + 0.45 * pulse) + metal * 0.10 * (0.4 + 0.6 * pulse))
    return _seam_loop(raw, n, nf, SAW_LOOP_PEAK)


# ---------------------------------------------------------------- 运行时
class Audio(object):
    """音效播放器。App 持有一个，场景通过 app.audio 调用。

    构造永不抛异常：没有音频设备时 available=False，一切调用变成空操作。
    """

    def __init__(self, enabled=True, volume=None):
        self.available = False
        self.volume = 0.7 if volume is None else _clamp01(volume)
        self.muted = False
        # enabled 只表示"允许出声"，与音量无关：音量调到 0 再拉回来时，
        # 必须还允许重新初始化设备。把两者混在一起的话，"音量 0 时启动"
        # 会让 enabled=False，之后玩家怎么拉音量都没有声音。
        self.enabled = bool(enabled)
        self._sounds = {}
        self._last = {}
        self._loops = {}
        self._error = ""
        if self.enabled and self.volume > 0.0:
            self._init_mixer()

    def _init_mixer(self):
        try:
            # pygame.init() 会顺手把 mixer 开成 44100 / 立体声。我们不接受
            # 那个格式：样本是按 22050 单声道合成的，混着播会快一倍、音高
            # 高八度（听起来像"音效坏了"，很难联想到采样率）。
            # 全项目只有这里用 mixer，所以可以直接 quit 再按自己的参数开。
            got = pygame.mixer.get_init()
            if got and (abs(got[0] - SAMPLE_RATE) > 1 or got[2] != 1):
                pygame.mixer.quit()
                got = None
            if not got:
                pygame.mixer.init(frequency=SAMPLE_RATE, size=-16,
                                  channels=1, buffer=512)
            got = pygame.mixer.get_init()
            if not got:
                self._error = u"mixer 未初始化"
                return
            # 走到这里格式仍可能不符：个别驱动会强制自己的采样率。
            # 这种情况宁可不播，也不要放出变调的怪声。
            # get_init() 返回 (频率, 位深, 声道)，频率在第 0 位。
            if abs(got[0] - SAMPLE_RATE) > 1:
                self._error = u"采样率 %d != %d" % (got[0], SAMPLE_RATE)
                return
            pygame.mixer.set_num_channels(CHANNELS)
            self.available = True
        except Exception as exc:          # 没有设备 / 驱动不支持 / 被独占
            self._error = u"%s" % exc
            self.available = False

    # ------------------------------------------------------------ 播放
    def play(self, name):
        """播放一个音效。返回是否真的响了（自检与调试用）。"""
        if not self.available or self.muted or self.volume <= 0.0:
            return False
        if name not in _SYNTH:
            return False
        now = time.time()
        if now - self._last.get(name, 0.0) < SAME_SFX_GAP:
            return False
        snd = self._sounds.get(name)
        if snd is None:
            snd = self._build(name)
            if snd is None:
                return False
        self._last[name] = now
        ch = snd.play()
        return ch is not None

    def _build(self, name):
        try:
            fn = _SYNTH.get(name) or _LOOPS.get(name)
            if fn is None:
                return None
            samples = fn()
            snd = pygame.mixer.Sound(buffer=samples.tobytes())
            snd.set_volume(self.volume)
            self._sounds[name] = snd
            return snd
        except Exception as exc:
            # 合成失败就整体关掉：每个音效都失败一次会拖慢每一帧
            self._error = u"合成 %s 失败：%s" % (name, exc)
            self.available = False
            return None

    # ------------------------------------------------------------ 循环音
    # 循环音（滑翔风、旋转刺轮）走单独的一条路：它要一个专属声道 + loops=-1。
    LOOP_FADE_MS = 220

    def prewarm(self, names):
        """提前把几个音效合成好，返回真正准备好的个数。

        合成是纯 Python 的逐样本循环：刺轮那条 2.95 秒要 79ms，风 30ms。
        这件事**必须发生在玩家听见它之前**——放在"第一次走到刺轮旁边"
        的那一刻做，玩家听到的第一个声音就是画面卡一下，而卡顿刚好会
        被理解成"这个音效有问题"。

        关卡加载时调用（那时本来就有淡入），代价几十毫秒，看不见。
        """
        if not self.available:
            return 0
        done = 0
        for name in names:
            if name in self._sounds:
                done += 1
                continue
            if self._build(name) is not None:
                done += 1
        return done

    def loop(self, name, on, gain=1.0):
        """开关一个循环音。``on`` 是"这一刻该不该响"，可以每帧调用。

        为什么接口是一个每帧喂进去的布尔值，而不是 start/stop 成对：
        成对调用总有人漏掉一半——暂停、切场景、死亡定格、结算面板，
        漏一个就是"风一直响"。让"该不该响"变成幂等的事实，就漏不掉。

        ``gain`` 是这一帧的相对响度（0~1），乘在 self.volume 上。它是给
        不动的音源用的：刺轮挂在关卡里不动，只在半径边缘硬开就会"走到
        某一步声音突然出现"。有了它，玩家听到的是慢慢变响——距离本身
        成了提示，而不用额外加一个"近了"的字幕。

        返回"现在是否在响"（自检与调试用）。
        """
        gain = _clamp01(gain)
        ch = self._loops.get(name)
        if (not on or gain <= 0.0 or not self.available
                or self.muted or self.volume <= 0.0):
            if ch is not None:
                ch.fadeout(self.LOOP_FADE_MS)
                del self._loops[name]
            return False
        if ch is not None and ch.get_busy():
            # 距离变了只改音量，不重开声道：重开就是每帧一次淡入，
            # 结果是"嗡————"变成一抽一抽的。
            ch.set_volume(gain)
            return True
        if name not in _LOOPS:
            return False
        snd = self._sounds.get(name)
        if snd is None:
            snd = self._build(name)
            if snd is None:
                return False
        snd.set_volume(self.volume)
        ch = snd.play(loops=-1, fade_ms=self.LOOP_FADE_MS)
        if ch is None:                    # 声道全被占满了
            return False
        ch.set_volume(gain)
        self._loops[name] = ch
        return True

    def stop_loops(self):
        """把所有循环音淡出。切场景时调用——新场景未必会调 loop()。"""
        for ch in self._loops.values():
            ch.fadeout(self.LOOP_FADE_MS)
        self._loops = {}

    @property
    def looping(self):
        """正在响的循环音名字，自检用。"""
        return sorted(self._loops.keys())

    # ------------------------------------------------------------ 设置
    def set_volume(self, ratio):
        self.volume = _clamp01(ratio)
        # 音量拉到 0 等同于静音，但**不在这里改 muted**：muted 是 M 键的
        # 临时开关，两者相互独立。否则"把音量拉到 0 再拉回来"会顺手把
        # 玩家按 M 静音的状态也解开，下次进游戏突然有声音。
        for snd in self._sounds.values():
            snd.set_volume(self.volume)
        # 循环音在响却被拉成 0：真的把它掐掉，别指望 vol=0 的声音自己安静
        # （有些驱动会把它当成"未定义"，反而漏出一点底噪）。
        if self.volume <= 0.0:
            self.stop_loops()
        if self.volume > 0.0 and self.enabled and not self.available \
                and not self.muted:
            # 玩家从 0 拉回来：这时候才值得再试一次 init（可能刚插上耳机）
            self._init_mixer()

    def toggle_mute(self):
        """M 键：静音开关。返回静音后的状态，给 toast 用。"""
        self.muted = not self.muted
        if self.muted:
            # 静音不只是"以后别播"：正在响的循环音必须当场停掉，否则玩家
            # 按了 M 还在听风，只会以为这个键坏了。
            self.stop_loops()
        return self.muted

    @property
    def status(self):
        if not self.enabled:
            return u"未启用（截图 / 自检 / --no-audio）"
        if self.volume <= 0.0:
            return u"音量为 0"
        if self.available:
            return u"可用，音量 %d%%" % int(round(self.volume * 100))
        return u"不可用（%s）" % (self._error or u"未知原因")


def _clamp01(v):
    return max(0.0, min(1.0, float(v)))


def synth_peek(name):
    """给自检用：直接合成一次并返回样本，不依赖音频设备。"""
    fn = _SYNTH.get(name)
    return None if fn is None else fn()


def synth_names():
    return sorted(_SYNTH.keys())


def loop_peek(name):
    """给自检用：直接合成一次循环音样本，不依赖音频设备。"""
    fn = _LOOPS.get(name)
    return None if fn is None else fn()


def loop_names():
    return sorted(_LOOPS.keys())
