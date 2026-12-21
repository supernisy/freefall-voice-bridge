"""add-tts-hotstop 单测：播报热停（短句停词判定 / 回声排除 / 可打断播放 / Bridge 半开耳朵）。

不联网、不碰真实声卡（play_clip 用假 OutputStream 验证分块+事件中断；真设备轻量用例失败即跳）。
"""
import argparse
import asyncio
import contextlib
import inspect
import io
import os
import sys
import threading
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness as hx
import tts_providers as tp
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


def skip(label):
    print("SKIP", label)


# ---------- 1. 热停词判定 hot_stop_hit ----------
chk(hx.hot_stop_hit("停") == "停", "单字「停」命中")
chk(hx.hot_stop_hit("停下！") == "停下" and hx.hot_stop_hit("停一下。") == "停一下",
    "带标点的短停词命中")
chk(hx.hot_stop_hit("停停停") == "停", "叠字「停停停」→ 停")
chk(hx.hot_stop_hit("电脑，停", ("电脑",)) == "停", "剥唤醒词后「电脑，停」命中")
chk(hx.hot_stop_hit("小助手停下", ("电脑", "小助手")) == "停下", "多唤醒词最长优先剥除")
chk(hx.hot_stop_hit("别说了") == "别说了" and hx.hot_stop_hit("闭上嘴") == "闭上嘴"
    and hx.hot_stop_hit("安静") == "安静" and hx.hot_stop_hit("打住") == "打住",
    "强打断词「别说了/闭嘴/安静/打住」命中")
chk(hx.hot_stop_hit("停下来吧") == "停", "句首「停」+ 短尾音命中")
chk(hx.hot_stop_hit("停下吧") == "停", "短句「停下吧」命中")
chk(hx.hot_stop_hit("停下来看看菜单") is None, "长句「停下来看看菜单」不触发热停")
chk(hx.hot_stop_hit("打开记事本") is None and hx.hot_stop_hit("任务完成") is None
    and hx.hot_stop_hit("") is None and hx.hot_stop_hit("   ") is None,
    "普通指令/空文本不误触")
chk(hx.hot_stop_hit("stop") == "stop" and hx.hot_stop_hit("Stop!") == "stop", "英文 stop 命中")

# ---------- 2. 回声排除 echo_like ----------
chk(hx.echo_like("已停止任务", "已停止任务") is True, "整句相同=回声")
chk(hx.echo_like("停止", "已停止任务") is True, "≥2 字子串=回声（播「已停止任务」听到「停止」不误掐）")
chk(hx.echo_like("停", "已停止任务") is False, "单字「停」视为用户喊停（宁掐播报不漏停）")
chk(hx.echo_like("停", "停") is True, "播报文本本身就是一个字「停」→ 当回声")
chk(hx.echo_like("任务完成耗时10秒", "任务完成（耗时 1.0s）") is True, "ASR 听错个别字仍判回声（字符重合高）")
chk(hx.echo_like("打开记事本", "任务完成（耗时 1.0s）") is False, "无关文本不是回声")
chk(hx.echo_like("", "任务完成") is False and hx.echo_like("停", "") is False, "空串不判回声")


# ---------- 3. TtsAnnouncer.stop()：播放期热停 / 合成期热停 / 状态复位 ----------
class LongProv(tp.TtsProvider):
    name = "longunit"

    def __init__(self, delay=0.0):
        self.delay = delay
        self.synth_calls = 0

    def available(self):
        return True, "ok"

    def synthesize(self, text, voice=None, rate=None):
        self.synth_calls += 1
        if self.delay:
            time.sleep(self.delay)
        return np.zeros(16000, dtype=np.float32), 16000  # 1 秒 @16k


class BlockingPlayer:
    """三参假 player：阻塞到 stop_event 置位；记录被调次数与阻塞时长。"""

    def __init__(self, step=0.01):
        self.calls = 0
        self.step = step
        self.blocked = 0.0
        self.stopped_flag = None

    def __call__(self, samples, sr, ev):
        self.calls += 1
        t0 = time.perf_counter()
        while not ev.is_set() and time.perf_counter() - t0 < 2.0:
            time.sleep(self.step)
        self.blocked = time.perf_counter() - t0
        self.stopped_flag = ev.is_set()


pl = BlockingPlayer()
ann = hx.TtsAnnouncer(provider="whatever", player=pl, echo=False, tail_sec=0.3)
ann._chain = [LongProv()]
chk(ann.speaking is False and ann.stop() is False, "未在播时 stop() 返回 False")

# 播放期热停：0.15s 后 stop()
res = {}


def run_say():
    res["said"] = ann.say("任务完成（耗时 9.9s）")


th = threading.Thread(target=run_say)
t_start = time.perf_counter()
th.start()
while not ann.speaking:
    time.sleep(0.005)
seen_speaking = ann.in_speech()
time.sleep(0.15)
t_stop = time.perf_counter()
stopped = ann.stop()
th.join(2.0)
wall = time.perf_counter() - t_start
chk(seen_speaking is True, "say 进入合成/播放期 speaking=True（in_speech 同步为真）")
chk(stopped is True and ann.interrupted is True, "播放期 stop() 返回 True 且标 interrupted")
chk(pl.calls == 1 and pl.stopped_flag is True and pl.blocked < 0.6, f"player 收到 stop 事件提前退出（{pl.blocked:.2f}s）")
chk(wall < 0.9 and t_stop - t_start < 0.5, f"热停立刻返回（say 总 {wall:.2f}s，1s 音频未播完）")
chk(res.get("said") == "任务完成（耗时 9.9s）", "热停仍返回播报文本")
chk(ann.speaking is False and ann.in_speech() is False, "热停后无回声尾巴（in_speech=False，耳朵立刻恢复）")
chk(ann.last_play_ms < 600, f"last_play_ms 反映被截断的播放时长（{ann.last_play_ms:.0f}ms）")

# 下一次播报不受上次 interrupted / 事件残留影响（走缓存，正常播）
pl.blocked_on_next = None


class FinitePlayer:
    def __init__(self):
        self.calls = 0

    def __call__(self, samples, sr, ev):
        self.calls += 1
        return 0.1


fp = FinitePlayer()
ann._player = fp
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    said = ann.say("任务完成（耗时 9.9s）")
chk(said.endswith("s）") and fp.calls == 1 and ann.interrupted is False
    and ann.in_speech() is True, "热停后下一轮播报正常（interrupted 复位、有尾巴）")
time.sleep(0.35)
chk(ann.in_speech() is False, "正常播完尾巴过后 in_speech=False")

# 合成期热停：合成阻塞 0.4s，0.1s 时 stop() → 合成完不播放
lp = LongProv(delay=0.4)
fp2 = FinitePlayer()
ann2 = hx.TtsAnnouncer(provider="whatever", player=fp2, echo=False)
ann2._chain = [lp]
res2 = {}
th2 = threading.Thread(target=lambda: res2.setdefault("said", ann2.say("合成期打断测试")))
th2.start()
while not ann2.speaking:
    time.sleep(0.005)
time.sleep(0.08)
s2 = ann2.stop()
th2.join(3.0)
chk(s2 is True and ann2.interrupted is True and fp2.calls == 0,
    "合成期 stop() → 标 interrupted 且合成完不再播放")
chk(ann2.speaking is False and ann2.in_speech() is False and res2.get("said") == "合成期打断测试",
    "合成期热停后状态复位、仍返回文本")

# 双参假 player 仍兼容（老接口不回退报错）
def two_arg_player(samples, sr):
    return 0.1


ann3 = hx.TtsAnnouncer(provider="whatever", player=two_arg_player, echo=False)
ann3._chain = [LongProv()]
with contextlib.redirect_stdout(io.StringIO()):
    ann3.say("双参玩家")
chk(ann3.interrupted is False and ann3.in_speech() is True, "双参自定义 player 兼容正常播放")

# ---------- 4. play_clip 分块播放 + 事件中断（假 OutputStream） ----------
import sounddevice as sd

orig_stream = sd.OutputStream


class FakeStream:
    written = 0

    def __init__(self, **kw):
        self.kw = kw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def write(self, chunk):
        FakeStream.written += len(chunk)
        time.sleep(len(chunk) / 16000.0)  # 按真实设备节奏消耗音频时长


sd.OutputStream = FakeStream
try:
    samples = np.zeros(16000, dtype=np.float32)  # 1 秒
    ev = threading.Event()
    threading.Timer(0.05, ev.set).start()
    t0 = time.perf_counter()
    played = tp.play_clip(samples, 16000, ev)
    el = time.perf_counter() - t0
    chk(0 < played < 0.6 and el < 0.8, f"play_clip 被事件提前打断（已播 {played:.2f}s / 总 1.0s，耗时 {el:.2f}s）")
    chk(FakeStream.written == int(round(played * 16000)), "play_clip 返回已播秒数与实际写入一致")
    # 未置位 → 完整播完
    FakeStream.written = 0
    ev2 = threading.Event()
    played2 = tp.play_clip(samples, 16000, ev2)
    chk(abs(played2 - 1.0) < 1e-6 and FakeStream.written == 16000, "无中断时完整播完（返回 1.0s）")
    # 已置位 → 一块都不播
    ev3 = threading.Event(); ev3.set()
    FakeStream.written = 0
    played3 = tp.play_clip(samples, 16000, ev3)
    chk(played3 == 0.0 and FakeStream.written == 0, "已置位事件 → 直接返回 0")
finally:
    sd.OutputStream = orig_stream

# 真设备轻量验证：极短静音 0.3s，50ms 后热停（设备不可用/无响应则跳过；线程兜底防声卡挂死卡住整个回归）
def _real_dev_probe():
    evr = threading.Event()
    threading.Timer(0.05, evr.set).start()
    t0 = time.perf_counter()
    p = tp.play_clip(np.zeros(4800, dtype=np.float32), 16000, evr)
    return p, time.perf_counter() - t0


_real = {}


def _real_dev_runner():
    try:
        _real["p"], _real["el"] = _real_dev_probe()
    except Exception as e:
        _real["err"] = f"{type(e).__name__}: {e}"


_th_r = threading.Thread(target=_real_dev_runner, daemon=True)
_th_r.start()
_th_r.join(3.0)
if _th_r.is_alive():
    skip("真声卡用例跳过（设备无响应/超时，不影响其它用例）")
elif "err" in _real:
    skip(f"真声卡用例跳过（{_real['err']}）")
else:
    chk(_real["p"] < 0.3 or _real["el"] < 0.6,
        f"真声卡分块播放+打断（播 {_real['p']:.2f}s，耗时 {_real['el']:.2f}s）")

# ---------- 5. Bridge 热停集成：半开耳朵 / 回声不误掐 / 开关 / 吞句窗 ----------
class BArgs:
    wake = ["电脑"]
    followup_sec = 25
    wake_join_sec = 10
    stop_words = {"停止", "停"}
    no_vad = True
    vad_thr = 0.01
    vp = False
    vp_thr = None
    mem = "off"
    executor = "freefall"
    workmem = "off"
    workmem_turns = 5
    workmem_ttl = 300.0
    stop_instant = True
    stop_buffer = 0.4
    fake_busy = 0
    no_log = True
    log_dir = "logs"
    wav = None
    wav2 = None
    wav_mic = False
    dry_run = True
    kws = "off"
    kws_thr = 0.25
    kws_score = 1.0
    kws_model = None
    roi = "off"
    text = None
    asr = "local"
    harness = "on"
    announce = "tts"
    tts_provider = "sapi"
    tts_voice = None
    tts_rate = None
    tts_interrupt = "on"
    trace_file = None


class FakeHotAnn:
    name = "tts"
    audible = True

    def __init__(self):
        self.speaking = False
        self.interrupted = False
        self.stop_calls = 0
        self.said = []

    def say(self, text):
        self.said.append(text)
        self.speaking = True
        self.interrupted = False
        t0 = time.perf_counter()
        while not self.interrupted and time.perf_counter() - t0 < 3.0:
            time.sleep(0.01)
        self.speaking = False
        return hx._short(text, hx.MSG_MAX)

    def stop(self):
        if not self.speaking:
            return False
        self.stop_calls += 1
        self.interrupted = True
        return True

    def in_speech(self):
        return self.speaking


bp = vb.Bridge(BArgs())
fa = FakeHotAnn()
bp.announcer = fa

# 未在播：不触发
chk(bp._hot_stop_try("停") is None and fa.stop_calls == 0, "未在播时喊停不动作")

# 播报中喊「停」→ 打断 + 吞句窗开启 + 静音窗清除
tr = bp.harness.begin("任务", "文字")
res3 = {}


async def hot_flow():
    async def run_announce():
        res3["spoken"] = await bp._announce(tr, "任务完成（耗时 1.0s）")

    task = asyncio.create_task(run_announce())
    for _ in range(200):
        if fa.speaking:
            break
        await asyncio.sleep(0.01)
    res3["during_try"] = bp._hot_stop_try("停")
    await asyncio.wait_for(task, 2.0)


buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(hot_flow())
out = buf.getvalue()
sp_b = [x for x in tr.spans if x.name == "broadcast"][-1]
chk(res3.get("during_try") == "停" and fa.stop_calls == 1, "播报中喊「停」→ 热停命中并调 stop()")
chk("[热停] 听到「停」→ 已打断播报" in out, "热停打印 [热停] 行")
chk(sp_b.note.endswith("·热停") and sp_b.status == "ok", f"broadcast 段 note 标 ·热停（{sp_b.note}）")
chk(bp._mute_until == 0.0 and bp._ears_muted() is False, "热停后耳朵立刻恢复（静音窗清零）")
chk(bp._swallow_until > time.time(), "热停后开启吞句窗")
chk(res3.get("spoken") == "任务完成（耗时 1.0s）", "热停不影响播报文本返回")

# 吞句窗：残余转写被吞，speech_started 结束吞句
chk(bp._swallow_event("delta") is True and bp._swallow_event("completed") is True
    and bp._swallow_event("speech_stopped") is True, "吞句窗内 delta/completed/speech_stopped 被吞")
chk(bp._swallow_event("speech_started") is True and bp._swallow_until == 0.0,
    "新句 speech_started 吞本次并结束吞句窗")
chk(bp._swallow_event("delta") is False, "吞句窗结束后 delta 正常放行")

# 回声不误掐：播报「已停止任务」时听到自己的「已停止任务」/「停止」→ 不打断
tr2 = bp.harness.begin("停任务", "文字")


async def echo_flow():
    async def run_announce():
        await bp._announce(tr2, "已停止任务")

    task = asyncio.create_task(run_announce())
    for _ in range(200):
        if fa.speaking:
            break
        await asyncio.sleep(0.01)
    r1 = bp._hot_stop_try("已停止任务")
    r2 = bp._hot_stop_try("停止")
    r3 = bp._hot_stop_try("停下来看看菜单")
    keep_speaking = fa.speaking
    r4 = bp._hot_stop_try("停")  # 用户真喊停
    await asyncio.wait_for(task, 2.0)
    return r1, r2, r3, keep_speaking, r4


with contextlib.redirect_stdout(io.StringIO()):
    e1, e2, e3, kept, e4 = asyncio.run(echo_flow())
chk(e1 is None and e2 is None and e3 is None and kept is True,
    "自己的播报回声/长句不误掐（已停止任务→停止 判回声）")
chk(e4 == "停", "回声过滤后用户真喊「停」仍能热停")

# 开关关闭：--tts-interrupt off → 不热停
bp_off = vb.Bridge(BArgs())
bp_off.args.tts_interrupt = "off"
fa_off = FakeHotAnn()
bp_off.announcer = fa_off
tr3 = bp_off.harness.begin("任务", "文字")


async def off_flow():
    task = asyncio.create_task(bp_off._announce(tr3, "任务完成"))
    for _ in range(200):
        if fa_off.speaking:
            break
        await asyncio.sleep(0.01)
    r = bp_off._hot_stop_try("停")
    fa_off.interrupted = True  # 手动结束阻塞的假播报
    await asyncio.wait_for(task, 2.0)
    return r


with contextlib.redirect_stdout(io.StringIO()):
    r_off = asyncio.run(off_flow())
chk(r_off is None and fa_off.stop_calls == 0, "tts_interrupt=off → 喊停不打断播报")

# 配置优先级：CLI > toml > 默认
def mk(**kw):
    a = argparse.Namespace(
        wake=None, followup_sec=None, wake_join_sec=None, stop_words=None,
        no_vad=False, vad_thr=None, vp=True, vp_thr=None, mem=None,
        executor=None, workmem=None, workmem_turns=None, workmem_ttl=None,
        stop_instant=True, stop_buffer=0.4, fake_busy=0, no_log=True,
        log_dir="logs", wav=None, wav2=None, wav_mic=False, dry_run=False,
        kws=None, kws_thr=None, kws_score=None, kws_model=None, roi=None,
        text=None, asr=None, asr_model=None, realtime_model=None, stt_model=None,
        planner_model=None, planner_base_url=None, planner_key_env=None,
        skydive_cmd=None, harness=None, announce=None, trace_file=None,
        tts_provider=None, tts_voice=None, tts_rate=None, tts_interrupt=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


eff = vb.apply_settings(mk(), {})
chk(eff.get("tts_interrupt") == "on", "默认 tts_interrupt=on")
eff = vb.apply_settings(mk(), {"tts_interrupt": "off"})
chk(eff.get("tts_interrupt") == "off", "bridge.toml tts_interrupt=off 生效")
eff = vb.apply_settings(mk(tts_interrupt="on"), {"tts_interrupt": "off"})
chk(eff.get("tts_interrupt") == "on", "CLI --tts-interrupt on 覆盖 toml")
eff = vb.apply_settings(mk(), {"tts_interrupt": "maybe"})
chk(eff.get("tts_interrupt") == "on", "非法值落回 on")

# 横幅含热停提示
bp_b = vb.Bridge(BArgs())
fa_b = FakeHotAnn()
bp_b.announcer = fa_b
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp_b._print_runtime_banner()
chk("喊「停」可热停" in buf.getvalue(), "横幅提示可热停")
bp_b.args.tts_interrupt = "off"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp_b._print_runtime_banner()
chk("热停关闭" in buf.getvalue(), "横幅提示热停关闭（tts_interrupt=off）")

# main 参数表包含 --tts-interrupt
src = open(os.path.join(HERE, "voice_bridge.py"), encoding="utf-8").read()
chk('"--tts-interrupt"' in src and "hot_stop_hit" in src and "_hot_stop_try" in src,
    "voice_bridge 含 --tts-interrupt 与热停接线")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
