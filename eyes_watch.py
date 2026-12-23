"""眼睛二期（add-eyes-presence-watch）：持续在场状态机 + 环境画面注入摘要。

设计（对齐业界风向：事件驱动 / 三频率解耦 / 拉取式注入）：
  - 低频本地采样（默认 2s 一帧）：只用 OpenCV Haar 本地人脸检测判「在不在」，不联网、不落盘图像
  - 状态机 PresenceMachine：away / present，带进入确认（arrive_frames 连续帧）与离开滞回（leave_sec 无脸才判离开）
  - 只有状态翻转（arrive / leave）才产出事件；VLM 画面理解（贵）不在后台每帧跑，
    只由按需 look() 产生「最近一次视觉观察」，带时间戳缓存
  - AmbientContext 把状态机快照 + 最近一次观察压成一段 ≤max_chars 的 [当前环境] 文本，
    由语音桥在任务组装时注入 planner（带年龄与出处；太旧的观察不注入；不写记忆库）
  - 摄像头不可用 → 不崩、标记 available=False 状态保持；恢复后继续
  - 人脸身份（add-face-identity）：PresenceWatcher 可接 identifier(jpeg)->(who, score)，
    事件扩展 owner_arrive / stranger_arrive / owner_present；识别缺失/异常降级 unknown，不崩

用法：
  python eyes.py watch --duration 15            # 真机看 15 秒状态变化（不联网不落盘）
  python eyes.py watch --interval 2 --leave-sec 12 --arrive-frames 2 --json
"""
from __future__ import annotations

import json
import threading
import time

import eyes as eyes_mod
from eyes import (DEFAULT_CAMERA_INDEX, DEFAULT_FACE_MIN_RATIO, DEFAULT_MAX_EDGE,
                  analyze_frame, make_camera, presence_summary)

DEFAULT_INTERVAL = 2.0            # 采样间隔秒
DEFAULT_LEAVE_SEC = 12.0          # 连续这么久没检出人脸 → 判离开
DEFAULT_ARRIVE_FRAMES = 2         # 连续这么多帧检出人脸 → 判在场（防单帧误检）
DEFAULT_CONTEXT_MAX_CHARS = 400   # [当前环境] 注入文本长度上限（控 token）
DEFAULT_LOOK_STALE_SEC = 900.0    # 最近一次视觉观察超过 15 分钟不再注入（可能过时）
DEFAULT_EVENT_FRESH_SEC = 120.0   # 状态变化事件新鲜期（2 分钟内才写进注入文本）
DEFAULT_ANSWER_MAX_CHARS = 120    # 注入文本里观察回答的截断长度
EVENTS_KEEP = 200                 # watcher 内存事件上限

STATE_AWAY = "away"
STATE_PRESENT = "present"


# ============================================================
# 1) 在场状态机（纯状态推进，便于单测）
# ============================================================
class PresenceMachine:
    """away <-> present 状态机。
    - away：连续 arrive_frames 帧 present → present（事件 "arrive"）
    - present：任一帧 present 刷新 last_seen；持续 leave_sec 没有 present 帧 → away（事件 "leave"）
      单帧漏检（低头/侧脸 Haar 漏检）不会触发离开，按 last_seen 计时滞回。
    """

    def __init__(self, arrive_frames=DEFAULT_ARRIVE_FRAMES, leave_sec=DEFAULT_LEAVE_SEC):
        self.arrive_frames = max(1, int(arrive_frames))
        self.leave_sec = max(0.0, float(leave_sec))
        self.state = STATE_AWAY
        self.seen = False         # 是否曾经确认在场（区分「从未见过」与「离开」）
        self.since = None         # 进入当前状态的时刻
        self.last_seen = None     # 最近一次 present 帧时刻（present 状态下每帧刷新）
        self.last_face_ts = None  # 最近一次检出任意人脸的时刻（含未达确认）
        self.faces = 0
        self.face_ratio = 0.0
        # 人脸身份（add-face-identity）：unknown=未识别/无模型；owner=主人；stranger=陌生人
        self.identity = "unknown"
        self.identity_score = 0.0
        self.last_identity = "unknown"
        self._pos = 0             # away 状态下连续 present 帧计数

    def feed(self, present, now, faces=0, face_ratio=0.0, identity=None, score=0.0):
        """喂一帧判定结果；返回事件 None | "arrive" | "leave" | "owner_arrive"
        | "stranger_arrive" | "owner_present"。
        identity：本帧身份 owner / stranger / unknown（不传=按 unknown，保持旧行为）。"""
        present = bool(present)
        ident = identity if identity in ("owner", "stranger", "unknown") else "unknown"
        if present:
            self.last_face_ts = float(now)
            self.faces = int(faces or 0)
            self.face_ratio = float(face_ratio or 0.0)
            self.identity = ident
            self.identity_score = float(score or 0.0)
        else:
            self.faces = 0
            self.face_ratio = 0.0
        if self.state == STATE_AWAY:
            if present:
                self._pos += 1
                if self._pos >= self.arrive_frames:
                    self.state = STATE_PRESENT
                    self.seen = True
                    self.since = float(now)
                    self.last_seen = float(now)
                    self._pos = 0
                    self.last_identity = ident
                    if ident == "owner":
                        return "owner_arrive"
                    if ident == "stranger":
                        return "stranger_arrive"
                    return "arrive"
            else:
                self._pos = 0
            return None
        # present 状态
        if present:
            self.last_seen = float(now)
            prev = self.last_identity
            self.last_identity = ident
            # 已经在场时，从「陌生人」变成「认出主人」→ owner_present（主人出现在陌生人旁边/接手）
            if prev == "stranger" and ident == "owner":
                return "owner_present"
            return None
        if self.last_seen is None:
            self.last_seen = float(now)
        if float(now) - self.last_seen >= self.leave_sec:
            self.state = STATE_AWAY
            self.since = float(now)
            self._pos = 0
            self.identity = "unknown"
            self.identity_score = 0.0
            self.last_identity = "unknown"
            return "leave"
        return None

    def snapshot(self, now=None):
        return {"state": self.state, "seen": bool(self.seen),
                "since": self.since, "last_seen": self.last_seen,
                "last_face_ts": self.last_face_ts,
                "faces": int(self.faces), "face_ratio": round(float(self.face_ratio), 4),
                "identity": self.identity, "identity_score": round(float(self.identity_score), 4)}


# ============================================================
# 2) 后台采样线程：抓帧 → 本地人脸 → 喂状态机
# ============================================================
class PresenceWatcher:
    """后台线程：每 interval 抓一帧 → analyze_frame → PresenceMachine。
    camera 默认每轮 eyes.make_camera(camera_index)（按需打开、抓完释放，不长期占用）；
    测试可注入假 camera（有 grab_jpeg(max_edge=...)）与假 detector（f(rgb)->boxes）。
    所有异常在内部消化（标 available=False + error），线程不退出。
    """

    def __init__(self, camera=None, camera_index=DEFAULT_CAMERA_INDEX, detector=None,
                 interval=DEFAULT_INTERVAL, leave_sec=DEFAULT_LEAVE_SEC,
                 arrive_frames=DEFAULT_ARRIVE_FRAMES, max_edge=DEFAULT_MAX_EDGE,
                 min_ratio=DEFAULT_FACE_MIN_RATIO, on_event=None, clock=None,
                 identifier=None):
        self.camera = camera
        self.camera_index = int(camera_index)
        self.detector = detector
        self.identifier = identifier     # 可选 f(jpeg)->(who, score)；None=不做身份识别（unknown）
        self.identify_configured = callable(identifier)
        self.identify_error = ""
        self.identity = "unknown"
        self.identity_score = 0.0
        self.interval = max(0.2, float(interval))
        self.max_edge = int(max_edge)
        self.min_ratio = float(min_ratio)
        self.clock = clock or time.time
        self.on_event = on_event
        self.machine = PresenceMachine(arrive_frames=arrive_frames, leave_sec=leave_sec)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self.available = True
        self.error = ""
        self.checks = 0
        self.last_check = None
        self.last_presence = None
        self.events = []          # [{"ts", "kind", "faces", "face_ratio", "identity", "score"}]

    # ---- 单次采样（不启动线程；测试/CLI 都可直接调） ----
    def run_once(self):
        now = self.clock()
        try:
            cam = self.camera if self.camera is not None else make_camera(self.camera_index)
            jpg = cam.grab_jpeg(max_edge=self.max_edge)
            info = analyze_frame(jpg, detector=self.detector, min_ratio=self.min_ratio)
        except Exception as e:
            with self._lock:
                self.available = False
                self.error = str(e) or type(e).__name__
                self.checks += 1
                self.last_check = now
            return None
        ev = None
        ident, score = "unknown", 0.0
        ident_err = None
        ident_fn = self.identifier
        if info.get("present") and callable(ident_fn):
            try:
                who, sc = ident_fn(jpg)
                if who in ("owner", "stranger"):
                    ident, score = who, float(sc or 0.0)
                self.identify_error = ""
            except Exception as e:
                # 模型/依赖缺失或识别异常 → 降级为 unknown 并停用识别器（不崩、不每帧刷错）
                ident_err = str(e) or type(e).__name__
                ident_fn = None
                ident, score = "unknown", 0.0
        with self._lock:
            self.available = True
            self.error = ""
            self.last_presence = info
            self.checks += 1
            self.last_check = now
            if ident_err is not None:
                self.identify_error = ident_err
                self.identifier = None
            self.identity = ident
            self.identity_score = score
            ev = self.machine.feed(
                bool(info.get("present")), now,
                faces=int(info.get("faces") or 0),
                face_ratio=float(info.get("face_ratio") or 0.0),
                identity=ident, score=score)
            if ev:
                rec = {"ts": now, "kind": ev,
                       "faces": int(info.get("faces") or 0),
                       "face_ratio": float(info.get("face_ratio") or 0.0),
                       "identity": ident, "score": round(float(score), 4)}
                self.events.append(rec)
                if len(self.events) > EVENTS_KEEP:
                    del self.events[: EVENTS_KEEP // 2]
        if ident_err is not None:
            print(f"[眼睛] 人脸识别不可用（{ident_err}）→ 降级仅在场检测（身份 unknown）", flush=True)
        if ev and callable(self.on_event):
            try:
                self.on_event(ev, self.snapshot(now=now))
            except Exception:
                pass
        return ev

    # ---- 线程 ----
    def _loop(self):
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:
                pass
            if self._stop.wait(self.interval):
                break

    def start(self):
        th = self._thread
        if th is not None and th.is_alive():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="eyes-presence-watch", daemon=True)
        self._thread.start()
        return True

    def stop(self, timeout=2.0):
        self._stop.set()
        th = self._thread
        if th is not None:
            th.join(timeout=timeout)
        self._thread = None
        return th is None or not th.is_alive()

    @property
    def is_running(self):
        th = getattr(self, "_thread", None)
        return bool(th is not None and th.is_alive())

    def snapshot(self, now=None):
        now = self.clock() if now is None else now
        with self._lock:
            snap = self.machine.snapshot(now=now)
            snap.update({"available": bool(self.available), "error": self.error,
                         "interval": self.interval, "checks": int(self.checks),
                         "last_check": self.last_check,
                         "identity": self.identity, "identity_score": round(float(self.identity_score), 4),
                         "identify_on": bool(self.identifier is not None),
                         "identify_error": self.identify_error,
                         "events": [dict(e) for e in self.events[-10:]]})
            return snap


# ============================================================
# 3) 环境画面注入摘要（状态机 + 最近一次视觉观察 → [当前环境] 文本）
# ============================================================
def _age_text(sec):
    sec = max(0.0, float(sec or 0.0))
    if sec < 60:
        return f"{int(sec)} 秒"
    if sec < 3600:
        return f"{int(sec // 60)} 分钟"
    return f"{sec / 3600.0:.1f} 小时"


def _hms(ts):
    try:
        return time.strftime("%H:%M:%S", time.localtime(float(ts)))
    except Exception:
        return "--:--:--"


def event_line(kind, snap):
    """状态翻转 → 一行终端文本（eyes.py watch 与语音桥监测共用同一格式）。"""
    snap = snap if isinstance(snap, dict) else {}
    ts = snap.get("since")
    faces = int(snap.get("faces") or 0)
    extra = f"，人脸 {faces}" if faces else ""
    id_tag = ""
    if kind == "owner_arrive":
        id_tag = "，认出主人"
    elif kind == "stranger_arrive":
        id_tag = "，陌生人"
    elif kind == "owner_present":
        id_tag = "，认出主人"
    return (f"[眼睛] {_hms(float(ts if ts is not None else time.time()))} "
            f"状态 → {snap.get('state')}（{kind}{extra}{id_tag}）")


def _presence_lines(snap, now):
    """状态机快照 → 中文描述行（含身份：主人 / 陌生人 / 未知）。"""
    lines = []
    if not snap.get("available", True):
        why = str(snap.get("error") or "未知原因")
        lines.append(f"摄像头不可用（{why}）；主人在不在电脑前未知")
        return lines
    state = snap.get("state")
    faces = int(snap.get("faces") or 0)
    ident = snap.get("identity") or "unknown"
    if state == STATE_PRESENT:
        age = max(0.0, now - float(snap.get("last_check") or now))
        if ident == "owner":
            line = f"主人在电脑前（已认出主人，{_age_text(age)}前检测到人脸）"
        elif ident == "stranger":
            line = (f"画面中是未识别的人（陌生人，可能不是主人；{_age_text(age)}前检测到人脸）"
                    f"——当前按 guest 处理：不读主人画像与记忆、不主动问候")
        else:
            line = f"主人在电脑前（{_age_text(age)}前检测到人脸；身份未识别）"
        if faces >= 2:
            line += f"；画面里有 {faces} 张人脸，旁边可能还有别人"
        lines.append(line)
    elif snap.get("seen"):
        age = max(0.0, now - float(snap.get("last_seen") or now))
        lines.append(f"主人不在电脑前（已离开约 {_age_text(age)}）")
    else:
        lines.append("尚未检测到主人在电脑前（本地监测中）")
    return lines


class AmbientContext:
    """环境账本：状态机快照 + 最近一次视觉观察 → [当前环境] 文本。
    只存文字摘要与时间戳（不存图像、不落盘、不写记忆库）；线程安全。
    """

    def __init__(self, max_chars=DEFAULT_CONTEXT_MAX_CHARS,
                 look_stale_sec=DEFAULT_LOOK_STALE_SEC,
                 event_fresh_sec=DEFAULT_EVENT_FRESH_SEC, clock=None):
        self.max_chars = max(80, int(max_chars))
        self.look_stale_sec = float(look_stale_sec)
        self.event_fresh_sec = float(event_fresh_sec)
        self.clock = clock or time.time
        self._lock = threading.Lock()
        self.watcher = None
        self.last_look = None
        self.last_event = None
        self.identity = "unknown"      # 最近一次状态事件时的身份（owner/stranger/unknown）

    def attach_watcher(self, watcher):
        """挂上状态监测器，并监听其状态翻转事件。"""
        with self._lock:
            self.watcher = watcher
        if watcher is not None:
            prev = getattr(watcher, "on_event", None)

            def _hook(kind, snap, _prev=prev):
                ts = snap.get("since") if isinstance(snap, dict) else None
                ident = (snap.get("identity") if isinstance(snap, dict) else None) or "unknown"
                with self._lock:
                    self.last_event = {"ts": float(ts if ts is not None else self.clock()),
                                       "kind": str(kind)}
                    self.identity = ident if ident in ("owner", "stranger") else "unknown"
                if callable(_prev):
                    try:
                        _prev(kind, snap)
                    except Exception:
                        pass

            watcher.on_event = _hook
        return self

    def identity_now(self):
        """当前在场身份：owner / stranger / unknown（未挂 watcher 或非在场 → unknown）。"""
        w = getattr(self, "watcher", None)
        if w is None:
            return "unknown"
        try:
            snap = w.snapshot()
        except Exception:
            return "unknown"
        if snap.get("state") != STATE_PRESENT:
            return "unknown"
        ident = snap.get("identity") or "unknown"
        return ident if ident in ("owner", "stranger") else "unknown"

    def is_stranger(self):
        """当前画面里是不是未识别的陌生人（在场且 identity=stranger）。"""
        return self.identity_now() == "stranger"

    def remember_look(self, answer, frames=None, presence=None, ts=None):
        """记下最近一次视觉观察（只存文字摘要 + 来源帧 + 在场摘要 + 时间，不存图像）。"""
        text = str(answer or "").strip()
        if not text:
            return None
        rec = {"ts": float(ts if ts is not None else self.clock()),
               "answer": text,
               "frames": [str(f) for f in (frames or [])],
               "presence": presence_summary(presence) if presence else ""}
        with self._lock:
            self.last_look = rec
        return rec

    def environment_text(self, now=None):
        """组装 [当前环境] 文本；没有任何可用信息 → ""。"""
        now = float(self.clock() if now is None else now)
        with self._lock:
            watcher = self.watcher
            look = dict(self.last_look) if self.last_look else None
            ev = dict(self.last_event) if self.last_event else None
        lines = []
        if watcher is not None:
            try:
                snap = watcher.snapshot(now=now)
            except Exception as e:
                snap = {"available": False, "error": str(e) or type(e).__name__}
            lines.extend(_presence_lines(snap, now))
        if ev and 0 <= now - float(ev.get("ts") or 0) <= self.event_fresh_sec:
            hm = _hms(ev.get("ts"))
            kind = ev.get("kind")
            if kind in ("arrive", "owner_arrive"):
                who = "认出主人" if kind == "owner_arrive" else "检测到主人"
                lines.append(f"状态变化：{hm} {who}回到电脑前")
            elif kind == "stranger_arrive":
                lines.append(f"状态变化：{hm} 画面中出现陌生人（按 guest：不读主人记忆、不问候）")
            elif kind == "owner_present":
                lines.append(f"状态变化：{hm} 认出主人（主人就在电脑前）")
            elif kind == "leave":
                lines.append(f"状态变化：{hm} 主人离开电脑前")
        if look:
            age = max(0.0, now - float(look.get("ts") or 0))
            if age <= self.look_stale_sec:
                src_map = {"camera": "摄像头", "screen": "屏幕"}
                src = "+".join(src_map.get(f, str(f)) for f in look.get("frames") or [])
                ans = " ".join(str(look.get("answer") or "").split())
                if len(ans) > DEFAULT_ANSWER_MAX_CHARS:
                    ans = ans[: DEFAULT_ANSWER_MAX_CHARS - 1] + "…"
                pnote = str(look.get("presence") or "").strip()
                if pnote:
                    pnote = f"（本地检测：{pnote}）"
                tag = f"最近一次画面观察（{_age_text(age)}前" + (f"，{src}" if src else "") + "）：" + ans + pnote
                lines.append(tag)
        if not lines:
            return ""
        tail = ("注：环境信息来自本地在场检测与最近一次视觉观察缓存，可能已过时；"
                "需要时请用户说「看看我/看看屏幕」。")
        body = "\n".join(f"- {ln}" for ln in lines + [tail])
        txt = "[当前环境]\n" + body
        if len(txt) > self.max_chars:
            txt = txt[: self.max_chars - 1] + "…"
        return txt


# ============================================================
# 4) CLI：watch（真机看状态变化；duration 秒后自动退出，便于冒烟）
# ============================================================
def watch_cli(duration=0.0, camera=None, camera_index=DEFAULT_CAMERA_INDEX,
              detector=None, interval=DEFAULT_INTERVAL, leave_sec=DEFAULT_LEAVE_SEC,
              arrive_frames=DEFAULT_ARRIVE_FRAMES, max_edge=DEFAULT_MAX_EDGE,
              json_out=False, identifier=None):
    """阻塞跑 watch：状态翻转时打印（或 JSON lines）；duration>0 秒后停止。返回事件列表。"""
    events = []

    def on_event(kind, snap):
        ts = snap.get("since") if isinstance(snap, dict) else None
        rec = {"ts": float(ts if ts is not None else time.time()), "kind": kind}
        events.append(rec)
        if json_out:
            print(json.dumps({"event": kind, "ts": rec["ts"], "state": snap.get("state"),
                              "faces": snap.get("faces"), "face_ratio": snap.get("face_ratio"),
                              "identity": snap.get("identity")},
                             ensure_ascii=False), flush=True)
        else:
            print(event_line(kind, snap), flush=True)

    w = PresenceWatcher(camera=camera, camera_index=camera_index, detector=detector,
                        interval=interval, leave_sec=leave_sec, arrive_frames=arrive_frames,
                        max_edge=max_edge, on_event=on_event, identifier=identifier)
    started = time.time()
    w.start()
    try:
        if duration and float(duration) > 0:
            deadline = started + float(duration)
            while time.time() < deadline and w.is_running:
                time.sleep(min(0.1, max(0.01, float(duration) / 20.0)))
        else:
            while w.is_running:
                time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        w.stop()
    if not json_out and w.checks == 0:
        snap = w.snapshot()
        if not snap.get("available", True):
            print(f"[眼睛] watch 没跑起来：摄像头不可用（{snap.get('error') or '未知原因'}）", flush=True)
    if not json_out:
        snap = w.snapshot()
        print(f"[眼睛] watch 结束：检测 {w.checks} 次，状态事件 {len(events)} 个，当前状态 {snap.get('state')}"
              + ("" if snap.get("available", True) else f"（摄像头不可用：{snap.get('error')}）"),
              flush=True)
    return events
