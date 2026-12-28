# -*- coding: utf-8 -*-
"""S1 加速单测：智能等待补丁（wait_patch）+ 截图减负/配置项 + 档位字段。

不碰真屏：缩略图/时钟/睡眠全部注入假实现；子进程只测 sitecustomize 是否按环境变量加载。
"""
import argparse
import asyncio
import contextlib
import io
import os
import subprocess
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "roi_hook"))

import voice_bridge as vb
import executors as ex
import wait_patch as wp

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


class FakeClock:
    def __init__(self, t=0.0):
        self.t = float(t)

    def now(self):
        return self.t

    async def sleep(self, sec):
        self.t += max(0.0, float(sec))


def thumbs(seq):
    """按调用顺序返回缩略图序列（用完后停在最后一帧）。"""
    st = {"i": 0}

    def grab():
        i = min(st["i"], len(seq) - 1)
        st["i"] += 1
        return seq[i]

    return grab


A = bytes([100] * 64)             # 基线
B = bytes([100] * 40 + [200] * 24)  # 变了 24 格
C = bytes([100] * 60 + [200] * 4)   # 变 4 格（≥ min_cells）
D = bytes([100] * 62 + [200] * 2)   # 只变 2 格（< min_cells，视为噪声）


def run_wait(seq, ms, **kw):
    ft = FakeClock()
    old_now, old_sleep = wp.WAIT_NOW, wp.WAIT_SLEEP
    wp.WAIT_NOW, wp.WAIT_SLEEP = ft.now, ft.sleep
    logs = []
    try:
        res = asyncio.run(wp.smart_wait(ms, grab=thumbs(seq), now=ft.now, sleep=ft.sleep,
                                        log=logs.append, **kw))
    finally:
        wp.WAIT_NOW, wp.WAIT_SLEEP = old_now, old_sleep
    return res, logs, ft


# ---------- 1. 纯函数 ----------
try:
    from PIL import Image
    chk(wp.img_to_thumb(Image.new("RGB", (200, 100), (50, 50, 50)))[:4] == bytes([50] * 4)
        and len(wp.img_to_thumb(Image.new("RGB", (200, 100), (0, 0, 0)), size=(64, 40))) == 64 * 38,
        "img_to_thumb：灰度缩略图去掉底边 5% 任务栏带")
    chk(wp.img_to_thumb(Image.new("RGB", (64, 40), (255, 255, 255))).count(255) == 64 * 38,
        "img_to_thumb：白图全 255")
except Exception as e:  # noqa: BLE001
    chk(False, f"img_to_thumb 依赖 PIL 可用（{e}）")

chk(wp.cell_diff(A, A) == 0 and wp.cell_diff(A, B) == 24, "cell_diff：相同/变化格计数")
chk(wp.cell_diff(A, bytes([100] * 63 + [108])) == 0, "cell_diff：差 8 < cell_thr(10) 不计")
chk(wp.cell_diff(A, bytes([100] * 63 + [110])) == 1, "cell_diff：差 10 ≥ cell_thr 计 1")
chk(wp.cell_diff(None, A) == 255 and wp.cell_diff(A, A[:10]) == 255, "cell_diff：缺图/长度不符视为全变")
chk("提前" in wp.format_wait_log(1500, 320, "changed", 3) and "1500" in wp.format_wait_log(1500, 320, "changed", 3),
    "format_wait_log：changed 行含提前量")
chk("等满" in wp.format_wait_log(800, 800, "full") and "截图不可用" in wp.format_wait_log(800, 800, "fallback")
    and "刹车" in wp.format_wait_log(800, 120, "stopped") and "无需等待" in wp.format_wait_log(0, 0, "zero"),
    "format_wait_log：各原因文案")

# ---------- 2. smart_wait 行为（假时钟/假缩略图） ----------
# 变化后稳定 → 提前结束（远小于 1500ms）
res, logs, ft = run_wait([A, B, B, B, B, B, B, B], 1500)
chk(res["reason"] == "changed" and res["waited_ms"] < 700 and res["checks"] >= 2,
    f"画面变化+稳定 → 提前结束（{res['waited_ms']}ms / {res['checks']} 次采样）")
chk(logs and logs[0].startswith("[等待] wait 1500") and "提前" in logs[0], f"日志行：{logs[0] if logs else ''}")
chk(ft.t * 1000 < 900, f"假时钟推进 {ft.t * 1000:.0f}ms < 1500ms")

# 画面始终没变 → 等满
res, logs, _ = run_wait([A] * 200, 800)
chk(res["reason"] == "full" and abs(res["waited_ms"] - 800) <= 120,
    f"画面不变 → 等满 800ms（{res['waited_ms']}ms）")

# 画面一直变 → 不提前，到上限返回
seq_alt = [A if i % 2 == 0 else B for i in range(200)]
res, logs, _ = run_wait(seq_alt, 600)
chk(res["reason"] == "changed" and abs(res["waited_ms"] - 600) <= 60,
    f"持续变化 → 到上限才返回（{res['waited_ms']}ms/{res['reason']}）")

# 变化幅度 < min_cells（噪声）→ 不算变，等满
res, _, _ = run_wait([A, D, D, D, D, D, D, D], 500)
chk(res["reason"] == "full", f"小于阈值的变化忽略 → full（{res['reason']}）")

# 截图不可用 → 回退等满
res, logs, _ = run_wait([None], 400)
chk(res["reason"] == "fallback" and res["waited_ms"] == 400 and "截图不可用" in logs[0],
    "抓图失败 → 回退等满原时长")

# 已刹车 → 立即返回
ft = FakeClock()
old_now, old_sleep = wp.WAIT_NOW, wp.WAIT_SLEEP
wp.WAIT_NOW, wp.WAIT_SLEEP = ft.now, ft.sleep
try:
    res = asyncio.run(wp.smart_wait(3000, grab=thumbs([A] * 50), now=ft.now, sleep=ft.sleep,
                                    stopped=lambda: True, log=lambda s: None))
finally:
    wp.WAIT_NOW, wp.WAIT_SLEEP = old_now, old_sleep
chk(res["reason"] == "stopped" and res["waited_ms"] <= 1, "killswitch 已停 → 立即返回")

res = asyncio.run(wp.smart_wait(0, log=lambda s: None))
chk(res["reason"] == "zero" and res["waited_ms"] == 0, "ms=0 → 立即返回")

# 抓帧抛异常 → 回退等满（不炸）
ft = FakeClock()
old_now, old_sleep = wp.WAIT_NOW, wp.WAIT_SLEEP
wp.WAIT_NOW, wp.WAIT_SLEEP = ft.now, ft.sleep
try:
    def boom():
        raise RuntimeError("grab fail")
    res = asyncio.run(wp.smart_wait(300, grab=boom, now=ft.now, sleep=ft.sleep, log=lambda s: None))
finally:
    wp.WAIT_NOW, wp.WAIT_SLEEP = old_now, old_sleep
chk(res["reason"] == "fallback" and res["waited_ms"] == 300, "抓帧抛异常 → 回退等满不崩")

# ---------- 3. install：真实 freefall Executor._post_events 被替换 ----------
from freefall.act.executor import Executor, ExecResult
from freefall.act.events import OSEvent
import freefall.commands as ffcommands

chk(wp.install() is True and getattr(Executor, "_ff_smart_wait", False) is True
    and wp.install() is True, "install 幂等挂上 Executor._post_events")


class FakeBackend:
    def __init__(self):
        self.posted = []

    def post(self, ev):
        self.posted.append(ev)


class FakeKill:
    def __init__(self):
        self.stopped = False


class FakeNS:
    pass


def make_cmd(verb="wait"):
    return argparse.Namespace(verb=verb, args={}, line="wait 1500")


def run_post(events, live=True, stopped=False):
    eb = FakeBackend()
    ek = FakeKill()
    ek.stopped = stopped
    exo = Executor(eb, clock=None, killswitch=ek, live=live)
    res = ExecResult(command=make_cmd(), events=events)
    return exo, eb, ek, res


ft = FakeClock()
old_now, old_sleep, old_grab = wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB
wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB = ft.now, ft.sleep, thumbs([A, B, B, B, B, B, B, B])
logs = []
old_log = wp.LOG
wp.LOG = logs.append
try:
    exo, eb, ek, res = run_post([OSEvent("sleep", ms=1500)])
    asyncio.run(exo._post_events(res))
finally:
    wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB, wp.LOG = old_now, old_sleep, old_grab, old_log
chk(res.error is None and eb.posted == [] and ft.t * 1000 < 700 and any("[等待]" in x for x in logs),
    f"_post_events：sleep 换智能等待（{ft.t * 1000:.0f}ms，无输入事件）")

# 非 sleep 事件照常投递 + held 状态维护 + 顺序不变
ft = FakeClock()
old_now, old_sleep, old_grab, old_log = wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB, wp.LOG
wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB, wp.LOG = ft.now, ft.sleep, thumbs([A] * 50), (lambda s: None)
try:
    kd = OSEvent("key_down", key="shift", keycode=1)
    up = OSEvent("key_up", key="shift", keycode=1)
    exo, eb, ek, res = run_post([kd, OSEvent("sleep", ms=200), up])
    asyncio.run(exo._post_events(res))
finally:
    wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB, wp.LOG = old_now, old_sleep, old_grab, old_log
chk([e.kind for e in eb.posted] == ["key_down", "key_up"] and exo.held.keys == []
    and abs(ft.t * 1000 - 200) <= 60 and res.error is None,
    "非 sleep 事件顺序不变、held 状态正确、sleep 等满 200ms")

# killswitch 在等待前已停 → res.error 置位、不投递
ft = FakeClock()
old_now, old_sleep, old_grab = wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB
wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB = ft.now, ft.sleep, thumbs([A] * 50)
try:
    exo, eb, ek, res = run_post([OSEvent("key_down", key="shift", keycode=1)], stopped=True)
    asyncio.run(exo._post_events(res))
finally:
    wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB = old_now, old_sleep, old_grab
chk(res.error == "stopped by kill switch" and eb.posted == [], "killswitch 已停 → 不投递事件 + error 置位")

# live=False（dry-run）下 sleep 仍走智能等待路径且不投递
ft = FakeClock()
old_now, old_sleep, old_grab, old_log = wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB, wp.LOG
wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB, wp.LOG = ft.now, ft.sleep, thumbs([A, B, B, B, B, B, B, B]), (lambda s: None)
try:
    exo, eb, ek, res = run_post([OSEvent("sleep", ms=1000)], live=False)
    asyncio.run(exo._post_events(res))
finally:
    wp.WAIT_NOW, wp.WAIT_SLEEP, wp.GRAB, wp.LOG = old_now, old_sleep, old_grab, old_log
chk(eb.posted == [] and res.error is None and ft.t * 1000 < 700, "dry-run：不投递事件但等待提前结束")

# ---------- 4. sitecustomize 环境变量开关 ----------
env_on = dict(os.environ)
env_on["FREEFALL_SMART_WAIT"] = "on"
env_on["PYTHONPATH"] = os.path.join(HERE, "roi_hook") + (
    os.pathsep + env_on["PYTHONPATH"] if env_on.get("PYTHONPATH") else "")
env_on.pop("FREEFALL_ROI", None)
p = subprocess.run([sys.executable, "-c",
                    "from freefall.act.executor import Executor; print('SW', getattr(Executor, '_ff_smart_wait', False))"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_on,
                   cwd=HERE, timeout=60)
chk("SW True" in (p.stdout or ""), f"FREEFALL_SMART_WAIT=on → sitecustomize 自动打补丁（{p.stdout.strip()[:40]}）")
env_off = dict(env_on)
env_off["FREEFALL_SMART_WAIT"] = "off"
p = subprocess.run([sys.executable, "-c",
                    "from freefall.act.executor import Executor; print('SW', getattr(Executor, '_ff_smart_wait', False))"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_off,
                   cwd=HERE, timeout=60)
chk("SW False" in (p.stdout or ""), "FREEFALL_SMART_WAIT=off → 不加载补丁")

# ---------- 5. FreefallExecutor.build_env 注入环境变量 ----------
ffex = ex.FreefallExecutor()
a = types.SimpleNamespace(roi="on", planner_key_env=None, planner_base_url=None, planner_model=None,
                          smart_wait="on", max_edge=1024, jpeg_quality=60)
e1, _ = ffex.build_env(a)
chk(e1.get("FREEFALL_SMART_WAIT") == "on" and e1.get("FREEFALL_MAX_EDGE") == "1024"
    and e1.get("FREEFALL_JPEG_QUALITY") == "60", "build_env：注入 smart_wait/max_edge/jpeg_quality")
a2 = types.SimpleNamespace(roi="on", planner_key_env=None, planner_base_url=None, planner_model=None,
                           smart_wait="off", max_edge=1280, jpeg_quality=70)
e2, _ = ffex.build_env(a2)
chk(e2.get("FREEFALL_SMART_WAIT") == "off" and e2.get("FREEFALL_MAX_EDGE") == "1280"
    and e2.get("FREEFALL_JPEG_QUALITY") == "70", "build_env：off/自定义值如实传入")
a3 = types.SimpleNamespace(roi="on", planner_key_env=None, planner_base_url=None, planner_model=None)
e3, _ = ffex.build_env(a3)
chk(e3.get("FREEFALL_SMART_WAIT") == "on" and "FREEFALL_MAX_EDGE" not in e3,
    "build_env：旧 args 无字段 → 默认 smart_wait=on、不强行改截图参数")

# ---------- 6. 档位字段（smart_wait/max_edge/jpeg_quality + 内置 pulse 档） ----------
names = ex.engine_names()
chk("pulse" in names and "freefall" in names, f"内置档含 pulse（{names}）")
pe = ex.resolve_engine("pulse")
chk(pe["executor"] == "pulse" and pe["planner_model"] == ex.DEFAULT_PLANNER_MODEL, "pulse 档 → executor=pulse")
cfg_c = {"engines": {"eco": {"executor": "freefall", "smart_wait": "on", "max_edge": 1024, "jpeg_quality": 60}}}
ee = ex.resolve_engine("eco", cfg_c)
chk(ee["max_edge"] == 1024 and ee["jpeg_quality"] == 60 and ee["smart_wait"] == "on",
    "自定义档可带 smart_wait/max_edge/jpeg_quality")
fe = ex.resolve_engine("freefall")
chk(fe["max_edge"] is None and fe["smart_wait"] is None, "内置档未指定加速字段 → None（用顶层配置/默认）")

# ---------- 7. apply_settings / CLI ----------
def base_ns(**kw):
    fields = ("wake", "followup_sec", "wake_join_sec", "stop_words", "vad_thr", "kws", "kws_thr",
              "kws_score", "roi", "mem", "engine", "executor", "pulse_fps", "pulse_change_thr",
              "pulse_max_turns", "smart_wait", "max_edge", "jpeg_quality", "workmem", "workmem_turns",
              "workmem_ttl", "chat", "chat_model", "chat_voice", "chat_aec", "chat_tasks", "asr",
              "asr_model", "realtime_model", "stt_model", "asr_idle_reconnect", "planner_model",
              "planner_base_url", "planner_key_env", "skydive_cmd", "harness", "announce", "trace_file",
              "tts_provider", "tts_voice", "tts_rate", "tts_stream", "tts_interrupt", "barge_in",
              "eyes", "eyes_camera", "watch", "watch_interval", "watch_leave_sec",
              "watch_arrive_frames", "eyes_context", "greet", "lock_on_away", "face_threshold",
              "mailbox", "mailbox_max", "fast_cmd", "mouth", "vp", "mem_distill", "distill_batch",
              "distill_queue", "shell", "stop_hotkey", "confirm", "confirm_timeout",
              "confirm_keywords", "confirm_words", "confirm_no_words")
    ns = argparse.Namespace(**{k: None for k in fields})
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


try:
    import confirm_gate as _cg
    _cg.reset()
except Exception:
    pass
ns = base_ns()
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {})
chk(ns.smart_wait == "on" and ns.max_edge == 1280 and ns.jpeg_quality == 70
    and eff["smart_wait"] == "on" and eff["max_edge"] == 1280 and eff["jpeg_quality"] == 70,
    f"apply_settings 默认：smart_wait=on / 1280 / 70（{ns.smart_wait}/{ns.max_edge}/{ns.jpeg_quality}）")

ns = base_ns(smart_wait="off", max_edge=1024, jpeg_quality=60)
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {})
chk(ns.smart_wait == "off" and ns.max_edge == 1024 and ns.jpeg_quality == 60
    and eff["max_edge"] == 1024 and eff["jpeg_quality"] == 60, "apply_settings：CLI --smart-wait/--max-edge/--jpeg-quality 生效")

ns = base_ns()
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {"smart_wait": "off", "max_edge": 960, "jpeg_quality": 55})
chk(ns.smart_wait == "off" and ns.max_edge == 960 and ns.jpeg_quality == 55, "apply_settings：bridge.toml 覆盖")

ns = base_ns()
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {"engine": "eco", "engines": {
        "eco": {"executor": "freefall", "smart_wait": "off", "max_edge": 1024, "jpeg_quality": 60}}})
chk(ns.max_edge == 1024 and ns.jpeg_quality == 60 and ns.smart_wait == "off",
    "apply_settings：发动机档字段覆盖顶层默认")

ns = base_ns(smart_wait="off", engine="eco")
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {"engines": {"eco": {"executor": "freefall", "smart_wait": "on"}}})
chk(ns.smart_wait == "off", "apply_settings：CLI 优先于发动机档")

ns = base_ns(max_edge=99999, jpeg_quality=1)
with contextlib.redirect_stdout(io.StringIO()):
    vb.apply_settings(ns, {})
chk(ns.max_edge == 2560 and ns.jpeg_quality == 30, f"apply_settings：越界夹紧（{ns.max_edge}/{ns.jpeg_quality}）")
ns = base_ns(max_edge="abc", jpeg_quality="xyz")
with contextlib.redirect_stdout(io.StringIO()):
    vb.apply_settings(ns, {})
chk(ns.max_edge == 1280 and ns.jpeg_quality == 70, "apply_settings：非法值回退默认")

# CLI --help 含新参数
env = dict(os.environ)
env["PYTHONIOENCODING"] = "utf-8"
pr = subprocess.run([sys.executable, "voice_bridge.py", "--help"], cwd=HERE, env=env,
                    capture_output=True, text=True, timeout=40)
hout = (pr.stdout or "") + (pr.stderr or "")
chk(pr.returncode == 0 and "--smart-wait" in hout and "--max-edge" in hout and "--jpeg-quality" in hout,
    "CLI --help 列出 --smart-wait/--max-edge/--jpeg-quality")

# bench 构造参数带加速字段
import bench_engine as be
ba = be.make_bench_args({"name": "eco", "executor": "freefall", "max_edge": 1024, "jpeg_quality": 60,
                         "smart_wait": "on"})
chk(ba.max_edge == 1024 and ba.jpeg_quality == 60 and ba.smart_wait == "on", "bench make_bench_args：传递加速字段")
ba2 = be.make_bench_args({"name": "freefall", "executor": "freefall"})
chk(ba2.max_edge == 1280 and ba2.jpeg_quality == 70 and ba2.smart_wait == "on", "bench make_bench_args：默认 1280/70/on")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
