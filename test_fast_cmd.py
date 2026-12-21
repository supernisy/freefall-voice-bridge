"""add-fast-command-path 单测：短指令快路径（HassIL 模板识别 / 护栏 / 5 类本地动作 / 桥接线与回退）。

不联网、不碰真实声卡/桌面：动作走假后端（PIL 真图存 tmp 目录）、桥端到端注入假 match/run/execute。
"""
import argparse
import asyncio
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fast_cmd as fc
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


# ---------- 1. 识别：内置应用 / 别名 / 开关 -------------------------------------------
def mkind(text, toml_path=None):
    m = fc.match(text, toml_path=toml_path)
    return (m.kind, m.tag, m.app["name"] if m and m.app else None, m.level) if m else None


chk(fc._HASSIL_OK, "hassil 可导入（HassIL 句子模板识别器）")
chk(mkind("打开记事本") == ("open_app", "launch notepad.exe", "记事本", None), "打开记事本 → open_app/Notepad")
chk(mkind("记事本") is None and mkind("画板") is None, "光说应用名不算打开（动词必选，HassIL [a|b] 可省已避坑）")
chk(mkind("打开记事本。") == ("open_app", "launch notepad.exe", "记事本", None), "句末标点剥掉仍命中")
chk(mkind("帮我打开计算器吧。") == ("open_app", "launch calc.exe", "计算器", None), "前缀/语气词/标点仍命中")
chk(mkind("请打开画图") == ("open_app", "launch mspaint.exe", "画图", None), "「请打开X」命中")
chk(mkind("打开画板") == ("open_app", "launch mspaint.exe", "画图", None), "别名「画板」→ 画图")
chk(mkind("打开 记事本") == ("open_app", "launch notepad.exe", "记事本", None), "带空格容错重试命中")
chk(mkind("关掉画图") == ("close_app", "close mspaint.exe", "画图", None), "关掉画图 → close_app/mspaint")
chk(mkind("关闭资源管理器") is None, "资源管理器不可关闭 → 不命中（回退 planner）")
chk(mkind("打开") is None and mkind("关闭") is None, "只有动词没宾语 → 不命中")

# 音量 / 静音 / 系统动作
chk(mkind("音量调到50") == ("volume_set", "volume 50%", None, 50), "音量调到50 → volume_set 50")
chk(mkind("把音量调到50") == ("volume_set", "volume 50%", None, 50), "把音量调到50 → volume_set 50")
chk(mkind("音量调到一百") == ("volume_set", "volume 100%", None, 100), "中文数词 一百 → 100")
chk(mkind("把音量调到百分之三十") == ("volume_set", "volume 30%", None, 30), "百分之三十 → 30")
chk(mkind("音量调到百分之50") == ("volume_set", "volume 50%", None, 50), "百分之50 → 50")
chk(mkind("音量调到") is None and mkind("音量调到二百") is None, "没数字/超 100 → 不命中")
chk(mkind("音量调大一点")[:2] == ("volume_up", "volume up"), "音量调大一点 → volume_up")
chk(mkind("音量调大")[:2] == ("volume_up", "volume up"), "音量调大 → volume_up")
chk(mkind("把声音调大")[:2] == ("volume_up", "volume up"), "把声音调大 → volume_up")
chk(mkind("声音大一点")[:2] == ("volume_up", "volume up"), "声音大一点 → volume_up")
chk(mkind("音量再大一点")[:2] == ("volume_up", "volume up"), "音量再大一点 → volume_up")
chk(mkind("音量调小一点")[:2] == ("volume_down", "volume down"), "音量调小一点 → volume_down")
chk(mkind("把音量调小")[:2] == ("volume_down", "volume down"), "把音量调小 → volume_down")
chk(mkind("静音")[:2] == ("mute", "mute"), "静音 → mute")
chk(mkind("关闭声音")[:2] == ("mute", "mute"), "关闭声音 → mute")
chk(mkind("把声音关掉")[:2] == ("mute", "mute"), "把声音关掉 → mute")
chk(mkind("取消静音")[:2] == ("unmute", "unmute"), "取消静音 → unmute")
chk(mkind("恢复声音")[:2] == ("unmute", "unmute"), "恢复声音 → unmute")
chk(mkind("锁屏")[:2] == ("lock", "lock"), "锁屏 → lock")
chk(mkind("锁定屏幕")[:2] == ("lock", "lock"), "锁定屏幕 → lock")
chk(mkind("显示桌面")[:2] == ("show_desktop", "desktop"), "显示桌面 → show_desktop")
chk(mkind("最小化全部")[:2] == ("show_desktop", "desktop"), "最小化全部 → show_desktop")
chk(mkind("回到桌面")[:2] == ("show_desktop", "desktop"), "回到桌面 → show_desktop")
chk(mkind("截个图")[:2] == ("screenshot", "screenshot"), "截个图 → screenshot")
chk(mkind("截图")[:2] == ("screenshot", "screenshot"), "截图 → screenshot")
chk(mkind("截屏")[:2] == ("screenshot", "screenshot"), "截屏 → screenshot")
chk(mkind("截一张图")[:2] == ("screenshot", "screenshot"), "截一张图 → screenshot")

# ---------- 2. 护栏：复杂句/多步/指代必须不接 ------------------------------------------
for bad in ("打开记事本然后输入hello", "关掉它", "打开记事本并且搜索天气",
            "帮我看看刚才那个文件夹里有什么", "打开记事本再打开计算器", "把音量调大一点然后把屏幕截图"):
    chk(fc.match(bad) is None, f"护栏拦下：{bad}")
chk("然后" in fc.guard_reason("打开记事本然后输入hello"), "guard_reason 给出原因（然后）")
chk("过长" in fc.guard_reason("请帮我把电脑上正在运行的所有程序窗口都挨个关掉"), "过长（>16 字）拦截")
chk("空" in fc.guard_reason("") or "空" in fc.guard_reason("。"), "空文本拦截")
chk(fc.normalize_text(" 打开记事本吧。 ") == "打开记事本", "normalize_text 去标点/语气词/空白")
chk(fc.GUARD_MAX_CHARS == 16, "GUARD_MAX_CHARS=16")

# ---------- 3. 自定义应用 fast_commands.toml ------------------------------------------
tmpd = tempfile.mkdtemp(prefix="fc_toml_")
toml_p = os.path.join(tmpd, "fast_commands.toml")
with open(toml_p, "w", encoding="utf-8") as f:
    f.write('''
[apps."网易云音乐"]
exe = "C:/Program Files/NetEase/CloudMusic/cloudmusic.exe"
aliases = ["网易云"]

[apps."记事本"]
exe = "notepad.exe"
close = false
''')
chk(mkind("打开网易云", toml_p) == ("open_app", "launch C:/Program Files/NetEase/CloudMusic/cloudmusic.exe",
                                   "网易云音乐", None), "toml 自定义应用：别名「网易云」命中")
m_close_custom = fc.match("关闭网易云音乐", toml_path=toml_p)
chk(m_close_custom is not None and m_close_custom.tag == "close cloudmusic.exe",
    "toml 自定义应用默认可关闭（proc=exe 文件名）")
chk(fc.match("关闭记事本", toml_path=toml_p) is None, "toml 覆盖内置 close=false → 不再可关闭")
# 坏 toml 静默回退内置
bad_p = os.path.join(tmpd, "bad.toml")
with open(bad_p, "w", encoding="utf-8") as f:
    f.write("[[[\nnot toml")
chk(mkind("打开记事本", bad_p) == ("open_app", "launch notepad.exe", "记事本", None),
    "坏 fast_commands.toml 静默回退内置表")
chk(len(fc.load_apps(bad_p)) >= 6, "load_apps 始终给内置应用表")
chk("5 类本地动作" in fc.describe(), "describe() 含 5 类动作说明")

# ---------- 4. 本地动作执行（假后端） -------------------------------------------------
TMP_SHOT = tempfile.mkdtemp(prefix="fc_shot_")


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.vol = 0.50
        self.muted = False
        self.popen_err = None
        self.tk_code = 0
        self.lock_rc = 1
        self.grab_err = None

    def popen(self, exe):
        if self.popen_err is not None:
            raise self.popen_err
        self.calls.append(("popen", exe))
        return object()

    def run(self, argv, timeout=10):
        self.calls.append(("run", tuple(argv)))
        return self.tk_code, ("INFO: ..." if self.tk_code else ""), ""

    def lock(self):
        self.calls.append(("lock",))
        return self.lock_rc

    def desktop(self):
        self.calls.append(("desktop",))

    def volume_get(self):
        return self.vol

    def volume_set(self, scalar):
        self.vol = scalar
        self.calls.append(("vol_set", round(scalar, 3)))

    def set_mute(self, flag):
        self.muted = bool(flag)
        self.calls.append(("mute", bool(flag)))

    def grab(self):
        if self.grab_err is not None:
            raise self.grab_err
        from PIL import Image
        return Image.new("RGB", (8, 8), (10, 20, 30))


fb = FakeBackend()
rc, tag, detail = fc.run(fc.match("打开记事本"), backend=fb)
chk(rc == 0 and tag == "launch notepad.exe" and fb.calls == [("popen", "notepad.exe")] and "记事本" in detail,
    "开应用：Popen(notepad.exe) 且 tag=launch notepad.exe")
fb2 = FakeBackend()
rc, tag, detail = fc.run(fc.match("关闭画图"), backend=fb2)
chk(rc == 0 and tag == "close mspaint.exe" and fb2.calls == [("run", ("taskkill", "/IM", "mspaint.exe", "/F"))],
    "关应用：taskkill /IM mspaint.exe /F")
fb3 = FakeBackend()
fb3.tk_code = 128
rc, tag, detail = fc.run(fc.match("关闭记事本"), backend=fb3)
chk(rc == 0 and "未在运行" in detail, "taskkill 128（本来没运行）→ 视为成功")
fb4 = FakeBackend()
fb4.tk_code = 1
try:
    fc.run(fc.match("关闭记事本"), backend=fb4)
    chk(False, "taskkill 非 0/128 → FastActionError")
except fc.FastActionError as e:
    chk("关闭失败" in str(e), f"taskkill 非 0/128 → FastActionError（{e}）")

fb5 = FakeBackend()
rc, tag, detail = fc.run(fc.match("音量调大一点"), backend=fb5)
chk(rc == 0 and tag == "volume up" and abs(fb5.vol - 0.60) < 1e-9 and "50%" in detail and "60%" in detail,
    "volume_up：0.50 → 0.60")
rc, tag, detail = fc.run(fc.match("音量调小一点"), backend=fb5)
chk(rc == 0 and tag == "volume down" and abs(fb5.vol - 0.50) < 1e-9, "volume_down：0.60 → 0.50")
fb5.vol = 0.95
fc.run(fc.match("音量调大一点"), backend=fb5)
chk(abs(fb5.vol - 1.0) < 1e-9, "volume_up 上限夹紧 1.0")
rc, tag, detail = fc.run(fc.match("音量调到150") if fc.match("音量调到150") else
                         fc.FastMatch(kind="volume_set", tag="volume 150%", text="", level=150), backend=fb5)
chk(rc == 0 and abs(fb5.vol - 1.0) < 1e-9 and tag == "volume 100%", "volume_set 超 100 夹紧 → 100%")
rc, tag, detail = fc.run(fc.match("音量调到30"), backend=fb5)
chk(rc == 0 and abs(fb5.vol - 0.30) < 1e-9 and tag == "volume 30%", "volume_set 30 → 0.30")
fc.run(fc.match("静音"), backend=fb5)
chk(fb5.muted is True, "mute → SetMute(True)")
fc.run(fc.match("取消静音"), backend=fb5)
chk(fb5.muted is False, "unmute → SetMute(False)")

fb6 = FakeBackend()
rc, tag, detail = fc.run(fc.match("锁屏"), backend=fb6)
chk(rc == 0 and tag == "lock" and fb6.calls == [("lock",)], "锁屏 → LockWorkStation()")
fb6.lock_rc = 0
try:
    fc.run(fc.match("锁屏"), backend=fb6)
    chk(False, "LockWorkStation 返回 0 → FastActionError")
except fc.FastActionError as e:
    chk("锁屏" in str(e), f"LockWorkStation 返回 0 → FastActionError（{e}）")
rc, tag, detail = fc.run(fc.match("显示桌面"), backend=fb6)
chk(rc == 0 and tag == "desktop" and fb6.calls[-1] == ("desktop",), "显示桌面 → Win+D")

fb7 = FakeBackend()
rc, tag, detail = fc.run(fc.match("截图"), backend=fb7, out_dir=TMP_SHOT)
shot1 = detail
chk(rc == 0 and tag.startswith("screenshot screenshot-") and os.path.isfile(shot1) and os.path.getsize(shot1) > 0,
    f"截图：PNG 落盘 {os.path.basename(shot1)}")
rc, tag, detail = fc.run(fc.match("截图"), backend=fb7, out_dir=TMP_SHOT)
chk(detail != shot1 and os.path.isfile(detail) and os.path.isfile(shot1), "同秒重复截图不覆盖（-2 后缀）")
p_a = fc._shot_path(TMP_SHOT, ts=1700000000)
open(p_a, "wb").write(b"x")
p_b = fc._shot_path(TMP_SHOT, ts=1700000000)
want_a = "screenshot-" + time.strftime("%Y%m%d-%H%M%S", time.localtime(1700000000)) + ".png"
chk(os.path.basename(p_a) == want_a and p_b.endswith("-2.png"),
    f"_shot_path 命名 {want_a}（-2 防覆盖）")

fb8 = FakeBackend()
fb8.popen_err = FileNotFoundError("notepad.exe")
try:
    fc.run(fc.match("打开记事本"), backend=fb8)
    chk(False, "启动失败 → FastActionError")
except fc.FastActionError as e:
    chk("启动失败" in str(e), f"启动失败 → FastActionError（{e}）")
fb9 = FakeBackend()
fb9.grab_err = RuntimeError("no display")
try:
    fc.run(fc.match("截图"), backend=fb9, out_dir=TMP_SHOT)
    chk(False, "抓屏失败 → FastActionError")
except fc.FastActionError as e:
    chk("抓屏失败" in str(e), f"抓屏失败 → FastActionError（{e}）")
try:
    fc.run(fc.FastMatch(kind="nope", tag="", text=""), backend=fb9)
    chk(False, "未知动作 → FastActionError")
except fc.FastActionError as e:
    chk("未知动作" in str(e), "未知动作 → FastActionError")


# 音量接口不可用（pycaw 缺失/无设备）→ FastActionError 供桥回退
class NoVolBackend(FakeBackend):
    def volume_get(self):
        raise fc.FastActionError("音量接口不可用: ImportError: pycaw")


try:
    fc.run(fc.match("音量调大"), backend=NoVolBackend())
    chk(False, "音量接口不可用 → FastActionError")
except fc.FastActionError as e:
    chk("音量接口不可用" in str(e), "音量接口不可用 → FastActionError（桥回退）")

# ---------- 5. 配置优先级 / CLI 参数 / bridge.toml / 横幅 ------------------------------


def make_ns(**kw):
    base = dict(wake=None, followup_sec=None, wake_join_sec=None, stop_words=None, vad_thr=None,
                kws=None, kws_thr=None, kws_score=None, kws_model=None, roi=None, mem=None,
                executor=None, workmem=None, workmem_turns=None, workmem_ttl=None, asr=None,
                asr_model=None, realtime_model=None, stt_model=None, asr_idle_reconnect=None,
                planner_model=None, planner_base_url=None, planner_key_env=None, skydive_cmd=None,
                harness=None, announce=None, trace_file=None, tts_provider=None, tts_voice=None,
                tts_rate=None, tts_stream=None, tts_interrupt=None, barge_in=None, eyes=None,
                eyes_camera=None, watch=None, watch_interval=None, watch_leave_sec=None,
                watch_arrive_frames=None, eyes_context=None, mailbox=None, mailbox_max=None,
                mem_distill=None, distill_batch=None, distill_queue=None, fast_cmd=None)
    base.update(kw)
    return argparse.Namespace(**base)


ns_e2e = make_ns(distill_queue=os.path.join(tempfile.mkdtemp(prefix="fc_dist_"), "q.jsonl"))
eff = vb.apply_settings(ns_e2e, {})
chk(ns_e2e.fast_cmd == "on" and eff["fast_cmd"] == "on", "apply_settings 默认 fast_cmd=on")
ns_b = make_ns(distill_queue=ns_e2e.distill_queue)
eff_b = vb.apply_settings(ns_b, {"fast_cmd": "off"})
chk(ns_b.fast_cmd == "off" and eff_b["fast_cmd"] == "off", "toml fast_cmd=off 生效")
ns_c = make_ns(fast_cmd="on", distill_queue=ns_e2e.distill_queue)
eff_c = vb.apply_settings(ns_c, {"fast_cmd": "off"})
chk(ns_c.fast_cmd == "on" and eff_c["fast_cmd"] == "on", "CLI --fast-cmd on 覆盖 toml off")
ns_d = make_ns(fast_cmd="weird", distill_queue=ns_e2e.distill_queue)
eff_d = vb.apply_settings(ns_d, {})
chk(ns_d.fast_cmd == "on" and eff_d["fast_cmd"] == "on", "非法值回退默认 on")
try:
    out_h = subprocess.run([sys.executable, os.path.join(HERE, "voice_bridge.py"), "--help"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60).stdout
except Exception as e:
    out_h = ""
    print("help err", e)
chk("--fast-cmd" in out_h and "短指令快路径" in out_h, "voice_bridge --help 含 --fast-cmd")
with open(os.path.join(HERE, "bridge.toml"), "r", encoding="utf-8") as f:
    bridge_toml = f.read()
chk('fast_cmd = "on"' in bridge_toml and "add-fast-command-path" in bridge_toml, "bridge.toml 含 fast_cmd = \"on\" 注释")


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
    dry_run = False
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
    distill_queue = ns_e2e.distill_queue
    eyes = "off"
    eyes_camera = 0
    watch = "off"
    watch_interval = 2.0
    watch_leave_sec = 12.0
    watch_arrive_frames = 2
    eyes_context = "off"
    fast_cmd = "on"


ba_on = BArgs()
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    vb.Bridge(ba_on)._print_runtime_banner()
txt = buf.getvalue()
chk("[快路径] 开：" in txt and "5 类本地动作" in txt, "横幅（开）：[快路径] 开 + describe()")
ba_off = BArgs()
ba_off.fast_cmd = "off"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    vb.Bridge(ba_off)._print_runtime_banner()
txt = buf.getvalue()
chk("[快路径] 已关闭（--fast-cmd off）" in txt, "横幅（关）：[快路径] 已关闭")

# ---------- 6. Bridge 端到端：命中走快路径 / 失败回退 / 关闭·dry-run·fake-busy 跳过 ------
orig_match, orig_run = fc.match, fc.run


def run_task_once(cleaned="打开记事本", args=None, match_fn=None, run_fn=None, exec_rc=0):
    a = args or BArgs()
    b = vb.Bridge(a)
    calls = {"exec": [], "match": 0, "run": 0}

    def fake_match(text, toml_path=None):
        calls["match"] += 1
        return match_fn(text) if match_fn else None

    def fake_run(fm, bridge=None, backend=None, out_dir=None):
        calls["run"] += 1
        return run_fn(fm) if run_fn else (0, "launch notepad.exe", "已启动 记事本")

    def fake_exec(text):
        calls["exec"].append(text)
        return exec_rc

    fc.match = fake_match
    fc.run = fake_run
    b.execute = fake_exec
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            asyncio.run(b._run_task(cleaned, "", trace=None))
    finally:
        fc.match, fc.run = orig_match, orig_run
    turn = b.harness.turns[-1] if b.harness and b.harness.turns else None
    hand = turn.grouped().get("hand", [None])[-1] if turn else None
    return b, buf.getvalue(), calls, (hand.note if hand else ""), (turn.outcome if turn else "")


FM_OPEN = fc.FastMatch(kind="open_app", tag="launch notepad.exe", text="打开记事本",
                       app={"name": "记事本", "exe": "notepad.exe", "proc": "notepad.exe", "close": True})

# 6a 命中快路径：不调 execute，记 last_actions / trace / 播报
b_hit, out_hit, calls_hit, note_hit, outcome_hit = run_task_once(match_fn=lambda t: FM_OPEN)
chk(calls_hit["exec"] == [] and calls_hit["run"] == 1, "命中快路径：不调用 execute（不调 planner/freefall）")
chk(b_hit.last_actions == ["launch notepad.exe"], "命中快路径：last_actions 记 tag")
chk("[快路径] 命中 open_app" in out_hit and "→ launch notepad.exe" in out_hit, "命中打印 [快路径] 命中 … → tag")
chk(note_hit.startswith("快路径·launch notepad.exe") and "ms)" in note_hit, f"trace hand note={note_hit}")
chk("[播报] 任务完成" in out_hit and outcome_hit == "任务成功", "命中后照常播报任务完成 + outcome 任务成功")

# 6b 未命中：照旧走执行器
b_miss, out_miss, calls_miss, note_miss, _ = run_task_once(match_fn=lambda t: None)
chk(calls_miss["exec"] == ["打开记事本"] and calls_miss["run"] == 0, "未命中：回退原执行器（execute 收到原文）")
chk(note_miss == "退出码 0" and "[快路径]" not in out_miss, "未命中：hand note=退出码 0，无快路径输出")

# 6c 命中但动作抛异常 → 回退执行器
def boom(fm):
    raise fc.FastActionError("启动失败: FileNotFoundError")


b_fb, out_fb, calls_fb, note_fb, outcome_fb = run_task_once(match_fn=lambda t: FM_OPEN, run_fn=boom)
chk(calls_fb["exec"] == ["打开记事本"] and calls_fb["run"] == 1,
    "动作失败：回退原执行器 execute 被调用一次")
chk("[快路径] 动作失败" in out_fb and "→ 回退执行器" in out_fb, "动作失败：打印失败原因与回退提示")
chk(note_fb == "快路径失败→回退 · 退出码 0" and outcome_fb == "任务成功", f"回退 trace note={note_fb}")

# 6d 命中但返回非 0 → 同样回退
b_f2, out_f2, calls_f2, note_f2, _ = run_task_once(match_fn=lambda t: FM_OPEN,
                                                   run_fn=lambda fm: (3, "", "设置静音失败"))
chk(calls_f2["exec"] == ["打开记事本"] and "快路径失败→回退 · 退出码 0" == note_f2,
    "动作返回非 0 → 回退执行器")

# 6e --fast-cmd off：不匹配，走执行器
a_off = BArgs()
a_off.fast_cmd = "off"
b_off, out_off, calls_off, _, _ = run_task_once(args=a_off, match_fn=lambda t: FM_OPEN)
chk(calls_off["match"] == 0 and calls_off["exec"] == ["打开记事本"] and calls_off["run"] == 0,
    "fast_cmd=off：不调 match，走原执行器")

# 6f --dry-run：不进快路径（避免演示模式真动桌面）
a_dry = BArgs()
a_dry.dry_run = True
b_dry, out_dry, calls_dry, _, _ = run_task_once(args=a_dry, match_fn=lambda t: FM_OPEN)
chk(calls_dry["match"] == 0 and calls_dry["exec"] == ["打开记事本"], "dry_run：不调 match，走原执行器")

# 6g --fake-busy：不进快路径
a_fb = BArgs()
a_fb.fake_busy = 0.05
b_fb2, out_fb2, calls_fb2, _, _ = run_task_once(args=a_fb, match_fn=lambda t: FM_OPEN)
chk(calls_fb2["match"] == 0 and calls_fb2["exec"] == [] and "假任务" in out_fb2, "fake_busy：不进快路径")

# 6h match 抛异常：按未命中处理，回退执行器
def match_boom(t, toml_path=None):
    calls_hit["match"] += 1
    raise RuntimeError("matcher broken")


a_me = BArgs()
b_me = vb.Bridge(a_me)
exec_calls = []
fc.match = match_boom
b_me.execute = lambda text: exec_calls.append(text) or 0
buf = io.StringIO()
try:
    with contextlib.redirect_stdout(buf):
        asyncio.run(b_me._run_task("打开记事本", "", trace=None))
finally:
    fc.match, fc.run = orig_match, orig_run
chk(exec_calls == ["打开记事本"] and "匹配异常" in buf.getvalue() and "回退执行器" in buf.getvalue(),
    "match 抛异常：打印告警并回退执行器")

# 6i 真实 match 全链路（不注入 match，仅注入 run 防真启动）：文字句 → 命中 open_app
b_real = vb.Bridge(BArgs())
real_run = []
b_real.execute = lambda text: real_run.append(text) or 0
orig_run2 = fc.run
fc.run = lambda fm, bridge=None, backend=None, out_dir=None: (real_run.append(fm.tag) or
                                                              (0, fm.tag, "假执行"))
buf = io.StringIO()
try:
    with contextlib.redirect_stdout(buf):
        asyncio.run(b_real._run_task("打开记事本", "", trace=None))
finally:
    fc.run = orig_run2
chk(real_run == ["launch notepad.exe"] and b_real.last_actions == ["launch notepad.exe"],
    "真实 match 命中「打开记事本」→ run 收到 open_app（不调 execute）")

# ---------- 7. CLI 自检（只匹配不执行） ------------------------------------------------
r1 = subprocess.run([sys.executable, os.path.join(HERE, "fast_cmd.py"), "打开记事本"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
chk("[命中] open_app tag=launch notepad.exe" in r1.stdout, "fast_cmd.py CLI：命中打印 open_app")
r2 = subprocess.run([sys.executable, os.path.join(HERE, "fast_cmd.py"), "关掉它"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
chk("[护栏]" in r2.stdout and "回退 planner" in r2.stdout, "fast_cmd.py CLI：护栏拦截并提示回退")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
