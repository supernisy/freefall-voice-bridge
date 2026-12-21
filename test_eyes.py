"""add-eyes-ambient-vision 单测：眼睛（摄像头看人 / 看页面）。

全隔离：不碰真摄像头、不联网——注入假摄像头 / 假 detector / 假屏幕 / 假 post / 假视觉函数。
覆盖：触发词正负例、本地在场阈值、视觉请求体与响应解析、look 组合与降级、CLI、语音桥集成
（--eyes on 走眼睛且不碰记忆；--eyes off 走原链路）。
"""
import argparse
import asyncio
import contextlib
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from PIL import Image

import eyes as ey
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


def make_jpeg(w=200, h=120, color=(120, 130, 140)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


JPG = make_jpeg()
JPG2 = make_jpeg(320, 180, (200, 180, 20))


class FakeCam:
    def __init__(self, jpg=JPG, fail=None):
        self.jpg = jpg
        self.fail = fail
        self.calls = []

    def grab_jpeg(self, max_edge=640):
        self.calls.append(max_edge)
        if self.fail:
            raise ey.EyesUnavailable(self.fail)
        return self.jpg


# ---------- 1. 触发词 ----------
for t in ("看看我", "看看屏幕", "看看画面", "看看周围", "用眼睛看一下", "眼睛看看",
          "看看我在不在", "看看我现在在干嘛", "看看我这边", "你看到我了吗", "你看得见我吗",
          "你在看什么", "你看到了什么", "眼睛，看一下屏幕", "帮我看看屏幕", "看看屏幕上是什么"):
    chk(ey.is_eyes_request(t), f"触发词命中：{t}")
for t in ("打开记事本", "看看我的文件", "眼睛疼", "眼睛不舒服", "", "看看", "停止", "电脑"):
    chk(not ey.is_eyes_request(t), f"非触发词不误触：{t or '(空)'}")
chk(ey.is_eyes_request("  看看 我。 "), "带空格/标点也命中")

# ---------- 2. 本地在场检测 analyze_frame ----------
p = ey.analyze_frame(JPG, detector=lambda rgb: [(10, 10, 100, 80)])
chk(p["width"] == 200 and p["height"] == 120 and p["faces"] == 1, "analyze_frame 尺寸/人脸数")
chk(abs(p["face_ratio"] - round(8000 / 24000, 4)) < 1e-4 and p["present"] is True,
    f"人脸占比 33.3% → 在场（{p['face_ratio']}）")

p0 = ey.analyze_frame(JPG, detector=lambda rgb: [])
chk(p0["faces"] == 0 and p0["face_ratio"] == 0.0 and p0["present"] is False, "无人脸 → 不在场")

ps = ey.analyze_frame(JPG, detector=lambda rgb: [(0, 0, 10, 10)])
chk(ps["faces"] == 1 and ps["present"] is False, "人脸过小（<1%）→ faces=1 但 present=False")
chk(ey.analyze_frame(JPG, detector=lambda rgb: [(0, 0, 10, 10)], min_ratio=0.001)["present"] is True,
    "min_ratio 可调：0.001 时小脸也算在场")
chk("未见人脸" in ey.presence_summary(p0), "摘要：无人脸")
chk("在场" in ey.presence_summary(p) and "1 张人脸" in ey.presence_summary(p), "摘要：在场")
chk("无结果" in ey.presence_summary(None), "摘要：None")

try:
    ey.analyze_frame(b"not a jpeg", detector=lambda rgb: [])
    chk(False, "非法 JPEG 应抛 EyesError")
except ey.EyesError as e:
    chk("解码失败" in str(e), "非法 JPEG → EyesError(解码失败)")

try:
    ey.analyze_frame(JPG, detector=lambda rgb: (_ for _ in ()).throw(ey.EyesUnavailable("opencv 缺失")))
    chk(False, "detector 异常应透传")
except ey.EyesUnavailable as e:
    chk("opencv" in str(e), "detector 异常透传 EyesUnavailable")

# ---------- 3. 视觉请求体与 FAQ ----------
payload = ey.build_vision_payload("看看我在不在", [JPG, JPG2], model="qwen-test")
content = payload["messages"][0]["content"]
chk(payload["model"] == "qwen-test" and payload["messages"][0]["role"] == "user", "payload 模型/角色")
chk(len(content) == 3 and content[0]["type"] == "image_url" and content[1]["type"] == "image_url"
    and content[2]["type"] == "text", "content = 2 image_url + text")
u0 = content[0]["image_url"]["url"]
chk(u0.startswith("data:image/jpeg;base64,") and
    u0.split(",", 1)[1] == __import__("base64").b64encode(JPG).decode(), "图像 data URL 编码正确")
chk(content[2]["text"] == "看看我在不在", "问题文本在最后")
chk(ey.build_vision_payload("q", [JPG])["model"] == ey.vision_model(), "默认模型复用 planner 配置")

seen_req = {}


def fake_post(url, body, headers, timeout):
    seen_req.update(url=url, body=body, headers=headers, timeout=timeout)
    return {"choices": [{"message": {"content": "  你在电脑前，屏幕是记事本  "}}]}


ans = ey.ask_vision("问题", [JPG, JPG2], model="m1", base_url="http://gw/v1/",
                    api_key="sk-test", timeout=7, post=fake_post)
chk(ans == "你在电脑前，屏幕是记事本", "ask_vision 解析回答并 strip")
chk(seen_req["url"] == "http://gw/v1/chat/completions", "base_url 去尾斜杠 + /chat/completions")
chk(seen_req["headers"].get("Authorization") == "Bearer sk-test", "Authorization 头")
chk(seen_req["timeout"] == 7 and seen_req["body"]["model"] == "m1", "透传 model/timeout")


def fake_post_list(url, body, headers, timeout):
    return {"choices": [{"message": {"content": [{"type": "text", "text": "甲"},
                                                {"type": "text", "text": "乙"}]}}]}


chk(ey.ask_vision("q", [JPG], post=fake_post_list) == "甲乙", "content 分段列表拼接")


def fake_post_err(url, body, headers, timeout):
    raise ConnectionError("网络不可达")


try:
    ey.ask_vision("q", [JPG], post=fake_post_err)
    chk(False, "post 异常 → EyesError")
except ey.EyesError as e:
    chk("视觉问答请求失败" in str(e), "post 异常 → EyesError")

try:
    ey.ask_vision("q", [JPG], post=lambda *a: {"choices": []})
    chk(False, "返回格式异常 → EyesError")
except ey.EyesError as e:
    chk("格式异常" in str(e), "返回格式异常 → EyesError")

try:
    ey.ask_vision("q", [JPG], post=lambda *a: {"choices": [{"message": {"content": "  "}}]})
    chk(False, "空回答 → EyesError")
except ey.EyesError as e:
    chk("空回答" in str(e), "空回答 → EyesError")

# ---------- 4. look() 组合与降级 ----------
seen_vision = {}


def fake_vision(q, frames):
    seen_vision["q"] = q
    seen_vision["frames"] = list(frames)
    return "我看到你了"


res = ey.look("看看我", camera=FakeCam(), screen=True, detector=lambda rgb: [(10, 10, 80, 60)],
              screen_grabber=JPG2 and (lambda: Image.new("RGB", (320, 180), (1, 2, 3))),
              vision=fake_vision)
chk(res["ok"] and res["answer"] == "我看到你了", "look：成功返回回答")
chk(res["frames"] == ["camera", "screen"], "look：frames 顺序 [camera, screen]")
chk(res["presence"] and res["presence"]["faces"] == 1 and res["presence"]["present"], "look：含在场结果")
chk(seen_vision["frames"][0] == JPG and len(seen_vision["frames"]) == 2, "look：摄像头帧在前 + 屏幕帧")
chk("屏幕截图" in seen_vision["q"] and "看看我" in seen_vision["q"], "look：问题含屏幕字样与用户原话")

# 摄像头坏 → 只看屏幕继续问
seen_vision.clear()
r2 = ey.look("看看屏幕", camera=FakeCam(fail="打不开摄像头 0"), screen=True,
             screen_grabber=lambda: Image.new("RGB", (64, 48), (9, 9, 9)),
             detector=lambda rgb: [], vision=fake_vision)
chk(r2["ok"] and r2["frames"] == ["screen"] and "camera" in r2["errors"],
    "摄像头坏 → 仅屏幕继续问（errors.camera 记录）")
chk(len(seen_vision["frames"]) == 1 and "屏幕截图" in seen_vision["q"], "单帧时问题措辞为屏幕截图")

# 屏幕坏 → 仅摄像头
r3 = ey.look("看看我", camera=FakeCam(), screen=True, detector=lambda rgb: [(10, 10, 60, 60)],
             screen_grabber=lambda: (_ for _ in ()).throw(RuntimeError("截屏失败")),
             vision=fake_vision)
chk(r3["ok"] and r3["frames"] == ["camera"] and "screen" in r3["errors"],
    "屏幕坏 → 仅摄像头继续问（errors.screen 记录）")

# 都没取到 → ok False
r4 = ey.look("看看我", camera=FakeCam(fail="无摄像头"), screen=False, vision=fake_vision)
chk(r4["ok"] is False and r4["frames"] == [] and "all" in r4["errors"], "双无画面 → ok=False")

# 视觉问答失败 → ok False + errors.vision
r5 = ey.look("看看我", camera=FakeCam(), screen=False,
             vision=lambda q, f: (_ for _ in ()).throw(RuntimeError("网关 401")))
chk(r5["ok"] is False and "vision" in r5["errors"] and r5["frames"] == ["camera"],
    "视觉失败 → ok=False + errors.vision")

# 人脸检测失败不阻断问答
r6 = ey.look("看看我", camera=FakeCam(), screen=False,
             detector=lambda rgb: (_ for _ in ()).throw(RuntimeError("检测崩")),
             vision=lambda q, f: "仍然回答")
chk(r6["ok"] and r6["presence"] is None and "presence" in r6["errors"],
    "人脸检测失败 → presence=None 不阻断问答")

# no-screen
r7 = ey.look("看看我", camera=FakeCam(), screen=False, detector=lambda rgb: [(1, 1, 50, 50)],
             vision=fake_vision)
chk(r7["ok"] and r7["frames"] == ["camera"] and "屏幕截图" not in seen_vision["q"],
    "screen=False：只抓摄像头且问题不提屏幕")

# ---------- 5. CLI ----------
_saved = (ey.make_camera, ey.default_face_detector, ey.ask_vision)
captured = {}


def fake_ask(q, images, **kw):
    captured["ask"] = (q, list(images), kw)
    return "CLI 回答"


ey.make_camera = lambda idx=0: FakeCam()
ey.default_face_detector = lambda rgb: [(10, 10, 90, 70)]
ey.ask_vision = fake_ask

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc_check = ey.main(["check", "--json"])
cj = json.loads(buf.getvalue())
chk(rc_check == 0 and cj["opencv"] and cj["frame"]["faces"] == 1 and cj["frame"]["present"],
    "CLI check --json：摄像头/在场结果与退出码 0")

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc_look = ey.main(["look", "--no-screen", "--json", "--question", "看看我"])
lj = json.loads(buf.getvalue())
chk(rc_look == 0 and lj["ok"] and lj["answer"] == "CLI 回答" and lj["frames"] == ["camera"],
    "CLI look --json：成功输出 JSON 与退出码 0")
chk("答案" not in lj and "question" not in lj, "CLI --json 不含内部问题串")

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc_empty = ey.main([])
chk(rc_empty == 2 and "usage" in buf.getvalue().lower(), "CLI 无子命令 → 退出码 2")

# CLI 失败路径：摄像头坏 + 不看屏幕
ey.make_camera = lambda idx=0: FakeCam(fail="无摄像头")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc_fail = ey.main(["look", "--no-screen", "--json"])
fj = json.loads(buf.getvalue())
chk(rc_fail == 1 and fj["ok"] is False and "camera" in fj["errors"], "CLI look 全失败 → 退出码 1")

ey.make_camera, ey.default_face_detector, ey.ask_vision = _saved

# ---------- 6. 配置 apply_settings：eyes / eyes_camera ----------
class A:
    def __init__(self, **kw):
        self.wake = kw.get("wake")
        self.followup_sec = kw.get("followup_sec")
        self.wake_join_sec = kw.get("wake_join_sec")
        self.stop_words = kw.get("stop_words")
        self.vad_thr = kw.get("vad_thr")
        self.eyes = kw.get("eyes")
        self.eyes_camera = kw.get("eyes_camera")


saved_g = (vb.FOLLOWUP_SEC, vb.WAKE_JOIN_SEC, set(vb.STOP_WORDS), vb.VAD_THR)
a = A()
eff = vb.apply_settings(a, {})
chk(eff["eyes"] == "off" and a.eyes == "off" and eff["eyes_camera"] == 0, "眼睛默认 off / 摄像头 0")
eff = vb.apply_settings(A(), {"eyes": "on", "eyes_camera": 2})
chk(eff["eyes"] == "on" and eff["eyes_camera"] == 2, "bridge.toml eyes=on / eyes_camera=2")
eff = vb.apply_settings(A(eyes="off", eyes_camera=1), {"eyes": "on", "eyes_camera": 2})
chk(eff["eyes"] == "off" and eff["eyes_camera"] == 1, "CLI 覆盖 bridge.toml")
eff = vb.apply_settings(A(), {"eyes": "maybe", "eyes_camera": "oops"})
chk(eff["eyes"] == "off" and eff["eyes_camera"] == 0, "非法值回落默认（off / 0）")
vb.FOLLOWUP_SEC, vb.WAKE_JOIN_SEC, vb.STOP_WORDS, vb.VAD_THR = saved_g

# ---------- 7. 语音桥集成 ----------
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
    workmem = "on"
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
    tts_interrupt = "on"
    barge_in = "on"
    eyes = "on"
    eyes_camera = 0
    trace_file = None


def boom(*a, **kw):
    raise AssertionError("眼睛分支不应调用记忆：%r" % (a[:1],))


saved_vb = (vb.eyes_mod.look, vb.mem_build, vb.mem_try_remember, vb.mem_record_task)
seen_look = {}


def fake_look(text, **kw):
    seen_look["text"] = text
    seen_look["kw"] = kw
    return {"ok": True, "answer": "屏幕是记事本", "presence": {"present": True, "faces": 1,
            "face_ratio": 0.12, "face_boxes": []}, "errors": {},
            "frames": ["camera", "screen"], "ms": 12.0}


vb.eyes_mod.look = fake_look
vb.mem_build = boom
vb.mem_try_remember = boom
vb.mem_record_task = boom

b1 = vb.Bridge(BArgs())
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b1.on_sentence("电脑，看看我", "文字"))
out1 = buf.getvalue()
chk(seen_look.get("text") == "看看我", "眼睛分支拿到清理后的指令「看看我」")
chk(seen_look.get("kw", {}).get("screen") is True and len(seen_look["kw"].get("frames", [])) == 0,
    "眼睛分支参数：screen=True 且注入摄像头")
chk("[眼睛] 本地人脸检测：1 张人脸" in out1 and "在场" in out1, "打印本地在场摘要")
chk("[眼睛] 回答：屏幕是记事本" in out1, "打印眼睛回答")
chk("[播报] 眼睛看到：屏幕是记事本" in out1, "播报眼睛回答")
t1 = b1.harness.turns[-1]
chk(t1.outcome == "眼睛观察", f"trace outcome=眼睛观察（{t1.outcome}）")
hs = [s for s in t1.spans if s.name == "hand"]
chk(bool(hs) and hs[-1].note.startswith("眼睛观察(camera+screen)"), "hand 段 note=眼睛观察(camera+screen)")
bs = [s for s in t1.spans if s.name == "broadcast"]
chk(bool(bs) and "眼睛看到" in (bs[-1].note or ""), "broadcast 段有播报文本")
chk(not any(s.name == "memory" for s in t1.spans), "眼睛分支没有记忆段（跳过召回）")
chk(len(b1.workmem.recent()) == 0, "眼睛分支不写会话工作记忆")
chk(b1.last_end > 0, "眼睛观察后打开跟进窗口")

# 眼睛失败：ok False → 眼睛不可用 + 播报失败原因
vb.eyes_mod.look = lambda text, **kw: {"ok": False, "answer": "", "presence": None,
                                       "errors": {"vision": "网关无 key"}, "frames": ["camera"], "ms": 5}
b2 = vb.Bridge(BArgs())
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b2.on_sentence("电脑，看看屏幕", "文字"))
out2 = buf.getvalue()
chk("眼睛没看成：网关无 key" in out2 and "[播报] 眼睛没看成：网关无 key" in out2, "眼睛失败打印并播报原因")
chk(b2.harness.turns[-1].outcome == "眼睛不可用", "trace outcome=眼睛不可用")

# 触发词不命中：走原任务链路（假任务），眼睛不被调用
calls = {"look": 0}


def fake_look_count(text, **kw):
    calls["look"] += 1
    return fake_look(text, **kw)


vb.eyes_mod.look = fake_look_count
vb.mem_build = lambda *a, **kw: ("", {"count": 0, "desc": "off"})
vb.mem_try_remember = lambda *a, **kw: None
vb.mem_record_task = lambda *a, **kw: True
b3 = vb.Bridge(BArgs())
b3.args.fake_busy = 1
b3.args.mem = "off"
b3.args.workmem = "off"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b3.on_sentence("电脑，打开记事本", "文字"))
chk(calls["look"] == 0 and b3.harness.turns[-1].outcome == "任务成功",
    "非观察指令（打开记事本）→ 走原链路，眼睛不调用")

# --eyes off：即使是「看看我」也走原链路
seen_look.clear()
b4 = vb.Bridge(BArgs())
b4.args.eyes = "off"
b4.args.fake_busy = 1
b4.args.mem = "off"
b4.args.workmem = "off"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b4.on_sentence("电脑，看看我", "文字"))
chk(not seen_look and b4.harness.turns[-1].outcome == "任务成功",
    "eyes=off：「看看我」走普通任务，不调眼睛")

vb.eyes_mod.look, vb.mem_build, vb.mem_try_remember, vb.mem_record_task = saved_vb

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
