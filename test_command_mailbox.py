"""add-command-mailbox 单测：指令邮箱（排队 / 改口 Steer / 停止清空 / 声纹门 / 配置 / 主循环端到端）。

不联网、不碰真实声卡与麦克风；端到端用例用假 ASR 通道 + 假执行器/假任务（--fake-busy）跑完整 Bridge.run。
"""
import argparse
import asyncio
import contextlib
import io
import os
import subprocess
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import command_mailbox as mbx
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


# ---------- 1. 改口判定与指令提取 ----------
chk(mbx.is_steer("不对，打开计算器") is True, "句首「不对」→ 改口")
chk(mbx.is_steer("不是打开记事本，改成打开计算器") is True, "「不是…改成…」→ 改口")
chk(mbx.is_steer("把音量调大") is False, "普通补充指令 → 不是改口")
chk(mbx.is_steer("打开计算器") is False, "普通指令 → 不是改口")
chk(mbx.is_steer("") is False and mbx.is_steer("   ") is False, "空串 → 不是改口")
chk(mbx.is_steer("电脑，打开记事本") is False, "带唤醒词的普通指令 → 不是改口")
chk(mbx.steer_instruction("不是打开记事本，改成打开计算器") == "打开计算器",
    "改口提取：取「改成」之后")
chk(mbx.steer_instruction("不对，打开计算器") == "打开计算器", "改口提取：「不对，」之后")
chk(mbx.steer_instruction("不要打开记事本，打开计算器") == "打开计算器",
    "改口提取：「不要…，」逗号后")
chk(mbx.steer_instruction("应该是打开记事本") == "打开记事本", "改口提取：「应该是」之后")
chk(mbx.steer_instruction("把音量调大") == "把音量调大", "非改口句原样返回")
chk("不对" in mbx.STEER_BARE_NEGATIONS and "重来" in mbx.STEER_BARE_NEGATIONS,
    "光杆否定词表含 不对/重来")

# 1b. 借自 voice-ctl 的更正规则（CORRECTION_MARKERS + detect_correction 两条规则）
chk(mbx.steer_instruction("打开百度，不对，打开淘宝") == "打开淘宝",
    "句中改口：「打开百度，不对，打开淘宝」→ 打开淘宝")
chk(mbx.steer_instruction("打开百度不对打开淘宝") == "打开淘宝",
    "无停顿改口（后面以开关动词开头）→ 打开淘宝")
chk(mbx.steer_instruction("打开百度网盘，呸") == "" and mbx.is_steer("打开百度网盘，呸") is True,
    "句尾「呸」→ 整句作废（只停不执行）")
chk(mbx.steer_instruction("呸") == "" and mbx.is_steer("呸") is True, "光杆「呸」→ 只停")
chk(mbx.steer_instruction("打开记事本，不对") == "", "句尾「不对」→ 整句作废")
chk(mbx.is_steer("提醒我不对账") is False and mbx.steer_instruction("提醒我不对账") == "提醒我不对账",
    "「不对」夹在词中（提醒我不对账）不误判")
chk(mbx.is_steer("不太对劲") is False, "「不太对劲」不误判改口")
chk(mbx.steer_instruction("说错了，打开计算器") == "打开计算器", "「说错了，」之后为新指令")
chk(mbx.steer_instruction("不是这个，打开计算器") == "打开计算器", "「不是这个，」之后为新指令")
chk(mbx.steer_instruction("不是打开记事本") == "" and mbx.is_steer("不是打开记事本") is True,
    "句首否定且没有新指令 → 只停")
chk(mbx.steer_instruction("先别打开记事本，把音量调大") == "把音量调大",
    "句首否定+停顿 → 取后段当新指令")
chk(mbx.steer_instruction("打开记事本，不对，算了") == "算了",
    "「不对，算了」→ 提取 算了（调用方按光杆否定只停）")
chk("呸" in mbx.CORRECTION_MARKERS and "口误" in mbx.CORRECTION_MARKERS
    and "当我没说" in mbx.CORRECTION_MARKERS and "说错了" in mbx.CORRECTION_MARKERS,
    "更正标记词表含 voice-ctl 的 呸/口误/当我没说/说错了 等")
chk(mbx.detect_correction("把音量调大") == ("把音量调大", False)
    and mbx.detect_correction("不对，打开计算器") == ("打开计算器", False)
    and mbx.detect_correction("不对") == ("", True),
    "detect_correction 返回 (可用文本, 是否作废)")

# ---------- 2. CommandMailbox 队列 ----------
mb = mbx.CommandMailbox(maxlen=2)
chk(len(mb) == 0 and mb.pop() is None, "空队列 pop → None")
chk(mb.enqueue("第一条") == 1, "入队返回序号 1")
chk(mb.enqueue("第二条", src="静默") == 2, "入队返回序号 2")
chk(mb.enqueue("第三条") is None and len(mb) == 2, "满员入队返回 None（不挤掉旧的）")
chk(mb.pop()["text"] == "第一条", "FIFO 先出第一条")
chk(mb.enqueue("插队", front=True) == 2 and mb.items()[0]["text"] == "插队",
    "front=True 插到最前")
it = mb.pop()
chk(it["text"] == "插队" and it["src"] == "执行中", "pop 返回 item 含 text/src/ts")
mb.enqueue("a"); mb.enqueue("b")
chk(mb.clear() == 2 and len(mb) == 0 and mb.clear() == 0, "clear 返回清掉条数且幂等")
chk(mb.enqueue("   ") is None and len(mb) == 0, "空白文本不入队")
chk(mbx.CommandMailbox(maxlen=0).maxlen == 1 and mbx.CommandMailbox(maxlen="x").maxlen == 5,
    "maxlen 非法回退（下限 1 / 默认 5）")


# ---------- 3. Bridge：入队打印 / 改口清空插队 / stop_task 清空 ----------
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
    announce = "console"
    tts_provider = "sapi"
    tts_voice = None
    tts_rate = None
    tts_interrupt = "off"
    barge_in = "off"
    trace_file = None
    mailbox = "on"
    mailbox_max = 5
    mem_distill = "off"
    distill_batch = 8
    distill_queue = None
    eyes = "off"
    eyes_camera = 0
    watch = "off"
    watch_interval = 2.0
    watch_leave_sec = 12.0
    watch_arrive_frames = 2
    eyes_context = "off"


bp = vb.Bridge(BArgs())
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    n1 = bp._mailbox_enqueue("打开计算器")
chk(n1 == 1 and "[邮箱] 任务执行中听到「打开计算器」→ 已排队（第 1 条" in buf.getvalue(),
    "入队打印 [邮箱]…已排队（第 1 条）")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    n2 = bp._mailbox_enqueue("改成打开画图", steer=True)
chk(n2 == 1 and len(bp.mailbox) == 1 and bp.mailbox.items()[0]["text"] == "改成打开画图",
    "改口 → 清空旧队列并插到最前（只剩新 1 条）")
chk("[邮箱] 改口「改成打开画图」→ 清空旧队列并排到最前" in buf.getvalue(), "改口打印提示")
for i in range(5):
    bp._mailbox_enqueue(f"指令{i}")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    n_full = bp._mailbox_enqueue("第六条")
chk(n_full is None and "队列已满（5 条）→ 丢弃「第六条」" in buf.getvalue(), "满员丢新并提示")


class FakeProc:
    def __init__(self):
        self.killed = False

    def poll(self):
        return None

    def kill(self):
        self.killed = True


bp_s = vb.Bridge(BArgs())
bp_s.proc = FakeProc()
bp_s.mailbox.enqueue("打开计算器")
bp_s.mailbox.enqueue("打开记事本")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    killed = asyncio.run(bp_s.stop_task("停止词"))
out_s = buf.getvalue()
chk(killed and bp_s.proc.killed, "stop_task 杀进程照旧")
chk(len(bp_s.mailbox) == 0 and "[邮箱] 已清空 2 条排队指令（停止即全停）" in out_s,
    "停止词刹车清空邮箱并打印条数")

# 无任务可刹但邮箱有货：也清空
bp_e = vb.Bridge(BArgs())
bp_e.mailbox.enqueue("打开计算器")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    killed_e = asyncio.run(bp_e.stop_task("停止词"))
chk(killed_e is False and len(bp_e.mailbox) == 0 and "已清空 1 条" in buf.getvalue(),
    "无任务可刹也清空邮箱（不返回已刹）")

# 关闭邮箱：_mailbox_on=False
bp_off = vb.Bridge(BArgs())
bp_off.args.mailbox = "off"
chk(bp_off._mailbox_on() is False and bp._mailbox_on() is True, "_mailbox_on 开关")


# ---------- 4. _mailbox_accept：声纹门（执行中听到的也判身份）/ 光杆否定 / 改口 ----------
async def accept_cases():
    res = {}
    # 4a 非主人 → 不入队
    b1 = vb.Bridge(BArgs())
    b1.args.vp = True
    b1.cur_utt = [np.zeros(vb.SR, dtype=np.float32)]
    saved_vp = vb.vp_check
    vb.vp_check = lambda audio, sr=16000, profile=None: (False, 0.51, "低于阈值")
    buf1 = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf1):
            await b1._mailbox_accept("打开计算器", "静默", None, "打开计算器")
    finally:
        vb.vp_check = saved_vp
    res["guest"] = (len(b1.mailbox), b1.vp_stat["blocked"], buf1.getvalue(),
                    b1.harness.turns[-1].outcome if b1.harness.turns else "")
    # 4b 光杆否定：清空队列 + 中止任务，不入队
    b2 = vb.Bridge(BArgs())
    b2.mailbox.enqueue("旧指令")
    proc2 = FakeProc()
    b2.proc = proc2
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        await b2._mailbox_accept("不对", "静默", None, "不对")
    res["bare"] = (len(b2.mailbox), proc2.killed, buf2.getvalue(),
                   b2.harness.turns[-1].outcome if b2.harness.turns else "")
    # 4c 改口：队列里旧指令被清、只留新指令提取结果
    b3 = vb.Bridge(BArgs())
    b3.busy = True  # 模拟任务执行中：入队后不立即接力
    b3.mailbox.enqueue("旧指令")
    buf3 = io.StringIO()
    with contextlib.redirect_stdout(buf3):
        await b3._mailbox_accept("不是打开记事本，改成打开计算器", "静默", None,
                                 "不是打开记事本，改成打开计算器")
    b3.busy = False
    res["steer"] = (b3.mailbox.items(), buf3.getvalue(),
                    b3.harness.turns[-1].outcome if b3.harness.turns else "")
    # 4d 普通补充：排到队尾
    b4 = vb.Bridge(BArgs())
    b4.busy = True  # 模拟任务执行中：入队后不立即接力
    b4.mailbox.enqueue("第一条")
    buf4 = io.StringIO()
    with contextlib.redirect_stdout(buf4):
        await b4._mailbox_accept("打开计算器", "静默", None, "打开计算器")
    b4.busy = False
    res["queue"] = (b4.mailbox.items(), buf4.getvalue(),
                    b4.harness.turns[-1].outcome if b4.harness.turns else "")
    return res


rc = asyncio.run(accept_cases())
chk(rc["guest"][0] == 0 and rc["guest"][1] == 1 and "非主人声音" in rc["guest"][2]
    and rc["guest"][3] == "声纹拦截",
    "执行中听到非主人声音 → 不入队、计入拦截、trace 声纹拦截")
chk(rc["bare"][0] == 0 and rc["bare"][1] is True and "改口（只停，不新执行）" in rc["bare"][2]
    and rc["bare"][3] == "邮箱改口停止",
    "光杆否定「不对」→ 清空队列+中止当前任务，不把否定词当新指令")
chk(len(rc["steer"][0]) == 1 and rc["steer"][0][0]["text"] == "打开计算器"
    and rc["steer"][2] == "邮箱改口",
    f"改口 → 旧队列清空，只留提取后的新指令（{rc['steer'][0]}）")
chk(len(rc["queue"][0]) == 2 and rc["queue"][0][1]["text"] == "打开计算器"
    and rc["queue"][2] == "邮箱排队",
    "普通补充 → 排到队尾，trace 邮箱排队")


# ---------- 5. 配置合并 / 横幅 / 源码接线 ----------
class MArgs:
    wake = None
    followup_sec = None
    wake_join_sec = None
    stop_words = None
    no_vad = False
    vad_thr = None
    vp = True
    vp_thr = None
    mem = None
    executor = None
    stop_instant = True
    stop_buffer = 0.4
    fake_busy = 0
    no_log = True
    log_dir = "logs"
    wav = None
    wav2 = None
    wav_mic = False
    dry_run = False
    kws = None
    kws_thr = None
    kws_score = None
    kws_model = None
    roi = None
    mailbox = None
    mailbox_max = None
    mem_distill = None
    distill_batch = None
    distill_queue = None


def mk(**kw):
    a = MArgs()
    for k, v in kw.items():
        setattr(a, k, v)
    return a


chk(vb.apply_settings(mk(), {})["mailbox"] == "on", "默认 mailbox=on")
chk(vb.apply_settings(mk(), {"mailbox": "off"})["mailbox"] == "off", "toml mailbox=off")
chk(vb.apply_settings(mk(mailbox="off"), {"mailbox": "on"})["mailbox"] == "off",
    "CLI 覆盖 toml（mailbox）")
chk(vb.apply_settings(mk(mailbox_max=0), {})["mailbox_max"] == 1
    and vb.apply_settings(mk(mailbox_max=99), {})["mailbox_max"] == 20
    and vb.apply_settings(mk(mailbox_max="x"), {})["mailbox_max"] == 5,
    "mailbox_max 越界/非法回退（1~20/5）")
chk(vb.apply_settings(mk(), {})["mem_distill"] == "on"
    and vb.apply_settings(mk(mem_distill="off"), {})["mem_distill"] == "off",
    "mem_distill 默认 on / 可关")
chk(vb.apply_settings(mk(distill_batch=3), {})["distill_batch"] == 3
    and vb.apply_settings(mk(distill_batch=0), {})["distill_batch"] == 1,
    "distill_batch 可调且下限 1")
cfg, _ = vb.load_bridge_config()
chk(cfg.get("mailbox") == "on" and cfg.get("mem_distill") == "on" and cfg.get("distill_batch") == 8,
    "仓库 bridge.toml 含 mailbox/mem_distill/distill_batch")
try:
    vb.apply_settings(mk(), {})   # 复位模块级蒸馏配置，避免污染后续测试
except Exception:
    pass

bp_b = vb.Bridge(BArgs())
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp_b._print_runtime_banner()
chk("[邮箱] 开：任务执行中听到的话自动排队（最多 5 条）" in buf.getvalue(), "横幅含邮箱说明")
bp_b2 = vb.Bridge(BArgs())
bp_b2.args.mailbox = "off"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp_b2._print_runtime_banner()
chk("[邮箱] 已关闭（--mailbox off）" in buf.getvalue(), "横幅含邮箱关闭说明")
src = open(os.path.join(HERE, "voice_bridge.py"), encoding="utf-8").read()
chk('"--mailbox"' in src and "_mailbox_accept" in src and "_kick_mailbox" in src
    and "command_mailbox" in src, "voice_bridge 含 --mailbox 与邮箱接线")


# ---------- 6. Bridge.run() 端到端：假 ASR 通道 ----------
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


async def run_e2e(script, *, exec_fn=None, fake_busy=0, mailbox="on", wait_fn=None, timeout=9.0):
    chan = FakeAsrChannel(script)
    args = BArgs()
    args.mailbox = mailbox
    args.fake_busy = fake_busy
    b = vb.Bridge(args)
    if exec_fn is not None:
        b.execute = exec_fn
    orig_build, orig_stream = vb.build_asr_channel, vb.sd.InputStream
    vb.build_asr_channel = lambda a: chan
    vb.sd.InputStream = FakeStream
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            task = asyncio.create_task(b.run())
            t0 = time.time()
            while time.time() - t0 < timeout:
                if await asyncio.to_thread(wait_fn, b):
                    break
                await asyncio.sleep(0.05)
            await asyncio.sleep(0.2)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
    finally:
        vb.build_asr_channel, vb.sd.InputStream = orig_build, orig_stream
        for t in list(getattr(b, "_mail_tasks", ())):
            t.cancel()
    return b, buf.getvalue()


# 6a 排队：执行 A 期间说 B → A 完成后自动执行 B（src=邮箱）
ex1 = []


def slow_exec(text):
    ex1.append(text)
    time.sleep(0.9)
    return 0


def wait_q(b):
    return len(ex1) >= 2 and any(t.src == "邮箱" and t.outcome for t in b.harness.turns)


b1, out1 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑打开记事本"}),
    (0.15, {"type": "completed", "text": "电脑打开记事本"}),
    (0.50, {"type": "speech_started"}),
    (0.55, {"type": "delta", "text": "打开计算器"}),
    (0.60, {"type": "completed", "text": "打开计算器"}),
], exec_fn=slow_exec, wait_fn=wait_q))
chk(ex1 == ["打开记事本", "打开计算器"], f"排队：执行 A 期间说的 B 在 A 后自动执行（{ex1}）")
t_mail = next((t for t in b1.harness.turns if t.src == "邮箱"), None)
t_q = next((t for t in b1.harness.turns if t.outcome == "邮箱排队"), None)
chk(t_q is not None and t_q.text == "打开计算器", "排队轮 trace 记 邮箱排队")
chk(t_mail is not None and t_mail.text == "打开计算器" and t_mail.outcome == "任务成功",
    "邮箱轮按完整链路执行成功（src=邮箱）")
chk("[邮箱] 任务执行中听到「打开计算器」→ 已排队（第 1 条" in out1
    and "[邮箱] 接着执行刚才排队的指令：打开计算器" in out1,
    "端到端打印 [邮箱] 排队与接力行")
chk("过滤·任务期间" not in " ".join(t.outcome for t in b1.harness.turns), "不再出现任务期间过滤")

# 6b 改口：执行 A 期间说「不是…改成 B」→ 中止 A，立刻执行 B（旧 A 不续跑）
def wait_steer(b):
    ts = [t for t in b.harness.turns if t.src == "邮箱" and t.outcome]
    return bool(ts)


b2, out2 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑打开记事本"}),
    (0.15, {"type": "completed", "text": "电脑打开记事本"}),
    (0.60, {"type": "speech_started"}),
    (0.65, {"type": "delta", "text": "不是打开记事本，改成打开计算器"}),
    (0.70, {"type": "completed", "text": "不是打开记事本，改成打开计算器"}),
], fake_busy=2, wait_fn=wait_steer, timeout=8.0))
t_st = next((t for t in b2.harness.turns if t.src == "邮箱"), None)
# v0.33 改口续做（add-midtask-redirect）：原任务「打开记事本」已执行，改口后新任务文本带原任务上下文续做
chk(t_st is not None and t_st.text == mbx.amend("打开记事本", "不是打开记事本，改成打开计算器") and t_st.outcome == "任务成功",
    "改口：邮箱轮按原任务+改口续做并成功")
chk("[刹车] 邮箱改口 → 已终止当前任务" in out2, "改口打印中止当前任务")
t_steer_tr = next((t for t in b2.harness.turns if t.outcome == "邮箱改口"), None)
chk(t_steer_tr is not None, "改口轮 trace 记 邮箱改口")
first = next((t for t in b2.harness.turns if t.text == "电脑打开记事本"), None)
chk(first is not None and first.outcome == "任务失败", "被改口中止的原任务记为失败（未完成）")

# 6c 停止清空：排队后说「停」→ 邮箱清空，B 不执行
ex3 = []


def slow_exec3(text):
    ex3.append(text)
    time.sleep(2.0)
    return 0


def wait_stop(b):
    return len(ex3) >= 1 and b.last_end and not b.busy and len(b.mailbox) == 0 \
        and any("停止任务" in (t.outcome or "") for t in b.harness.turns)


b3, out3 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑打开记事本"}),
    (0.15, {"type": "completed", "text": "电脑打开记事本"}),
    (0.45, {"type": "speech_started"}),
    (0.50, {"type": "delta", "text": "打开计算器"}),
    (0.55, {"type": "completed", "text": "打开计算器"}),
    (0.75, {"type": "speech_started"}),
    (0.80, {"type": "delta", "text": "停"}),
    (0.85, {"type": "completed", "text": "停"}),
], exec_fn=slow_exec3, wait_fn=wait_stop, timeout=6.0))
# slow_exec3 不能被杀（execute 是线程函数）→ 这里验证邮箱被清空 + 停止词被识别即可
chk(len(b3.mailbox) == 0 and "已清空 1 条排队指令" in out3, "停止词清空邮箱（端到端）")
chk(not any(t.src == "邮箱" for t in b3.harness.turns), "清空后不再执行排队的 B")

# 6d mailbox=off：旧行为，执行中听到的话丢弃
ex4 = []


def slow_exec4(text):
    ex4.append(text)
    time.sleep(0.5)
    return 0


b4, out4 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑打开记事本"}),
    (0.15, {"type": "completed", "text": "电脑打开记事本"}),
    (0.35, {"type": "speech_started"}),
    (0.40, {"type": "delta", "text": "打开计算器"}),
    (0.45, {"type": "completed", "text": "打开计算器"}),
], exec_fn=slow_exec4, mailbox="off", wait_fn=lambda b: len(ex4) >= 1 and b.last_end and not b.busy))
chk(ex4 == ["打开记事本"] and "[过滤] 任务期间听到的话不执行" in out4
    and len(b4.mailbox) == 0 and not any(t.src == "邮箱" for t in b4.harness.turns),
    "mailbox=off：恢复旧行为（执行中听到的话过滤丢弃）")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
