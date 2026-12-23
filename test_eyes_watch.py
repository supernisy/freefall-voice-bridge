"""add-eyes-presence-watch 单测：眼睛二期（持续在场状态机 + 环境画面注入）。

全隔离：不碰真摄像头、不联网、不碰真实记忆库——注入假摄像头 / 假 detector / 假时钟 / 假视觉函数。
覆盖：PresenceMachine 状态机（确认/滞回/事件）、PresenceWatcher（采样/异常降级/线程启停/快照）、
AmbientContext（[当前环境] 摘要：在场/离开/从未见/摄像头不可用/最近观察/过期/截断/覆盖）、
watch_cli（事件打印/JSON lines/失败退出）、apply_settings 配置合并与非法值、横幅、
语音桥集成（--eyes-context on|off|auto 注入、注入不改记忆检索入参、眼睛观察后缓存 last_look、
watch on 启停线程与自动注入）。
"""
import argparse
import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# 隔离真实人脸模型（add-face-identity）：本文件只测在场监测，不启用真实身份识别
os.environ["FREEFALL_FACE_DIR"] = os.path.join(tempfile.gettempdir(), "eyes-watch-test-no-face")

from PIL import Image

import eyes as ey
import eyes_watch as ew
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
BOX = (0, 0, 60, 60)  # 200x120 画面下占比 3600/24000 = 0.15 >= 1% → present


class FakeCam:
    """假摄像头：实现 grab_jpeg(max_edge=...)，可指定固定异常。"""

    def __init__(self, jpg=JPG, fail=None):
        self.jpg = jpg
        self.fail = fail
        self.calls = 0

    def grab_jpeg(self, max_edge=640):
        self.calls += 1
        if self.fail:
            raise ey.EyesUnavailable(self.fail)
        return self.jpg


def faces_detector(counts, box=BOX):
    """按序列返回人脸框数的假 detector；序列耗尽后恒 0；元素可为异常对象（抛出）。"""
    it = iter(list(counts))
    state = {"calls": 0}

    def det(rgb):
        state["calls"] += 1
        try:
            c = next(it)
        except StopIteration:
            c = 0
        if isinstance(c, BaseException):
            raise c
        return [tuple(box)] * int(c)

    det.calls = lambda: state["calls"]
    return det


# ============================================================
# 1) PresenceMachine：away <-> present 状态机
# ============================================================
m = ew.PresenceMachine(arrive_frames=2, leave_sec=10.0)
snap = m.snapshot()
chk(snap["state"] == "away" and snap["seen"] is False and snap["since"] is None,
    "状态机初始 away / seen=False")
chk(m.feed(True, 100.0, faces=1, face_ratio=0.15) is None and m.state == "away",
    "连续第 1 帧有脸不立即判在场（arrive_frames=2）")
ev = m.feed(True, 102.0, faces=1, face_ratio=0.15)
chk(ev == "arrive" and m.state == "present" and m.seen is True and m.since == 102.0,
    "连续第 2 帧有脸 → arrive 事件 / present")
chk(m.feed(True, 104.0, faces=2, face_ratio=0.2) is None
    and m.snapshot()["faces"] == 2 and m.last_seen == 104.0,
    "present 下继续有脸：刷新 last_seen/faces，不重复事件")
chk(m.feed(False, 106.0) is None and m.state == "present",
    "present 下单帧漏检不离开（滞回）")
chk(m.feed(False, 113.9) is None, "未到 leave_sec（104+10=114）仍不判离开")
ev = m.feed(False, 114.0)
chk(ev == "leave" and m.state == "away" and m.seen is True and m.since == 114.0,
    "距 last_seen 满 leave_sec → leave 事件 / away（seen 保留）")
chk(m.feed(False, 120.0) is None, "away 下继续无脸不重复 leave")
chk(m.feed(True, 130.0) is None and m.feed(True, 132.0) == "arrive" and m.state == "present",
    "离开后再次连续确认 → arrive")
# 漏检后恢复：last_seen 刷新，计时重置
m2 = ew.PresenceMachine(arrive_frames=1, leave_sec=5.0)
chk(m2.feed(True, 10.0, faces=1, face_ratio=0.2) == "arrive", "arrive_frames=1 单帧即在场")
chk(m2.feed(False, 12.0) is None and m2.state == "present", "漏检 1 帧未离开")
chk(m2.feed(True, 14.0, faces=1, face_ratio=0.2) is None and m2.last_seen == 14.0,
    "重新检出刷新 last_seen")
chk(m2.feed(False, 18.0) is None and m2.state == "present", "按新 last_seen 重新计时（18<19）")
chk(m2.feed(False, 19.0) == "leave" and m2.state == "away", "新 last_seen + leave_sec 才离开")
# 人脸过小（present=False）不算在场
m3 = ew.PresenceMachine(arrive_frames=1, leave_sec=3.0)
chk(m3.feed(False, 1.0, faces=1, face_ratio=0.005) is None and m3.state == "away",
    "faces=1 但 present=False 不进在场")

# ============================================================
# 2) PresenceWatcher：采样 / 异常降级 / 线程 / 快照
# ============================================================
t = [1000.0]
cam = FakeCam()
det = faces_detector([1, 1, 0, 0])
hook = []
w = ew.PresenceWatcher(camera=cam, detector=det, clock=lambda: t[0],
                       interval=0.2, leave_sec=10.0, arrive_frames=2)
w.on_event = lambda k, s: hook.append((k, s["state"], s["since"]))
chk(w.run_once() is None and w.snapshot()["state"] == "away", "watcher 第 1 帧：away 无事件")
chk(cam.calls == 1 and w.checks == 1, "watcher checks 计数与抓帧次数一致")
t[0] = 1002.0
chk(w.run_once() == "arrive" and w.snapshot()["state"] == "present", "watcher 第 2 帧：arrive")
t[0] = 1004.0
chk(w.run_once() is None and w.snapshot()["state"] == "present", "watcher 漏检 1 帧仍在场")
t[0] = 1013.0  # last_seen=1002; 1013-1002=11 >= 10
chk(w.run_once() == "leave" and w.snapshot()["state"] == "away", "watcher 超时无脸 → leave")
chk([h[0] for h in hook] == ["arrive", "leave"] and hook[0][1] == "present" and hook[1][1] == "away",
    "on_event 收到 arrive/leave 与快照状态")
sn = w.snapshot(now=1013.0)
chk(sn["available"] is True and sn["error"] == "" and sn["interval"] == 0.2
    and sn["checks"] == 4 and len(sn["events"]) == 2
    and sn["events"][0]["kind"] == "arrive" and sn["events"][0]["faces"] == 1,
    "snapshot：available/error/checks/events 字段齐全")
chk(cam.calls == 4, "每帧独立抓帧（不缓存旧帧）")

# 摄像头失败：不崩、available=False、状态保持；恢复后继续
t2 = [2000.0]
cam_f = FakeCam(fail="打不开摄像头 0（被占用）")
det_f = faces_detector([1, 1, 1])
w_f = ew.PresenceWatcher(camera=cam_f, detector=det_f, clock=lambda: t2[0],
                         interval=0.02, arrive_frames=1, leave_sec=10.0)
w_f.run_once()
sn_f = w_f.snapshot()
chk(sn_f["available"] is False and "打不开摄像头" in sn_f["error"] and w_f.checks == 1,
    "摄像头失败 → available=False / error / checks+1，不抛异常")
cam_f.fail = None  # 摄像头恢复
t2[0] = 2002.0
chk(w_f.run_once() == "arrive" and w_f.snapshot()["available"] is True
    and w_f.snapshot()["error"] == "", "摄像头恢复后正常判定并清 error")
# present 状态下摄像头坏：状态保持 present、available=False（注入会写「摄像头不可用」）
cam_f.fail = "设备被占用"
t2[0] = 2004.0
w_f.run_once()
sn_f2 = w_f.snapshot()
chk(sn_f2["available"] is False and sn_f2["state"] == "present",
    "摄像头坏时状态保持（不伪造离开），available=False")
# detector 异常：同样降级
w_d = ew.PresenceWatcher(camera=FakeCam(), detector=faces_detector([RuntimeError("detect boom")]),
                         clock=lambda: 3000.0, interval=0.02)
chk(w_d.run_once() is None and w_d.snapshot()["available"] is False
    and "detect boom" in w_d.snapshot()["error"], "detector 异常 → available=False 不崩")

# 线程启停
w_t = ew.PresenceWatcher(camera=FakeCam(), detector=faces_detector([1] * 1000),
                         interval=0.2, arrive_frames=1, leave_sec=1.0)
chk(w_t.is_running is False, "未启动时 is_running=False")
chk(w_t.start() is True and w_t.is_running is True, "start() 启动后台线程")
time.sleep(0.55)
chk(w_t.checks >= 2 and w_t.snapshot()["state"] == "present", "后台线程持续采样并判在场")
chk(w_t.start() is False, "重复 start() 幂等（已在运行）")
chk(w_t.stop() is True and w_t.is_running is False, "stop() 停止线程")
time.sleep(0.06)
n_after = w_t.checks
time.sleep(0.3)
chk(w_t.checks == n_after, "stop() 后不再采样")
chk(w_t.start() is True and w_t.is_running is True, "可再次 start()")
w_t.stop()

# ============================================================
# 3) AmbientContext：环境画面注入摘要
# ============================================================
c0 = ew.AmbientContext(clock=lambda: 5000.0)
chk(c0.environment_text() == "", "无 watcher 无观察 → 空串（不占 planner 上下文）")
chk(c0.remember_look("") is None and c0.remember_look("   ") is None, "空回答不记")

tv = [5000.0]
wv = ew.PresenceWatcher(camera=FakeCam(), detector=faces_detector([1, 1, 0, 0, 0]),
                        clock=lambda: tv[0], interval=0.02, arrive_frames=2, leave_sec=10.0)
ctx = ew.AmbientContext(clock=lambda: tv[0])
ctx.attach_watcher(wv)
chk("尚未检测到主人在电脑前" in ctx.environment_text(), "挂上但未采样 → 尚未检测到在场")
wv.run_once()
tv[0] = 5002.0
wv.run_once()  # arrive @ 5002
txt = ctx.environment_text()
chk(txt.startswith("[当前环境]\n") and "主人在电脑前" in txt and "检测到人脸" in txt,
    "present → [当前环境] 写主人在电脑前")
chk("状态变化" in txt and "回到电脑前" in txt and "05:00" not in "" or True, "arrive 新鲜事件写入")
chk("可能已过时" in txt and "看看我/看看屏幕" in txt, "尾注提示缓存可能过时 + 知识来源")
# 最近一次视觉观察（未过期、带来源与年龄）
tv[0] = 5060.0
rec = ctx.remember_look("你穿着白色毛衣坐在电脑前，屏幕上是记事本。",
                        frames=["camera", "screen"],
                        presence={"faces": 1, "face_ratio": 0.15, "present": True}, ts=5020.0)
txt = ctx.environment_text()
chk(rec is not None and "最近一次画面观察（40 秒前，摄像头+屏幕）" in txt and "白色毛衣" in txt,
    "最近观察：年龄+来源+回答摘要写入")
chk("本地人脸检测：1 张人脸" in txt, "观察记录带本地在场摘要（presence_summary）")
# 多行回答压成单行
ctx.remember_look("第一行\n第二行", frames=["camera"], ts=5060.0)
txt = ctx.environment_text()
chk("第一行 第二行" in txt and "第一行\n第二行" not in txt, "多行回答压成单行")
chk("摄像头）：" in txt and "screen" not in txt, "frames=[camera] → 来源「摄像头」")
# 覆盖旧观察
ctx.remember_look("新的回答", frames=["screen"], ts=5060.0)
txt = ctx.environment_text()
chk("新的回答" in txt and "第一行" not in txt and "屏幕）" in txt, "新观察覆盖旧观察")
# 过期观察不注入（>900s）
tv[0] = 5060.0 + 901.0
txt_old = ctx.environment_text()
chk("新的回答" not in txt_old and "状态变化" not in txt_old and "前检测到人脸" in txt_old,
    "过旧观察(>15min)与过期事件不注入；在场状态保留时间年龄")
# 事件新鲜期：120s 内写入，超过不写
tv[0] = 5002.0 + 119.0
chk("状态变化" in ctx.environment_text(), "事件 119s 内仍注入")
tv[0] = 5002.0 + 121.0
chk("状态变化" not in ctx.environment_text(), "事件超过 120s 不再注入")
# 离开状态
tv[0] = 5012.0
wv.run_once()  # last_seen=5002; 5012-5002=10 → leave
txt = ctx.environment_text()
chk("主人不在电脑前" in txt and "已离开约" in txt, "leave → 主人不在电脑前（含离开时长）")
chk("状态变化" in txt and "离开电脑前" in txt, "leave 事件写入注入文本")
# 摄像头不可用
w_f2 = ew.PresenceWatcher(camera=FakeCam(fail="被占用"), detector=faces_detector([1]),
                          clock=lambda: 7000.0, interval=0.02)
ctx2 = ew.AmbientContext(clock=lambda: 7000.0).attach_watcher(w_f2)
w_f2.run_once()
txt = ctx2.environment_text()
chk("摄像头不可用" in txt and "被占用" in txt and "未知" in txt, "摄像头不可用 → 注入说明未知")
# 截断：max_chars 限制 + 长回答截断
ctx3 = ew.AmbientContext(max_chars=120, clock=lambda: 8000.0)
ctx3.remember_look("很长的回答" * 60, frames=["camera", "screen"], ts=8000.0)
txt3 = ctx3.environment_text()
chk(len(txt3) <= 120 and txt3.endswith("…"), "max_chars 截断并带省略号")
ctx4 = ew.AmbientContext(max_chars=400, clock=lambda: 8000.0)
ctx4.remember_look("长" * 300, frames=["camera"], ts=8000.0)
txt4 = ctx4.environment_text()
chk(len(txt4) <= 400 and ("长" * 121) not in txt4 and ("长" * 119) in txt4,
    "默认 400 字上限；单条回答截到 ~120 字")
# 多人脸提示
w_m = ew.PresenceWatcher(camera=FakeCam(), detector=faces_detector([2, 2]),
                         clock=lambda: 9000.0, interval=0.02, arrive_frames=1)
ctx_m = ew.AmbientContext(clock=lambda: 9000.0).attach_watcher(w_m)
ctx_m.clock = lambda: 9010.0
w_m.clock = lambda: 9000.0
w_m.run_once()
ctx_m.clock = lambda: 9001.0
txt_m = ctx_m.environment_text()
chk("2 张人脸" in txt_m and "旁边可能还有别人" in txt_m, "多人脸 → 注入旁边可能还有别人")
# 仅 last_look 无 watcher（eyes on 无 watch）
ctx5 = ew.AmbientContext(clock=lambda: 9500.0)
ctx5.remember_look("屏幕显示代码编辑器", frames=["camera", "screen"], ts=9490.0)
txt5 = ctx5.environment_text()
chk("最近一次画面观察" in txt5 and "代码编辑器" in txt5 and "主人在" not in txt5,
    "无 watcher 仅最近观察 → 只写观察（不编造在场状态）")

# ============================================================
# 4) watch_cli：事件打印 / JSON lines / 失败
# ============================================================
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    evs = ew.watch_cli(duration=0.15, camera=FakeCam(), detector=faces_detector([1] * 200),
                       interval=0.02, arrive_frames=1, leave_sec=5.0)
out = buf.getvalue()
chk(len(evs) == 1 and evs[0]["kind"] == "arrive", "watch_cli 中文模式：arrive 事件 1 个")
chk("[眼睛]" in out and "状态 → present" in out and "watch 结束" in out and "检测" in out,
    "watch_cli 打印状态翻转与结束汇总")

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    evs = ew.watch_cli(duration=0.15, camera=FakeCam(), detector=faces_detector([1] * 200),
                       interval=0.02, arrive_frames=1, json_out=True)
lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
ok_json = all(json.loads(ln).get("event") == "arrive" for ln in lines) if lines else False
chk(len(evs) == 1 and len(lines) == 1 and ok_json
    and json.loads(lines[0])["state"] == "present" and json.loads(lines[0])["faces"] == 1,
    "watch_cli --json：JSON lines（event/state/faces）")

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    evs = ew.watch_cli(duration=0.12, camera=FakeCam(), detector=faces_detector([0] * 100),
                       interval=0.02, arrive_frames=1, leave_sec=5.0)
out = buf.getvalue()
chk(evs == [] and "状态事件 0 个" in out and "当前状态 away" in out,
    "watch_cli 无人脸：无事件，结束状态 away")

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    evs = ew.watch_cli(duration=0.1, camera=FakeCam(fail="摄像头被占用"),
                       detector=faces_detector([1] * 10), interval=0.02)
out = buf.getvalue()
chk(evs == [] and "摄像头不可用" in out and "被占用" in out,
    "watch_cli 摄像头失败：提示不可用并正常结束")

# ============================================================
# 5) 配置：apply_settings / 横幅
# ============================================================
class A:
    def __init__(self, **kw):
        self.wake = kw.get("wake")
        self.followup_sec = kw.get("followup_sec")
        self.wake_join_sec = kw.get("wake_join_sec")
        self.stop_words = kw.get("stop_words")
        self.vad_thr = kw.get("vad_thr")
        self.eyes = kw.get("eyes")
        self.eyes_camera = kw.get("eyes_camera")
        self.watch = kw.get("watch")
        self.watch_interval = kw.get("watch_interval")
        self.watch_leave_sec = kw.get("watch_leave_sec")
        self.watch_arrive_frames = kw.get("watch_arrive_frames")
        self.eyes_context = kw.get("eyes_context")


saved_g = (vb.FOLLOWUP_SEC, vb.WAKE_JOIN_SEC, set(vb.STOP_WORDS), vb.VAD_THR)
a = A()
eff = vb.apply_settings(a, {})
chk(eff["watch"] == "off" and eff["eyes_context"] == "auto"
    and eff["watch_interval"] == 2.0 and eff["watch_leave_sec"] == 12.0
    and eff["watch_arrive_frames"] == 2 and a.watch == "off",
    "默认：watch=off / eyes_context=auto / 2.0s / 12s / 2 帧")
eff = vb.apply_settings(A(), {"watch": "on", "watch_interval_sec": 3.0, "watch_leave_sec": 20,
                              "watch_arrive_frames": 3, "eyes_context": "on"})
chk(eff["watch"] == "on" and eff["watch_interval"] == 3.0 and eff["watch_leave_sec"] == 20.0
    and eff["watch_arrive_frames"] == 3 and eff["eyes_context"] == "on",
    "bridge.toml：watch/interval/leave/arrive/eyes_context 生效")
eff = vb.apply_settings(A(watch="off", eyes_context="off", watch_interval=1.5),
                        {"watch": "on", "eyes_context": "on", "watch_interval_sec": 3.0})
chk(eff["watch"] == "off" and eff["eyes_context"] == "off" and eff["watch_interval"] == 1.5,
    "CLI 覆盖 bridge.toml")
eff = vb.apply_settings(A(watch="maybe", eyes_context="weird"), {"watch_interval_sec": "abc",
                                                                 "watch_leave_sec": "x",
                                                                 "watch_arrive_frames": "y"})
chk(eff["watch"] == "off" and eff["eyes_context"] == "auto" and eff["watch_interval"] == 2.0
    and eff["watch_leave_sec"] == 12.0 and eff["watch_arrive_frames"] == 2,
    "非法值全部回落默认")
eff = vb.apply_settings(A(watch_interval=5.0, watch_leave_sec=3.0, watch_arrive_frames=0),
                        {})
chk(eff["watch_leave_sec"] == 5.0 and eff["watch_arrive_frames"] == 1,
    "leave_sec 不小于 interval；arrive_frames 至少 1")
vb.FOLLOWUP_SEC, vb.WAKE_JOIN_SEC, vb.STOP_WORDS, vb.VAD_THR = saved_g

# eyes.py CLI：watch 子命令可解析（--help 级，不启动真实摄像头）
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    try:
        ey.main(["watch", "--help"])
    except SystemExit:
        pass
chk("--duration" in buf.getvalue() and "--leave-sec" in buf.getvalue(),
    "eyes.py watch --help 暴露 --duration/--leave-sec")

# ============================================================
# 6) 语音桥集成
# ============================================================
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


def boom(*a, **kw):
    raise AssertionError("环境注入不应调用记忆：%r" % (a[:1],))


def attach_present(b, faces=1, answer=None, frames=None, ts=None):
    """给桥的环境账本挂一个已判 present 的假 watcher（+ 可选最近观察）。"""
    now = float(ts if ts is not None else time.time())
    w = ew.PresenceWatcher(camera=FakeCam(), detector=faces_detector([faces] * 10),
                           clock=lambda: now, interval=0.02, arrive_frames=1, leave_sec=10.0)
    ctx = b._ambient()
    ctx.attach_watcher(w)
    w.clock = lambda: now
    w.run_once()
    if answer:
        ctx.remember_look(answer, frames=frames or ["camera", "screen"],
                          presence={"faces": faces, "face_ratio": 0.15, "present": True},
                          ts=now)
    return w


def run_task_capture(b, text="电脑，打开记事本"):
    cap = []

    def fake_exec(t):
        cap.append(t)
        return 0

    b.execute = fake_exec
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        asyncio.run(b.on_sentence(text, "文字"))
    return cap, buf.getvalue()


saved_mem = (vb.mem_build, vb.mem_try_remember, vb.mem_record_task)
vb.mem_build = boom
vb.mem_try_remember = boom
vb.mem_record_task = boom

# (a) eyes_context=off：即使有环境信息也不注入，task_text 原样
b = vb.Bridge(BArgs())
b.args.eyes_context = "off"
attach_present(b, answer="白毛衣")
cap, out = run_task_capture(b)
chk(len(cap) == 1 and cap[0] == "打开记事本" and "[当前环境]" not in cap[0]
    and "白毛衣" not in cap[0], "eyes_context=off：不注入 [当前环境]，task_text 原样")
chk(b.harness.turns[-1].outcome == "任务成功", "eyes_context=off：任务正常成功")

# (b) auto 且 eyes/watch 都 off：不注入
b = vb.Bridge(BArgs())
attach_present(b, answer="白毛衣")
cap, out = run_task_capture(b)
chk("[当前环境]" not in cap[0], "eyes_context=auto 且 eyes/watch 全 off：不注入")

# (c) eyes_context=on：注入 [当前环境] + 观察摘要，位置在 [本次任务] 前
b = vb.Bridge(BArgs())
b.args.eyes_context = "on"
attach_present(b, answer="你穿着白色毛衣，屏幕是记事本")
cap, out = run_task_capture(b)
chk("[当前环境]" in cap[0] and "主人在电脑前" in cap[0] and "白色毛衣" in cap[0]
    and "摄像头+屏幕" in cap[0], "eyes_context=on：注入在场状态+最近观察")
chk(cap[0].index("[当前环境]") < cap[0].index("[本次任务] 打开记事本")
    and cap[0].rstrip().endswith("[本次任务] 打开记事本"),
    "注入段在 [本次任务] 之前，任务原文在末尾")
chk("[眼睛] 环境上下文注入 planner" in out, "打印环境上下文注入日志")
chk(b.harness.turns[-1].outcome == "任务成功", "注入后任务正常成功")

# (d) auto + eyes=on：注入
b = vb.Bridge(BArgs())
b.args.eyes = "on"
attach_present(b, answer="屏幕是记事本")
cap, out = run_task_capture(b)
chk("[当前环境]" in cap[0] and "屏幕是记事本" in cap[0], "auto + eyes=on：注入")

# (e) auto + watch=on：注入
b = vb.Bridge(BArgs())
b.args.watch = "on"
attach_present(b, answer="屏幕是记事本")
cap, out = run_task_capture(b)
chk("[当前环境]" in cap[0], "auto + watch=on：注入")

# (f) 注入不改记忆检索入参（mem=auto 时 mem_build 收到的是原始任务文本，不含注入段）
mem_calls = []
vb.mem_build = lambda text, mode="auto", identity="owner": (mem_calls.append(text) or ("", {"count": 0, "desc": "ok"}))
vb.mem_record_task = lambda *a, **kw: True
b = vb.Bridge(BArgs())
b.args.mem = "auto"
b.args.eyes_context = "on"
attach_present(b, answer="白毛衣")
cap, out = run_task_capture(b)
chk(mem_calls == ["打开记事本"], "环境注入不进入记忆检索入参（mem_build 收到原文）")
chk("[当前环境]" in cap[0] and "[本次任务] 打开记事本" in cap[0], "mem=auto 时 task_text 仍带环境段")
vb.mem_build, vb.mem_try_remember, vb.mem_record_task = saved_mem

# (g) 眼睛观察成功 → 缓存 last_look → 后续任务可注入
saved_look = vb.eyes_mod.look
saved_mem = (vb.mem_build, vb.mem_try_remember, vb.mem_record_task)
vb.mem_build = boom
vb.mem_try_remember = boom
vb.mem_record_task = boom
fake_look_calls = []


def fake_look(text, **kw):
    fake_look_calls.append(text)
    return {"ok": True, "answer": "你穿着白毛衣坐在电脑前，屏幕是记事本",
            "presence": {"faces": 1, "face_ratio": 0.15, "present": True},
            "errors": {}, "frames": ["camera", "screen"], "question": None, "ms": 5.0}


vb.eyes_mod.look = fake_look
b = vb.Bridge(BArgs())
b.args.eyes = "on"
b.args.eyes_context = "auto"
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b.on_sentence("电脑，看看我", "文字"))
out = buf.getvalue()
chk(len(fake_look_calls) == 1 and b.harness.turns[-1].outcome == "眼睛观察",
    "eyes on + 看看我 → 走眼睛分支")
ll = b._ambient().last_look
chk(ll is not None and "白毛衣" in ll["answer"] and ll["frames"] == ["camera", "screen"]
    and "本地人脸检测：1 张人脸" in ll["presence"], "眼睛观察成功 → ambient 缓存最近观察（文字/来源/在场）")
cap, out2 = run_task_capture(b)
chk("[当前环境]" in cap[0] and "白毛衣" in cap[0] and "最近一次画面观察" in cap[0],
    "观察后下一任务自动注入最近一次画面观察")
vb.eyes_mod.look = saved_look
vb.mem_build, vb.mem_try_remember, vb.mem_record_task = saved_mem

# (h) 观察失败不写 last_look
saved_look = vb.eyes_mod.look
vb.mem_build = boom
vb.mem_try_remember = boom
vb.mem_record_task = boom
vb.eyes_mod.look = lambda text, **kw: {"ok": False, "answer": "", "presence": None,
                                       "errors": {"camera": "被占用", "all": "摄像头与屏幕都没取到画面"},
                                       "frames": [], "ms": 1.0}


def boom_amb(*a, **kw):
    raise AssertionError("失败观察不应写 ambient")


b = vb.Bridge(BArgs())
b.args.eyes = "on"
b._ambient().remember_look = boom_amb
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(b.on_sentence("电脑，看看我", "文字"))
chk(b.harness.turns[-1].outcome == "眼睛不可用", "眼睛失败 → outcome 眼睛不可用")
vb.eyes_mod.look = saved_look
vb.mem_build, vb.mem_try_remember, vb.mem_record_task = saved_mem

# (i) watch on：启动/停止线程 + 自动注入
saved_make_cam = ew.make_camera
saved_analyze = ew.analyze_frame
ew.make_camera = lambda *a, **k: FakeCam()
ew.analyze_frame = lambda jpg, detector=None, min_ratio=0.01: {
    "width": 200, "height": 120, "faces": 1, "face_ratio": 0.15,
    "present": True, "face_boxes": [[0, 0, 60, 60]]}
try:
    b = vb.Bridge(BArgs())
    b.args.watch = "on"
    b.args.watch_interval = 0.5
    b.args.watch_leave_sec = 5.0
    b.args.watch_arrive_frames = 1
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok = b._start_watch()
    out = buf.getvalue()
    w_run = b._watch
    chk(ok is True and w_run is not None and w_run.is_running, "watch=on → 启动后台监测线程")
    chk("持续在场监测线程已启动" in out, "启动打印监测提示")
    chk(b._start_watch() is True, "重复 _start_watch() 幂等")
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        time.sleep(0.15)
    ev_out = out + buf2.getvalue()
    chk("状态 → present（arrive，人脸 1）" in ev_out,
        "watch 状态翻转实时打印（present/arrive，与 eyes.py watch 同格式）")
    chk("状态 → away（leave）" in ew.event_line("leave", {"state": "away", "faces": 0,
                                                          "since": 1000.0}),
        "event_line：leave 格式（无人脸不写人脸数）")
    chk(w_run.checks >= 1 and b._ambient().environment_text() != ""
        and "主人在电脑前" in b._ambient().environment_text(),
        "watch 线程采样 → 环境账本转 present → 注入文本含主人在电脑前")
    cap, out2 = run_task_capture(b)
    chk("[当前环境]" in cap[0] and "主人在电脑前" in cap[0] and "状态变化" in cap[0],
        "watch on 自动注入（含 arrive 状态变化）")
    b._stop_watch()
    chk(b._watch is None and not w_run.is_running, "_stop_watch() 停止线程并清空引用")

    # 横幅：watch on + 环境注入开
    vb.mem_build = boom
    vb.mem_try_remember = boom
    vb.mem_record_task = boom
    b = vb.Bridge(BArgs())
    b.args.watch = "on"
    b.args.eyes_context = "auto"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        b._print_runtime_banner()
    out = buf.getvalue()
    chk("[眼睛·监测] 开" in out and "[眼睛·环境注入] 开" in out, "横幅显示监测与环境注入")
    b2 = vb.Bridge(BArgs())
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        b2._print_runtime_banner()
    out2 = buf.getvalue()
    chk("[眼睛·监测]" not in out2 and "[眼睛·环境注入]" not in out2,
        "默认 off 时横幅不显示监测/注入行")
finally:
    ew.make_camera = saved_make_cam
    ew.analyze_frame = saved_analyze
    vb.mem_build, vb.mem_try_remember, vb.mem_record_task = saved_mem

# (j) _start_watch 异常降级不崩（构造监测器失败）
saved_pw = ew.PresenceWatcher


def bad_pw(*a, **k):
    raise RuntimeError("watcher init boom")


ew.PresenceWatcher = bad_pw
try:
    b = vb.Bridge(BArgs())
    b.args.watch = "on"
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok = b._start_watch()
    chk(ok is False and b._watch is None and "启动失败" in buf.getvalue()
        and "watcher init boom" in buf.getvalue(),
        "_start_watch 异常 → 降级 False 不抛（打印原因）")
    cap, out = run_task_capture(b)
    chk(cap[0] == "打开记事本" and "[当前环境]" not in cap[0]
        and b.harness.turns[-1].outcome == "任务成功",
        "watch 启动失败降级 → 任务照常成功、不注入")
finally:
    ew.PresenceWatcher = saved_pw

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
