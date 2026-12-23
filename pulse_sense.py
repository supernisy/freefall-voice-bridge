"""流式看屏执行器 pulse（add-pulse-sense，v0.31.0）。

对标 SkyDive 的「持续看着屏幕、看着变化就点」：不再「截图→思考→点击」一次一轮回，
而是后台线程持续抓屏（按 fps）+ 灰度缩略图帧差变化门控（画面没变不调模型、不重复思考），
规划模型每步只拿最新帧 + 最近动作史 → 输出 JSON 动作集 → 本地注入（键鼠/等待）。

组件：
  - frame_diff(prev, cur, thr)：帧差纯函数（灰度缩略图平均绝对差），返回 (score, changed)
  - FrameStream(grab, fps, change_thr)：后台抓帧线程；只保留最新帧 + 版本号；异常降级不崩
  - parse_pulse_action / format_action / scale_action：动作解析/格式化/坐标换算纯函数
  - PulseActuator(dry, backend)：动作注入（pyautogui 优先，否则 ctypes 键鼠 + 剪贴板粘贴）
  - parse_decision：模型文本 → {actions, say, note, done}（容忍代码围栏/杂质）
  - PulseLoop(task, planner, actor, frames, ...)：主循环（无变化不调模型、首步即动、取消即停、重试一次）
  - build_planner(model/base_url/key/post)：OpenAI 兼容多模态网关规划器

零新依赖（PIL / requests / win32clipboard 均已在项目环境里）；不依赖 pyautogui。
"""
from __future__ import annotations

import base64
import io
import json
import re
import threading
import time

DEFAULT_FPS = 3.0
DEFAULT_CHANGE_THR = 1.0    # 显著变化格数阈值（64×40 缩略图，灰度差≥10 的格子数 ≥ 阈值 → 算画面变化）
DEFAULT_CELL_THR = 10.0     # 单格灰度差阈值（过滤光标闪烁等微小抖动）
MASK_BOTTOM_RATIO = 0.05    # 底边 5% 任务栏带不计入帧差（避免时钟跳秒误触发）
DEFAULT_MAX_TURNS = 12
DEFAULT_MAX_EDGE = 1280
DEFAULT_QUALITY = 75
DEFAULT_WAIT_TIMEOUT = 6.0   # 动作后等画面变化的秒数（冷启动应用实测可到 4s+；画面一变立即返回）
DEFAULT_FIRST_TIMEOUT = 8.0
THUMB_SIZE = (64, 40)
MAX_ACTIONS_PER_STEP = 8


# ============================================================
# 1) 变化门控（纯函数）
# ============================================================
def frame_diff(prev, cur, thr=DEFAULT_CHANGE_THR, cell_thr=DEFAULT_CELL_THR):
    """灰度缩略图逐格比较 → (score, changed)。
    score = 显著变化格数（|差值| ≥ cell_thr 的格子数，float）；changed = score ≥ thr。
    用「格计数」而非全屏均值：小窗口里的数字变化（如计算器结果）只占极少像素，均值会被稀释到测不出；
    计数只看变化格有没有达到阈值，单格改动也能命中，同时 cell_thr 挡掉光标闪烁这类微小抖动。
    缺帧/长度不一致视为变化。"""
    if prev is None or cur is None:
        return (255.0, True)
    try:
        n = len(prev)
        if n == 0 or len(cur) != n:
            return (255.0, True)
        cnt = 0
        for a, b in zip(prev, cur):
            if abs(float(a) - float(b)) >= float(cell_thr):
                cnt += 1
    except Exception:
        return (255.0, True)
    score = float(cnt)
    return (score, score >= float(thr))


def _thumb_gray(img, size=THUMB_SIZE, mask_bottom_ratio=MASK_BOTTOM_RATIO):
    """PIL 图 → 缩略灰度像素列表（去掉底边任务栏带，用于帧差）。"""
    from PIL import Image
    w, h = int(size[0]), int(size[1])
    g = img.convert("L").resize((w, h), Image.BILINEAR)
    rows = max(1, int(round(h * (1.0 - float(mask_bottom_ratio)))))
    return [float(v) for v in g.tobytes()[: w * rows]]


def _encode_jpeg(img, max_edge=DEFAULT_MAX_EDGE, quality=DEFAULT_QUALITY):
    """PIL 图 → (jpeg_bytes, (w, h))；长边超过 max_edge 等比缩小。"""
    from PIL import Image
    w, h = img.size
    if max(w, h) > int(max_edge):
        scale = float(max_edge) / float(max(w, h))
        img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=int(quality))
    return buf.getvalue(), (int(img.size[0]), int(img.size[1]))


# ============================================================
# 2) 后台持续抓帧线程
# ============================================================
class FrameStream:
    """后台持续抓屏：只保留最新帧 + 内容版本号（变化才 +1）。
    grab 可注入（测试用假图）；抓屏/编码异常只记 last_error，不抛到主流程。"""

    def __init__(self, grab=None, fps=DEFAULT_FPS, change_thr=DEFAULT_CHANGE_THR,
                 max_edge=DEFAULT_MAX_EDGE, quality=DEFAULT_QUALITY):
        self._grab = grab
        self.fps = max(0.2, min(20.0, float(fps or DEFAULT_FPS)))
        self.change_thr = float(DEFAULT_CHANGE_THR if change_thr is None else change_thr)
        self.max_edge = int(max_edge)
        self.quality = int(quality)
        self._lock = threading.Lock()
        self._jpeg = None
        self._size = (0, 0)       # 截图（缩放后）像素
        self._screen = (0, 0)     # 真实屏幕像素
        self._version = 0
        self._changed = False
        self._prev_thumb = None
        self._score = 0.0
        self._last_error = None
        self._stop = threading.Event()
        self._thread = None

    def _grab_image(self):
        if self._grab is not None:
            return self._grab()
        from PIL import ImageGrab
        return ImageGrab.grab()

    def read_once(self):
        """抓一帧并判定变化。返回 (version, changed)；失败返回 None（不抛）。"""
        try:
            img = self._grab_image()
            if img is None:
                raise RuntimeError("抓屏返回空")
            img = img.convert("RGB")
            screen = (int(img.size[0]), int(img.size[1]))
            thumb = _thumb_gray(img)
            jpeg, size = _encode_jpeg(img, self.max_edge, self.quality)
            with self._lock:
                prev = self._prev_thumb
                prev_screen = self._screen
            score, changed = frame_diff(prev, thumb, self.change_thr)
            if prev is not None and prev_screen != (0, 0) and prev_screen != screen:
                changed = True  # 分辨率/投屏切换也算变化
            with self._lock:
                self._score = score
                self._prev_thumb = thumb
                self._jpeg = jpeg
                self._size = size
                self._screen = screen
                self._last_error = None
                if prev is None or changed:
                    self._version += 1
                    self._changed = True
                else:
                    self._changed = False
                return (self._version, changed)
        except Exception as e:
            with self._lock:
                self._last_error = "%s: %s" % (type(e).__name__, e)
            return None

    def run(self):
        interval = 1.0 / self.fps
        while not self._stop.is_set():
            t0 = time.time()
            self.read_once()
            remain = interval - (time.time() - t0)
            if remain > 0:
                self._stop.wait(remain)

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self.run, name="pulse-stream", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout=1.5):
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=timeout)
        self._thread = None

    def latest(self):
        """(jpeg_bytes|None, version, last_changed)。"""
        with self._lock:
            return (self._jpeg, self._version, self._changed)

    def sizes(self):
        """((图宽,图高), (屏宽,屏高))。"""
        with self._lock:
            return (self._size, self._screen)

    def error(self):
        with self._lock:
            return self._last_error

    def wait_change(self, since_version, timeout=DEFAULT_WAIT_TIMEOUT):
        """等版本号超过 since_version；超时/已停返回 False。"""
        deadline = time.time() + max(0.0, float(timeout))
        while True:
            with self._lock:
                ver = self._version
            if ver > since_version:
                return True
            if self._stop.is_set():
                return False
            if time.time() >= deadline:
                return False
            time.sleep(0.04)

    def wait_frame(self, timeout=DEFAULT_FIRST_TIMEOUT):
        """等首帧；返回 latest() 三元组（超时 jpeg 仍为 None）。"""
        deadline = time.time() + max(0.0, float(timeout))
        while True:
            with self._lock:
                if self._jpeg is not None:
                    return (self._jpeg, self._version, self._changed)
            if time.time() >= deadline:
                return self.latest()
            time.sleep(0.04)


# ============================================================
# 3) 动作解析 / 格式化 / 坐标换算（纯函数）
# ============================================================
class PulseActionError(RuntimeError):
    pass


def _num(s):
    s = str(s).strip()
    v = float(s)
    return int(v) if v.is_integer() else v


def parse_pulse_action(text):
    """动作字符串 → dict；无法解析返回 None。
    支持：move / click / double / drag / scroll / type / key(press/hotkey) / wait。"""
    s = str(text or "").strip()
    if not s:
        return None
    m = re.match(r"^([a-zA-Z_]+)\b\s*(.*)$", s)
    if not m:
        return None
    kind = m.group(1).lower()
    rest = m.group(2).strip()
    if kind == "move":
        p = rest.split()
        if len(p) < 2:
            return None
        try:
            return {"kind": "move", "x": _num(p[0]), "y": _num(p[1])}
        except Exception:
            return None
    if kind == "click":
        p = rest.split()
        if len(p) < 2:
            return None
        try:
            x, y = _num(p[0]), _num(p[1])
        except Exception:
            return None
        btn, cnt = "left", 1
        for tok in p[2:]:
            t = tok.lower()
            if t in ("left", "right", "middle"):
                btn = t
            elif re.fullmatch(r"x\d+", t):
                cnt = max(1, min(5, int(t[1:])))
            elif t.isdigit():
                cnt = max(1, min(5, int(t)))
            else:
                return None
        return {"kind": "click", "x": x, "y": y, "button": btn, "count": cnt}
    if kind == "double":
        p = rest.split()
        if len(p) < 2:
            return None
        try:
            return {"kind": "double", "x": _num(p[0]), "y": _num(p[1])}
        except Exception:
            return None
    if kind == "drag":
        p = rest.split()
        if len(p) < 4:
            return None
        try:
            x1, y1, x2, y2 = [_num(t) for t in p[:4]]
        except Exception:
            return None
        return {"kind": "drag", "x1": x1, "y1": y1, "x2": x2, "y2": y2}
    if kind == "scroll":
        p = rest.split()
        if len(p) < 4:
            return None
        try:
            x, y, dx, dy = [_num(t) for t in p[:4]]
        except Exception:
            return None
        return {"kind": "scroll", "x": x, "y": y, "dx": dx, "dy": dy}
    if kind == "type":
        if not rest:
            return {"kind": "type", "text": ""}
        q = rest[0]
        if q in "\"'":
            body, i = [], 1
            while i < len(rest):
                ch = rest[i]
                if ch == "\\" and i + 1 < len(rest):
                    nxt = rest[i + 1]
                    body.append({"n": "\n", "t": "\t", "r": "\r", "\\": "\\",
                                 '"': '"', "'": "'"}.get(nxt, nxt))
                    i += 2
                    continue
                if ch == q:
                    break
                body.append(ch)
                i += 1
            return {"kind": "type", "text": "".join(body)}
        return {"kind": "type", "text": rest}
    if kind in ("key", "press", "hotkey"):
        if not rest:
            return None
        return {"kind": "key", "combo": rest.strip()}
    if kind == "wait":
        p = rest.split()
        try:
            ms = int(float(p[0]))
        except Exception:
            return None
        return {"kind": "wait", "ms": max(0, min(10000, ms))}
    return None


def format_action(act, limit=60):
    """动作 dict → 日志/摘要短串。"""
    if not isinstance(act, dict):
        return ""
    k = act.get("kind")
    if k == "move":
        s = "move %s %s" % (act.get("x"), act.get("y"))
    elif k == "click":
        s = "click %s %s" % (act.get("x"), act.get("y"))
        if act.get("button", "left") != "left":
            s += " " + str(act.get("button"))
        if int(act.get("count", 1)) > 1:
            s += " x%d" % int(act["count"])
    elif k == "double":
        s = "double %s %s" % (act.get("x"), act.get("y"))
    elif k == "drag":
        s = "drag %s %s %s %s" % (act.get("x1"), act.get("y1"), act.get("x2"), act.get("y2"))
    elif k == "scroll":
        s = "scroll %s %s %s %s" % (act.get("x"), act.get("y"), act.get("dx"), act.get("dy"))
    elif k == "type":
        body = str(act.get("text", "")).replace("\\", "\\\\").replace('"', '\\"')
        body = body.replace("\n", "\\n").replace("\t", "\\t")
        s = 'type "%s"' % body
    elif k == "key":
        s = "key " + str(act.get("combo", ""))
    elif k == "wait":
        s = "wait %s" % act.get("ms")
    else:
        s = str(k or "")
    return s[:limit]


def scale_action(act, sx=1.0, sy=1.0):
    """把截图坐标换算到真实屏幕坐标（返回新 dict；sx/sy 为 None 或 <=0 视为 1）。"""
    sx = float(sx) if sx and float(sx) > 0 else 1.0
    sy = float(sy) if sy and float(sy) > 0 else 1.0
    out = dict(act)
    if abs(sx - 1.0) < 1e-6 and abs(sy - 1.0) < 1e-6:
        return out
    k = out.get("kind")
    try:
        if k in ("move", "click", "double"):
            out["x"] = int(round(float(out["x"]) * sx))
            out["y"] = int(round(float(out["y"]) * sy))
        elif k == "drag":
            for kk, sc in (("x1", sx), ("y1", sy), ("x2", sx), ("y2", sy)):
                out[kk] = int(round(float(out[kk]) * sc))
        elif k == "scroll":
            out["x"] = int(round(float(out["x"]) * sx))
            out["y"] = int(round(float(out["y"]) * sy))
    except Exception:
        pass
    return out


# ============================================================
# 4) 动作注入（Windows：pyautogui 优先，否则 ctypes 键鼠 + 剪贴板粘贴）
# ============================================================
_VK = {
    "ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10,
    "win": 0x5B, "cmd": 0x5B, "super": 0x5B,
    "return": 0x0D, "enter": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "ins": 0x2D, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21,
    "pagedown": 0x22, "pgdn": 0x22, "capslock": 0x14, "printscreen": 0x2C,
    "minus": 0xBD, "equal": 0xBB, "comma": 0xBC, "period": 0xBE, "slash": 0xBF,
    "backslash": 0xDC, "semicolon": 0xBA, "quote": 0xDE,
    ",": 0xBC, ".": 0xBE, "/": 0xBF, "-": 0xBD, "=": 0xBB, ";": 0xBA,
    "'": 0xDE, "[": 0xDB, "]": 0xDD, "\\": 0xDC, "`": 0xC0,
}
_MODS = ("ctrl", "control", "alt", "shift", "win", "cmd", "super")


def _vk_of(name):
    t = str(name or "").strip().lower()
    if not t:
        return None
    if t in _VK:
        return _VK[t]
    if len(t) == 1 and t.isalnum():
        return ord(t.upper())
    m = re.fullmatch(r"f(\d{1,2})", t)
    if m and 1 <= int(m.group(1)) <= 24:
        return 0x70 + int(m.group(1)) - 1
    return None


def _ensure_dpi_aware():
    """进程声明 DPI 感知：否则 150% 缩放屏上 SetCursorPos/GetSystemMetrics 走逻辑坐标（1707×1067），
    与截图物理像素（2560×1600）不一致 → 点击全部打偏。幂等；失败静默（无 DPI 环境不受影响）。"""
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class _WinBackend:
    """真实 Windows 键鼠后端：ctypes（零新依赖）；文字走剪贴板 + Ctrl+V（中文可靠）。"""

    def __init__(self):
        import ctypes
        _ensure_dpi_aware()
        self._ct = ctypes
        self._u32 = ctypes.windll.user32

    def _move(self, x, y):
        self._u32.SetCursorPos(int(round(float(x))), int(round(float(y))))

    def _button(self, button):
        return {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010),
                "middle": (0x0020, 0x0040)}.get(str(button or "left").lower(), (0x0002, 0x0004))

    def move(self, x, y):
        self._move(x, y)

    def click(self, x, y, button="left", count=1):
        self._move(x, y)
        time.sleep(0.03)
        dn, up = self._button(button)
        for _ in range(max(1, int(count))):
            self._u32.mouse_event(dn, 0, 0, 0, 0)
            time.sleep(0.015)
            self._u32.mouse_event(up, 0, 0, 0, 0)
            time.sleep(0.04)

    def double(self, x, y):
        self.click(x, y, "left", 2)

    def drag(self, x1, y1, x2, y2):
        self._move(x1, y1)
        time.sleep(0.03)
        self._u32.mouse_event(0x0002, 0, 0, 0, 0)
        steps = 12
        for i in range(1, steps + 1):
            self._u32.SetCursorPos(int(round(float(x1) + (float(x2) - float(x1)) * i / steps)),
                                   int(round(float(y1) + (float(y2) - float(y1)) * i / steps)))
            time.sleep(0.015)
        self._u32.mouse_event(0x0004, 0, 0, 0, 0)

    def scroll(self, x, y, dy):
        self._move(x, y)
        time.sleep(0.02)
        notches = max(1, min(20, int(round(abs(float(dy)) / 100.0)) or 1))
        data = -120 if float(dy) > 0 else 120
        for _ in range(notches):
            self._u32.mouse_event(0x0800, 0, 0, data, 0)
            time.sleep(0.02)

    def _vk_event(self, vk, up=False):
        self._u32.keybd_event(int(vk), 0, 2 if up else 0, 0)
        time.sleep(0.012)

    def key(self, combo):
        toks = [t.strip() for t in str(combo or "").split("+") if t.strip()]
        if not toks:
            raise PulseActionError("空按键")
        main = toks[-1]
        mods = toks[:-1]
        mod_vks = []
        for mname in mods:
            vk = _vk_of(mname)
            if vk is None:
                raise PulseActionError("未知修饰键: %s" % mname)
            mod_vks.append(vk)
        mvk = _vk_of(main)
        if mvk is None:
            raise PulseActionError("未知按键: %s" % main)
        for vk in mod_vks:
            self._vk_event(vk)
        try:
            self._vk_event(mvk)
        finally:
            self._vk_event(mvk, True)
            for vk in reversed(mod_vks):
                self._vk_event(vk, True)

    def _paste(self, text):
        try:
            import win32clipboard as cb
            import win32con
        except Exception as e:
            raise PulseActionError("剪贴板不可用（win32clipboard 缺失）: %s" % e)
        ok = False
        for _ in range(6):
            try:
                cb.OpenClipboard()
                ok = True
                break
            except Exception:
                time.sleep(0.05)
        if not ok:
            raise PulseActionError("剪贴板被占用")
        try:
            cb.EmptyClipboard()
            cb.SetClipboardData(win32con.CF_UNICODETEXT, str(text))
        finally:
            try:
                cb.CloseClipboard()
            except Exception:
                pass
        self.key("ctrl+v")

    def type_text(self, text):
        self._paste(text)

    def wait(self, ms):
        time.sleep(max(0.0, float(ms)) / 1000.0)


class PulseActuator:
    """动作注入壳：dry=True 只返回标签不注入；backend 可注入（测试用假后端）。"""

    def __init__(self, dry=False, backend=None, log=None):
        self.dry = bool(dry)
        self._backend = backend
        self._log = log

    def _get_backend(self):
        if self._backend is None:
            try:
                self._backend = _WinBackend()
            except Exception as e:
                raise PulseActionError("动作注入不可用: %s: %s" % (type(e).__name__, e))
        return self._backend

    def execute(self, act, scale=(1.0, 1.0)):
        """执行一个动作 dict，返回动作标签；失败抛 PulseActionError。"""
        if not isinstance(act, dict):
            raise PulseActionError("非法动作: %r" % (act,))
        sx, sy = (scale or (1.0, 1.0))
        a = scale_action(act, sx, sy)
        tag = format_action(act)
        if self.dry:
            return tag
        b = self._get_backend()
        k = a.get("kind")
        try:
            if k == "move":
                b.move(a["x"], a["y"])
            elif k == "click":
                b.click(a["x"], a["y"], a.get("button", "left"), int(a.get("count", 1)))
            elif k == "double":
                b.double(a["x"], a["y"])
            elif k == "drag":
                b.drag(a["x1"], a["y1"], a["x2"], a["y2"])
            elif k == "scroll":
                b.scroll(a["x"], a["y"], a["dy"])
            elif k == "type":
                b.type_text(a.get("text", ""))
            elif k == "key":
                b.key(a.get("combo", ""))
            elif k == "wait":
                b.wait(a.get("ms", 0))
            else:
                raise PulseActionError("未知动作: %s" % k)
        except PulseActionError:
            raise
        except Exception as e:
            raise PulseActionError("%s 执行失败: %s: %s" % (tag, type(e).__name__, e))
        return tag


# ============================================================
# 5) 模型决策解析（纯函数）
# ============================================================
def _norm_decision(d):
    if not isinstance(d, dict):
        return None
    acts = d.get("actions")
    if acts is None:
        acts = []
    if isinstance(acts, str):
        acts = [acts]
    if not isinstance(acts, list):
        return None
    actions = [a.strip() for a in acts if isinstance(a, str) and a.strip()]
    done = bool(d.get("done"))
    say = str(d.get("say") or "").strip()
    note = str(d.get("note") or "").strip()
    if not actions and not done and not say:
        return None
    return {"actions": actions[:MAX_ACTIONS_PER_STEP], "done": done, "say": say, "note": note}


def parse_decision(text):
    """模型文本 → {actions, say, note, done}；容忍 ```json 围栏与前后杂字；失败返回 None。"""
    s = str(text or "").strip()
    if not s:
        return None
    if "```" in s:
        s = re.sub(r"```[a-zA-Z]*", "", s).replace("```", "").strip()
    a = s.find("{")
    b = s.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        d = json.loads(s[a:b + 1])
    except Exception:
        return None
    return _norm_decision(d)


# ============================================================
# 6) 多模态规划器（OpenAI 兼容网关）
# ============================================================
def _default_post(url, payload, headers, timeout):
    import requests
    r = requests.post(url, json=payload, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r.json()


def build_planner(model, base_url, key, post=None, timeout=60.0):
    """返回 planner(req) -> 模型文本（str）。req = {task, history, image, size, screen}。"""
    import pulse_prompt

    def plan(req):
        payload = pulse_prompt.build_plan_payload(req, model)
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = "Bearer " + str(key)
        url = str(base_url).rstrip("/") + "/chat/completions"
        data = (post or _default_post)(url, payload, headers, timeout)
        content = data["choices"][0]["message"].get("content")
        if isinstance(content, list):
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        return str(content or "")

    return plan


# ============================================================
# 7) 主循环
# ============================================================
class PulseLoop:
    """流式看屏 → 决策 → 注入 → 等画面变化 → 下一步。
    约束：首步立即调模型；之后画面版本不变则最多等 wait_timeout 秒，仍无变化就结束（不重复调模型）；
    取消信号（停止词刹车/改口）即停、不再注入；规划解析失败重试一次；步数上限 max_turns。"""

    def __init__(self, task, planner, actor, frames, max_turns=DEFAULT_MAX_TURNS,
                 cancel=None, wait_timeout=DEFAULT_WAIT_TIMEOUT, first_timeout=DEFAULT_FIRST_TIMEOUT,
                 history_limit=6, log=None, sleep_fn=None):
        self.task = str(task or "").strip()
        self.planner = planner
        self.actor = actor
        self.frames = frames
        self.max_turns = max(1, int(max_turns or DEFAULT_MAX_TURNS))
        self.cancel = cancel
        self.wait_timeout = float(wait_timeout)
        self.first_timeout = float(first_timeout)
        self.history_limit = max(1, int(history_limit))
        self.log = log if log is not None else (lambda s: None)
        self.sleep_fn = sleep_fn or time.sleep
        self.planner_calls = 0

    def _canceled(self):
        if self.cancel is None:
            return False
        try:
            return bool(self.cancel())
        except Exception:
            return False

    def _sizes(self):
        try:
            size, screen = self.frames.sizes()
        except Exception:
            size, screen = ((0, 0), (0, 0))
        return (size or (0, 0)), (screen or (0, 0))

    def _scale(self, size, screen):
        try:
            if size and screen and size[0] and size[1] and screen[0] and screen[1]:
                return (float(screen[0]) / float(size[0]), float(screen[1]) / float(size[1]))
        except Exception:
            pass
        return (1.0, 1.0)

    def _sleep(self, sec):
        end = time.time() + max(0.0, float(sec))
        while True:
            if self._canceled():
                return
            left = end - time.time()
            if left <= 0:
                return
            self.sleep_fn(min(0.05, left))

    def _ask(self, req):
        """调规划器并解析；失败重试一次，两次都失败返回 None。"""
        for _ in range(2):
            if self._canceled():
                return None
            self.planner_calls += 1
            try:
                out = self.planner(req)
            except Exception as e:
                self.log("  [pulse·规划失败] %s: %s" % (type(e).__name__, e))
                out = None
            dec = out if isinstance(out, dict) else parse_decision(out)
            if isinstance(dec, dict):
                dec = _norm_decision(dec) if "actions" in dec or "done" in dec or "say" in dec else None
            if dec is not None:
                return dec
        return None

    def _result(self, ok, turns, actions, say, t0, reason):
        return {"ok": bool(ok), "turns": int(turns), "actions": list(actions), "say": say,
                "elapsed_ms": int((time.time() - t0) * 1000), "reason": reason,
                "planner_calls": self.planner_calls}

    def run(self):
        t0 = time.time()
        self.planner_calls = 0
        actions_all, history, say = [], [], ""
        ok, reason, turns = False, "未开始", 0

        if hasattr(self.frames, "wait_frame"):
            jpeg, ver, _ = self.frames.wait_frame(self.first_timeout)
        else:
            jpeg, ver, _ = self.frames.latest()
        if jpeg is None:
            self.log("  [pulse] 无画面（抓屏失败或超时）")
            return self._result(False, 0, actions_all, "", t0, "无画面")
        seen_ver = ver

        while turns < self.max_turns:
            if self._canceled():
                reason = "取消"
                break
            jpeg, ver, _ = self.frames.latest()
            if turns > 0 and ver == seen_ver:
                # 画面没变：等一会儿看有没有变化；没有就收手（不重复调模型）
                if not self.frames.wait_change(seen_ver, self.wait_timeout):
                    reason = "画面无变化"
                    break
                jpeg, ver, _ = self.frames.latest()
            seen_ver = ver
            size, screen = self._sizes()
            req = {"task": self.task, "history": list(history), "image": jpeg,
                   "size": size, "screen": screen, "step": turns + 1}
            dec = self._ask(req)
            if dec is None:
                reason = "规划解析失败" if not self._canceled() else "取消"
                break
            turns += 1
            scale = self._scale(size, screen)
            step_acts = []
            for i, raw in enumerate(dec["actions"], 1):
                if self._canceled():
                    break
                act = parse_pulse_action(raw) if isinstance(raw, str) else None
                if act is None:
                    self.log("  [pulse·忽略] 无法解析动作: %s" % str(raw)[:80])
                    continue
                tag = format_action(act)
                try:
                    if act["kind"] == "wait":
                        self._sleep(act["ms"] / 1000.0)
                    else:
                        self.actor.execute(act, scale=scale)
                except Exception as e:
                    self.log("  [pulse·动作失败] %s → %s: %s" % (tag, type(e).__name__, e))
                    continue
                step_acts.append(tag)
                actions_all.append(tag)
                self.log("  cmd %d.%d  %s" % (turns, i, tag))
            if dec["say"]:
                say = dec["say"]
                if dec["done"]:
                    self.log("  result: " + say[:175])
            history.append({"step": turns, "actions": step_acts,
                            "say": dec["say"], "note": dec["note"]})
            if len(history) > self.history_limit:
                history = history[-self.history_limit:]
            if dec["done"]:
                ok, reason = True, "完成"
                break
            if not dec["actions"]:
                reason = "模型只回话未给动作"
                break
            if self._canceled():
                reason = "取消"
                break
        else:
            reason = "达到步数上限"
        if self._canceled() and not ok:
            reason = "取消"
        if not ok:
            self.log("  [pulse·结束] %s（%d 步 / %d 次规划）" % (reason, turns, self.planner_calls))
        return self._result(ok, turns, actions_all, say, t0, reason)
