"""add-voice-barge-in 单测：播报中抢话执行（回声剥离 / 抢话判定 / 主循环接线 / 静默兜底 / 配置）。

不联网、不碰真实声卡；Bridge.run() 用例用假 ASR 通道 + 假播音器 + 假输入流跑完整主循环。
"""
import argparse
import asyncio
import contextlib
import io
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness as hx
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


# ---------- 1. echo_residual：播报回声剥离 ----------
chk(hx.echo_residual("已停止任务", "已停止任务") == "", "整句相同=纯回声")
chk(hx.echo_residual("任务完成", "任务完成（耗时 1.0s）") == "", "听到是播报子串=纯回声")
chk(hx.echo_residual("任务完成耗时十秒", "任务完成（耗时 1.0s）") == "",
    "ASR 模糊回声（耗时十秒 / 0.1s 类误听）判纯回声")
chk(hx.echo_residual("任务完成（耗时 10 秒）", "任务完成（耗时 1.0s）") == "",
    "带标点/数字变体的回声判纯回声")
chk(hx.echo_residual("已停止任务打开计算器", "已停止任务") == "打开计算器",
    "播报回声 + 用户插话 → 残余「打开计算器」")
chk(hx.echo_residual("任务完成打开计算器", "任务完成（耗时 1.0s）") == "打开计算器",
    "模糊回声里夹用户话 → 残余「打开计算器」")
chk(hx.echo_residual("打开计算器", "任务完成（耗时 1.0s）") == "打开计算器",
    "完全不像回声 → 原文本")
chk(hx.echo_residual("停", "任务完成（耗时 1.0s）") == "", "单字「停」不当抢话候选（热停已处理）")
chk(hx.echo_residual("", "任务完成") == "" and hx.echo_residual("   ", "任务完成") == "",
    "空文本 → 空")
chk(hx.echo_residual("打开计算器", "") == "打开计算器", "未在播报（无播报文本）→ 原文本")
chk(hx.echo_residual("电脑打开记事本", "任务完成") == "电脑打开记事本", "带唤醒词的新句不被当回声")
chk(hx.BARGE_MIN_CHARS == 2, "BARGE_MIN_CHARS=2")


# ---------- 2. Bridge._barge_in_try 单元 ----------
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
    barge_in = "on"
    trace_file = None


class FakeBargeAnn:
    """可打断假播音器：speaking 期间阻塞 say() 到 stop() 或 3s 超时。"""

    name = "tts"
    audible = True

    def __init__(self, tail=False, block=True):
        self.speaking = False
        self.interrupted = False
        self.stop_kind = None
        self.stop_calls = 0
        self.said = []
        self.tail = tail          # True: 仅模拟播后尾巴（speaking=False 但 in_speech=True）
        self.block = block
        self.release = threading.Event()

    def say(self, text):
        self.said.append(text)
        self.interrupted = False
        self.speaking = True
        if self.block:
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
fa = FakeBargeAnn()
bp.announcer = fa

chk(bp._barge_in_try("打开计算器") is None and fa.stop_calls == 0, "未在播/未在尾巴 → 不动作")

# 播报中：真指令 → 返回候选 + stop + 清静音窗 + 吞句窗 + 打印
tr = bp.harness.begin("任务", "文字")
res = {}


async def barge_flow():
    async def run_announce():
        res["spoken"] = await bp._announce(tr, "任务完成（耗时 1.0s）")

    task = asyncio.create_task(run_announce())
    for _ in range(200):
        if fa.speaking:
            break
        await asyncio.sleep(0.01)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res["echo"] = bp._barge_in_try("任务完成")
        res["frag"] = bp._barge_in_try("停")          # 单字 ⊆ 播报文本 → 热停处理？此处回声排除
        res["cand"] = bp._barge_in_try("打开计算器")
        res["again"] = bp._barge_in_try("打开记事本")   # 已打断 → 不再受理
    res["out"] = buf.getvalue()
    await asyncio.wait_for(task, 2.0)


with contextlib.redirect_stdout(io.StringIO()):
    asyncio.run(barge_flow())
chk(res.get("echo") is None, "播报回声不触发抢话")
chk(res.get("cand") == "打开计算器", "播报中说新指令 → 返回待执行文本")
chk(fa.stop_calls == 1 and fa.interrupted is True, "抢话只调一次 stop() 打断播报")
chk(res.get("again") is None, "已打断后残留转写不再受理（防重复执行）")
chk("[抢话] 播报中听到「打开计算器」→ 已打断播报，转执行" in res.get("out", ""), "打印 [抢话] 行")
chk(bp._mute_until == 0.0 and bp._ears_muted() is False, "抢话后耳朵立刻恢复（静音窗清零）")
chk(bp._swallow_until > time.time(), "抢话后开启吞句窗")
sp_b = [x for x in tr.spans if x.name == "broadcast"][-1]
chk(sp_b.note.endswith("·抢话") and sp_b.status == "ok", f"broadcast 段 note 标 ·抢话（{sp_b.note}）")
chk(fa.stop_kind == "抢话", "播音器 stop_kind=抢话")

# 回声夹停词：已停止任务 + 停 → 转热停，不返回指令
bp2 = vb.Bridge(BArgs())
fa2 = FakeBargeAnn()
bp2.announcer = fa2
tr2 = bp2.harness.begin("任务2", "文字")
res2 = {}


async def mixed_stop_flow():
    task = asyncio.create_task(bp2._announce(tr2, "已停止任务"))
    for _ in range(200):
        if fa2.speaking:
            break
        await asyncio.sleep(0.01)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        res2["cand"] = bp2._barge_in_try("已停止任务停")
    res2["out"] = buf.getvalue()
    await asyncio.wait_for(task, 2.0)


with contextlib.redirect_stdout(io.StringIO()):
    asyncio.run(mixed_stop_flow())
chk(res2.get("cand") is None, "回声夹停词不返回指令")
chk("[热停] 听到「停」→ 已打断播报" in res2.get("out", "") and fa2.stop_calls == 1,
    "回声夹停词 → 转发热停打断")
chk(res2.get("cand") is None and not res2.get("out", "").count("[抢话]"), "不打印 [抢话]")

# 尾巴期（speaking=False 但 in_speech=True）：不打断、直接接续执行
bp3 = vb.Bridge(BArgs())
fa3 = FakeBargeAnn()
fa3.speaking = False
fa3.tail = True
fa3.in_speech = lambda: True
bp3.announcer = fa3
bp3._announce_text = "任务完成（耗时 1.0s）"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    cand_tail = bp3._barge_in_try("把音量调大")
chk(cand_tail == "把音量调大" and fa3.stop_calls == 0, "尾巴期听到新指令 → 接住，不调 stop()")
chk("[抢话] 播报间隙听到「把音量调大」→ 接续执行" in buf.getvalue(), "尾巴期打印 [抢话]…接续执行")
chk(bp3._swallow_until > time.time(), "尾巴期接续也开吞句窗")

# 开关：barge_in=off 只保留热停；tts_interrupt=off 全关
bp4 = vb.Bridge(BArgs())
bp4.args.barge_in = "off"
fa4 = FakeBargeAnn()
fa4.speaking = True
bp4.announcer = fa4
bp4._announce_text = "任务完成（耗时 1.0s）"
chk(bp4._barge_in_try("打开计算器") is None and fa4.stop_calls == 0, "barge_in=off → 抢话不生效")
fa4.interrupted = False
chk(bp4._hot_stop_try("停") == "停" and fa4.stop_calls == 1, "barge_in=off 时热停仍可用")

bp5 = vb.Bridge(BArgs())
bp5.args.tts_interrupt = "off"
fa5 = FakeBargeAnn()
fa5.speaking = True
bp5.announcer = fa5
bp5._announce_text = "任务完成（耗时 1.0s）"
chk(bp5._barge_in_try("打开计算器") is None and bp5._hot_stop_try("停") is None
    and fa5.stop_calls == 0, "tts_interrupt=off → 热停与抢话都不生效")

# 不可打断播音器（console）：不动作
bp6 = vb.Bridge(BArgs())
bp6.announcer = hx.get_announcer("console")
chk(bp6._barge_in_try("打开计算器") is None, "console 播音器（不可打断）→ 抢话不生效")

# 抢话轮次 _run_task：声纹段 skip（不调 vp_check），执行照常
calls_vp = []
orig_vp_check = vb.vp_check
vb.vp_check = lambda *a, **k: calls_vp.append(1) or (True, 0.9, "stub")
try:
    bp_vp = vb.Bridge(BArgs())
    bp_vp.announcer = hx.get_announcer("console")  # 本用例只测抢话轮次声纹，不依赖真实声卡播放
    bp_vp.args.vp = True
    bp_vp.execute = lambda text: 0
    bp_vp.workmem = None
    tr_vp = bp_vp.harness.begin("打开计算器", "抢话")
    with contextlib.redirect_stdout(io.StringIO()):
        asyncio.run(bp_vp._run_task("打开计算器", "抢话", trace=tr_vp))
    sp_vp = [x for x in tr_vp.spans if x.name == "voiceprint"]
    chk(not calls_vp, "抢话轮次不调声纹判定（不碰混回声音频）")
    chk(bool(sp_vp) and sp_vp[-1].status == "skip" and "抢话跳过" in sp_vp[-1].note,
        "抢话轮次声纹段标 skip / 抢话跳过（混播报回声）")
    chk(tr_vp.outcome == "任务成功", "抢话轮次执行成功")
finally:
    vb.vp_check = orig_vp_check


# ---------- 3. 配置与横幅 ----------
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
        tts_provider=None, tts_voice=None, tts_rate=None, tts_interrupt=None,
        barge_in=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


eff = vb.apply_settings(mk(), {})
chk(eff.get("barge_in") == "on", "默认 barge_in=on")
eff = vb.apply_settings(mk(), {"barge_in": "off"})
chk(eff.get("barge_in") == "off", "bridge.toml barge_in=off 生效")
eff = vb.apply_settings(mk(barge_in="on"), {"barge_in": "off"})
chk(eff.get("barge_in") == "on", "CLI --barge-in on 覆盖 toml")
eff = vb.apply_settings(mk(), {"barge_in": "maybe"})
chk(eff.get("barge_in") == "on", "非法值落回 on")

bp_b = vb.Bridge(BArgs())
fa_b = FakeBargeAnn()
bp_b.announcer = fa_b
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp_b._print_runtime_banner()
chk("说新指令可抢话执行" in buf.getvalue(), "横幅提示可抢话执行")
bp_b.args.barge_in = "off"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp_b._print_runtime_banner()
chk("喊「停」可热停" in buf.getvalue() and "（抢话关闭）" in buf.getvalue(), "横幅提示抢话关闭（仍保留热停）")

src = open(os.path.join(HERE, "voice_bridge.py"), encoding="utf-8").read()
chk('"--barge-in"' in src and "_barge_in_try" in src and "echo_residual" in src,
    "voice_bridge 含 --barge-in 与抢话接线")


# ---------- 4. Bridge.run() 端到端：假 ASR 通道 + 假播音器 + 假输入流 ----------
class FakeStream:
    def __init__(self, *a, **kw):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


class FakeAsrChannel:
    """按时间表吐事件的假 ASR 通道（openspec asr channel 契约）。"""

    name = "fake"

    def __init__(self, script):
        self.script = list(script)
        self.t0 = None
        self._idx = 0

    def available(self):
        return True, "ok"

    def describe(self):
        return "fake-script"

    async def open(self):
        self.t0 = time.time()

    async def send(self, pcm):
        pass

    async def commit(self):
        pass

    async def recv(self, timeout=None):
        deadline = None if timeout is None else time.time() + timeout
        while True:
            if self._idx >= len(self.script):
                if timeout is None:
                    await asyncio.sleep(3600)
                await asyncio.sleep(timeout)
                raise asyncio.TimeoutError()
            due, ev = self.script[self._idx]
            wait = due - (time.time() - self.t0)
            if wait <= 0:
                self._idx += 1
                return dict(ev)
            if deadline is not None and time.time() + wait > deadline:
                await asyncio.sleep(max(0.0, deadline - time.time()))
                raise asyncio.TimeoutError()
            await asyncio.sleep(wait)

    async def close(self):
        pass


class E2EAnn(FakeBargeAnn):
    """端到端假播音器：第一次播报阻塞到被打断/超时；后续播报 20ms 即完。"""

    def __init__(self):
        super().__init__()
        self.calls = 0

    def say(self, text):
        idx = self.calls
        self.calls += 1
        self.said.append(text)
        self.interrupted = False
        if idx > 0:
            self.speaking = True
            time.sleep(0.02)
            self.speaking = False
            return hx._short(text, hx.MSG_MAX)
        self.speaking = True
        t0 = time.perf_counter()
        while not self.interrupted and time.perf_counter() - t0 < 4.0:
            time.sleep(0.01)
        self.speaking = False
        return hx._short(text, hx.MSG_MAX)


async def run_e2e(script, exec_log, timeout_wait=6.0, wait_n=2):
    chan = FakeAsrChannel(script)
    ann = E2EAnn()
    args = BArgs()
    args.vp = False
    args.harness = "on"
    args.mem = "off"
    args.workmem = "off"
    args.announce = "tts"
    args.barge_in = "on"
    args.tts_interrupt = "on"
    args.asr = "local"
    args.kws = "off"
    args.no_vad = True
    b = vb.Bridge(args)
    b.announcer = ann
    b.execute = lambda text: (exec_log.append(text), 0)[1]
    orig_build, orig_stream = vb.build_asr_channel, vb.sd.InputStream
    vb.build_asr_channel = lambda a: chan
    vb.sd.InputStream = FakeStream
    buf = io.StringIO()
    task = None
    try:
        with contextlib.redirect_stdout(buf):
            task = asyncio.create_task(b.run())
            t0 = time.time()
            while len(exec_log) < wait_n and time.time() - t0 < timeout_wait:
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.15)    # 给第二轮播报/落档收尾一点时间
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
    finally:
        vb.build_asr_channel, vb.sd.InputStream = orig_build, orig_stream
    return b, ann, buf.getvalue()


# 4a. completed 路径：首轮播报中注入「打开计算器」→ 掐播报 + 第二轮 src=抢话 执行
log1 = []
b1, ann1, out1 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑打开记事本"}),
    (0.15, {"type": "completed", "text": "电脑打开记事本"}),
    (0.90, {"type": "delta", "text": "打开计算器"}),
    (1.00, {"type": "completed", "text": "打开计算器"}),
], log1))
chk(log1 == ["打开记事本", "打开计算器"], f"首轮执行 + 抢话第二轮执行（{log1}）")
chk(ann1.stop_calls == 1, "首轮播报被抢话打断一次")
chk("[抢话] 播报中听到「打开计算器」→ 已打断播报，转执行" in out1, "端到端打印 [抢话] 行")
turns1 = list(b1.harness.turns)
t_first = next((t for t in turns1 if t.text == "电脑打开记事本"), None)
t_barge = next((t for t in turns1 if t.src == "抢话"), None)
chk(t_barge is not None and t_barge.text == "打开计算器", "第二轮编排轨迹 src=抢话")
chk(t_barge is not None and t_barge.outcome == "任务成功", "抢话轮次执行成功")
sp_first = [x for x in (t_first.spans if t_first else []) if x.name == "broadcast"]
chk(bool(sp_first) and sp_first[-1].note.endswith("·抢话"),
    f"首轮 broadcast 段 note 标 ·抢话（{sp_first[-1].note if sp_first else '无'}）")

# 4b. 纯 delta 无 completed：静默兜底触发抢话（QUIET_SEC=1.2s）
log2 = []
b2, ann2, out2 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑打开记事本"}),
    (0.15, {"type": "completed", "text": "电脑打开记事本"}),
    (0.70, {"type": "delta", "text": "把音量调大"}),
    # 没有 completed：靠 delta 静默 1.2s 兜底
], log2, timeout_wait=7.0))
chk(log2 == ["打开记事本", "把音量调大"], f"completed 不来：静默兜底触发抢话执行（{log2}）")
chk("[抢话] 播报中听到「把音量调大」→ 已打断播报，转执行" in out2, "静默兜底也打印 [抢话] 行")
t2b = next((t for t in b2.harness.turns if t.src == "抢话"), None)
chk(t2b is not None and t2b.text == "把音量调大" and t2b.outcome == "任务成功", "静默兜底轮次执行成功")

# 4c. 播报中只收到自己回声 + 非回声为空 → 不打断、无第二轮
log3 = []
b3, ann3, out3 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑打开记事本"}),
    (0.15, {"type": "completed", "text": "电脑打开记事本"}),
    (0.90, {"type": "delta", "text": "任务完成耗时十秒"}),
    (1.00, {"type": "completed", "text": "任务完成耗时十秒"}),
], log3, wait_n=1, timeout_wait=1.2))
chk(log3 == ["打开记事本"], f"播报回声不误触发抢话（{log3}）")
chk(ann3.stop_calls == 0, "回声不打断播报")
chk("[抢话]" not in out3, "回声场景无 [抢话] 输出")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
