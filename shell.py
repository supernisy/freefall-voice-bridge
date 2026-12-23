"""常驻桌面壳 shell.py（add-desktop-shell，P2-1，v0.37.0）。

给语音座舱一个能天天用的外形（对标 SkyDive 常驻 App），全部本机、零新增必装依赖：
  - 状态模型 ShellState（纯函数，可单测）：idle/listening/thinking/acting/speaking/stopped -> 文案/颜色
  - 单实例锁 SingleInstanceLock：Windows 命名 mutex（非 Windows 锁文件），避免双开抢麦克风
  - 置顶半透明状态浮层 TkOverlay：tkinter 内置；显示 状态 + 当前任务一行 + 点 Stop 即停
  - 全局 Stop 热键 HotkeyListener：Windows RegisterHotKey（默认 Ctrl+Alt+Space，可配）
  - 托盘图标 TrayIcon：pystray 可选依赖，缺失优雅降级为无托盘（热键/浮层照常）
  - ShellController / start_shell(bridge)：把组件接到 voice_bridge（状态回调、热键=刹车同路径）

依赖策略：本模块顶层不 import tkinter / pystray；--shell off 时 voice_bridge 不加载本模块。
测试：组件均可注入假工厂（test_desktop_shell.py），不弹真窗口。
"""
import os
import tempfile
import threading
import time

DEFAULT_HOTKEY = "ctrl+alt+space"
DEFAULT_LOCK_NAME = "FreefallCockpitShell"
TASK_MAX_CHARS = 24
OVERLAY_ALPHA = 0.86
OVERLAY_W = 320
OVERLAY_H = 74

# 状态 -> 文案 / 颜色 / 圆点（浮层 + 托盘共用）
STATE_META = {
    "idle":      {"label": "待命",   "color": "#6b7280", "dot": "○"},
    "listening": {"label": "在听",   "color": "#22c55e", "dot": "●"},
    "thinking":  {"label": "在想",   "color": "#eab308", "dot": "●"},
    "acting":    {"label": "在做",   "color": "#3b82f6", "dot": "●"},
    "speaking":  {"label": "在说",   "color": "#a855f7", "dot": "●"},
    "stopped":   {"label": "已停止", "color": "#ef4444", "dot": "■"},
}
SHELL_STATES = tuple(STATE_META)


# ============================================================
# 1) 纯函数 / 状态模型
# ============================================================
def state_meta(state):
    """状态元信息（未知状态回退 idle，不抛异常）。"""
    return STATE_META.get(str(state or "").strip().lower(), STATE_META["idle"])


def state_label(state):
    return state_meta(state)["label"]


def state_color(state):
    return state_meta(state)["color"]


def truncate_task(text, limit=TASK_MAX_CHARS):
    """当前任务一行显示：空白折叠为单空格；超长截到 limit 字符以内（末尾 …）。"""
    s = " ".join(str(text or "").split())
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = TASK_MAX_CHARS
    if limit <= 0:
        return ""
    if len(s) <= limit:
        return s
    return s[:max(0, limit - 1)] + "…"


def status_text(state, task=""):
    """浮层/托盘一行文案：「在做 · 打开记事本」。"""
    label = state_label(state)
    t = truncate_task(task)
    return f"{label} · {t}" if t else label


class ShellState:
    """桌面壳状态纯模型：state + task；set() 返回自身；snapshot() 给 UI 线程传值。"""

    def __init__(self, state="idle", task=""):
        self.state = "idle"
        self.task = ""
        self.updated_at = time.time()
        self.set(state, task)

    def set(self, state, task=None):
        """切状态。task=None 保留当前任务文本；"" 清空；新串替换。未知状态回退 idle。"""
        st = str(state or "").strip().lower()
        if st not in STATE_META:
            st = "idle"
        self.state = st
        if task is not None:
            self.task = " ".join(str(task or "").split())
        self.updated_at = time.time()
        return self

    def text(self):
        return status_text(self.state, self.task)

    def snapshot(self):
        m = state_meta(self.state)
        return {"state": self.state, "label": m["label"], "color": m["color"], "dot": m["dot"],
                "task": truncate_task(self.task), "text": self.text(), "updated_at": self.updated_at}

    def __repr__(self):
        return f"ShellState({self.state!r}, {truncate_task(self.task)!r})"


def _hotkey_tokens(spec):
    if isinstance(spec, (list, tuple)):
        raw = [str(x).strip().lower() for x in spec if str(x).strip()]
    else:
        raw = [t.strip().lower() for t in str(spec or "").replace("-", "+").split("+") if t.strip()]
    if not raw:
        raise ValueError("热键为空")
    return raw


def hotkey_display(spec=DEFAULT_HOTKEY):
    """规范化显示：ctrl+alt+space -> Ctrl+Alt+Space（无法解析则原样返回）。"""
    try:
        toks = _hotkey_tokens(spec)
        out = []
        for t in toks:
            if t in ("ctrl", "alt", "shift", "win", "space", "enter", "esc", "tab"):
                out.append(t.capitalize())
            else:
                out.append(t.upper())
        return "+".join(out)
    except Exception:
        return str(spec or "")


MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN = 0x0001, 0x0002, 0x0004, 0x0008
_MOD_MAP = {"alt": MOD_ALT, "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
            "shift": MOD_SHIFT, "win": MOD_WIN, "super": MOD_WIN, "meta": MOD_WIN}
_VK_NAMED = {"space": 0x20, "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
             "tab": 0x09, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
             "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23,
             "pageup": 0x21, "pagedown": 0x22, "up": 0x26, "down": 0x28,
             "left": 0x25, "right": 0x27}


def parse_hotkey(spec=DEFAULT_HOTKEY):
    """解析热键字符串 -> (mods, vk)（Windows RegisterHotKey 所需）。非法抛 ValueError。
    支持 ctrl/alt/shift/win + 单个主键（a-z、0-9、f1-f24、space/enter/esc/tab…）。"""
    toks = _hotkey_tokens(spec)
    mods = 0
    vk = None
    for t in toks:
        if t in _MOD_MAP:
            mods |= _MOD_MAP[t]
            continue
        if vk is not None:
            raise ValueError(f"热键含多个主键: {spec!r}")
        if t in _VK_NAMED:
            vk = _VK_NAMED[t]
        elif len(t) == 1 and t.isalnum():
            vk = ord(t.upper())
        elif t.startswith("f") and t[1:].isdigit() and 1 <= int(t[1:]) <= 24:
            vk = 0x6F + int(t[1:])  # F1 = 0x70
        else:
            raise ValueError(f"未知按键 {t!r}（热键 {spec!r}）")
    if vk is None:
        raise ValueError(f"热键缺少主键: {spec!r}")
    return mods, vk


# ============================================================
# 2) 单实例锁
# ============================================================
class SingleInstanceLock:
    """单实例锁：Windows 命名 mutex（Local\\<name>）；其他系统锁文件 + pid 判活。"""

    def __init__(self, name=DEFAULT_LOCK_NAME):
        self.name = str(name or DEFAULT_LOCK_NAME)
        self._handle = None
        self._path = None
        self.acquired = False
        self.error = ""

    def acquire(self):
        if self.acquired:
            return True
        if os.name == "nt":
            try:
                import ctypes
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
                k32.CreateMutexW.restype = ctypes.c_void_p
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                k32.CloseHandle.restype = ctypes.c_int
                h = k32.CreateMutexW(None, False, "Local\\" + self.name)
                err = ctypes.get_last_error()
                if not h:
                    self.error = f"CreateMutex 失败 err={err}"
                    return False
                if err == 183:  # ERROR_ALREADY_EXISTS
                    k32.CloseHandle(h)
                    self.error = "已有实例持有单实例锁"
                    return False
                self._handle = h
                self.acquired = True
                return True
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                return False
        path = os.path.join(tempfile.gettempdir(), self.name + ".lock")
        for _ in range(2):
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                self._path = path
                self.acquired = True
                return True
            except FileExistsError:
                try:
                    with open(path, "r", encoding="ascii") as f:
                        pid = int((f.read() or "0").strip() or "0")
                    if pid > 0:
                        os.kill(pid, 0)
                        self.error = f"已有实例 pid={pid}"
                        return False
                except Exception:
                    pass
                try:
                    os.remove(path)
                except OSError:
                    pass
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                return False
        self.error = "锁文件被占用"
        return False

    def release(self):
        if not self.acquired:
            return
        try:
            if os.name == "nt" and self._handle:
                import ctypes
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CloseHandle.argtypes = [ctypes.c_void_p]
                k32.CloseHandle(ctypes.c_void_p(self._handle))
            elif self._path:
                os.remove(self._path)
        except Exception:
            pass
        finally:
            self._handle = None
            self._path = None
            self.acquired = False


# ============================================================
# 3) tkinter 置顶半透明浮层
# ============================================================
class TkOverlay:
    """置顶半透明状态浮层（tkinter 独立线程；线程安全经 queue 传快照）。
    外观：圆点 + 状态文字 + 任务一行 + 「停」按钮；可拖动；不占任务栏。
    tkinter 不可用 -> start() 抛异常，由上层降级。"""

    def __init__(self, state=None, on_stop=None, alpha=OVERLAY_ALPHA,
                 width=OVERLAY_W, height=OVERLAY_H):
        import queue
        self._q = queue.Queue()
        self._init_state = dict(state or ShellState().snapshot())
        self.on_stop = on_stop
        self.alpha = float(alpha)
        self.width = int(width)
        self.height = int(height)
        self.error = ""
        self.ok = False
        self._ready = threading.Event()
        self._done = threading.Event()
        self._thread = None
        self._root = None
        self._ui = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="shell-overlay", daemon=True)
        self._thread.start()
        self._ready.wait(3.0)
        if not self.ok:
            raise RuntimeError(self.error or "浮层启动超时")
        return True

    def _make_ui(self, tk, root):
        bg = "#111827"
        root.configure(bg=bg)
        try:
            sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        except Exception:
            sw, sh = 1920, 1080
        x = max(12, sw - self.width - 24)
        y = max(12, sh - self.height - 76)
        root.geometry(f"{self.width}x{self.height}+{x}+{y}")
        outer = tk.Frame(root, bg=bg, highlightthickness=2, highlightbackground="#374151")
        outer.pack(fill="both", expand=True)
        top = tk.Frame(outer, bg=bg)
        top.pack(fill="x", padx=10, pady=(8, 0))
        dot = tk.Label(top, text="●", bg=bg, fg="#22c55e",
                       font=("Microsoft YaHei UI", 11, "bold"))
        dot.pack(side="left")
        lab = tk.Label(top, text="待命", bg=bg, fg="#22c55e",
                       font=("Microsoft YaHei UI", 11, "bold"), anchor="w")
        lab.pack(side="left", padx=(4, 0))
        btn = tk.Button(top, text="■ 停", command=self._click_stop, bg="#b91c1c",
                        fg="#ffffff", activebackground="#dc2626", activeforeground="#ffffff",
                        relief="flat", bd=0, padx=10, pady=1, cursor="hand2",
                        font=("Microsoft YaHei UI", 9, "bold"))
        btn.pack(side="right")
        task = tk.Label(outer, text="", bg=bg, fg="#e5e7eb", anchor="w", justify="left",
                        font=("Microsoft YaHei UI", 9))
        task.pack(fill="x", padx=10, pady=(4, 8))
        ui = {"root": root, "outer": outer, "dot": dot, "label": lab,
              "task": task, "bg": bg, "button": btn}
        for w in (outer, top, dot, lab, task):
            w.bind("<Button-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)
        return ui

    def _run(self):
        """Tk 线程主体：创建与销毁都在本线程内；退出后在本线程 gc 回收，防跨线程 Tcl_AsyncDelete。"""
        root = None
        try:
            import tkinter as tk
            root = tk.Tk()
            self._root = root
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.attributes("-alpha", self.alpha)
            self._ui = self._make_ui(tk, root)
            self._apply(self._init_state)
            self.ok = True
            self._ready.set()
            root.after(60, self._drain)
            root.mainloop()
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            self.ok = False
            self._ready.set()
        finally:
            self._ready.set()
            try:
                if root is not None:
                    root.destroy()
            except Exception:
                pass
            self._ui = None
            self._root = None
            root = None
            try:
                import gc
                gc.collect()
            except Exception:
                pass
            self._done.set()

    def _drag_start(self, ev):
        self._dx, self._dy = ev.x_root, ev.y_root
        try:
            self._win_x, self._win_y = self._root.winfo_x(), self._root.winfo_y()
        except Exception:
            self._win_x = self._win_y = 0

    def _drag_move(self, ev):
        try:
            nx = self._win_x + (ev.x_root - self._dx)
            ny = self._win_y + (ev.y_root - self._dy)
            self._root.geometry(f"+{int(nx)}+{int(ny)}")
        except Exception:
            pass

    def _click_stop(self):
        self.update(ShellState("stopped").snapshot())
        cb = self.on_stop
        if callable(cb):
            try:
                cb()
            except Exception:
                pass

    def _apply(self, snap):
        ui = self._ui
        if not ui:
            return
        meta = state_meta(snap.get("state"))
        color = snap.get("color") or meta["color"]
        task = snap.get("task") or ""
        try:
            ui["dot"].config(text=meta["dot"], fg=color)
            ui["label"].config(text=snap.get("label") or meta["label"], fg=color)
            ui["task"].config(text=task if task else ("（空闲）" if snap.get("state") == "idle" else ""))
            ui["outer"].config(highlightbackground=color)
        except Exception:
            pass

    def _drain(self):
        try:
            while True:
                item = self._q.get_nowait()
                if item is None:
                    try:
                        self._root.destroy()
                    except Exception:
                        pass
                    return
                self._apply(item)
        except Exception:
            pass
        try:
            self._root.after(60, self._drain)
        except Exception:
            pass

    def update(self, snap):
        """任意线程可调：快照入队，Tk 线程 60ms 内刷新。"""
        try:
            self._q.put_nowait(dict(snap))
        except Exception:
            pass

    def stop(self):
        try:
            self._q.put_nowait(None)
        except Exception:
            pass
        t = self._thread
        if t and t.is_alive():
            self._done.wait(2.0)  # 等 Tk 线程自己销毁 root/回收解释器后再返回
            if t.is_alive():
                t.join(timeout=0.5)


# ============================================================
# 4) 全局 Stop 热键（Windows RegisterHotKey，不依赖第三方库）
# ============================================================
class HotkeyListener:
    """全局 Stop 热键监听线程（RegisterHotKey + PeekMessage 轮询，无窗口）。"""

    HOTKEY_ID = 0xF0FF

    def __init__(self, spec=DEFAULT_HOTKEY, on_hotkey=None, poll_sec=0.03):
        self.spec = spec or DEFAULT_HOTKEY
        self.mods, self.vk = parse_hotkey(self.spec)
        self.on_hotkey = on_hotkey
        self.poll_sec = float(poll_sec or 0.03)
        self.ok = False
        self.error = ""
        self.count = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = None

    @property
    def display(self):
        return hotkey_display(self.spec)

    def start(self):
        if os.name != "nt":
            self.error = "仅 Windows 支持全局热键"
            return False
        self._thread = threading.Thread(target=self._run, name="shell-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self.ok

    def _run(self):
        try:
            import ctypes
            from ctypes import wintypes
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            u32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int,
                                           wintypes.UINT, wintypes.UINT]
            u32.RegisterHotKey.restype = wintypes.BOOL
            u32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
            u32.UnregisterHotKey.restype = wintypes.BOOL
            u32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                         wintypes.UINT, wintypes.UINT, wintypes.UINT]
            u32.PeekMessageW.restype = wintypes.BOOL
            MOD_NOREPEAT = 0x4000
            if not u32.RegisterHotKey(None, self.HOTKEY_ID, self.mods | MOD_NOREPEAT, self.vk):
                err = ctypes.get_last_error()
                self.error = f"RegisterHotKey 失败（热键可能被其他程序占用，err={err}）"
                self._ready.set()
                return
            self.ok = True
            self._ready.set()
            msg = wintypes.MSG()
            WM_HOTKEY, WM_QUIT, PM_REMOVE = 0x0312, 0x0012, 1
            while not self._stop.is_set():
                if u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_HOTKEY:
                        self._fire()
                    elif msg.message == WM_QUIT:
                        break
                else:
                    time.sleep(self.poll_sec)
            u32.UnregisterHotKey(None, self.HOTKEY_ID)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            self._ready.set()
        finally:
            self._ready.set()

    def _fire(self):
        self.count += 1
        cb = self.on_hotkey
        if callable(cb):
            try:
                cb()
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=1.2)


# ============================================================
# 5) 托盘图标（pystray 可选依赖，缺失降级）
# ============================================================
def build_tray_actions(controller):
    """托盘菜单动作表 [(文案, 回调)]：听/停/状态/打开日志/退出。"""
    return [
        ("听（回到在听）", lambda: controller.on_listen()),
        ("停（立刻刹车）", lambda: controller.on_stop()),
        ("状态", lambda: controller.on_status()),
        ("打开日志目录", lambda: controller.on_open_log()),
        ("退出座舱", lambda: controller.on_quit()),
    ]


def make_tray_image(color="#22c55e", size=64):
    """生成托盘圆形图标（PIL Image），失败抛异常由 TrayIcon 降级。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m = max(2, size // 10)
    d.ellipse((m, m, size - m, size - m), fill=color)
    r = max(4, size // 5)
    c = size // 2
    d.ellipse((c - r // 2, c - r // 2, c + r // 2, c + r // 2), fill="#ffffff")
    return img


class TrayIcon:
    """系统托盘图标：pystray 未安装时 start() 返回 False（上层降级无托盘）。"""

    def __init__(self, controller):
        self.controller = controller
        self.ok = False
        self.error = ""
        self._icon = None
        self._thread = None

    def _title(self, snap=None):
        snap = snap or self.controller.state.snapshot()
        return ("freefall 座舱 · " + (snap.get("text") or ""))[:120]

    def start(self):
        try:
            import pystray
        except Exception as e:
            self.error = f"未安装 pystray（{type(e).__name__}）"
            return False
        try:
            snap = self.controller.state.snapshot()
            items = []
            for label, fn in build_tray_actions(self.controller):
                def _cb(icon, item, fn=fn):
                    try:
                        fn()
                    except Exception:
                        pass
                items.append(pystray.MenuItem(label, _cb, default=label.startswith("停")))
            self._icon = pystray.Icon("freefall-cockpit", make_tray_image(snap.get("color")),
                                      self._title(snap), menu=pystray.Menu(*items))
            self._thread = threading.Thread(target=self._run, name="shell-tray", daemon=True)
            self._thread.start()
            self.ok = True
            return True
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            self.ok = False
            return False

    def _run(self):
        try:
            self._icon.run()
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            self.ok = False

    def update(self, snap):
        if not self.ok or self._icon is None:
            return
        try:
            self._icon.icon = make_tray_image(snap.get("color"))
            self._icon.title = self._title(snap)
        except Exception:
            pass

    def stop(self):
        if self._icon is not None:
            try:
                self._icon.stop()
            except Exception:
                pass
        self._icon = None
        self.ok = False


# ============================================================
# 6) 控制器：把浮层/热键/托盘接到 Bridge
# ============================================================
class ShellController:
    """桌面壳总控：单实例锁 + 浮层 + 热键 + 托盘；set_state 由 Bridge 状态变化回调。"""

    def __init__(self, bridge=None, hotkey=DEFAULT_HOTKEY, lock_name=DEFAULT_LOCK_NAME,
                 overlay_enabled=True, tray_enabled=True, hotkey_enabled=True,
                 overlay_factory=None, hotkey_factory=None, tray_factory=None,
                 lock_factory=None, log_dir=None):
        self.bridge = bridge
        self.hotkey_spec = hotkey or DEFAULT_HOTKEY
        self.hotkey_display = hotkey_display(self.hotkey_spec)
        self.lock_name = lock_name or DEFAULT_LOCK_NAME
        self.overlay_enabled = bool(overlay_enabled)
        self.tray_enabled = bool(tray_enabled)
        self.hotkey_enabled = bool(hotkey_enabled)
        self._overlay_factory = overlay_factory or TkOverlay
        self._hotkey_factory = hotkey_factory or HotkeyListener
        self._tray_factory = tray_factory or TrayIcon
        self._lock_factory = lock_factory or SingleInstanceLock
        self.log_dir = log_dir
        self.state = ShellState()
        self._lock = threading.RLock()
        self.lock = None
        self.overlay = None
        self.hotkey_listener = None
        self.tray = None
        self.started = False
        self.stopped = False
        self.notes = []
        self.last_stop_reason = ""

    # ---- 生命周期 ----
    def start(self):
        if self.started:
            return True
        try:
            self.lock = self._lock_factory(self.lock_name)
            got = bool(self.lock.acquire())
        except Exception as e:
            got = False
            self.notes.append(f"单实例锁异常：{e}")
        if not got:
            self.notes.append("单实例锁：已有实例在运行")
            print("[壳] 已有座舱实例在运行（单实例锁）→ 本次不启动桌面壳（主流程照常）", flush=True)
            return False
        snap = self.state.snapshot()
        if self.overlay_enabled:
            try:
                ov = self._overlay_factory(snap, on_stop=self.on_stop_click)
                ok = ov.start()
                if ok is False:
                    raise RuntimeError(getattr(ov, "error", "") or "浮层启动失败")
                self.overlay = ov
            except Exception as e:
                self.notes.append(f"浮层不可用：{e}")
                print(f"[壳] 状态浮层不可用（{e}）→ 仅用热键/托盘", flush=True)
        if self.hotkey_enabled:
            try:
                hl = self._hotkey_factory(self.hotkey_spec, on_hotkey=self.on_hotkey)
                if hl.start():
                    self.hotkey_listener = hl
                else:
                    why = getattr(hl, "error", "") or "启动失败"
                    self.notes.append(f"热键不可用：{why}")
                    print(f"[壳] 全局热键不可用（{why}）→ 仍可用浮层 Stop/语音停", flush=True)
            except Exception as e:
                self.notes.append(f"热键不可用：{e}")
                print(f"[壳] 全局热键不可用（{e}）→ 仍可用浮层 Stop/语音停", flush=True)
        if self.tray_enabled:
            try:
                tr = self._tray_factory(self)
                if tr.start():
                    self.tray = tr
                else:
                    why = getattr(tr, "error", "") or "不可用"
                    self.notes.append(f"托盘不可用：{why}")
                    print(f"[壳] 托盘不可用（{why}）→ 降级无托盘（热键/浮层照常）", flush=True)
            except Exception as e:
                self.notes.append(f"托盘不可用：{e}")
                print(f"[壳] 托盘不可用（{e}）→ 降级无托盘（热键/浮层照常）", flush=True)
        self.started = True
        self.stopped = False
        print(f"[壳] 桌面壳已启动：Stop 热键 {self.hotkey_display}（与喊「停」同一刹车路径） | "
              f"浮层={'开' if self.overlay else '不可用'} | 托盘={'开' if self.tray else '不可用'}",
              flush=True)
        return True

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        for name, comp in (("浮层", self.overlay), ("热键", self.hotkey_listener), ("托盘", self.tray)):
            if comp is not None:
                try:
                    comp.stop()
                except Exception as e:
                    print(f"[壳] {name}停止异常（{type(e).__name__}: {e}）", flush=True)
        self.overlay = None
        self.hotkey_listener = None
        self.tray = None
        if self.started and self.lock is not None:  # 锁没拿到（单实例被占）时绝不误释放
            try:
                self.lock.release()
            except Exception:
                pass
        if self.started:
            print("[壳] 桌面壳已停止（单实例锁已释放）", flush=True)

    # ---- 状态回调 ----
    def set_state(self, state, task=None):
        with self._lock:
            self.state.set(state, task)
            snap = self.state.snapshot()
        self._push(snap)
        return snap

    def _push(self, snap):
        for comp in (self.overlay, self.tray):
            if comp is not None:
                try:
                    comp.update(snap)
                except Exception:
                    pass

    # ---- 用户动作（热键/浮层/托盘/控制台）----
    def _request_stop(self, reason):
        self.last_stop_reason = reason
        fn = getattr(self.bridge, "request_stop_threadsafe", None)
        if callable(fn):
            try:
                return bool(fn(reason))
            except Exception:
                return False
        return False

    def on_hotkey(self):
        """全局 Stop 热键 → 与语音「停」同一路径（Bridge.stop_task）。"""
        return self._request_stop("热键 Stop")

    def on_stop_click(self):
        """浮层/托盘点 Stop → 同上。"""
        return self._request_stop("浮层 Stop")

    def on_stop(self):
        return self.on_stop_click()

    def on_listen(self):
        snap = self.set_state("listening", "")
        return snap["text"]

    def on_status(self):
        txt = self.state.text()
        print(f"[壳] 状态：{txt}", flush=True)
        return txt

    def on_open_log(self):
        d = self.log_dir
        if not d:
            a = getattr(self.bridge, "args", None)
            d = getattr(a, "log_dir", None) or "logs"
        path = os.path.abspath(d)
        try:
            if os.name == "nt" and os.path.isdir(path):
                os.startfile(path)
        except Exception as e:
            print(f"[壳] 打开日志目录失败（{type(e).__name__}: {e}）：{path}", flush=True)
        return path

    def on_quit(self):
        fn = getattr(self.bridge, "request_quit_threadsafe", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                return False
        self.stop()
        return True


def start_shell(bridge, hotkey=None, log_dir=None, **kw):
    """启动桌面壳并挂到 bridge.shell（缺失依赖内部已优雅降级）；返回 ShellController。"""
    args = getattr(bridge, "args", None)
    hk = hotkey or getattr(args, "stop_hotkey", None) or DEFAULT_HOTKEY
    ld = log_dir or getattr(args, "log_dir", None) or "logs"
    ctrl = ShellController(bridge=bridge, hotkey=hk, log_dir=ld, **kw)
    ctrl.start()
    try:
        bridge.shell = ctrl
    except Exception:
        pass
    return ctrl


def _self_test():
    """shell.py 自检：状态模型 + 热键解析 + 单实例锁（不弹窗）。"""
    print("状态:", " | ".join(f"{k}={v['label']}" for k, v in STATE_META.items()))
    print("热键:", hotkey_display(DEFAULT_HOTKEY), "->", parse_hotkey(DEFAULT_HOTKEY))
    nm = DEFAULT_LOCK_NAME + "_selftest_" + str(os.getpid())
    lock = SingleInstanceLock(nm)
    ok1 = lock.acquire()
    ok2 = SingleInstanceLock(nm).acquire()
    lock.release()
    print("单实例锁: 首次=%s 二次=%s（应 True/False）" % (ok1, ok2))


if __name__ == "__main__":
    _self_test()
