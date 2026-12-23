"""add-desktop-shell 单测：状态模型纯函数 / 热键解析 / 单实例锁 / 控制器降级 / 热键即停 / 桥对接。
不弹真窗口、不碰真实桌面（全部假工厂）；真机冒烟另在文档记录。"""
import asyncio
import contextlib
import io
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import shell
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


# ============================================================
# 1. 状态模型纯函数
# ============================================================
chk(shell.SHELL_STATES == ("idle", "listening", "thinking", "acting", "speaking", "stopped"),
    "状态集合：idle/listening/thinking/acting/speaking/stopped")
chk([shell.state_label(s) for s in shell.SHELL_STATES] == ["待命", "在听", "在想", "在做", "在说", "已停止"],
    "状态文案：待命/在听/在想/在做/在说/已停止")
chk(all(shell.state_color(s).startswith("#") for s in shell.SHELL_STATES), "每个状态都有 # 颜色")
chk(shell.state_label("bogus") == "待命" and shell.state_color(None) == shell.STATE_META["idle"]["color"],
    "未知状态回退 idle")
chk(shell.state_label("ACTING") == "在做", "状态名大小写不敏感")

chk(shell.truncate_task("") == "" and shell.truncate_task(None) == "", "截断：空/None → 空串")
chk(shell.truncate_task("  打开\n  记事本  ") == "打开 记事本", "截断：空白折叠为单空格")
short = shell.truncate_task("打开记事本")
chk(short == "打开记事本", "截断：短任务原样")
long_task = "把桌面上的所有文件都移动到一个新建的文件夹里并重命名"
tl = shell.truncate_task(long_task)
chk(len(tl) == shell.TASK_MAX_CHARS and tl.endswith("…") and tl[:-1] == long_task[:shell.TASK_MAX_CHARS - 1],
    f"截断：超长截到 {shell.TASK_MAX_CHARS} 字以内末尾 …（{tl}）")
chk(shell.truncate_task("abc", 0) == "" and shell.truncate_task("abcdef", 4) == "abc…",
    "截断：limit=0 空 / limit=4 三字+…")
chk(shell.truncate_task("abcdef", "bad") == "abcdef", "截断：非法 limit 回退默认")

chk(shell.status_text("acting", "打开记事本") == "在做 · 打开记事本", "status_text：状态 · 任务")
chk(shell.status_text("thinking") == "在想" and shell.status_text("idle", "  ") == "待命",
    "status_text：无任务只显示状态")

st = shell.ShellState()
chk(st.state == "idle" and st.text() == "待命" and st.task == "", "ShellState 初始 idle/待命")
st.set("thinking", "打开记事本")
chk(st.text() == "在想 · 打开记事本", "ShellState.set 切状态带任务")
st.set("speaking")  # task=None 保留
chk(st.state == "speaking" and st.task == "打开记事本", "ShellState.set 不传任务 → 保留当前任务")
st.set("idle", "")
chk(st.state == "idle" and st.task == "" and st.text() == "待命", "ShellState.set('idle','') 清任务")
st.set("bogus", "x")
chk(st.state == "idle", "ShellState 未知状态回退 idle")
st.set("acting", "a\nb")
snap = st.snapshot()
chk(set(snap) >= {"state", "label", "color", "dot", "task", "text", "updated_at"},
    "snapshot 字段齐全")
chk(snap["state"] == "acting" and snap["label"] == "在做" and snap["task"] == "a b",
    f"snapshot 值正确（{snap['label']} / {snap['task']}）")
chk("ShellState" in repr(st), "repr 可读")

# ============================================================
# 2. 热键解析
# ============================================================
m, vk = shell.parse_hotkey("ctrl+alt+space")
chk(m == (shell.MOD_CONTROL | shell.MOD_ALT) and vk == 0x20, "parse_hotkey：ctrl+alt+space → (3, 0x20)")
chk(shell.hotkey_display("ctrl+alt+space") == "Ctrl+Alt+Space", "hotkey_display：Ctrl+Alt+Space")
chk(shell.parse_hotkey("Ctrl+Shift+S") == (shell.MOD_CONTROL | shell.MOD_SHIFT, ord("S")),
    "parse_hotkey：大小写不敏感 Ctrl+Shift+S")
chk(shell.parse_hotkey("alt+f4") == (shell.MOD_ALT, 0x73), "parse_hotkey：alt+f4 → F4=0x73")
chk(shell.parse_hotkey("win+space") == (shell.MOD_WIN, 0x20), "parse_hotkey：win+space")
chk(shell.parse_hotkey("ctrl-alt-a") == (shell.MOD_CONTROL | shell.MOD_ALT, ord("A")),
    "parse_hotkey：连字符分隔也可")
chk(shell.parse_hotkey(["ctrl", "alt", "space"]) == (3, 0x20), "parse_hotkey：列表形式")
bad = 0
for spec in ("", "ctrl+alt", "ctrl+a+b", "ctrl+foo", "ctrl+"):
    try:
        shell.parse_hotkey(spec)
    except ValueError:
        bad += 1
chk(bad == 5, f"parse_hotkey：5 种非法输入都抛 ValueError（{bad}/5）")
chk(shell.hotkey_display("ctrl+alt") == "Ctrl+Alt", "hotkey_display：缺主键也尽量展示")

# ============================================================
# 3. 单实例锁
# ============================================================
nm = "FreefallShellTest_%d_%d" % (os.getpid(), int(time.time() * 1000) % 1000000)
l1 = shell.SingleInstanceLock(nm)
l2 = shell.SingleInstanceLock(nm)
chk(l1.acquire() is True, "单实例锁：首次 acquire 成功")
chk(l1.acquire() is True, "单实例锁：重复 acquire 幂等 True")
chk(l2.acquire() is False and l2.error, f"单实例锁：同名第二实例被拒（{l2.error}）")
l1.release()
chk(l1.acquired is False, "单实例锁：release 后标记清除")
l3 = shell.SingleInstanceLock(nm)
chk(l3.acquire() is True, "单实例锁：释放后可再获取")
l3.release()
chk(shell.SingleInstanceLock(nm + "_x").acquire() is True, "单实例锁：不同名互不影响")

# ============================================================
# 假工厂 / 假桥
# ============================================================
class FakeLock:
    def __init__(self, name, allow=True):
        self.name = name
        self.allow = allow
        self.acquired = False
        self.released = False
        self.error = ""

    def acquire(self):
        self.acquired = self.allow
        if not self.allow:
            self.error = "已有实例"
        return self.allow

    def release(self):
        self.released = True
        self.acquired = False


class FakeOverlay:
    def __init__(self, state, on_stop=None, **kw):
        self.init = dict(state)
        self.on_stop = on_stop
        self.updates = []
        self.started = False
        self.stopped = False
        self.ok = True
        self.error = ""

    def start(self):
        self.started = True
        return True

    def update(self, snap):
        self.updates.append(dict(snap))

    def stop(self):
        self.stopped = True


class FakeHotkey:
    def __init__(self, spec, on_hotkey=None, **kw):
        self.spec = spec
        self.on_hotkey = on_hotkey
        self.ok = True
        self.error = ""
        self.started = False
        self.stopped = False
        self.count = 0

    def start(self):
        self.started = True
        return self.ok

    def stop(self):
        self.stopped = True

    def fire(self):
        self.count += 1
        if self.on_hotkey:
            self.on_hotkey()


class FakeTray:
    def __init__(self, controller):
        self.controller = controller
        self.updates = []
        self.started = False
        self.stopped = False
        self.ok = True
        self.error = ""

    def start(self):
        self.started = True
        return self.ok

    def update(self, snap):
        self.updates.append(dict(snap))

    def stop(self):
        self.stopped = True


class FakeBridge:
    def __init__(self):
        self.stops = []
        self.quits = 0
        self.args = None

    def request_stop_threadsafe(self, reason="热键 Stop"):
        self.stops.append(reason)
        return True

    def request_quit_threadsafe(self):
        self.quits += 1
        return True


def make_controller(allow_lock=True, overlay=True, hotkey=True, tray=True, **kw):
    made = {"overlay": [], "hotkey": [], "tray": [], "lock": []}

    def ov(*a, **k):
        o = FakeOverlay(*a, **k)
        made["overlay"].append(o)
        return o

    def hk(*a, **k):
        o = FakeHotkey(*a, **k)
        made["hotkey"].append(o)
        return o

    def tr(*a, **k):
        o = FakeTray(*a, **k)
        made["tray"].append(o)
        return o

    def lk(name):
        o = FakeLock(name, allow=allow_lock)
        made["lock"].append(o)
        return o

    bridge = FakeBridge()
    ctrl = shell.ShellController(bridge=bridge, overlay_enabled=overlay, tray_enabled=tray,
                                 hotkey_enabled=hotkey, overlay_factory=ov, hotkey_factory=hk,
                                 tray_factory=tr, lock_factory=lk, log_dir=HERE, **kw)
    return ctrl, bridge, made


# ============================================================
# 4. 控制器：启动/状态回调/热键即停/浮层即停/降级/停止
# ============================================================
buf = io.StringIO()
ctrl, bridge, made = make_controller()
with contextlib.redirect_stdout(buf):
    ok = ctrl.start()
out = buf.getvalue()
chk(ok is True and ctrl.started, "控制器：start 成功")
chk(made["lock"][0].acquired and made["lock"][0].name == shell.DEFAULT_LOCK_NAME,
    "控制器：先拿单实例锁（默认名 FreefallCockpitShell）")
chk(len(made["overlay"]) == 1 and made["overlay"][0].started, "控制器：浮层已启动（初始快照 idle）")
chk(made["overlay"][0].init["state"] == "idle" and made["overlay"][0].init["label"] == "待命",
    "控制器：浮层初始快照为 待命")
chk(len(made["hotkey"]) == 1 and made["hotkey"][0].started
    and made["hotkey"][0].spec == shell.DEFAULT_HOTKEY, "控制器：热键监听已启动（默认 ctrl+alt+space）")
chk(len(made["tray"]) == 1 and made["tray"][0].started, "控制器：托盘已启动")
chk("[壳] 桌面壳已启动" in out and "Ctrl+Alt+Space" in out and "浮层=开" in out and "托盘=开" in out,
    f"控制器：启动打印摘要（{out.strip().splitlines()[-1][:70]}）")
chk(ctrl.start() is True and len(made["overlay"]) == 1, "控制器：重复 start 幂等不重建组件")

# 状态回调 → 浮层/托盘同步
snap = ctrl.set_state("thinking", "打开记事本")
chk(snap["state"] == "thinking" and snap["label"] == "在想" and snap["task"] == "打开记事本",
    "set_state(thinking)：快照正确")
chk(made["overlay"][0].updates[-1]["label"] == "在想"
    and made["overlay"][0].updates[-1]["text"] == "在想 · 打开记事本",
    "set_state：浮层收到「在想 · 打开记事本」")
chk(made["tray"][0].updates[-1]["label"] == "在想", "set_state：托盘同步收到状态")
for stt, lab in (("acting", "在做"), ("speaking", "在说"), ("stopped", "已停止")):
    ctrl.set_state(stt)
    chk(made["overlay"][0].updates[-1]["label"] == lab, f"set_state({stt}) → 浮层「{lab}」")
chk(made["overlay"][0].updates[-1]["task"] == "打开记事本", "状态切换保留当前任务文本")
ctrl.set_state("listening", "")
chk(ctrl.state.text() == "在听", "set_state(listening,'') → 在听")

# 热键 → 同刹车路径
made["hotkey"][0].fire()
chk(bridge.stops == ["热键 Stop"] and ctrl.last_stop_reason == "热键 Stop",
    f"热键触发 → bridge.request_stop_threadsafe('热键 Stop')（{bridge.stops}）")
chk(made["hotkey"][0].count == 1, "热键计数 +1")
# 浮层 Stop 按钮
made["overlay"][0].on_stop()
chk(bridge.stops[-1] == "浮层 Stop", f"浮层点 Stop → request_stop_threadsafe('浮层 Stop')（{bridge.stops}）")
# 托盘动作表
acts = shell.build_tray_actions(ctrl)
labels = [a[0] for a in acts]
chk(len(acts) == 5 and any("听" in x for x in labels) and any(x.startswith("停") for x in labels)
    and "状态" in labels and any("日志" in x for x in labels) and any("退出" in x for x in labels),
    f"托盘菜单：听/停/状态/打开日志/退出（{labels}）")
acts[0][1]()  # 听
chk(ctrl.state.state == "listening", "托盘「听」→ 状态回在听")
n_stops = len(bridge.stops)
acts[1][1]()  # 停
chk(len(bridge.stops) == n_stops + 1 and bridge.stops[-1] == "浮层 Stop", "托盘「停」→ 同刹车路径")
status_ret = ctrl.on_status()
chk(status_ret == ctrl.state.text() and "在听" in status_ret, f"托盘「状态」→ 返回当前状态文案（{status_ret}）")
chk(ctrl.on_open_log() == os.path.abspath(HERE) and ctrl.log_dir == HERE, "托盘「打开日志」→ 返回日志目录绝对路径")
chk(ctrl.on_quit() is True and bridge.quits == 1, "托盘「退出」→ bridge.request_quit_threadsafe")

# 停止
with contextlib.redirect_stdout(io.StringIO()) as ob:
    ctrl.stop()
chk(made["overlay"][0].stopped and made["hotkey"][0].stopped and made["tray"][0].stopped,
    "stop()：浮层/热键/托盘全部停止")
chk(made["lock"][0].released, "stop()：单实例锁已释放")
chk("桌面壳已停止" in ob.getvalue(), "stop() 打印已停止")
ctrl.stop()
chk(made["overlay"][0].stopped, "stop() 幂等")

# 单实例锁被占 → 不启动壳但主流程不受影响
ctrl2, bridge2, made2 = make_controller(allow_lock=False)
with contextlib.redirect_stdout(io.StringIO()) as b2:
    ok2 = ctrl2.start()
chk(ok2 is False and not made2["overlay"] and not made2["hotkey"] and not made2["tray"],
    "单实例锁被占 → 不创建浮层/热键/托盘")
chk("单实例锁" in b2.getvalue() and "主流程照常" in b2.getvalue(),
    f"单实例锁被占 → 打印提示（{b2.getvalue().strip()[-30:]}）")
ctrl2.stop()
chk(not made2["lock"][0].released, "锁未获取时 stop 不误释放")

# 降级：浮层失败 → 热键/托盘照常
def bad_overlay(*a, **k):
    raise RuntimeError("无显示环境")

bridge3 = FakeBridge()
c3 = shell.ShellController(bridge=bridge3, overlay_factory=bad_overlay, hotkey_factory=FakeHotkey,
                           tray_factory=FakeTray, lock_factory=FakeLock)
with contextlib.redirect_stdout(io.StringIO()) as b3:
    ok3 = c3.start()
chk(ok3 is True and c3.overlay is None and c3.hotkey_listener is not None and c3.tray is not None,
    "降级：浮层失败 → 热键+托盘照常")
chk(any("浮层不可用" in n for n in c3.notes) and "状态浮层不可用" in b3.getvalue(),
    f"降级：notes/打印记录浮层不可用（{c3.notes}）")
with contextlib.redirect_stdout(io.StringIO()):
    c3.stop()


class FailHotkey(FakeHotkey):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.ok = False
        self.error = "热键被占用"


class FailTray(FakeTray):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.ok = False
        self.error = "未安装 pystray"


c4 = shell.ShellController(bridge=FakeBridge(), overlay_factory=FakeOverlay,
                           hotkey_factory=FailHotkey, tray_factory=FailTray, lock_factory=FakeLock)
with contextlib.redirect_stdout(io.StringIO()) as b4:
    ok4 = c4.start()
chk(ok4 is True and c4.overlay is not None and c4.hotkey_listener is None and c4.tray is None,
    "降级：热键/托盘不可用 → 浮层照常，控制器仍算启动")
chk(any("热键不可用" in n for n in c4.notes) and any("托盘不可用" in n for n in c4.notes),
    f"降级：notes 记录热键/托盘原因（{c4.notes}）")
chk("全局热键不可用" in b4.getvalue() and "托盘不可用" in b4.getvalue(),
    "降级：打印热键/托盘不可用")
with contextlib.redirect_stdout(io.StringIO()):
    c4.stop()

# 三件全不可用：仍拿锁、start True（壳降级为空壳，主流程继续）
c5 = shell.ShellController(bridge=FakeBridge(), overlay_factory=bad_overlay,
                           hotkey_factory=FailHotkey, tray_factory=FailTray, lock_factory=FakeLock)
with contextlib.redirect_stdout(io.StringIO()):
    ok5 = c5.start()
chk(ok5 is True and c5.overlay is None and c5.hotkey_listener is None and c5.tray is None,
    "降级：浮层/热键/托盘全不可用 → 仍返回 True（主流程继续）")
with contextlib.redirect_stdout(io.StringIO()):
    c5.stop()

# pystray 缺失：TrayIcon 优雅失败
if "pystray" not in sys.modules:
    ti = shell.TrayIcon(c5)
    ok_t = ti.start()
    chk(ok_t is False and "pystray" in ti.error, f"TrayIcon：未装 pystray → False 并说明（{ti.error}）")
try:
    img = shell.make_tray_image("#22c55e", 32)
    chk(img.size == (32, 32), "make_tray_image：PIL 生成 32x32 图标")
except Exception as e:
    chk(False, f"make_tray_image 异常 {e}")

# start_shell 挂 bridge.shell + 默认参数
class MiniBridge:
    args = type("A", (), {"stop_hotkey": "ctrl+shift+s", "log_dir": HERE})()

mb = MiniBridge()
c6 = shell.start_shell(mb, overlay_factory=FakeOverlay, hotkey_factory=FakeHotkey,
                       tray_factory=FakeTray, lock_factory=FakeLock)
chk(mb.shell is c6 and c6.hotkey_spec == "ctrl+shift+s" and c6.hotkey_display == "Ctrl+Shift+S",
    "start_shell：挂到 bridge.shell 且用 args.stop_hotkey")
with contextlib.redirect_stdout(io.StringIO()):
    c6.stop()

# ============================================================
# 5. voice_bridge 对接（--shell off 零加载 / on 状态链 / 热键即停 / 退出）
# ============================================================
code = (
    "import sys, types; sys.path.insert(0, %r);"
    "import voice_bridge as vb;"
    "a = types.SimpleNamespace(shell='off', stop_hotkey=None, log_dir='logs', text='x');"
    "b = vb.Bridge.__new__(vb.Bridge); b.args = a; b.shell = None;"
    "r = vb.Bridge._start_shell(b);"
    "bad = [m for m in ('tkinter', 'shell', 'pystray') if m in sys.modules];"
    "print('BAD=%%s R=%%s' %% (bad, r));"
    "sys.exit(1 if (bad or r is not None) else 0)"
) % HERE
env = dict(os.environ)
env["PYTHONIOENCODING"] = "utf-8"
pr = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env, capture_output=True,
                    text=True, timeout=60)
chk(pr.returncode == 0 and "BAD=[] R=None" in (pr.stdout or ""),
    f"--shell off：不 import shell/tkinter/pystray，_start_shell 返回 None（{ (pr.stdout or pr.stderr).strip()[-60:] }）")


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
    tts_interrupt = "off"
    barge_in = "off"
    trace_file = None
    mailbox = "on"
    mailbox_max = 5
    mem_distill = "off"
    distill_batch = 8
    distill_queue = None
    eyes = "off"
    eyes_camera = 0
    watch = "off"
    watch_interval = 2.0
    watch_leave_sec = 12.0
    watch_arrive_frames = 2
    eyes_context = "off"
    shell = "on"
    stop_hotkey = "ctrl+alt+space"


def bridge_with_shell(voice=False):
    args = BArgs()
    args.text = None if voice else "测试"
    b = vb.Bridge(args)
    rec = {"overlay": [], "hotkey": []}

    def ov(*a, **k):
        o = FakeOverlay(*a, **k)
        rec["overlay"].append(o)
        return o

    def hk(*a, **k):
        o = FakeHotkey(*a, **k)
        rec["hotkey"].append(o)
        return o

    b._shell_opts = {"overlay_factory": ov, "hotkey_factory": hk, "tray_factory": FakeTray,
                     "lock_factory": FakeLock}
    return b, rec


with contextlib.redirect_stdout(io.StringIO()):
    b, rec = bridge_with_shell(voice=False)
    ctrl_b = b._start_shell()
chk(ctrl_b is b.shell and isinstance(ctrl_b, shell.ShellController), "_start_shell：bridge.shell 挂上控制器")
chk(rec["overlay"] and rec["hotkey"], "_start_shell：浮层+热键创建")

labels = lambda: [u["label"] for u in rec["overlay"][0].updates]

with contextlib.redirect_stdout(io.StringIO()):
    b._shell_idle()
chk(labels()[-1] == "待命", f"文字模式 _shell_idle → 待命（{labels()[-1]}）")

with contextlib.redirect_stdout(io.StringIO()):
    b.execute = lambda text: 0
    asyncio.run(b._run_task("打开记事本", "测试"))
seq = labels()
chk(seq[-4:] == ["在想", "在做", "在说", "待命"], f"_run_task 状态链 在想→在做→在说→待命（{seq}）")
think = [u for u in rec["overlay"][0].updates if u["label"] == "在想"][-1]
chk(think["task"] == "打开记事本", f"【在想】时浮层显示当前任务（{think['task']}）")

# 语音模式：空闲回「在听」
with contextlib.redirect_stdout(io.StringIO()):
    bv, recv = bridge_with_shell(voice=True)
    bv._start_shell()
    bv._shell_idle()
chk(recv["overlay"][0].updates[-1]["label"] == "在听", "语音模式 _shell_idle → 在听")

# 停止态保持：已停止不被立刻覆盖，保持期过后回空闲
with contextlib.redirect_stdout(io.StringIO()):
    bv._shell_show_stopped()
chk(recv["overlay"][0].updates[-1]["label"] == "已停止", "_shell_show_stopped → 浮层 已停止")
with contextlib.redirect_stdout(io.StringIO()):
    bv._shell_idle()
chk(recv["overlay"][0].updates[-1]["label"] == "已停止", "保持期内 _shell_idle 不覆盖 已停止")
bv._shell_stop_hold_until = 0.0
with contextlib.redirect_stdout(io.StringIO()):
    bv._shell_idle()
chk(recv["overlay"][0].updates[-1]["label"] == "在听", "保持期过后回 在听")

# 热键即停：request_stop_threadsafe → stop_task 同路径（kill 子进程 + 已停止）
class FakeProc:
    def __init__(self):
        self.killed = False

    def poll(self):
        return 1 if self.killed else None

    def kill(self):
        self.killed = True


async def hot_stop_scenario():
    b2, rec2 = bridge_with_shell(voice=True)
    b2._start_shell()
    b2.loop = asyncio.get_running_loop()
    b2.proc = FakeProc()
    b2.mailbox.enqueue("排队1")
    ok = b2.request_stop_threadsafe("热键 Stop")
    await asyncio.sleep(0.08)
    return ok, b2, rec2


with contextlib.redirect_stdout(io.StringIO()):
    ok_hs, b_hs, rec_hs = asyncio.run(hot_stop_scenario())
chk(ok_hs is True and b_hs.proc.killed, "热键即停：request_stop_threadsafe → stop_task kill 子进程")
chk(len(b_hs.mailbox) == 0, "热键即停：清空邮箱排队指令（停止=全停）")
chk(rec_hs["overlay"][0].updates[-1]["label"] == "已停止",
    f"热键即停：浮层显示 已停止（{rec_hs['overlay'][0].updates[-1]['label']}）")

# 热键监听回调 → 控制器 → bridge
with contextlib.redirect_stdout(io.StringIO()):
    b3, rec3 = bridge_with_shell(voice=True)
    b3._start_shell()
    b3.loop = None
    b3.proc = FakeProc()
    rec3["hotkey"][0].fire()
chk(b3.proc.killed and b3.shell.last_stop_reason == "热键 Stop",
    "热键监听器 fire → 控制器 → bridge 刹车（无 loop 兜底直接 kill）")

# 退出：request_quit_threadsafe → KeyboardInterrupt（等价 Ctrl+C）


async def quit_scenario():
    bq, _ = bridge_with_shell()
    bq.loop = asyncio.get_running_loop()
    r = bq.request_quit_threadsafe()
    await asyncio.sleep(0.1)
    return r


raised = False
try:
    with contextlib.redirect_stdout(io.StringIO()):
        asyncio.run(quit_scenario())
except KeyboardInterrupt:
    raised = True
chk(raised, "request_quit_threadsafe：事件循环内触发 KeyboardInterrupt（走正常收尾）")

# run() 完整收尾：--shell on 文字模式跑一句 → 任务执行 → 壳收回（锁释放/浮层停）
args_e2e = BArgs()
args_e2e.text = "打开记事本"
args_e2e.wake = []
args_e2e.shell = "on"
with contextlib.redirect_stdout(io.StringIO()):
    b_e2e = vb.Bridge(args_e2e)
    rec_e2e = {"overlay": []}
    b_e2e.execute = lambda text: 0

    def ov_e2e(*a, **k):
        o = FakeOverlay(*a, **k)
        rec_e2e["overlay"].append(o)
        return o

    b_e2e._shell_opts = {"overlay_factory": ov_e2e, "hotkey_factory": FakeHotkey,
                         "tray_factory": FakeTray, "lock_factory": FakeLock}
    asyncio.run(b_e2e.run())
chk(rec_e2e["overlay"] and rec_e2e["overlay"][0].started and rec_e2e["overlay"][0].stopped,
    "run() --shell on：启动浮层并在会话结束时收回")
chk(b_e2e.shell is None, "run() 结束：bridge.shell 清空")
chk([u["label"] for u in rec_e2e["overlay"][0].updates][:4] == ["待命", "在想", "在做", "在说"],
    f"run() 端到端状态链（{[u['label'] for u in rec_e2e['overlay'][0].updates]}）")

# --shell on 走 apply_settings 合并（CLI > toml > 默认）
a_ok = type("A", (), {})()
a_ok.shell = None
a_ok.stop_hotkey = None
import argparse as _ap
full = _ap.ArgumentParser()
for nm_, dv in (("shell", None), ("stop_hotkey", None)):
    full.add_argument("--" + nm_.replace("_", "-"), default=dv)
ns = full.parse_args(["--shell", "on", "--stop-hotkey", "ctrl+shift+s"])
ns.wake = None
ns.followup_sec = None
ns.wake_join_sec = None
ns.stop_words = None
ns.vad_thr = None
ns.followup_sec = None
ns.kws = None
ns.kws_thr = None
ns.kws_score = None
ns.roi = None
ns.mem = None
ns.engine = None
ns.executor = None
ns.pulse_fps = None
ns.pulse_change_thr = None
ns.pulse_max_turns = None
ns.workmem = None
ns.workmem_turns = None
ns.workmem_ttl = None
ns.chat = None
ns.chat_model = None
ns.chat_voice = None
ns.chat_aec = None
ns.chat_tasks = None
ns.asr = None
ns.asr_model = None
ns.realtime_model = None
ns.stt_model = None
ns.asr_idle_reconnect = None
ns.planner_model = None
ns.planner_base_url = None
ns.planner_key_env = None
ns.skydive_cmd = None
ns.harness = None
ns.announce = None
ns.trace_file = None
ns.tts_provider = None
ns.tts_voice = None
ns.tts_rate = None
ns.tts_stream = None
ns.tts_interrupt = None
ns.barge_in = None
ns.eyes = None
ns.eyes_camera = None
ns.watch = None
ns.watch_interval = None
ns.watch_leave_sec = None
ns.watch_arrive_frames = None
ns.eyes_context = None
ns.greet = None
ns.lock_on_away = None
ns.face_threshold = None
ns.mailbox = None
ns.mailbox_max = None
ns.fast_cmd = None
ns.mouth = None
ns.vp = None
ns.mem_distill = None
ns.distill_batch = None
ns.distill_queue = None
with contextlib.redirect_stdout(io.StringIO()):
    eff = vb.apply_settings(ns, {})
chk(ns.shell == "on" and ns.stop_hotkey == "ctrl+shift+s",
    "apply_settings：CLI --shell on --stop-hotkey 生效")
chk(eff.get("shell") == "on" and eff.get("stop_hotkey") == "ctrl+shift+s",
    "apply_settings：返回摘要含 shell/stop_hotkey")
ns2 = full.parse_args([])
for nm_ in ("wake", "followup_sec", "wake_join_sec", "stop_words", "vad_thr", "kws", "kws_thr",
            "kws_score", "roi", "mem", "engine", "executor", "pulse_fps", "pulse_change_thr",
            "pulse_max_turns", "workmem", "workmem_turns", "workmem_ttl", "chat", "chat_model",
            "chat_voice", "chat_aec", "chat_tasks", "asr", "asr_model", "realtime_model",
            "stt_model", "asr_idle_reconnect", "planner_model", "planner_base_url",
            "planner_key_env", "skydive_cmd", "harness", "announce", "trace_file",
            "tts_provider", "tts_voice", "tts_rate", "tts_stream", "tts_interrupt", "barge_in",
            "eyes", "eyes_camera", "watch", "watch_interval", "watch_leave_sec",
            "watch_arrive_frames", "eyes_context", "greet", "lock_on_away", "face_threshold",
            "mailbox", "mailbox_max", "fast_cmd", "mouth", "vp", "mem_distill",
            "distill_batch", "distill_queue"):
    setattr(ns2, nm_, None)
with contextlib.redirect_stdout(io.StringIO()):
    eff2 = vb.apply_settings(ns2, {})
chk(ns2.shell == "off" and ns2.stop_hotkey == "ctrl+alt+space" and eff2.get("shell") == "off",
    "apply_settings：未传 → 默认 off / ctrl+alt+space")
ns3 = full.parse_args([])
for nm_ in ("wake", "followup_sec", "wake_join_sec", "stop_words", "vad_thr", "kws", "kws_thr",
            "kws_score", "roi", "mem", "engine", "executor", "pulse_fps", "pulse_change_thr",
            "pulse_max_turns", "workmem", "workmem_turns", "workmem_ttl", "chat", "chat_model",
            "chat_voice", "chat_aec", "chat_tasks", "asr", "asr_model", "realtime_model",
            "stt_model", "asr_idle_reconnect", "planner_model", "planner_base_url",
            "planner_key_env", "skydive_cmd", "harness", "announce", "trace_file",
            "tts_provider", "tts_voice", "tts_rate", "tts_stream", "tts_interrupt", "barge_in",
            "eyes", "eyes_camera", "watch", "watch_interval", "watch_leave_sec",
            "watch_arrive_frames", "eyes_context", "greet", "lock_on_away", "face_threshold",
            "mailbox", "mailbox_max", "fast_cmd", "mouth", "vp", "mem_distill",
            "distill_batch", "distill_queue"):
    setattr(ns3, nm_, None)
with contextlib.redirect_stdout(io.StringIO()):
    eff3 = vb.apply_settings(ns3, {"shell": "on", "stop_hotkey": "ctrl+alt+f"})
chk(ns3.shell == "on" and ns3.stop_hotkey == "ctrl+alt+f" and eff3.get("shell") == "on",
    "apply_settings：bridge.toml 可开启壳与热键")

# banner 提及壳
with contextlib.redirect_stdout(io.StringIO()) as bbuf:
    b_e2e._print_runtime_banner()
chk("[壳] 桌面壳=开" in bbuf.getvalue() and "Ctrl+Alt+Space" in bbuf.getvalue(),
    "banner：--shell on 打印壳摘要")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
