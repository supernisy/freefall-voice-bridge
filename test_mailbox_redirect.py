"""add-midtask-redirect 单测：执行中改口续做（amend 纯函数 / 邮箱条目元信息 / 桥接续做 / 上限降级 / 端到端）。"""
import argparse
import asyncio
import contextlib
import io
import os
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


# ---------- 1. amend 纯函数 ----------
chk(mbx.amend("", "打开计算器") == "打开计算器", "amend：无原任务 → 返回改口原文")
chk(mbx.amend("  ", "  打开计算器。") == "打开计算器", "amend：空原任务+去标点")
chk(mbx.amend(None, None) == "", "amend：全空 → 空串")
a = mbx.amend("帮我画一个正方形", "圆形")
chk(a == "原任务：帮我画一个正方形。主人改口：圆形。请在当前屏幕状态基础上继续，只做改口后的要求，不要重头再来。",
    "amend：模板逐字匹配")
chk("在当前屏幕状态基础上继续" in a and "不要重头再来" in a, "amend：含续做提示语")
a_fit = mbx.amend("x" * 100, "y" * 100, max_len=200)
chk(len(a_fit) <= 200 and "…" in a_fit and a_fit.endswith("不要重头再来。")
    and "主人改口：y" in a_fit, f"amend：超长截断原任务尾部且总长≤max_len（{len(a_fit)}）")
a_long = mbx.amend("原任务原任务" * 50, "改口改口" * 50, max_len=80)
chk(len(a_long) <= 80 and a_long.endswith("不要重头再来。") and "…" in a_long,
    f"amend：原任务/改口都超长仍 ≤max_len 且结构完整（{len(a_long)}）")
chk(mbx.amend("a" * 500, "b", max_len=50) == mbx.amend("a" * 500, "b", max_len=50) and
    len(mbx.amend("a" * 500, "b", max_len=50)) <= 50, "amend：确定性与截断上限")
chk(mbx.amend("a", "b", max_len=0) == "" and mbx.amend("a", "b", max_len="x").startswith("原任务："),
    "amend：max_len 非法回退默认")
chk(mbx.REDIRECT_MAX_DEFAULT == 3 and mbx.AMEND_MAX_LEN == 400, "常量：上限 3 次 / 默认长 400")

# ---------- 2. CommandMailbox 条目元信息 ----------
m = mbx.CommandMailbox()
n = m.enqueue("原任务：A。主人改口：B", "邮箱", front=True, base_task="A", redirects=2)
it = m.pop()
chk(n == 1 and it["base_task"] == "A" and it["redirects"] == 2 and it["src"] == "邮箱",
    "enqueue：改口条目带 base_task 与续做次数")
m.enqueue("普通指令")
plain = m.pop()
chk("base_task" not in plain and "redirects" not in plain, "普通条目不带续做元信息")


# ---------- 3. Bridge._mailbox_accept：续做 / 上限降级 ----------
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


class FakeProc:
    def __init__(self):
        self.killed = False

    def poll(self):
        return None

    def kill(self):
        self.killed = True


async def accept_cases():
    res = {}
    # 3a 有原任务：改口 → 刹停旧任务 → 续做文本含原任务+改口 → trace note 改口续做
    b = vb.Bridge(BArgs())
    b.busy = True
    b.last_task_text = "帮我画一个正方形"
    b.proc = FakeProc()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        await b._mailbox_accept("不对，改成圆形", "执行中", None, "不对，改成圆形")
    items = b.mailbox.items()
    res["redirect"] = (items, b.proc.killed, buf.getvalue(), b._redirect_count,
                       b.harness.turns[-1].to_dict() if b.harness.turns else {})
    # 3b 无原任务：退化为普通改口（纯新指令，无模板）
    b2 = vb.Bridge(BArgs())
    b2.busy = True
    b2.proc = FakeProc()
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        await b2._mailbox_accept("不对，打开计算器", "执行中", None, "不对，打开计算器")
    res["nobase"] = (b2.mailbox.items(), b2._redirect_count, buf2.getvalue())
    # 3c 连续改口到第 4 次：降级为普通排队（不刹停、不拼原任务）
    b3 = vb.Bridge(BArgs())
    b3.busy = True
    b3.last_task_text = "画正方形"
    b3._redirect_count = 3
    b3.proc = FakeProc()
    b3.mailbox.enqueue("旧排队")
    buf3 = io.StringIO()
    with contextlib.redirect_stdout(buf3):
        await b3._mailbox_accept("不对，改成圆形", "执行中", None, "不对，改成圆形")
    res["degraded"] = (b3.mailbox.items(), b3.proc.killed, buf3.getvalue(),
                       b3.harness.turns[-1].to_dict() if b3.harness.turns else {})
    return res


rc = asyncio.run(accept_cases())
it_r, killed_r, out_r, cnt_r, tr_r = rc["redirect"]
chk(it_r and it_r[0]["text"] == mbx.amend("帮我画一个正方形", "不对，改成圆形")
    and it_r[0]["base_task"] == "帮我画一个正方形" and it_r[0]["redirects"] == 1,
    f"续做：新任务文本=amend(原任务, 改口) 且带 base_task/次数（{it_r}）")
chk(killed_r and "改口 → 已中止当前任务" in out_r, "续做：先刹停当前任务")
chk("原任务：帮我画一个正方形" in it_r[0]["text"] and "主人改口：不对，改成圆形" in it_r[0]["text"]
    and "在当前屏幕状态基础上继续" in it_r[0]["text"], "续做：新任务含原任务+改口+续做语")
chk(cnt_r == 1, "续做：连续改口计数 +1")
chk("[改口] 承接「帮我画一个正方形」→ 改成圆形" in out_r or "[改口] 承接「帮我画一个正方形」→ 圆形" in out_r,
    f"续做：打印 [改口] 承接 行（{out_r.strip().splitlines()[-1] if out_r.strip() else ''}）")
chk("改口续做" in str(tr_r), "续做：trace note 含 改口续做")

it_nb, cnt_nb, out_nb = rc["nobase"]
chk(it_nb and it_nb[0]["text"] == "打开计算器" and "base_task" not in it_nb[0] and cnt_nb == 0
    and "[改口] 承接" not in out_nb, "无原任务：退化为普通改口（v0.29 旧行为）")

it_dg, killed_dg, out_dg, tr_dg = rc["degraded"]
item_dg = [x for x in it_dg if x["text"] == "圆形"]
chk(len(it_dg) == 2 and item_dg and "base_task" not in item_dg[0]
    and it_dg[0]["text"] == "旧排队", f"降级：按普通排队追加且不拼原任务（{[x['text'] for x in it_dg]}）")
chk(killed_dg is False and "降级为普通排队" in out_dg, "降级：不刹停当前任务并打印降级")
chk(tr_dg and tr_dg.get("outcome") == "改口降级" and "改口降级" in str(tr_dg), "降级：trace 标 改口降级")

# 3d 同步环境 _kick_mailbox 无事件循环：放回队首并保留 base_task/redirects
b4 = vb.Bridge(BArgs())
b4.mailbox.enqueue(mbx.amend("原任务A", "改口B"), "邮箱", front=True, base_task="原任务A", redirects=2)
buf4 = io.StringIO()
with contextlib.redirect_stdout(buf4):
    kicked = b4._kick_mailbox()
back = b4.mailbox.items()
chk(kicked is False and back and back[0]["base_task"] == "原任务A" and back[0]["redirects"] == 2
    and "[邮箱] 改口续做：" in buf4.getvalue(), "无事件循环：接力条目放回队首且元信息不丢")


# ---------- 4. Bridge.run() 端到端：假 ASR 通道 ----------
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


# 4a 执行中改口：原任务「画正方形」被中止（真子进程假任务可 kill）→ 新任务文本=原任务+改口（续做）
def wait_redirect(b):
    ts = [t for t in b.harness.turns if t.src == "邮箱" and t.outcome]
    return bool(ts)


b1, out1 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑画一个正方形"}),
    (0.15, {"type": "completed", "text": "电脑画一个正方形"}),
    (0.60, {"type": "speech_started"}),
    (0.65, {"type": "delta", "text": "不对，改成圆形"}),
    (0.70, {"type": "completed", "text": "不对，改成圆形"}),
], fake_busy=2, wait_fn=wait_redirect, timeout=8.0))
t_mail = next((t for t in b1.harness.turns if t.src == "邮箱" and t.outcome), None)
chk(t_mail is not None and t_mail.outcome == "任务成功"
    and "原任务：画一个正方形" in t_mail.text and "主人改口：不对，改成圆形" in t_mail.text
    and "在当前屏幕状态基础上继续" in t_mail.text,
    f"端到端：续做任务文本带原任务+改口+续做语（{t_mail.text[:70] if t_mail else None}）")
chk("[改口] 承接「画一个正方形」→ 圆形" in out1 and "[邮箱] 改口续做：" in out1,
    "端到端：打印 [改口] 承接 与 [邮箱] 改口续做")
t_first = next((t for t in b1.harness.turns if t.text == "电脑画一个正方形"), None)
chk(t_first is not None and t_first.outcome == "任务失败", "端到端：原任务被中止记失败")
chk("[刹车] 邮箱改口 → 已终止当前任务" in out1, "端到端：改口刹停真子进程")
t_steer = next((t for t in b1.harness.turns if t.outcome == "邮箱改口"), None)
chk(t_steer is not None and "改口续做" in str(t_steer.to_dict()), "端到端：改口轮 trace note 含 改口续做")

# 4b mailbox=off：旧行为（执行中听到的话丢弃，不出现续做）
seen2 = []


def slow_exec2(text):
    seen2.append(text)
    time.sleep(0.5)
    return 0


b2, out2 = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑打开记事本"}),
    (0.15, {"type": "completed", "text": "电脑打开记事本"}),
    (0.35, {"type": "speech_started"}),
    (0.40, {"type": "delta", "text": "不对，改成打开计算器"}),
    (0.46, {"type": "completed", "text": "不对，改成打开计算器"}),
], exec_fn=slow_exec2, mailbox="off", wait_fn=lambda b: len(seen2) >= 1 and b.last_end and not b.busy))
chk(seen2 == ["打开记事本"] and "[过滤] 任务期间听到的话不执行" in out2
    and "[改口] 承接" not in out2 and len(b2.mailbox) == 0,
    f"mailbox=off：旧行为不变（执行中改口被丢弃，{seen2}）")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
