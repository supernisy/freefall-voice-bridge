# -*- coding: utf-8 -*-
"""S2 隐私边界单测：截图脱敏内核 privacy_guard + 运行时补丁 privacy_patch + 配置接入。

不碰真屏：像素断言全用合成的 PIL 图；窗口列表用假数据注入；只有 sitecustomize 检查开子进程。
"""
import argparse
import contextlib
import io
import os
import subprocess
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "roi_hook"))

from PIL import Image, ImageDraw

import privacy_guard as pg
import privacy_patch as pp
import voice_bridge as vb
import executors as ex

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


def noisy_image(w=120, h=120, box=None):
    """白底 + 指定区域画高频条纹（马赛克后一定看得出来变化）。"""
    im = Image.new("RGB", (w, h), (250, 250, 250))
    d = ImageDraw.Draw(im)
    x0, y0, x1, y1 = box or (20, 20, 80, 80)
    for y in range(y0, y1, 2):
        for x in range(x0, x1, 2):
            if ((x + y) // 2) % 2 == 0:
                d.point((x, y), fill=(0, 0, 0))
    return im


class FakeDisplay:
    def __init__(self, x=0.0, y=0.0, w=1920.0, h=1080.0):
        self.x, self.y, self.width_pt, self.height_pt = x, y, w, h


# ---------- 1. 关键词 / 配置 ----------
pg.reset()
chk(len(pg.SENSITIVE_TITLE_KEYWORDS) >= 20, f"内置敏感词表 ≥20（{len(pg.SENSITIVE_TITLE_KEYWORDS)}）")
ok, kw = pg.is_sensitive_title("Bitwarden 密码管理器")
chk(ok is True and kw in pg.SENSITIVE_TITLE_KEYWORDS, f"敏感标题命中：{kw}")
chk(pg.is_sensitive_title("记事本") == (False, ""), "普通标题不命中")
ok2, _ = pg.is_sensitive_title("Payment - Google Chrome")
chk(ok2 is True, "英文敏感词大小写不敏感")
chk(pg.is_sensitive_title("招商银行网上银行")[0] is True, "银行类标题命中")
chk(pg.is_sensitive_title("") == (False, "") and pg.is_sensitive_title(None) == (False, ""),
    "空/None 标题不命中不炸")
chk(pg.is_sensitive_title("随便什么标题", keywords=("随便",))[0] is True, "keywords 可覆盖词表")

pg.configure(extra_keywords=["我的保险箱"])
chk(pg.is_sensitive_title("我的保险箱 - 记事本")[0] is True, "extra_keywords 追加生效")
pg.reset()
chk(pg.is_sensitive_title("我的保险箱 - 记事本")[0] is False, "reset 清掉追加词")
chk(pg.current_config()["mode"] == "mosaic" and pg.current_config()["block"] == 24, "默认 mosaic/24")
pg.configure(mode="black", block=100)
c = pg.current_config()
chk(c["mode"] == "black" and c["block"] == 100, "configure mode/block 生效")
pg.configure(mode="xxx")
chk(pg.current_config()["mode"] == "mosaic", "非法 mode → 回默认 mosaic")
pg.configure(block=1)
chk(pg.current_config()["block"] == 4, "block 过小夹紧到 4")
pg.configure(block="abc")
chk(pg.current_config()["block"] == 24, "block 非法 → 默认 24")
pg.reset()

# ---------- 2. 坐标映射 ----------
wins = [{"title": "记事本", "rect": (0, 0, 500, 500)},
        {"title": "Bitwarden 密码", "rect": (960, 540, 1920, 1080)}]
r = pg.sensitive_rects_for_display(wins, (0, 0, 1920, 1080), (1280, 720))
chk(r == [(640, 360, 1280, 720)], f"1920→1280 缩放映射正确：{r}")
chk(pg.sensitive_rects_for_display(wins, (0, 0, 1920, 1080), (1920, 1080)) == [(960, 540, 1920, 1080)],
    "1:1 帧尺寸映射正确")
wins_out = [{"title": "银行", "rect": (2000, 100, 2400, 400)}]
chk(pg.sensitive_rects_for_display(wins_out, (0, 0, 1920, 1080), (1280, 720)) == [],
    "完全在屏外的窗口 → 不含")
wins_part = [{"title": "银行", "rect": (1800, 900, 2200, 1400)}]
rp = pg.sensitive_rects_for_display(wins_part, (0, 0, 1920, 1080), (1280, 720))
chk(rp == [(1200, 600, 1280, 720)], f"部分越界窗口裁剪到帧内：{rp}")
wins_off = [{"title": "支付", "rect": (1920, 0, 2880, 1080)}]
chk(pg.sensitive_rects_for_display(wins_off, (1920, 0, 1920, 1080), (1280, 720)) == [(0, 0, 640, 720)],
    "副屏偏移 display 相对坐标正确")
wins_dup = [{"title": "密码", "rect": (100, 100, 300, 300)},
            {"title": "Password", "rect": (100, 100, 300, 300)}]
chk(len(pg.sensitive_rects_for_display(wins_dup, (0, 0, 1920, 1080), (1280, 720))) == 1,
    "同一矩形去重")
chk(pg.sensitive_rects_for_display(wins, (0, 0, 1920, 1080), (0, 0)) == [], "frame 尺寸 0 → 空")
chk(pg.sensitive_rects_for_display(wins, (0, 0, 0, 0), (1280, 720)) == [], "display 宽度 0 → 空")
chk(pg.sensitive_rects_for_display([{"title": "密码"}], (0, 0, 1920, 1080), (1280, 720)) == [],
    "窗口缺 rect → 跳过不炸")

# ---------- 3. 图像脱敏 ----------
base = noisy_image(120, 120, (20, 20, 80, 80))
before = base.copy()
pg.configure(mode="mosaic", block=24)
out = pg.redact_image(base, [(20, 20, 80, 80)])
chk(out is not base and out.size == (120, 120), "redact_image 返回新图")
chk(out.getpixel((0, 0)) == (250, 250, 250) and out.getpixel((110, 110)) == (250, 250, 250),
    "rect 外部像素不被改")
chk(out.getpixel((21, 21)) == out.getpixel((22, 22)), "mosaic：同块内像素一致（被块化）")
chk(out.getpixel((45, 45)) not in ((250, 250, 250), (0, 0, 0)), "mosaic：块内为混合色非纯黑/白")
chk(base.getpixel((21, 21)) == before.getpixel((21, 21)), "原图不被修改")

out_b = pg.redact_image(base, [(20, 20, 80, 80)], mode="black")
chk(out_b.getpixel((50, 50)) == (0, 0, 0) and out_b.getpixel((0, 0)) == (250, 250, 250),
    "black 模式：rect 内纯黑、外部不动")
out_edge = pg.redact_image(base, [(100, 100, 500, 500)], mode="black")
chk(out_edge.getpixel((110, 110)) == (0, 0, 0), "越界 rect 裁剪到帧内仍生效")
chk(pg.redact_image(base, []) is base, "空 rects 原样返回（同一对象）")
rgba = base.convert("RGBA")
out_rgba = pg.redact_image(rgba, [(20, 20, 50, 50)], mode="black")
chk(out_rgba.mode == "RGB", "RGBA 图输出 RGB")

# ---------- 4. redact_screen（注入窗口列表） ----------
pg.reset()
disp = FakeDisplay(0, 0, 1920, 1080)
screen = Image.new("RGB", (1280, 720), (240, 240, 240))
win_sens = [{"title": "1Password", "rect": (0, 0, 640, 360)}]
pg.configure(mode="black")
calls0 = pg.stats()["calls"]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    o1, r1 = pg.redact_screen(screen, disp, windows=win_sens)
chk(len(r1) >= 1 and o1 is not screen and o1.getpixel((10, 10)) == (0, 0, 0),
    "redact_screen：命中敏感窗口 → 输出已打码")
chk(pg.stats()["calls"] == calls0 + 1 and pg.stats()["hit_frames"] >= 1, "stats 计数 calls/hit_frames")
chk("[隐私]" in buf.getvalue(), f"命中时打印 [隐私] 日志：{buf.getvalue().strip()[:50]}")

buf2 = io.StringIO()
with contextlib.redirect_stdout(buf2):
    o2, r2 = pg.redact_screen(screen, disp, windows=win_sens)
chk(o2.getpixel((10, 10)) == (0, 0, 0), "第二次仍打码")
chk("[隐私]" not in buf2.getvalue(), "同组窗口标题不重复刷屏")
o3, r3 = pg.redact_screen(screen, disp, windows=[{"title": "记事本", "rect": (0, 0, 300, 300)}])
chk(r3 == [] and o3 is screen, "无敏感窗口：原图原样返回")
o4, r4 = pg.redact_screen(screen, disp, windows=[])
chk(r4 == [] and o4 is screen, "空窗口列表：原样返回")
pg.reset()

# ---------- 5. privacy_patch.install（假截图后端） ----------
class FakeBackend:
    def grab(self, display, max_edge):
        return Image.new("RGB", (int(display.width_pt), int(display.height_pt)), (240, 240, 240))


pg.configure(mode="black")
old_lister = pg.list_top_windows
pg.list_top_windows = lambda: [{"title": "支付宝 - 收银台", "rect": (0, 0, 960, 540)}]
try:
    r_install = pp.install(FakeBackend)
    wrapped = FakeBackend.grab
    r_again = pp.install(FakeBackend)
    chk(r_install is True and r_again is True and FakeBackend.grab is wrapped, "install 幂等（同对象、返回 True）")
    chk(getattr(FakeBackend.grab, "_ff_privacy", False) is True, "包装函数带 _ff_privacy 标记")
    img = FakeBackend().grab(FakeDisplay(0, 0, 1280, 720), 1280)
    chk(img.getpixel((100, 100)) == (0, 0, 0) and img.getpixel((1200, 700)) == (240, 240, 240),
        "安装后 grab 返回的图：敏感区域被涂黑，其他区域正常")

    def boom():
        raise RuntimeError("enum failed")

    pg.list_top_windows = boom
    img2 = FakeBackend().grab(FakeDisplay(0, 0, 1280, 720), 1280)
    chk(img2.getpixel((100, 100)) == (240, 240, 240), "枚举窗口抛异常 → 补丁吞掉返回原图（不阻断执行）")
finally:
    pg.list_top_windows = old_lister
    FakeBackend.grab = FakeBackend.grab._ff_privacy_orig
    pg.reset()

# ---------- 6. sitecustomize 环境变量开关 ----------
env_base = dict(os.environ)
env_base["PYTHONPATH"] = os.path.join(HERE, "roi_hook") + (
    os.pathsep + env_base["PYTHONPATH"] if env_base.get("PYTHONPATH") else "")
for k in ("FREEFALL_ROI", "FREEFALL_SMART_WAIT"):
    env_base.pop(k, None)
env_on = dict(env_base); env_on["FREEFALL_PRIVACY"] = "on"
p = subprocess.run([sys.executable, "-c",
                    "from freefall.capture.backends import MSSBackend; print('PR', getattr(MSSBackend.grab, '_ff_privacy', False))"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_on,
                   cwd=HERE, timeout=90)
chk("PR True" in (p.stdout or ""), f"FREEFALL_PRIVACY=on → sitecustomize 自动打补丁（{(p.stdout or p.stderr).strip()[:60]}）")
env_off = dict(env_base); env_off["FREEFALL_PRIVACY"] = "off"
p = subprocess.run([sys.executable, "-c",
                    "from freefall.capture.backends import MSSBackend; print('PR', getattr(MSSBackend.grab, '_ff_privacy', False))"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", env=env_off,
                   cwd=HERE, timeout=90)
chk("PR False" in (p.stdout or ""), "FREEFALL_PRIVACY=off → 不加载补丁")

# ---------- 7. FreefallExecutor.build_env 透传 ----------
ffex = ex.FreefallExecutor()
a1 = types.SimpleNamespace(roi="on", planner_key_env=None, planner_base_url=None, planner_model=None,
                           privacy="off")
e1, _ = ffex.build_env(a1)
chk(e1.get("FREEFALL_PRIVACY") == "off", "build_env：privacy=off → FREEFALL_PRIVACY=off")
a2 = types.SimpleNamespace(roi="on", planner_key_env=None, planner_base_url=None, planner_model=None)
e2, _ = ffex.build_env(a2)
chk(e2.get("FREEFALL_PRIVACY") == "on", "build_env：缺字段默认 on")
a3 = types.SimpleNamespace(roi="on", planner_key_env=None, planner_base_url=None, planner_model=None,
                           privacy="on")
e3, _ = ffex.build_env(a3)
chk(e3.get("FREEFALL_PRIVACY") == "on", "build_env：privacy=on 如实传入")

# ---------- 8. apply_settings / CLI / bench ----------
def base_ns(**kw):
    fields = ("wake", "followup_sec", "wake_join_sec", "stop_words", "vad_thr", "kws", "kws_thr",
              "kws_score", "roi", "mem", "engine", "executor", "pulse_fps", "pulse_change_thr",
              "pulse_max_turns", "smart_wait", "max_edge", "jpeg_quality", "privacy", "workmem",
              "workmem_turns", "workmem_ttl", "chat", "chat_model", "chat_voice", "chat_aec",
              "chat_tasks", "asr", "asr_model", "realtime_model", "stt_model", "asr_idle_reconnect",
              "planner_model", "planner_base_url", "planner_key_env", "skydive_cmd", "harness",
              "announce", "trace_file", "tts_provider", "tts_voice", "tts_rate", "tts_stream",
              "tts_interrupt", "barge_in", "eyes", "eyes_camera", "watch", "watch_interval",
              "watch_leave_sec", "watch_arrive_frames", "eyes_context", "greet", "lock_on_away",
              "face_threshold", "mailbox", "mailbox_max", "fast_cmd", "mouth", "vp", "mem_distill",
              "distill_batch", "distill_queue", "shell", "stop_hotkey", "confirm", "confirm_timeout",
              "confirm_keywords", "confirm_words", "confirm_no_words")
    ns = argparse.Namespace(**{k: None for k in fields})
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


ns = base_ns()
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {})
chk(ns.privacy == "on" and eff.get("privacy") == "on", f"apply_settings 默认 on（{ns.privacy}/{eff.get('privacy')}）")

ns = base_ns(privacy="off")
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {})
chk(ns.privacy == "off" and eff.get("privacy") == "off", "apply_settings：CLI --privacy off 生效")

ns = base_ns()
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {"privacy": "off"})
chk(ns.privacy == "off", "apply_settings：bridge.toml privacy=off 生效")

ns = base_ns()
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {"privacy": "???"})
chk(ns.privacy == "on", "apply_settings：非法值回退 on（安全默认）")

env = dict(os.environ); env["PYTHONIOENCODING"] = "utf-8"
pr = subprocess.run([sys.executable, "voice_bridge.py", "--help"], cwd=HERE, env=env,
                    capture_output=True, text=True, timeout=40)
hout = (pr.stdout or "") + (pr.stderr or "")
chk(pr.returncode == 0 and "--privacy" in hout, "CLI --help 列出 --privacy")

import bench_engine as be
ba = be.make_bench_args({"name": "freefall", "executor": "freefall"})
chk(getattr(ba, "privacy", None) == "on", "bench make_bench_args：privacy 默认 on")
ba2 = be.make_bench_args({"name": "freefall", "executor": "freefall", "privacy": "off"})
chk(ba2.privacy == "off", "bench make_bench_args：privacy 可覆盖")

pg.reset()
print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
