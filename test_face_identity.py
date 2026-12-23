"""add-face-identity 单测：本地人脸身份（SFace 接口/模型存取/状态机身份/陌生人 guest/问候/锁屏/降级）。

全隔离：不碰真摄像头、不联网、不依赖模型文件——用假 embedder / 假 detector / 假识别器 / 假摄像头 / 隔离目录。
覆盖：
  1. face_id：to_rgb / crop / enroll 原子写+备份+过滤无脸 / identify owner|stranger|unknown /
     阈值边界 / 缺失模型抛 FaceUnavailable / 依赖缺失可捕获 / model_info / ready / CLI json
  2. eyes_watch：PresenceMachine 身份事件（owner_arrive/stranger_arrive/arrive/owner_present/leave）/
     PresenceWatcher identifier 注入、异常降级停用、无脸不调识别 / AmbientContext 身份字段与注入文本
  3. voice_bridge：apply_settings greet/lock_on_away/face_threshold / 横幅 /
     _build_face_identifier 就绪与降级 / _start_watch 传 identifier /
     主人问候（10s 去抖、greet off、陌生人问候） / 离开锁屏（取消、不误锁、0 关闭） /
     stranger 在场时 _run_task 记忆 guest 零注入且不写画像/偏好/L3、任务照常执行 / owner 正常注入
"""
import argparse
import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cabin_memory as cm
import eyes as ey
import eyes_watch as ew
import face_id as fid
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


TMP = tempfile.mkdtemp(prefix="face-identity-test-")
fid.FACE_DIR = os.path.join(TMP, "face")
os.environ.pop("FREEFALL_FACE_DIR", None)
os.environ.pop("FREEFALL_FACE_MODEL", None)


# ============================================================
# 0. 测试夹具
# ============================================================
def make_jpeg(w=200, h=120, color=(120, 130, 140)):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


JPG = make_jpeg()
FRAME = np.full((120, 160, 3), 80, dtype=np.uint8)
BOX = (20, 20, 60, 60)          # 160x120 内 3600/19200=0.1875 ≥1% → present


def det_one(rgb):
    return [BOX]


def det_none(rgb):
    return []


class FakeEmb:
    """假特征提取器：返回固定单位向量（或按 fn 生成）；可记录调用次数。"""

    def __init__(self, vec=None, fn=None):
        self.vec = vec
        self.fn = fn
        self.calls = 0

    def embed(self, face_rgb):
        self.calls += 1
        if self.fn is not None:
            v = np.asarray(self.fn(face_rgb), dtype=np.float32)
        else:
            v = np.asarray(self.vec, dtype=np.float32)
        n = float(np.linalg.norm(v))
        return v / n if n > 1e-8 else v


VA = np.zeros(fid.EMBED_DIM, np.float32)
VA[0] = 1.0
VB = np.zeros(fid.EMBED_DIM, np.float32)
VB[1] = 1.0
VM = np.zeros(fid.EMBED_DIM, np.float32)
VM[0] = 0.6
VM[1] = 0.8         # 与 VA 余弦 = 0.6


# ============================================================
# 1. face_id：解码 / 裁剪 / 注册 / 识别 / 模型信息
# ============================================================
rgb = fid.to_rgb(JPG)
chk(rgb.shape == (120, 200, 3) and rgb.dtype == np.uint8, "to_rgb：JPEG bytes → RGB ndarray")
chk(fid.to_rgb(FRAME).shape == (120, 160, 3), "to_rgb：ndarray 透传")
try:
    fid.to_rgb(b"not an image")
    chk(False, "to_rgb：坏字节应抛 FaceError")
except fid.FaceError:
    chk(True, "to_rgb：坏字节抛 FaceError")
face = fid.crop_face(FRAME, BOX)
chk(face.shape == (fid.FACE_SIZE, fid.FACE_SIZE, 3), "crop_face：裁剪缩放 112x112x3")
chk(fid.detect_faces(FRAME, detector=lambda r: [(0, 0, 10, 10), BOX])[0] == BOX,
    "detect_faces：按面积从大到小排序")

# 注册：3 帧，其中 1 帧无脸（被跳过）
mp = os.path.join(TMP, "m1.npz")
embA = FakeEmb(vec=VA)
_seq = iter([[BOX], [], [BOX]])
res = fid.enroll("owner", [FRAME, FRAME, FRAME], model_path=mp, embedder=embA,
                 detector=lambda r: next(_seq, []))
chk(res["ok"] and res["n"] == 2 and res["skipped"] == 1
    and res["who"] == "owner" and res["threshold"] == fid.DEFAULT_THRESHOLD,
    f"enroll：跳过无脸帧，存 2 条特征（{res}）")
chk(os.path.isfile(mp) and not [f for f in os.listdir(TMP) if ".tmp." in f],
    "enroll：原子写不留临时文件")
chk(fid.model_info(mp)["exists"] is True and fid.model_info(mp)["count"] == 2
    and fid.model_info(mp)["who"] == "owner", "model_info：已注册信息")
chk(fid.model_info(mp)["ready"] is False and "SFace" in fid.model_info(mp)["reason"],
    "model_info：缺 ONNX 模型 → ready=False 并说明原因")

# 再次注册 → 生成备份
r2 = fid.enroll("owner", [FRAME, FRAME], model_path=mp, embedder=embA, detector=det_one,
                threshold=0.45)
chk(r2["n"] == 2 and r2["threshold"] == 0.45
    and os.path.isfile(os.path.join(TMP, fid.BACKUP_NAME)),
    "enroll：重录覆盖并备份 face_model.bak.npz")
chk(abs(fid.model_info(mp)["threshold"] - 0.45) < 1e-5, "enroll：阈值随模型保存")

# 无脸全跳过 → 抛错且不落盘
mp_bad = os.path.join(TMP, "noface.npz")
try:
    fid.enroll("owner", [FRAME, FRAME], model_path=mp_bad, embedder=FakeEmb(vec=VA),
               detector=det_none)
    chk(False, "enroll：全无效应抛 FaceError")
except fid.FaceError:
    chk(not os.path.exists(mp_bad), "enroll：无可用人脸不落盘并抛 FaceError")

# 识别：同人 owner / 异人 stranger / 阈值边界 / 无脸 unknown
ident_same = fid.FaceIdentifier(model_path=mp, embedder=FakeEmb(vec=VA),
                                detector=det_one, threshold=0.32)
who, sc = ident_same.identify(FRAME)
chk(who == "owner" and abs(sc - 1.0) < 1e-4, f"identify：同特征 → owner（{who}, {sc}）")
who2, sc2 = fid.FaceIdentifier(model_path=mp, embedder=FakeEmb(vec=VB),
                               detector=det_one, threshold=0.32).identify(FRAME)
chk(who2 == "stranger" and sc2 < 0.01, f"identify：正交特征 → stranger（{who2}, {sc2}）")
who3, sc3 = fid.FaceIdentifier(model_path=mp, embedder=FakeEmb(vec=VM),
                               detector=det_one, threshold=0.5).identify(FRAME)
chk(who3 == "owner" and abs(sc3 - 0.6) < 1e-4, "identify：0.6 ≥ 阈值 0.5 → owner")
who4, sc4 = fid.FaceIdentifier(model_path=mp, embedder=FakeEmb(vec=VM),
                               detector=det_one, threshold=0.7).identify(FRAME)
chk(who4 == "stranger" and abs(sc4 - 0.6) < 1e-4, "identify：0.6 < 阈值 0.7 → stranger")
who5, sc5 = fid.FaceIdentifier(model_path=mp, embedder=FakeEmb(vec=VA),
                               detector=det_none).identify(FRAME)
chk(who5 == "unknown" and sc5 == 0.0, "identify：无脸 → unknown/0.0")
chk(fid.identify(FRAME, model_path=mp, embedder=FakeEmb(vec=VA), detector=det_one) == ("owner", 1.0),
    "模块级 identify() 便捷入口")

# 模块级 ready / 缺模型 / 缺依赖
chk(fid.ready(mp) is False, "ready()：缺 ONNX 时 False")
dummy_onnx = os.path.join(fid.face_dir(), fid.ONNX_NAME)
os.makedirs(fid.face_dir(), exist_ok=True)
open(dummy_onnx, "wb").write(b"0" * 16)
chk(fid.ready(mp) is True and fid.model_info(mp)["ready"] is True,
    "ready()：模型 + ONNX 文件都在 → True")
try:
    fid.identify(FRAME, model_path=os.path.join(TMP, "missing.npz"), embedder=FakeEmb(vec=VA),
                 detector=det_one)
    chk(False, "identify：未注册应抛 FaceUnavailable")
except fid.FaceUnavailable as e:
    chk("未注册人脸" in str(e), "identify：未注册 → FaceUnavailable（可捕获）")

bad_emb_model = os.path.join(TMP, "m2.npz")
fid.enroll("owner", [FRAME], model_path=bad_emb_model, embedder=FakeEmb(vec=VA), detector=det_one)
sface_missing = fid.SFaceEmbedder(path=os.path.join(TMP, "no_such.onnx"), download=False)
try:
    fid.FaceIdentifier(model_path=bad_emb_model, embedder=sface_missing,
                       detector=det_one).identify(FRAME)
    chk(False, "identify：SFace 模型缺失应抛 FaceUnavailable")
except fid.FaceUnavailable as e:
    chk("SFace 模型缺失" in str(e), "identify：依赖/模型缺失 → FaceUnavailable（可捕获）")


# 假检测器 + 假 embedder 驱动 enroll_cli（不走真摄像头）
class FakeCam:
    def __init__(self, jpg=JPG):
        self.jpg = jpg
        self.calls = 0

    def grab_jpeg(self, max_edge=640):
        self.calls += 1
        return self.jpg


cli_mp = os.path.join(TMP, "cli.npz")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc_res = fid.enroll_cli(who="owner", frames_n=3, camera=FakeCam(), detector=det_one,
                            interval=0.01, timeout=2.0, embedder=FakeEmb(vec=VA),
                            model_path=cli_mp)
chk(rc_res["ok"] and rc_res["n"] == 3 and rc_res["captured"] == 3
    and "已采集 3/3 张" in buf.getvalue(), "enroll_cli：自动采集 3 张 → 注册成功并打印进度")
no_face_res = fid.enroll_cli(who="owner", frames_n=2, camera=FakeCam(), detector=det_none,
                             interval=0.01, timeout=0.15, embedder=FakeEmb(vec=VA),
                             model_path=os.path.join(TMP, "nf.npz"),
                             on_progress=lambda s: None)
chk(no_face_res["ok"] is False and "未检测到人脸" in no_face_res["reason"],
    "enroll_cli：超时无人脸 → 失败说明")


# ============================================================
# 2. eyes_watch：状态机身份事件 / watcher identifier / AmbientContext
# ============================================================
m = ew.PresenceMachine(arrive_frames=2, leave_sec=10.0)
chk(m.feed(True, 1.0, faces=1, face_ratio=0.2, identity="owner", score=0.9) is None,
    "状态机：away 第 1 帧 owner 未达确认")
ev = m.feed(True, 2.0, faces=1, face_ratio=0.2, identity="owner", score=0.9)
chk(ev == "owner_arrive" and m.state == "present", "状态机：连续 2 帧 owner → owner_arrive")
sn = m.snapshot(now=3.0)
chk(sn["identity"] == "owner" and sn["identity_score"] == 0.9, "状态机快照：带 identity/identity_score")
ms = ew.PresenceMachine(arrive_frames=2, leave_sec=10.0)
ms.feed(True, 1.0, identity="stranger", score=0.1)
chk(ms.feed(True, 2.0, identity="stranger", score=0.1) == "stranger_arrive"
    and ms.snapshot()["identity"] == "stranger", "状态机：陌生人 2 帧 → stranger_arrive")
chk(ms.feed(True, 3.0, identity="owner", score=0.8) == "owner_present"
    and ms.snapshot()["identity"] == "owner", "状态机：在场从陌生人变主人 → owner_present")
chk(ms.feed(True, 4.0, identity="owner", score=0.8) is None, "状态机：owner_present 只报一次")
chk(ms.feed(False, 20.0) == "leave" and ms.snapshot()["identity"] == "unknown",
    "状态机：离开 → leave 且身份复位 unknown")
mu = ew.PresenceMachine(arrive_frames=1)
chk(mu.feed(True, 5.0, faces=1, face_ratio=0.2) == "arrive"
    and mu.snapshot()["identity"] == "unknown", "状态机：不传 identity → 旧 arrive 行为（unknown）")
chk(ew.event_line("owner_arrive", {"state": "present", "since": 100.0, "faces": 1})
    .endswith("（owner_arrive，人脸 1，认出主人）"), "event_line：owner_arrive 带认出主人")
chk(ew.event_line("stranger_arrive", {"state": "present", "since": 100.0, "faces": 1})
    .endswith("（stranger_arrive，人脸 1，陌生人）"), "event_line：stranger_arrive 带陌生人")
chk("状态 → away（leave）" in ew.event_line("leave", {"state": "away", "faces": 0, "since": 1000.0}),
    "event_line：leave 旧格式不变")


def make_watcher(faces_seq, ident_fn=None, arrive_frames=1, clock_vals=None, jpg=JPG):
    it = iter(list(faces_seq))
    cv = iter(list(clock_vals or []))

    def det(r):
        try:
            return next(it)
        except StopIteration:
            return []

    now = [10.0]
    w = ew.PresenceWatcher(camera=FakeCam(jpg), detector=det, interval=0.05,
                           arrive_frames=arrive_frames, leave_sec=5.0,
                           clock=lambda: now[0], identifier=ident_fn)
    w._test_now = now
    return w


# watcher：identifier 认出主人 → owner_arrive
calls = []


def ident_owner(jpg_bytes):
    calls.append(1)
    return ("owner", 0.88)


w = make_watcher([[BOX], [BOX]], ident_owner, arrive_frames=2)
hook = []
w.on_event = lambda k, s: hook.append((k, s.get("identity")))
chk(w.run_once() is None and w.run_once() == "owner_arrive", "watcher：2 帧主人 → owner_arrive")
chk(hook == [("owner_arrive", "owner")] and len(calls) == 2, "watcher：on_event 收到 owner_arrive/owner")
sn = w.snapshot()
chk(sn["identity"] == "owner" and sn["identify_on"] is True and sn["identify_error"] == ""
    and sn["events"][-1]["kind"] == "owner_arrive" and sn["events"][-1]["identity"] == "owner",
    "watcher 快照：identity/identify_on/events 带身份")

# watcher：陌生人
w_s = make_watcher([[BOX]], ident_fn=lambda jpg: ("stranger", 0.12), arrive_frames=1)
chk(w_s.run_once() == "stranger_arrive" and w_s.snapshot()["identity"] == "stranger"
    and w_s.snapshot()["identity_score"] == 0.12, "watcher：陌生人 → stranger_arrive")

# watcher：无脸不调用识别
nc = []


def ident_count(jpg):
    nc.append(1)
    return ("owner", 0.9)


w_nf = make_watcher([[]], ident_count, arrive_frames=1)
chk(w_nf.run_once() is None and len(nc) == 0 and w_nf.snapshot()["identity"] == "unknown",
    "watcher：无人脸不调用识别")

# watcher：identifier 抛 FaceUnavailable → 降级 unknown、停用识别、不崩
ec = []


def ident_boom(jpg):
    ec.append(1)
    raise fid.FaceUnavailable("未注册人脸")


w_err = make_watcher([[BOX], [BOX]], ident_boom, arrive_frames=1)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    ev1 = w_err.run_once()
    ev2 = w_err.run_once()
sn_e = w_err.snapshot()
chk(ev1 == "arrive" and ev2 is None and len(ec) == 1
    and sn_e["identity"] == "unknown" and sn_e["identify_on"] is False
    and "未注册人脸" in sn_e["identify_error"] and "降级仅在场检测" in buf.getvalue(),
    "watcher：递归识别异常 → 降级 unknown/停用识别/不崩不刷错")

# watcher：无 identifier → 旧行为
w_plain = make_watcher([[BOX]], ident_fn=None, arrive_frames=1)
chk(w_plain.run_once() == "arrive" and w_plain.snapshot()["identity"] == "unknown",
    "watcher：无 identifier → 旧 arrive 行为")

# AmbientContext：主人 / 陌生人 / owner_present / 离开
w_o = make_watcher([[BOX], [BOX]], ident_owner, arrive_frames=2, clock_vals=None)
ctx_o = ew.AmbientContext(clock=lambda: 100.0)
ctx_o.attach_watcher(w_o)
w_o.run_once()
w_o.run_once()
txt_o = ctx_o.environment_text(now=100.0)
chk("已认出主人" in txt_o and "认出主人回到电脑前" in txt_o and "陌生人" not in txt_o,
    f"AmbientContext：主人在场 → 文本含已认出主人/状态变化（{txt_o[:80]}）")
chk(ctx_o.identity_now() == "owner" and ctx_o.is_stranger() is False, "AmbientContext：identity_now=owner")

w_st = make_watcher([[BOX]], ident_fn=lambda jpg: ("stranger", 0.1), arrive_frames=1)
ctx_s = ew.AmbientContext(clock=lambda: 100.0)
ctx_s.attach_watcher(w_st)
w_st.run_once()
txt_s = ctx_s.environment_text(now=100.0)
chk("陌生人" in txt_s and "guest" in txt_s and "状态变化" in txt_s,
    "AmbientContext：陌生人 → 文本标注 guest 不读记忆不问候")
chk(ctx_s.identity_now() == "stranger" and ctx_s.is_stranger() is True,
    "AmbientContext：is_stranger() True")

w_op = make_watcher([[BOX], [BOX]], ident_fn=None, arrive_frames=1)
seq = iter([("stranger", 0.1), ("owner", 0.9)])
w_op.identifier = lambda jpg: next(seq)
ctx_op = ew.AmbientContext(clock=lambda: 100.0)
ctx_op.attach_watcher(w_op)
w_op.run_once()
w_op.run_once()
txt_op = ctx_op.environment_text(now=100.0)
chk("认出主人" in txt_op and ctx_op.identity_now() == "owner", "AmbientContext：owner_present 文本/身份")

w_away = make_watcher([[]], ident_fn=None, arrive_frames=1, clock_vals=None)
w_away.clock = lambda: 50.0
w_away.machine.last_seen = 10.0
w_away.run_once()
ctx_a = ew.AmbientContext(clock=lambda: 50.0)
ctx_a.attach_watcher(w_away)
chk(ctx_a.identity_now() == "unknown" and ctx_a.is_stranger() is False,
    "AmbientContext：非在场 → identity unknown / 非陌生人")


# ============================================================
# 3. voice_bridge：配置 / 降级 / 问候 / 锁屏 / guest 记忆
# ============================================================
class AnyArgs:
    def __init__(self, **kw):
        self.__dict__.update(kw)

    def __getattr__(self, name):
        return None


a0 = AnyArgs()
eff0 = vb.apply_settings(a0, {})
chk(a0.greet == "off" and eff0.get("greet") == "off", "配置：greet 默认 off")
chk(a0.lock_on_away == 0.0 and eff0.get("lock_on_away") == 0.0, "配置：lock_on_away 默认 0（关）")
chk(abs(a0.face_threshold - fid.DEFAULT_THRESHOLD) < 1e-6
    and abs(eff0.get("face_threshold") - fid.DEFAULT_THRESHOLD) < 1e-6,
    "配置：face_threshold 默认 0.32")
a1 = AnyArgs(greet="on", lock_on_away=30, face_threshold=0.5)
vb.apply_settings(a1, {})
chk(a1.greet == "on" and a1.lock_on_away == 30.0 and abs(a1.face_threshold - 0.5) < 1e-6,
    "配置：CLI 显式 greet=on / lock_on_away=30 / face_threshold=0.5")
a2 = AnyArgs()
vb.apply_settings(a2, {"greet": "on", "lock_on_away": 45, "face_threshold": 0.4})
chk(a2.greet == "on" and a2.lock_on_away == 45.0 and abs(a2.face_threshold - 0.4) < 1e-6,
    "配置：bridge.toml 提供 greet/lock_on_away/face_threshold")
a3 = AnyArgs(greet="off", lock_on_away=0)
vb.apply_settings(a3, {"greet": "on", "lock_on_away": 45})
chk(a3.greet == "off" and a3.lock_on_away == 0.0, "配置：CLI 覆盖 toml")
a4 = AnyArgs(lock_on_away="bad", face_threshold="bad", greet="嗯")
vb.apply_settings(a4, {})
chk(a4.lock_on_away == 0.0 and abs(a4.face_threshold - fid.DEFAULT_THRESHOLD) < 1e-6
    and a4.greet == "off", "配置：非法值回退默认")
a5 = AnyArgs(lock_on_away=-5, face_threshold=9)
vb.apply_settings(a5, {})
chk(a5.lock_on_away == 0.0 and a5.face_threshold == 1.0, "配置：越界钳制（负→0 / >1→1）")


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
    tts_interrupt = "on"
    barge_in = "on"
    eyes = "off"
    eyes_camera = 0
    trace_file = None
    watch = "off"
    watch_interval = 2.0
    watch_leave_sec = 12.0
    watch_arrive_frames = 2
    eyes_context = "auto"
    greet = "off"
    lock_on_away = 0.0
    face_threshold = fid.DEFAULT_THRESHOLD


# 3.1 人脸识别构建：未就绪降级 / 就绪启用
saved_mi = fid.model_info
saved_fi = fid.FaceIdentifier
try:
    fid.model_info = lambda *a, **k: {"ready": False, "reason": "未注册人脸（python eyes.py enroll-face）"}
    b = vb.Bridge(BArgs())
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ident = b._build_face_identifier()
    chk(ident is None and "人脸识别未启用" in buf.getvalue() and "未注册人脸" in buf.getvalue(),
        "_build_face_identifier：模型未注册 → None 并打印降级")

    fid.model_info = lambda *a, **k: {"ready": True, "who": "owner", "count": 5, "threshold": 0.32}
    fid.FaceIdentifier = lambda threshold=None: AnyArgs(threshold=threshold,
                                                        identify=lambda jpg: ("owner", 0.9))
    b2 = vb.Bridge(BArgs())
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ident2 = b2._build_face_identifier()
    chk(callable(ident2) and "人脸识别已启用" in buf.getvalue() and "5 条特征" in buf.getvalue()
        and ident2(JPG) == ("owner", 0.9), "_build_face_identifier：就绪 → 返回 identify 可调用")

    fid.model_info = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    b3 = vb.Bridge(BArgs())
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ident3 = b3._build_face_identifier()
    chk(ident3 is None and "初始化失败" in buf.getvalue(), "_build_face_identifier：异常 → 降级 None")
finally:
    fid.model_info = saved_mi
    fid.FaceIdentifier = saved_fi

# 3.2 _start_watch 把 identifier / on_event 传下去
saved_pw = ew.PresenceWatcher


class FakePW:
    last = None

    def __init__(self, **kw):
        self.kw = kw
        self.started = False
        FakePW.last = self

    def start(self):
        self.started = True
        return True

    def stop(self, timeout=2.0):
        return True

    def snapshot(self, now=None):
        return {"state": "away", "available": True, "identity": "unknown"}


ew.PresenceWatcher = FakePW
try:
    fid.model_info = lambda *a, **k: {"ready": False, "reason": "未注册人脸"}
    b = vb.Bridge(BArgs())
    b.args.watch = "on"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        okw = b._start_watch()
    chk(okw is True and FakePW.last.kw.get("identifier") is None
        and callable(FakePW.last.kw.get("on_event")) and FakePW.last.kw.get("on_event") == b._on_presence_event
        and b._identifier is None, "_start_watch：无模型 → identifier=None 仍启动监测（旧行为）")
    b._stop_watch()
finally:
    ew.PresenceWatcher = saved_pw
    fid.model_info = saved_mi

# 3.3 主人问候：仅 greet on、10s 去抖、陌生人/离开不问候、忙时只打印
b = vb.Bridge(BArgs())
b.args.greet = "on"
spoken = []


async def fake_announce(trace, text, sentence_iter=None):
    spoken.append(text)


b._announce = fake_announce


async def _greet_flow():
    b._last_greet_ts = 0.0
    b._greet_count = 0
    t0 = time.time()
    b._on_presence_event("owner_arrive", {"state": "present", "since": t0, "faces": 1})
    await asyncio.sleep(0.05)
    n1 = len(spoken)
    b._on_presence_event("owner_arrive", {"state": "present", "since": t0 + 1, "faces": 1})
    await asyncio.sleep(0.05)
    n2 = len(spoken)
    b._last_greet_ts -= (vb.GREET_DEBOUNCE_SEC + 1.0)
    b._on_presence_event("owner_present", {"state": "present", "since": t0 + 20, "faces": 1})
    await asyncio.sleep(0.05)
    n3 = len(spoken)
    return n1, n2, n3


n1, n2, n3 = asyncio.run(_greet_flow())
chk(n1 == 1 and spoken and spoken[0].startswith("欢迎回来，") and "现在是" in spoken[0],
    f"问候：owner_arrive → 播报欢迎回来+时段+时间（{spoken[:1]}）")
chk(n2 == 1, "问候：10s 内不重复问候")
chk(n3 == 2 and b._greet_count == 2, "问候：超过 10s 再次问候（owner_present 也问候）")
spoken.clear()
b._last_greet_ts = 0.0
b._greet_count = 0


async def _no_greet_flow():
    b._on_presence_event("stranger_arrive", {"state": "present", "since": time.time(), "faces": 1})
    b.args.greet = "off"
    b._on_presence_event("owner_arrive", {"state": "present", "since": time.time() + 1, "faces": 1})
    await asyncio.sleep(0.05)
    return len(spoken)


chk(asyncio.run(_no_greet_flow()) == 0 and b._greet_count == 0,
    "问候：陌生人到达不问候；greet off 不问候")
b.args.greet = "on"
b._last_greet_ts = 0.0
b.busy = True
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rbusy = b._maybe_greet()
    asyncio.run(asyncio.sleep(0.02))
chk(rbusy is True and "仅打印不播报" in buf.getvalue() and not spoken,
    "问候：忙时只打印不抢音频")
b.busy = False

# 3.4 离开锁屏：取消 / 触发 / 0 关闭 / stop 取消
b = vb.Bridge(BArgs())
allowed = []
b._lock_fn = lambda: allowed.append(time.time())
b.args.lock_on_away = 0.0
chk(b._schedule_lock() is False and b._lock_timer is None, "锁屏：lock_on_away=0 → 不启动")
b.args.lock_on_away = 0.25
b._on_presence_event("leave", {"state": "away", "since": time.time(), "faces": 0})
chk(b._lock_timer is not None and b._lock_timer.is_alive(), "锁屏：leave → 启动倒计时线程")
b._on_presence_event("owner_arrive", {"state": "present", "since": time.time(), "faces": 1})
time.sleep(0.4)
chk(not allowed and b._lock_timer is None, "锁屏：主人回来 → 取消倒计时，不误锁")
b.args.greet = "off"
b.args.lock_on_away = 0.12
b._on_presence_event("leave", {"state": "away", "since": time.time(), "faces": 0})
deadline = time.time() + 1.5
while not allowed and time.time() < deadline:
    time.sleep(0.03)
chk(len(allowed) == 1 and b._lock_count == 1, "锁屏：离开超过 lock_on_away → 调锁屏一次")
b.args.lock_on_away = 5.0
b._on_presence_event("leave", {"state": "away", "since": time.time(), "faces": 0})
b._stop_watch()
time.sleep(0.15)
chk(len(allowed) == 1 and b._lock_timer is None, "锁屏：_stop_watch 取消未到期倒计时")

# 3.5 stranger 在场 → _run_task 记忆 guest 零注入、不写画像/偏好/L3；任务照常执行
saved = (vb.mem_build, vb.mem_try_remember, vb.mem_profile_remember, vb.mem_record_task)
saved_make_cam = ew.make_camera
saved_analyze = ew.analyze_frame
try:
    # 用真 AmbientContext + 假 watcher（陌生人在场）
    w_st2 = make_watcher([[BOX], [BOX]], ident_fn=lambda jpg: ("stranger", 0.1), arrive_frames=1)
    ctx_s2 = ew.AmbientContext()
    ctx_s2.attach_watcher(w_st2)
    w_st2.run_once()

    calls_log = []

    def boom(*a, **k):
        raise AssertionError("陌生人在场不应写画像/偏好/L3：%r" % (a[:1],))

    def fake_build(text, mode="auto", identity="owner"):
        calls_log.append(("build", text, mode, identity))
        return "", {"count": 0, "desc": "非主人·零注入"}

    vb.mem_build = fake_build
    vb.mem_try_remember = boom
    vb.mem_profile_remember = boom
    vb.mem_record_task = boom

    b = vb.Bridge(BArgs())
    b.args.mem = "auto"
    b.args.eyes_context = "on"
    b.ambient = ctx_s2
    cap = []
    b.execute = lambda t: (cap.append(t) or 0)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        asyncio.run(b.on_sentence("电脑，打开记事本", "文字"))
    out = buf.getvalue()
    t = b.harness.turns[-1]
    chk(len(cap) == 1 and cap[0].split("[本次任务]")[-1].strip() == "打开记事本",
        "guest：任务照常执行")
    chk(cap and "[主人]" not in cap[0] and "[相关记忆]" not in cap[0] and "[记忆·" not in cap[0],
        "guest：任务注入不含 [主人]/[相关记忆]")
    chk(any(x[0] == "build" and x[3] == "guest" for x in calls_log),
        "guest：mem_build 以 identity=guest 调用（零注入）")
    chk("按 guest" in out and "陌生人在场·guest" in str(t.to_dict()) and t.outcome == "任务成功",
        "guest：打印 guest 提示 + trace memory 记陌生人在场·guest + 任务成功")
    chk("[画像]" not in out and "[记忆] 已记住偏好" not in out, "guest：不写画像/偏好/L3")

    # 主人身份（watcher 换成 owner）→ 正常注入 [主人]，mem_build identity=owner
    seq = iter([("owner", 0.9)])
    w_st2.identifier = lambda jpg: next(seq)
    w_st2.run_once()   # present: stranger → owner → owner_present，identity=owner
    chk(ctx_s2.identity_now() == "owner", "测试前提：watcher 切换为主人")

    calls_log.clear()

    def fake_build_owner(text, mode="auto", identity="owner"):
        calls_log.append(("build", text, mode, identity))
        return "[主人] 称呼：super", {"count": 1, "desc": "画像+座舱0", "profile": 1}

    vb.mem_build = fake_build_owner
    vb.mem_try_remember = lambda utt: None
    vb.mem_profile_remember = lambda utt: None
    vb.mem_record_task = lambda *a, **k: True

    cap2 = []
    b2 = vb.Bridge(BArgs())
    b2.args.mem = "auto"
    b2.args.eyes_context = "on"
    b2.ambient = ctx_s2
    b2.execute = lambda t: (cap2.append(t) or 0)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        asyncio.run(b2.on_sentence("电脑，我是谁", "文字"))
    out2 = buf.getvalue()
    chk(len(cap2) == 1 and "[主人] 称呼：super" in cap2[0]
        and cap2[0].index("[主人]") < cap2[0].index("[本次任务]"),
        "owner：正常注入 [主人] 画像在 [本次任务] 前")
    chk(any(x[0] == "build" and x[3] == "owner" for x in calls_log)
        and "已认出主人" in cap2[0] and "按 guest" not in out2,
        "owner：mem_build identity=owner，环境文本标明已认出主人")
finally:
    vb.mem_build, vb.mem_try_remember, vb.mem_profile_remember, vb.mem_record_task = saved
    ew.make_camera = saved_make_cam
    ew.analyze_frame = saved_analyze

# 3.6 横幅：watch on 时显示身份/问候/锁屏口径
b = vb.Bridge(BArgs())
b.args.watch = "on"
b.args.greet = "on"
b.args.lock_on_away = 120.0
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    b._print_runtime_banner()
outb = buf.getvalue()
chk("[身份] 人脸识别：" in outb and "陌生人按 guest" in outb
    and "主人回来问候=开" in outb and "离开锁屏=120s" in outb,
    f"横幅：watch on 显示身份/guest/问候/锁屏（{outb.splitlines()[-1][:70] if outb.splitlines() else ''}）")
b2 = vb.Bridge(BArgs())
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    b2._print_runtime_banner()
chk("[身份] 人脸识别：" not in buf.getvalue(), "横幅：watch 关时不显示身份行")


print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
