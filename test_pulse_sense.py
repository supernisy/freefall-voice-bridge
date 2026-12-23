# -*- coding: utf-8 -*-
"""add-pulse-sense 单测：帧差门控 / 帧流线程 / 动作解析与注入 / 决策解析 / PulseLoop / pulse 执行器接入。"""
import os
import subprocess
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import executors as ex
import pulse_prompt
import pulse_sense as ps

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


# ============================================================
# 1. 帧差门控（纯函数）
# ============================================================
chk(ps.frame_diff([10] * 100, [10] * 100) == (0.0, False), "帧差：相同画面 0 格变化 不判变化")
sc, ch = ps.frame_diff([10] * 100, [20] * 100)
chk(sc == 100.0 and ch is True, f"帧差：整屏灰变 100 格 ≥ 阈值 → 变化 ({sc})")
sc, ch = ps.frame_diff([10] * 100, [19] * 100)
chk(sc == 0.0 and ch is False, "帧差：灰度差 9 < cell_thr 10 → 视为微小抖动不算")
sc, ch = ps.frame_diff([10] * 100, [20] + [10] * 99)
chk(sc == 1.0 and ch is True, f"帧差：单格显著变化也命中（格计数不稀释）{sc}")
sc, ch = ps.frame_diff([10] * 100, [20] + [10] * 99, thr=2.0)
chk(sc == 1.0 and ch is False, "帧差：阈值 2 格时单格变化不算")
chk(ps.frame_diff(None, [1, 2])[1] is True, "帧差：缺上一帧 → 视为变化（首帧）")
chk(ps.frame_diff([1, 2], [1, 2, 3])[1] is True, "帧差：长度不一致 → 视为变化")

# 小窗口里的大数字变化（计算器结果）——旧的全屏均值门控测不出，新格计数能命中
from PIL import Image, ImageDraw, ImageFont
_f_big = ImageFont.load_default(size=90)
_f_clk = ImageFont.load_default(size=28)


def _fake_screen(digits, clock="22:14"):
    img = Image.new("RGB", (2560, 1600), (245, 245, 245))
    d = ImageDraw.Draw(img)
    d.rectangle([120, 180, 460, 360], fill=(250, 250, 250))
    d.text((130, 200), digits, fill=(20, 20, 20), font=_f_big)
    d.text((2360, 1528), clock, fill=(235, 235, 235), font=_f_clk)
    return img


t_a = ps._thumb_gray(_fake_screen("2 × 5 ="))
t_b = ps._thumb_gray(_fake_screen("10"))
t_c = ps._thumb_gray(_fake_screen("2 × 5 =", "22:15"))
sc, ch = ps.frame_diff(t_a, t_b)
_sa, _sb = _fake_screen("2 × 5 ="), _fake_screen("10")
_old_mean = sum(abs(x - y) for x, y in zip(ps._thumb_gray(_sa), ps._thumb_gray(_sb))) / len(t_a)
chk(ch is True and sc >= 3, f"小窗口大数字变化被捕获：显著格数 {sc:.0f}（旧全屏均值仅 {_old_mean:.2f} 测不出）")
chk(ps.frame_diff(t_a, t_c) == (0.0, False), "仅任务栏时钟跳秒（底边 5% 带）不计入变化")

# 缩略图与 JPEG 编码
img_big = Image.new("RGB", (1600, 900), (120, 30, 30))
jpeg, size = ps._encode_jpeg(img_big, 1280, 75)
chk(isinstance(jpeg, (bytes, bytearray)) and len(jpeg) > 100, "编码 JPEG 非空")
chk(max(size) <= 1280 and size == (1280, 720), f"长边超限等比缩小 {size}")
im = Image.open(ps.io.BytesIO(jpeg))
chk(im.size == (1280, 720), "JPEG 可解码且尺寸一致")
th = ps._thumb_gray(img_big)
chk(len(th) == ps.THUMB_SIZE[0] * 38 and all(isinstance(v, float) for v in th[:5]),
    f"灰度缩略图去掉底边任务栏带后 {len(th)} 像素")
jpeg_s, size_s = ps._encode_jpeg(Image.new("RGB", (400, 300), (0, 0, 0)), 1280, 75)
chk(size_s == (400, 300), "小图不放大")

# ============================================================
# 2. 动作解析 / 格式化 / 坐标换算（纯函数）
# ============================================================
a = ps.parse_pulse_action("click 556 303")
chk(a == {"kind": "click", "x": 556, "y": 303, "button": "left", "count": 1}, f"click 解析 {a}")
a = ps.parse_pulse_action("click 10 20 right x2")
chk(a["button"] == "right" and a["count"] == 2, "click right x2")
a = ps.parse_pulse_action("move 100 200")
chk(a == {"kind": "move", "x": 100, "y": 200}, "move 解析")
a = ps.parse_pulse_action("double 5 6")
chk(a == {"kind": "double", "x": 5, "y": 6}, "double 解析")
a = ps.parse_pulse_action("drag 1 2 30 40")
chk(a == {"kind": "drag", "x1": 1, "y1": 2, "x2": 30, "y2": 40}, "drag 解析")
a = ps.parse_pulse_action("scroll 500 400 0 300")
chk(a == {"kind": "scroll", "x": 500, "y": 400, "dx": 0, "dy": 300}, "scroll 解析")
a = ps.parse_pulse_action('type "你好\\n世界"')
chk(a == {"kind": "type", "text": "你好\n世界"}, f"type 转义解析 {a}")
a = ps.parse_pulse_action('type "a\\"b"')
chk(a["text"] == 'a"b', "type 引号转义")
a = ps.parse_pulse_action("key ctrl+shift+t")
chk(a == {"kind": "key", "combo": "ctrl+shift+t"}, "key 解析")
a = ps.parse_pulse_action("press win+r")
chk(a == {"kind": "key", "combo": "win+r"}, "press 别名 → key")
a = ps.parse_pulse_action("wait 99999")
chk(a == {"kind": "wait", "ms": 10000}, f"wait 上限 10000 {a}")
for bad in ("", "click", "click a b", "wait abc", "fly 1 2", "click 1 2 nosuch"):
    chk(ps.parse_pulse_action(bad) is None, f"非法动作拒绝: {bad!r}")

chk(ps.format_action(ps.parse_pulse_action("click 556 303")) == "click 556 303", "format click")
chk(ps.format_action(ps.parse_pulse_action("click 1 2 right x3")) == "click 1 2 right x3", "format click right x3")
chk(ps.format_action(ps.parse_pulse_action('type "你好"')) == 'type "你好"', "format type")
chk(ps.format_action(ps.parse_pulse_action("wait 500")) == "wait 500", "format wait")

sa = ps.scale_action(ps.parse_pulse_action("click 100 50"), 2.0, 3.0)
chk(sa["x"] == 200 and sa["y"] == 150, "scale_action click")
sa = ps.scale_action(ps.parse_pulse_action("drag 10 10 20 20"), 2.0, 2.0)
chk((sa["x1"], sa["y1"], sa["x2"], sa["y2"]) == (20, 20, 40, 40), "scale_action drag")
sa = ps.scale_action(ps.parse_pulse_action("wait 300"), 2.0, 2.0)
chk(sa["ms"] == 300, "scale_action 不动 wait")
sa = ps.scale_action(ps.parse_pulse_action("click 100 50"), None, None)
chk(sa["x"] == 100, "scale_action 空比例视为 1")

# ============================================================
# 3. 模型决策解析（纯函数）
# ============================================================
d = ps.parse_decision('{"actions": ["click 1 2"], "say": "好了", "done": true}')
chk(d == {"actions": ["click 1 2"], "say": "好了", "note": "", "done": True}, f"parse_decision 标准 {d}")
d = ps.parse_decision('```json\n{"action": "x", "actions": ["key return"], "done": false}\n```')
chk(d["actions"] == ["key return"] and d["done"] is False, "parse_decision 容忍代码围栏")
d = ps.parse_decision('思考一下：{"actions": "move 1 2", "say": "看看"} 以上')
chk(d["actions"] == ["move 1 2"] and d["say"] == "看看", "parse_decision 容忍前后杂质 + actions 字符串")
chk(ps.parse_decision("我不知道") is None, "parse_decision 非 JSON → None")
chk(ps.parse_decision("") is None, "parse_decision 空 → None")
chk(ps.parse_decision('{"note": "x"}') is None, "parse_decision 空决策（无动作/无 say/无 done）→ None")
d = ps.parse_decision(ps.json.dumps({"actions": ["move 1 1"] * 20, "done": False}))
chk(len(d["actions"]) == ps.MAX_ACTIONS_PER_STEP, f"单步动作数截断到 {ps.MAX_ACTIONS_PER_STEP}")

# ============================================================
# 4. 动作注入（假后端）
# ============================================================
class FakeBackend:
    def __init__(self):
        self.calls = []

    def move(self, x, y):
        self.calls.append(("move", x, y))

    def click(self, x, y, button="left", count=1):
        self.calls.append(("click", x, y, button, count))

    def double(self, x, y):
        self.calls.append(("double", x, y))

    def drag(self, x1, y1, x2, y2):
        self.calls.append(("drag", x1, y1, x2, y2))

    def scroll(self, x, y, dy):
        self.calls.append(("scroll", x, y, dy))

    def type_text(self, text):
        self.calls.append(("type", text))

    def key(self, combo):
        self.calls.append(("key", combo))

    def wait(self, ms):
        self.calls.append(("wait", ms))


fb = FakeBackend()
actr = ps.PulseActuator(dry=False, backend=fb)
for s in ("move 1 2", "click 3 4 right x2", "double 5 6", "drag 7 8 9 10",
          "scroll 1 1 0 200", 'type "hi"', "key ctrl+l", "wait 20"):
    actr.execute(ps.parse_pulse_action(s))
chk(len(fb.calls) == 8, f"8 种动作全执行 {len(fb.calls)}")
chk(fb.calls[1] == ("click", 3, 4, "right", 2), "click right x2 参数透传")
chk(fb.calls[5] == ("type", "hi") and fb.calls[6] == ("key", "ctrl+l"), "type/key 透传")
tag = actr.execute(ps.parse_pulse_action("click 100 50"), scale=(2.0, 2.0))
chk(fb.calls[-1] == ("click", 200, 100, "left", 1) and tag == "click 100 50",
    "execute 按 scale 换算后注入，标签仍用截图坐标")

fb2 = FakeBackend()
dry = ps.PulseActuator(dry=True, backend=fb2)
chk(dry.execute(ps.parse_pulse_action("click 1 2")) == "click 1 2" and not fb2.calls,
    "dry 模式不注入只回标签")


class BoomBackend(FakeBackend):
    def click(self, *a, **kw):
        raise RuntimeError("驱动挂了")


try:
    ps.PulseActuator(backend=BoomBackend()).execute(ps.parse_pulse_action("click 1 2"))
    ok = False
except ps.PulseActionError as e:
    ok = "click 1 2" in str(e)
chk(ok, "后端异常包成 PulseActionError（带动作标签）")

# ============================================================
# 5. FrameStream（后台线程 + 变化门控）
# ============================================================
st = {"color": 10, "calls": 0}


def fake_grab():
    st["calls"] += 1
    if st["color"] < 0:
        raise RuntimeError("抓屏失败")
    c = int(st["color"])
    return Image.new("RGB", (320, 200), (c, c, c))


fs = ps.FrameStream(grab=fake_grab, fps=25.0, change_thr=6.0)
fs.start()
jpg, ver, ch = fs.wait_frame(3.0)
chk(jpg is not None and ver >= 1 and st["calls"] >= 1, f"首帧到达 version={ver}")
time.sleep(0.25)
jpg2, ver2, _ = fs.latest()
chk(ver2 == ver, f"画面不变版本号不涨 ({ver}→{ver2})")
chk(fs.sizes()[1] == (320, 200), f"真实屏幕尺寸记录 {fs.sizes()}")
st["color"] = 220
changed = fs.wait_change(ver2, 2.0)
jpg3, ver3, chflag = fs.latest()
chk(changed is True and ver3 > ver2, f"画面变化 wait_change 命中 ({ver2}→{ver3})")
chk(fs.sizes()[0] == (320, 200), "小图不缩放，截图尺寸=屏幕尺寸")
st["color"] = -1
time.sleep(0.3)
chk(fs.error() is not None, f"抓屏异常只记 error 不崩: {fs.error()}")
fs.stop()
chk(not (fs._thread and fs._thread.is_alive()), "stop 后线程退出")

fs2 = ps.FrameStream(grab=lambda: Image.new("RGB", (1600, 900), (0, 0, 0)), fps=20.0)
fs2.start()
j2, v2, _ = fs2.wait_frame(3.0)
chk(fs2.sizes() == ((1280, 720), (1600, 900)), f"大屏：截图缩放+真实屏幕尺寸 {fs2.sizes()}")
fs2.stop()

# ============================================================
# 6. PulseLoop（假 planner / 假 actor / 假帧）
# ============================================================
class FakeFrames:
    def __init__(self, jpeg=b"JPG", size=(1280, 720), screen=(2560, 1440)):
        self.jpeg = jpeg
        self.ver = 1
        self.size = size
        self.screen = screen
        self.waits = []

    def start(self):
        return self

    def stop(self, timeout=0):
        pass

    def latest(self):
        return (self.jpeg, self.ver, False)

    def wait_frame(self, timeout=0):
        return self.latest()

    def sizes(self):
        return (self.size, self.screen)

    def wait_change(self, since, timeout=0):
        self.waits.append((since, timeout))
        return False

    def bump(self):
        self.ver += 1


class FakeActor:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def execute(self, act, scale=(1.0, 1.0)):
        if self.fail_on and act.get("kind") == self.fail_on:
            raise ps.PulseActionError("假失败")
        self.calls.append((act, scale))
        return ps.format_action(act)


def mk_planner(seq, frames=None, bump_after=None):
    """seq: 每次调用的返回（str 或 dict）；可用需 bump 的步号集合 bump_after（0 基）。"""
    st = {"i": 0, "reqs": []}

    def plan(req):
        st["reqs"].append(req)
        i = st["i"]
        st["i"] += 1
        if frames is not None and bump_after is not None and i in bump_after:
            frames.bump()
        out = seq[min(i, len(seq) - 1)]
        if isinstance(out, Exception):
            raise out
        return out

    return plan, st


logs = []
# 6.1 首步即动 + done
ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner([{"actions": ["click 100 50"], "say": "好了", "done": True}])
loop = ps.PulseLoop("打开计算器", pl, fa, ff, max_turns=5, log=lambda s: logs.append(s))
res = loop.run()
chk(res["ok"] and res["turns"] == 1 and res["actions"] == ["click 100 50"] and res["say"] == "好了",
    f"首步点击即 done: {res}")
chk(res["planner_calls"] == 1 and len(fa.calls) == 1, "只规划 1 次、注入 1 次")
chk(fa.calls[0][1] == (2.0, 2.0), f"截图→真实屏幕坐标换算 (2,2) 实际 {fa.calls[0][1]}")
chk(any("cmd 1.1  click 100 50" in s for s in logs), "打印 cmd 行")
chk(any("result: 好了" in s for s in logs), "done 时打印 result 行")
chk(stp["reqs"][0]["size"] == (1280, 720) and stp["reqs"][0]["screen"] == (2560, 1440), "规划请求带尺寸")
chk(stp["reqs"][0]["image"] == b"JPG" and stp["reqs"][0]["task"] == "打开计算器", "规划请求带最新帧与任务")

# 6.2 画面无变化 → 不重复调模型
ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner([{"actions": ["click 1 1"], "done": False}])
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5, wait_timeout=0.4)
res = loop.run()
chk(res["planner_calls"] == 1 and res["turns"] == 1 and not res["ok"] and res["reason"] == "画面无变化",
    f"无变化不调模型并结束: {res}")
chk(ff.waits and ff.waits[0][1] == 0.4, "等变化超时用 wait_timeout")

# 6.3 画面变化 → 第二步继续，直到 done
ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner([{"actions": ["click 1 1"], "done": False},
                      {"actions": ["type \"5\""], "say": "算好了", "done": True}],
                     frames=ff, bump_after={0})
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5)
res = loop.run()
chk(res["ok"] and res["turns"] == 2 and len(res["actions"]) == 2 and res["planner_calls"] == 2,
    f"画面变化进入第二步: {res}")
chk(len(stp["reqs"][1]["history"]) == 1 and stp["reqs"][1]["history"][0]["actions"] == ["click 1 1"],
    "第二步请求带最近动作史")
chk(not ff.waits, "画面已变化时不空等")

# 6.4 达到步数上限
ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner([{"actions": ["click 1 1"], "done": False}], frames=ff, bump_after={0, 1, 2, 3, 4})
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=3)
res = loop.run()
chk(not res["ok"] and res["turns"] == 3 and res["reason"] == "达到步数上限" and res["planner_calls"] == 3,
    f"步数上限收口: {res}")

# 6.5 取消信号（动作间立刻停、不再注入）
ff = FakeFrames()
fa = FakeActor()
flag = {"c": False}


class StopAfterOne(FakeActor):
    def execute(self, act, scale=(1.0, 1.0)):
        super().execute(act, scale)
        flag["c"] = True
        return ps.format_action(act)


fa = StopAfterOne()
pl, stp = mk_planner([{"actions": ["click 1 1", "click 2 2"], "done": False}], frames=ff, bump_after={0})
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5, cancel=lambda: flag["c"])
res = loop.run()
chk(not res["ok"] and res["reason"] == "取消" and len(fa.calls) == 1 and res["actions"] == ["click 1 1"],
    f"取消即停、第二步动作不注入: {res}")

# 6.6 解析失败重试一次（第二次成功 / 两次都失败）
ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner(["这不是 JSON", {"actions": ["click 1 1"], "done": True}])
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5)
res = loop.run()
chk(res["ok"] and res["planner_calls"] == 2, f"解析失败重试一次后成功: {res}")

ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner(["垃圾输出"])
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5)
res = loop.run()
chk(not res["ok"] and res["planner_calls"] == 2 and res["reason"] == "规划解析失败",
    f"连续解析失败只重试一次: {res}")

ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner([RuntimeError("网关超时"), {"actions": ["click 1 1"], "done": True}])
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5)
res = loop.run()
chk(res["ok"] and res["planner_calls"] == 2, f"规划异常也重试一次: {res}")

# 6.7 wait 动作走可取消等待（不调 actor）
ff = FakeFrames()
fa = FakeActor()
slept = []
logs = []
pl, stp = mk_planner([{"actions": ["wait 120", "click 3 4"], "done": True}])
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5,
                    sleep_fn=lambda s: (time.sleep(s), slept.append(s)), log=lambda s: logs.append(s))
res = loop.run()
chk(res["ok"] and len(fa.calls) == 1 and fa.calls[0][0]["kind"] == "click"
    and 0.08 <= sum(slept) <= 0.4, f"wait 走本地等待、actor 只收 click (slept={sum(slept):.2f})")

# 6.8 非法动作跳过、注入失败不崩
ff = FakeFrames()
fa = FakeActor(fail_on="click")
logs = []
pl, stp = mk_planner([{"actions": ["fly to moon", "click 1 1", "move 5 6"], "done": True}])
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5, log=lambda s: logs.append(s))
res = loop.run()
chk(res["ok"] and len(fa.calls) == 1 and fa.calls[0][0]["kind"] == "move",
    f"非法动作跳过、失败动作继续后续: {res['actions']}")
chk(any("无法解析动作" in s for s in logs) and any("动作失败" in s for s in logs),
    "非法/失败动作各有日志")

# 6.9 模型只回话不给动作 → 收口
ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner([{"actions": [], "say": "需要先打开浏览器", "done": False}])
loop = ps.PulseLoop("任务", pl, fa, ff, max_turns=5)
res = loop.run()
chk(not res["ok"] and res["say"] == "需要先打开浏览器" and res["planner_calls"] == 1
    and res["reason"] == "模型只回话未给动作", f"只回话即收口: {res}")

# 6.10 首帧拿不到（抓屏失败）
class NoFrame(FakeFrames):
    def wait_frame(self, timeout=0):
        return (None, 0, False)


res = ps.PulseLoop("任务", lambda r: None, FakeActor(), NoFrame(), max_turns=3).run()
chk(not res["ok"] and res["reason"] == "无画面" and res["planner_calls"] == 0, f"无画面安全收口: {res}")

# ============================================================
# 7. pulse_prompt 拼装
# ============================================================
sp = pulse_prompt.build_system_prompt("windows")
chk("JSON" in sp and "click X Y" in sp and "Windows" in sp, "系统提示含 JSON 协议与动作表")
ut = pulse_prompt.build_user_text("打开计算器", [{"actions": ["click 1 2"], "say": "试试", "note": "n1"}],
                                  (1280, 720), (2560, 1440))
chk("任务：打开计算器" in ut and "1280×720" in ut and "2560×1440" in ut
    and "第1步: click 1 2" in ut and "say=试试" in ut, "用户消息含任务/尺寸/动作史")
chk("这是第一步" in pulse_prompt.build_user_text("x", [], (100, 100)), "首步提示")
pl_payload = pulse_prompt.build_plan_payload({"task": "x", "history": [], "image": b"\xff\xd8", "size": (10, 10)},
                                             "qwen3.8-flash")
chk(pl_payload["model"] == "qwen3.8-flash" and pl_payload["messages"][0]["role"] == "system"
    and pl_payload["messages"][1]["content"][0]["type"] == "image_url"
    and "data:image/jpeg;base64," in pl_payload["messages"][1]["content"][0]["image_url"]["url"],
    "请求体：system + 截图 data URL + 文本")

# ============================================================
# 8. pulse 执行器接入（注册 / 取消契约 / run 走注入组件）
# ============================================================
chk("pulse" in ex.available(), f"pulse 已注册进执行器注册表 {ex.available()}")
pe = ex.get_executor("pulse")
chk(isinstance(pe, ex.PulseExecutor), "get_executor('pulse') 返回 PulseExecutor")
chk({"stream.sense", "actions.digest", "dry_run"} <= set(pe.capabilities),
    f"pulse 能力声明 {sorted(pe.capabilities)}")

tok = ex._CancelToken()
chk(tok.poll() is None and tok.canceled is False, "取消令牌初始未取消")
tok.kill()
chk(tok.poll() == 1 and tok.canceled is True, "kill() 后 poll 非 None（stop_task 契约）")

# run：注入假帧/假 planner/假 actor
ff = FakeFrames()
fa = FakeActor()
logs = []
pl, stp = mk_planner([{"actions": ["click 10 20", "key win+r"], "say": "开了", "done": True}])
args = types.SimpleNamespace(planner_model="qwen3.8-flash", planner_base_url="https://x/v1",
                             planner_key_env="TOKEN_PLAN_API_KEY", dry_run=True,
                             pulse_fps=2.0, pulse_change_thr=5.0, pulse_max_turns=4)
br = types.SimpleNamespace(args=args, proc="SENTINEL", last_actions=[], pulse_frames=ff,
                           pulse_planner=pl, pulse_actor=fa)
old_print = ps_print = None
import io as _io
import contextlib
buf = _io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = pe.run("帮我打开运行框", br)
out = buf.getvalue()
chk(rc == 0 and br.proc is None, f"pulse run 成功 rc={rc} 且清理 bridge.proc")
chk(br.last_actions == ["click 10 20", "key win+r"], f"动作摘要写 bridge.last_actions {br.last_actions}")
chk("[执行中] 执行器=pulse" in out and "cmd 1.1  click 10 20" in out
    and "[执行完] 退出码 0" in out and "步数 1/4" in out, "执行日志行齐（执行中/cmd/执行完）")
chk(len(fa.calls) == 2, "两个动作都注入")

# run：失败（未 done）→ rc=1 + last_actions 仍记录
ff = FakeFrames()
fa = FakeActor()
pl, stp = mk_planner([{"actions": ["click 1 1"], "done": False}])
br = types.SimpleNamespace(args=args, proc=None, last_actions=[], pulse_frames=ff,
                           pulse_planner=pl, pulse_actor=fa)
buf = _io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = pe.run("任务", br)
out = buf.getvalue()
chk(rc == 1 and "画面无变化" in out and br.last_actions == ["click 1 1"], f"未完成 rc=1 + 原因日志 (rc={rc})")

# ============================================================
# 9. 配置合并 + 命令行冒烟
# ============================================================
def mkargs(**kw):
    base = dict(wake=None, followup_sec=None, wake_join_sec=None, stop_words=None, vad_thr=None,
                engine=None, executor=None, planner_model=None, planner_base_url=None,
                planner_key_env=None, skydive_cmd=None, dry_run=True, fake_busy=0,
                pulse_fps=None, pulse_change_thr=None, pulse_max_turns=None)
    base.update(kw)
    return types.SimpleNamespace(**base)


import voice_bridge as vb
a1 = mkargs()
eff = vb.apply_settings(a1, {})
chk((a1.pulse_fps, a1.pulse_change_thr, a1.pulse_max_turns) == (3.0, 1.0, 12),
    f"默认 pulse 参数 {a1.pulse_fps}/{a1.pulse_change_thr}/{a1.pulse_max_turns}")
chk(eff["pulse_fps"] == 3.0 and eff["pulse_change_thr"] == 1.0 and eff["pulse_max_turns"] == 12,
    "摘要含 pulse 字段")
a2 = mkargs(pulse_fps=5.0)
vb.apply_settings(a2, {"pulse_fps": 2.0, "pulse_change_thr": 8.0, "pulse_max_turns": 20})
chk(a2.pulse_fps == 5.0 and a2.pulse_change_thr == 8.0 and a2.pulse_max_turns == 20,
    f"CLI > bridge.toml > 默认 {a2.pulse_fps}/{a2.pulse_change_thr}/{a2.pulse_max_turns}")
a3 = mkargs(pulse_fps=999, pulse_max_turns=0)
vb.apply_settings(a3, {})
chk(a3.pulse_fps == 10.0 and a3.pulse_max_turns == 1, f"越界夹紧 {a3.pulse_fps}/{a3.pulse_max_turns}")
a4 = mkargs(pulse_change_thr="bad")
vb.apply_settings(a4, {})
chk(a4.pulse_change_thr == 1.0, "非法阈值回退默认")

PY = sys.executable
VB = os.path.join(HERE, "voice_bridge.py")
p = subprocess.run([PY, VB, "--executor", "pulse", "--text", "你好", "--fake-busy", "1", "--no-log",
                    "--wake", "", "--mem", "off", "--announce", "off"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   timeout=90, cwd=HERE)
out = (p.stdout or "") + (p.stderr or "")
chk("[执行器] pulse" in out and "stream.sense" in out, "启动横幅显示 pulse 执行器与能力")
chk(p.returncode == 0, f"pulse 执行器启动冒烟退出 0 (rc={p.returncode})")

print(f"\n--- {passed} pass / {failed} fail")
sys.exit(0 if failed == 0 else 1)
