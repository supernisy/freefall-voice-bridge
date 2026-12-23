"""add-owner-profile-slot 单测：L0 主人画像槽（读写/预算/注入顺序/口述识别/CLI/假通道端到端）。"""
import asyncio
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cabin_memory as cm
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


TMP = tempfile.mkdtemp(prefix="owner-profile-test-")
cm.CABIN_DATA = os.path.join(TMP, "data-cabin")   # 隔离：绝不碰真实座舱库


# ---------- 1. 存储：路径 / 空 / 原子写 / 600B / 渲染 ----------
chk(cm.profile_path() == os.path.join(cm.CABIN_DATA, "owner_profile.md"), "profile_path 位于数据目录")
chk(cm.load_profile() == {} and cm.profile_text() == "", "缺失文件 → 空 dict / 空文本")
chk(cm.parse_profile_utterance("记住我叫 super") == ("称呼", "super", False), "解析：记住我叫 super → 称呼")
chk(cm.parse_profile_utterance("以后叫我阿扬") == ("称呼", "阿扬", False), "解析：以后叫我阿扬")
chk(cm.parse_profile_utterance("我习惯用深色模式") == ("习惯", "用深色模式", True), "解析：我习惯…")
chk(cm.parse_profile_utterance("我喜欢简短回答") == ("偏好", "简短回答", True), "解析：我喜欢…")
chk(cm.parse_profile_utterance("我不喜欢被催") == ("禁忌", "被催", True), "解析：我不喜欢…")
chk(cm.parse_profile_utterance("我不吃香菜") == ("禁忌", "香菜", True), "解析：我不吃…")
chk(cm.parse_profile_utterance("我对海鲜过敏") == ("过敏", "海鲜", True), "解析：我对…过敏")
chk(cm.parse_profile_utterance("我叫什么名字") is None and cm.parse_profile_utterance("我是谁") is None,
    "问句（我叫什么名字/我是谁）不误判画像")
chk(cm.parse_profile_utterance("打开记事本") is None
    and cm.parse_profile_utterance("记住以后下载放 D 盘") is None, "普通指令/普通记住不误判画像")

ok_s = cm.save_profile({"称呼": "super", "偏好": "简短回答"})
d1 = cm.load_profile()
chk(ok_s and d1.get("称呼") == "super" and d1.get("偏好") == "简短回答", "save/load 往返")
raw = open(cm.profile_path(), encoding="utf-8").read()
chk(raw.startswith("---\ntitle: 主人画像\nupdated: ") and "称呼：super" in raw, "文件含 frontmatter title/updated")
chk(not [f for f in os.listdir(cm.CABIN_DATA) if ".tmp." in f], "原子写不留临时文件")
pt = cm.profile_text()
chk(pt == "[主人] 称呼：super；偏好：简短回答", f"profile_text 渲染 → {pt}")
chk(len(pt) <= cm.PROFILE_TEXT_MAX and len(pt) <= 200, "profile_text ≤200 字符")

p_huge = {"称呼": "x" * 300, "偏好": "y" * 500, "禁区": "z" * 400}
ok_h = cm.save_profile(p_huge)
b_h = os.path.getsize(cm.profile_path())
d_h = cm.load_profile()
chk(ok_h and b_h <= cm.PROFILE_MAX_BYTES, f"save_profile 总量 ≤600B（实际 {b_h}B）")
chk(d_h.get("称呼", "").startswith("x") and d_h.get("偏好", "").startswith("y"), "超限时各槽位保留开头")
# 多字段渲染仍 ≤200 字符
many = {k: "很长的内容" * 10 for k in cm.PROFILE_FIELDS}
pt_many = cm.profile_text(many)
chk(len(pt_many) <= 200 and pt_many.endswith("…"), f"profile_text 超长截断 ≤200（{len(pt_many)}）")
cm.save_profile({})   # 清空回到基础用例

# ---------- 2. 口述写入：只改 profile，不写 L1/L3 ----------
r1 = cm.update_profile_from_utterance("记住我叫 super")
chk(r1 == (True, "称呼：super") and cm.load_profile()["称呼"] == "super",
    f"口述「记住我叫 super」→ 称呼=super（{r1}）")
r2 = cm.update_profile_from_utterance("我习惯用深色模式")
chk(r2 and r2[0] and cm.load_profile().get("习惯") == "用深色模式", "口述「我习惯…」→ 习惯槽")
r3 = cm.update_profile_from_utterance("我喜欢简短回答")
chk(r3 and cm.load_profile().get("偏好") == "简短回答", "口述「我喜欢…」→ 偏好槽")
r4 = cm.update_profile_from_utterance("我不吃香菜")
chk(r4 and cm.load_profile().get("禁忌") == "香菜", "口述「我不吃…」→ 禁忌槽")
r5 = cm.update_profile_from_utterance("我对海鲜过敏")
chk(r5 and cm.load_profile().get("过敏") == "海鲜", "口述「我对…过敏」→ 过敏槽")
chk(cm.update_profile_from_utterance("打开记事本") is None, "非画像口述返回 None（走原链路）")
# try_remember 路由：画像口述不写 L1（store 目录不应出现 semantic 条）
cm.save_profile({})
r6 = cm.try_remember("记住我叫 super")
chk(r6 == (True, "称呼：super") and cm.load_profile().get("称呼") == "super", "try_remember 先路由画像")
store_dir = os.path.join(cm.CABIN_DATA, "store")
sem_files = []
if os.path.isdir(store_dir):
    for root, _, fs in os.walk(store_dir):
        sem_files += [f for f in fs if f.startswith("semantic--pref-")]
chk(not sem_files, "画像口述不写 L1 偏好（无 pref 条目）")

# ---------- 3. build_memory：固定 [主人] 段 / 顺序 / 预算 / 档位 ----------
cm.save_profile({"称呼": "super", "偏好": "简短回答"})
real_buckets = cm._recall_buckets
cm._recall_buckets = lambda q, pull=120: {"cabin": [("偏好：下载都放 D 盘", "semantic")], "background": [("背景：A2UI 复盘", "semantic")]}
body, meta = cm.build_memory("我是谁", "auto", "owner")
lines = body.splitlines()
chk(lines and lines[0] == "[主人] 称呼：super；偏好：简短回答", f"注入开头固定 [主人] 段（{lines[:1]}）")
chk(meta.get("profile") == 1 and meta["count"] == 2 and "画像+座舱" in meta["desc"],
    f"meta 标画像 + 计数（{meta}）")
chk(len(lines) >= 2 and lines[1].startswith("- [记忆·偏好]"), "顺序：[主人] 在管家层之前")
chk("A2UI" not in body, "auto+普通问句不碰背景底库（[主人] 非召回）")
body_full, meta_full = cm.build_memory("我是谁", "full", "owner")
lfull = body_full.splitlines()
chk(lfull[0].startswith("[主人]") and any("[记忆·个人背景]" in x for x in lfull)
    and lfull[-1].startswith("- [记忆·个人背景]"), "full：顺序 主人→管家层→背景底库")
# 固定存在不依赖召回：召回为空也注入 [主人]
cm._recall_buckets = lambda q, pull=120: {"cabin": [], "background": []}
body_only, meta_only = cm.build_memory("打开记事本", "auto", "owner")
chk(body_only.startswith("[主人]") and meta_only["count"] == 1, "零召回仍带 [主人]（不靠 L1~L4 命中）")
# guest / off 不注入
body_g, meta_g = cm.build_memory("我是谁", "auto", "guest")
chk(body_g == "" and "[主人]" not in body_g and meta_g["desc"] == "非主人·零注入", "guest 身份不注入 [主人]")
body_o, meta_o = cm.build_memory("我是谁", "off", "owner")
chk(body_o == "" and "[主人]" not in body_o and meta_o["desc"] == "已关闭", "--mem off 零读取不注入")
# 独立 200B 预算：超长画像注入段 ≤200B 且保留开头
cm.save_profile({"称呼": "super", "偏好": "很长的偏好" * 80})
cm._recall_buckets = real_buckets
body_b, _ = cm.build_memory("打开记事本", "auto", "owner")
first_line = body_b.splitlines()[0] if body_b else ""
chk(first_line.startswith("[主人] 称呼：super") and len(first_line.encode("utf-8")) <= cm.PROFILE_BUDGET,
    f"注入画像段独立预算 ≤200B（{len(first_line.encode('utf-8'))}B）")
chk(first_line == cm._truncate_utf8(cm.profile_text(), cm.PROFILE_BUDGET).strip(), "预算截断口径一致")
cm._recall_buckets = real_buckets
cm.save_profile({"称呼": "super", "偏好": "简短回答"})

# ---------- 4. CLI：profile show / set ----------
env = dict(os.environ, FREEFALL_CABIN_DATA=cm.CABIN_DATA, PYTHONIOENCODING="utf-8")
r_show = subprocess.run([sys.executable, os.path.join(HERE, "cabin_memory.py"), "profile", "show"],
                        capture_output=True, text=True, encoding="utf-8", env=env)
chk(r_show.returncode == 0 and "[主人] 称呼：super；偏好：简短回答" in r_show.stdout,
    f"CLI profile show 输出 [主人] 段（{r_show.stdout.strip()[:60]}）")
env2 = dict(env, FREEFALL_CABIN_DATA=os.path.join(TMP, "cli-cabin"))
r_set = subprocess.run([sys.executable, os.path.join(HERE, "cabin_memory.py"), "profile", "set",
                        "称呼=阿扬", "偏好=先给结论"], capture_output=True, text=True, encoding="utf-8", env=env2)
r_show2 = subprocess.run([sys.executable, os.path.join(HERE, "cabin_memory.py"), "profile", "show"],
                         capture_output=True, text=True, encoding="utf-8", env=env2)
chk(r_set.returncode == 0 and "[主人] 称呼：阿扬；偏好：先给结论" in r_show2.stdout,
    f"CLI profile set → show（{r_show2.stdout.strip()[:60]}）")
r_bad = subprocess.run([sys.executable, os.path.join(HERE, "cabin_memory.py"), "profile", "set", "没有等号"],
                       capture_output=True, text=True, encoding="utf-8", env=env2)
chk(r_bad.returncode == 2, "CLI profile set 参数错误返回 2")
r_empty = subprocess.run([sys.executable, os.path.join(HERE, "cabin_memory.py"), "profile", "show"],
                         capture_output=True, text=True, encoding="utf-8",
                         env=dict(env, FREEFALL_CABIN_DATA=os.path.join(TMP, "empty-cabin")))
chk(r_empty.returncode == 0 and "主人画像为空" in r_empty.stdout, "CLI profile show 空画像提示")


# ---------- 5. voice_bridge：口述画像走分支，不执行、不落档 ----------
class BArgs:
    wake = ["电脑"]
    followup_sec = 25
    wake_join_sec = 10
    stop_words = {"停止", "停"}
    no_vad = True
    vad_thr = 0.01
    vp = False
    vp_thr = None
    mem = "auto"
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


async def run_e2e(script, *, mem="auto", wait_fn=None, timeout=7.0):
    chan = FakeAsrChannel(script)
    args = BArgs()
    args.mem = mem
    b = vb.Bridge(args)
    exec_calls = []

    def fake_exec(text):
        exec_calls.append(text)
        return 0
    b.execute = fake_exec
    rec_calls = []
    orig_rec = vb.mem_record_task
    vb.mem_record_task = lambda *a, **kw: (rec_calls.append(a), True)[1]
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
            await asyncio.sleep(0.15)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
    finally:
        vb.mem_record_task = orig_rec
        vb.build_asr_channel, vb.sd.InputStream = orig_build, orig_stream
    return b, buf.getvalue(), exec_calls, rec_calls


cm.save_profile({})
b_p, out_p, ex_p, rec_p = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑记住我叫 super"}),
    (0.16, {"type": "completed", "text": "电脑记住我叫 super"}),
], wait_fn=lambda b: b.last_end and not b.busy))
chk(b_p is not None and cm.load_profile().get("称呼") == "super",
    f"假通道口述「记住我叫 super」→ profile 称呼=super（{cm.load_profile()}）")
chk(not ex_p, f"口述画像不启动执行器（{ex_p}）")
chk("已更新主人画像：称呼：super" in out_p and "[画像]" in out_p, "打印 [画像] 已更新")
chk(not rec_p, f"口述画像不写 L3/蒸馏队列（{rec_p}）")
turns_p = [t.to_dict() for t in b_p.harness.turns]
chk(any(t.get("outcome") == "已更新画像" for t in turns_p), f"trace outcome 已更新画像（{[t.get('outcome') for t in turns_p]}）")

# 普通「记住…」仍走 L1 旧路径（不误伤）
b_n, out_n, ex_n, rec_n = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑记住以后下载都放 D 盘"}),
    (0.16, {"type": "completed", "text": "电脑记住以后下载都放 D 盘"}),
], wait_fn=lambda b: b.last_end and not b.busy))
chk(cm.load_profile().get("称呼") == "super", "普通「记住…」不改画像")
chk("已记住偏好" in out_n or "记住失败" in out_n, f"普通「记住…」仍走 L1 分支（{out_n.strip().splitlines()[-1] if out_n.strip() else ''}）")
chk(not ex_n, "普通「记住…」不启动执行器")

# --mem off：不写画像、不注入
cm.save_profile({})
b_o, out_o, ex_o, rec_o = asyncio.run(run_e2e([
    (0.05, {"type": "speech_started"}),
    (0.10, {"type": "delta", "text": "电脑记住我叫 super"}),
    (0.16, {"type": "completed", "text": "电脑记住我叫 super"}),
], mem="off", wait_fn=lambda b: b.last_end and not b.busy))
chk(cm.load_profile() == {}, "--mem off 不写画像")
chk("已关闭" in out_o, "--mem off 记忆段打印已关闭")

# --text 下问「我是谁」：任务文本带 [主人] 段（在 _run_task 内构造，exec 捕获 task_text）
cm.save_profile({"称呼": "super", "偏好": "简短回答"})
seen_texts = []


def cap_exec(text):
    seen_texts.append(text)
    return 0


b_w = vb.Bridge(BArgs())
b_w.execute = cap_exec
buf_w = io.StringIO()
with contextlib.redirect_stdout(buf_w):
    asyncio.run(b_w._run_task("我是谁", "测试"))
chk(seen_texts and seen_texts[0].startswith("[主人] 称呼：super；偏好：简短回答"),
    f"任务注入文本开头 [主人]（{seen_texts[0][:50] if seen_texts else ''}）")
chk("我是谁" in (seen_texts[0] if seen_texts else "") and "[本次任务]" in (seen_texts[0] if seen_texts else ""),
    "注入原文含 [本次任务]")

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
