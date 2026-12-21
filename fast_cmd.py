"""短指令快路径（add-fast-command-path, v0.22.0）

把「开/关应用、音量/静音、锁屏、显示桌面、截图」这几类确定短命令在本地直接认出来并执行，
不再起 freefall 子进程、不调 planner 模型（执行段实测 4~11s → <1s）；认不出 / 有歧义 / 带后续动作
一律回退原执行器，功能一条不少。

识别借 Home Assistant 的开源意图语言 **HassIL**（Apache-2.0，`hassil` 3.x，pip 已装进 venv312）：
语音指令写成整句模板（`[可选词]`、`(候选a|候选b)`、`{槽位}`），由 hassil 编译并整句匹配。
本模块只做三件事：护栏预过滤 → 模板识别给出 FastMatch → 白名单动作本地执行（后端可注入便于单测）。

模板与内置应用写在本文件；自定义应用放同目录 `fast_commands.toml`（加应用不改代码；TOML 裸键
只支持 ASCII，中文名要加引号）：
    [apps."网易云音乐"]
    exe = "C:/Program Files/NetEase/CloudMusic/cloudmusic.exe"
    close = true            # 是否允许「关闭XX」；默认 true
    aliases = ["网易云"]     # 可选别名

命令行自检（只匹配不执行）：
    python fast_cmd.py "打开记事本"
"""
import ctypes
import os
import re
import subprocess
import time
import tomllib
from dataclasses import dataclass
from functools import lru_cache

try:
    from hassil import Intents, recognize
    _HASSIL_OK = True
except Exception:  # 未安装/损坏：不阻断语音桥，快路径恒不命中（等价关闭）
    Intents = recognize = None
    _HASSIL_OK = False

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TOML = os.path.join(HERE, "fast_commands.toml")
GUARD_MAX_CHARS = 16

# 内置应用表：name 显示名 / exe 启动命令 / proc 进程名（关闭用）/ close 是否允许关闭 / aliases 别名
BUILTIN_APPS = (
    {"name": "记事本", "exe": "notepad.exe", "proc": "notepad.exe", "close": True, "aliases": ("notepad",)},
    {"name": "计算器", "exe": "calc.exe", "proc": "calc.exe", "close": True, "aliases": ("calculator",)},
    {"name": "画图", "exe": "mspaint.exe", "proc": "mspaint.exe", "close": True,
     "aliases": ("画板", "画图工具", "mspaint")},
    {"name": "资源管理器", "exe": "explorer.exe", "proc": "explorer.exe", "close": False,
     "aliases": ("文件管理器", "此电脑")},
    {"name": "命令提示符", "exe": "cmd.exe", "proc": "cmd.exe", "close": True,
     "aliases": ("命令行", "cmd", "终端")},
    {"name": "任务管理器", "exe": "taskmgr.exe", "proc": "taskmgr.exe", "close": True, "aliases": ("taskmgr",)},
)

# 多步连接词 / 开放动作 / 指代 / 别的话题词：命中即护栏拦下（模板整句匹配本已严格，这是第二道保险）
GUARD_WORDS = (
    "然后", "接着", "并且", "而且", "顺便", "同时", "之后", "再打开", "再关",
    "输入", "打字", "搜索", "搜一下", "搜下", "查一下", "查下", "下载", "删除",
    "新建", "保存", "复制", "粘贴", "发给", "发送", "重命名", "拖", "移动",
    "放大", "缩小", "最大化", "那个", "这个", "刚才", "上一", "它", "继续",
    "网页", "页面", "文件夹",
)

_PUNCT_RE = re.compile(r"[。．.!！?？,，、；;：:~～…]+")
_TAIL_RE = re.compile(r"[吧啊呀哦嘛啦呗了\s]+$")
_SPACE_RE = re.compile(r"\s+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_ACTION_TAGS = {
    "VolumeUp": ("volume_up", "volume up"),
    "VolumeDown": ("volume_down", "volume down"),
    "Mute": ("mute", "mute"),
    "Unmute": ("unmute", "unmute"),
    "Lock": ("lock", "lock"),
    "ShowDesktop": ("show_desktop", "desktop"),
    "Screenshot": ("screenshot", "screenshot"),
}

# 中文整句模板：HassIL 语法；中文词元之间不加空格（实测「打开 {app}」带空格反而匹配不到）。
# 注意 HassIL 里 `[...]` 是「可省略」组（`[a|b]` 整组可缺省），必选候选要写圆括号 `(a|b)`。
_SENTENCES = {
    "OpenApp": ["[请|帮我|麻烦|给我](打开|启动|开|运行){app_open}[吧|啊|呀]"],
    "CloseApp": ["[请|帮我|麻烦|给我](关闭|关掉|退出|关){app_close}[吧|啊|呀]"],
    "VolumeUp": [
        "[请|帮我|麻烦][把|将](音量|声音)[再][调](大一点|调大|加大|大点声|增大|调高|开大声点)[吧|啊|呀]",
        "[请|帮我|麻烦][把|将](音量|声音)[再](大一点|调大|加大|大点声|增大|调高)[吧|啊|呀]",
        "[请|帮我|麻烦](音量|声音)[再][调](大一点|调大|加大|大点声|增大|调高)[吧|啊|呀]",
        "[请|帮我|麻烦](音量|声音)[再](大一点|调大|加大|大点声|增大|调高)[吧|啊|呀]",
    ],
    "VolumeDown": [
        "[请|帮我|麻烦][把|将](音量|声音)[再][调](小一点|调小|减小|小点声|降低|调低|关小点)[吧|啊|呀]",
        "[请|帮我|麻烦][把|将](音量|声音)[再](小一点|调小|减小|小点声|降低|调低)[吧|啊|呀]",
        "[请|帮我|麻烦](音量|声音)[再][调](小一点|调小|减小|小点声|降低|调低)[吧|啊|呀]",
        "[请|帮我|麻烦](音量|声音)[再](小一点|调小|减小|小点声|降低|调低)[吧|啊|呀]",
    ],
    "VolumeSet": [
        "[请|帮我|麻烦][把|将](音量|声音)(调到|调成|设为|设置为){level}[吧|啊|呀]",
        "[请|帮我|麻烦](音量|声音)(调到|调成|设为|设置为){level}[吧|啊|呀]",
        "[请|帮我|麻烦][把|将](音量|声音)(调到|调成|设为|设置为)百分之{level}",
        "[请|帮我|麻烦](音量|声音)(调到|调成|设为|设置为)百分之{level}",
    ],
    "Mute": [
        "[请|帮我|麻烦](静音|静音一下|开启静音|打开静音|关闭声音|关掉声音)[吧|啊|呀]",
        "[请|帮我|麻烦][把|将](音量|声音)(静音|关掉|关闭)[吧|啊|呀]",
    ],
    "Unmute": [
        "[请|帮我|麻烦](取消静音|解除静音|恢复声音|打开声音|关掉静音|恢复音量)[吧|啊|呀]",
    ],
    "Lock": ["[请|帮我|麻烦](锁屏|锁定屏幕|锁一下屏|锁电脑|锁一下电脑|锁定电脑)[吧|啊|呀]"],
    "ShowDesktop": ["[请|帮我|麻烦](显示桌面|回到桌面|最小化全部|最小化所有窗口)[吧|啊|呀]"],
    "Screenshot": ["[请|帮我|麻烦](截[个|一张|张]图|截图|截屏|截一下屏|屏幕截图)[吧|啊|呀]"],
}


class FastActionError(RuntimeError):
    """快路径本地动作失败（语音桥捕获后回退原执行器）。"""


@dataclass
class FastMatch:
    kind: str
    tag: str
    text: str
    app: dict | None = None
    level: int | None = None


def normalize_text(text):
    """去标点、收尾语气词（吧/啊/呀/哦/嘛/啦/呗/了）与首尾空白；句中空白压成一个空格。"""
    s = _PUNCT_RE.sub("", str(text or ""))
    s = _SPACE_RE.sub(" ", s).strip()
    while True:
        ns = _TAIL_RE.sub("", s).strip()
        if ns == s:
            break
        s = ns
    return s


def guard_reason(text):
    """护栏：返回拦截原因串；空串=放行。"""
    s = normalize_text(text)
    if not s:
        return "空文本"
    if len(s) > GUARD_MAX_CHARS:
        return f"过长({len(s)}>{GUARD_MAX_CHARS})"
    for w in GUARD_WORDS:
        if w in s:
            return f"含复杂成分「{w}」"
    return ""


def _resolve_toml(toml_path=None):
    if toml_path is not None:
        return str(toml_path)
    return os.environ.get("FREEFALL_FAST_COMMANDS") or DEFAULT_TOML


def load_apps(toml_path=None):
    """内置应用表 + `fast_commands.toml` `[apps.名称]` 合并（同名覆盖）；坏配置静默忽略。"""
    apps = [dict(a, aliases=tuple(a.get("aliases", ()))) for a in BUILTIN_APPS]
    path = _resolve_toml(toml_path)
    if not path or not os.path.isfile(path):
        return apps
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        section = data.get("apps") or {}
        if not isinstance(section, dict):
            return apps
        for name, spec in section.items():
            if isinstance(spec, str):
                spec = {"exe": spec}
            if not isinstance(spec, dict):
                continue
            exe = str(spec.get("exe") or spec.get("command") or "").strip()
            name = str(name).strip()
            if not exe or not name:
                continue
            proc = str(spec.get("proc") or os.path.basename(exe.replace("\\", "/")) or exe).strip()
            aliases = spec.get("aliases") or []
            if isinstance(aliases, str):
                aliases = [aliases]
            entry = {"name": name, "exe": exe, "proc": proc,
                     "close": bool(spec.get("close", True)),
                     "aliases": tuple(str(x).strip() for x in aliases if str(x).strip())}
            apps = [a for a in apps if a.get("name") != name] + [entry]
    except Exception:
        pass
    return apps


def _slot_values(apps, close_only=False):
    seen, values = set(), []
    for app in apps:
        if close_only and not app.get("close", True):
            continue
        for word in (app["name"],) + tuple(app.get("aliases", ())):
            w = str(word).strip()
            if w and w not in seen:
                seen.add(w)
                values.append({"in": w, "out": app["name"]})
    return values


def _build_intents(apps):
    """把模板表 + 应用表编译成 hassil.Intents；失败返回 None。"""
    if not _HASSIL_OK:
        return None
    data = {
        "language": "zh",
        "intents": {name: {"data": [{"sentences": list(sents)}]} for name, sents in _SENTENCES.items()},
        "lists": {
            "app_open": {"values": _slot_values(apps, close_only=False)},
            "app_close": {"values": _slot_values(apps, close_only=True)},
            "level": {"range": {"type": "percentage", "from": 0, "to": 100}},
        },
    }
    try:
        return Intents.from_dict(data)
    except Exception:
        return None


@lru_cache(maxsize=8)
def _load_cached(path, mtime):
    apps = load_apps(path)
    return _build_intents(apps), tuple(apps)


def _load(path):
    mtime = os.path.getmtime(path) if path and os.path.isfile(path) else 0.0
    return _load_cached(path, mtime)


def describe():
    """横幅一句话说明（含 5 类动作；hassil 缺失时说明不可用）。"""
    if not _HASSIL_OK:
        return "不可用（未安装 hassil）→ 所有指令照旧交执行器/planner"
    return ("5 类本地动作（开/关应用、音量/静音、锁屏、显示桌面、截图），"
            "HassIL 模板整句命中即本地执行不调 planner、不起 freefall 子进程；其余照旧交 planner")


def _make_match(intent_name, result, apps, text):
    app = None
    level = None
    if intent_name == "OpenApp":
        key = result.entities["app_open"].value
        app = next((a for a in apps if a["name"] == key), None)
        if app is None:
            return None
        kind, tag = "open_app", f"launch {app['exe']}"
    elif intent_name == "CloseApp":
        key = result.entities["app_close"].value
        app = next((a for a in apps if a["name"] == key and a.get("close", True)), None)
        if app is None:
            return None
        kind, tag = "close_app", f"close {app.get('proc') or app['exe']}"
    elif intent_name == "VolumeSet":
        ent = result.entities.get("level")
        if ent is None:
            return None
        try:
            level = max(0, min(100, int(round(float(ent.value)))))
        except (TypeError, ValueError):
            return None
        kind, tag = "volume_set", f"volume {level}%"
    elif intent_name in _ACTION_TAGS:
        kind, tag = _ACTION_TAGS[intent_name]
    else:
        return None
    return FastMatch(kind=kind, tag=tag, text=text, app=app, level=level)


def match(text, toml_path=None):
    """整句模板匹配：命中返回 FastMatch，否则 None（护栏拦下也返回 None）。不抛异常。"""
    if not _HASSIL_OK:
        return None
    s = normalize_text(text)
    if guard_reason(s):
        return None
    try:
        intents, apps = _load(_resolve_toml(toml_path))
        if intents is None:
            return None
        res = recognize(s, intents)
        if res is None and " " in s and _CJK_RE.search(s):
            res = recognize(s.replace(" ", ""), intents)
        if res is None:
            return None
        return _make_match(res.intent.name, res, apps, s)
    except Exception:
        return None


# ============================================================
# 本地动作执行（5 类白名单；单测可注入 backend）
# ============================================================
class SystemBackend:
    """真实 Windows 后端：开应用 / taskkill / pycaw 音量 / 锁屏 / Win+D / PIL 抓屏。"""

    def popen(self, exe):
        return subprocess.Popen([exe], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, close_fds=True,
                                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))

    def run(self, argv, timeout=10):
        r = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.returncode, (r.stdout or ""), (r.stderr or "")

    def key(self, vk, up=False):
        ctypes.windll.user32.keybd_event(vk, 0, 2 if up else 0, 0)

    def lock(self):
        return int(ctypes.windll.user32.LockWorkStation())

    def desktop(self):
        vk_lwin, vk_d = 0x5B, 0x44
        self.key(vk_lwin)
        try:
            self.key(vk_d)
        finally:
            self.key(vk_d, True)
            self.key(vk_lwin, True)

    def grab(self):
        from PIL import ImageGrab
        return ImageGrab.grab()

    # --- 音量（pycaw / Windows Core Audio）---
    def _volume(self):
        try:
            from pycaw.pycaw import AudioUtilities
            dev = AudioUtilities.GetSpeakers()
            ev = getattr(dev, "EndpointVolume", None)
            if ev is None:
                from ctypes import cast, POINTER
                from comtypes import CLSCTX_ALL
                from pycaw.pycaw import IAudioEndpointVolume
                iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                ev = cast(iface, POINTER(IAudioEndpointVolume))
            return ev
        except Exception as e:
            raise FastActionError(f"音量接口不可用: {type(e).__name__}: {e}")

    def volume_get(self):
        return float(self._volume().GetMasterVolumeLevelScalar())

    def volume_set(self, scalar):
        self._volume().SetMasterVolumeLevelScalar(max(0.0, min(1.0, float(scalar))), None)

    def set_mute(self, flag):
        self._volume().SetMute(1 if flag else 0, None)


def _default_shot_dir():
    env = os.environ.get("FREEFALL_FAST_SCREENSHOT_DIR")
    if env:
        return env
    home = os.path.expanduser("~")
    for cand in (os.path.join(home, "Desktop"), os.path.join(home, "Pictures")):
        if os.path.isdir(cand):
            return cand
    return home


def _shot_path(out_dir=None, ts=None):
    base = out_dir or _default_shot_dir()
    os.makedirs(base, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(ts if ts is not None else time.time()))
    path = os.path.join(base, f"screenshot-{stamp}.png")
    i = 2
    while os.path.exists(path):
        path = os.path.join(base, f"screenshot-{stamp}-{i}.png")
        i += 1
    return path


def _run_volume(fm, b):
    if fm.kind in ("mute", "unmute"):
        try:
            b.set_mute(fm.kind == "mute")
        except Exception as e:
            raise FastActionError(f"设置静音失败: {type(e).__name__}: {e}")
        return 0, fm.tag, "已静音" if fm.kind == "mute" else "已取消静音"
    try:
        cur = max(0.0, min(1.0, float(b.volume_get())))
    except FastActionError:
        raise
    except Exception as e:
        raise FastActionError(f"读取音量失败: {type(e).__name__}: {e}")
    if fm.kind == "volume_set":
        target = max(0, min(100, int(fm.level if fm.level is not None else 0))) / 100.0
        tag = f"volume {int(round(target * 100))}%"
    else:
        step = 0.10 if fm.kind == "volume_up" else -0.10
        target = max(0.0, min(1.0, round(cur + step, 2)))
        tag = fm.tag
    try:
        b.volume_set(target)
    except Exception as e:
        raise FastActionError(f"设置音量失败: {type(e).__name__}: {e}")
    return 0, tag, f"音量 {cur:.0%} → {target:.0%}"


def run(fm, bridge=None, backend=None, out_dir=None):
    """执行一条已命中的短指令；返回 (rc, tag, detail)；失败抛 FastActionError。
    `bridge` 仅为与 executors 契约对齐保留（本批动作均瞬时完成，不挂 bridge.proc）。"""
    b = backend if backend is not None else SystemBackend()
    k = fm.kind
    if k == "open_app":
        app = fm.app or {}
        exe = str(app.get("exe") or "").strip()
        if not exe:
            raise FastActionError("应用缺少可执行文件")
        try:
            b.popen(exe)
        except Exception as e:
            raise FastActionError(f"启动失败: {type(e).__name__}: {e}")
        return 0, f"launch {exe}", f"已启动 {app.get('name', exe)}"
    if k == "close_app":
        app = fm.app or {}
        proc = str(app.get("proc") or os.path.basename(str(app.get("exe", "")).replace("\\", "/"))).strip()
        if not proc:
            raise FastActionError("应用缺少进程名")
        try:
            code, out, err = b.run(["taskkill", "/IM", proc, "/F"])
        except Exception as e:
            raise FastActionError(f"taskkill 调用失败: {type(e).__name__}: {e}")
        if code == 0:
            return 0, f"close {proc}", f"已关闭 {app.get('name', proc)}"
        if code == 128:  # 进程本来没在跑（taskkill 约定）
            return 0, f"close {proc}", f"{app.get('name', proc)} 未在运行"
        first = next((ln.strip() for ln in (out or err or "").splitlines() if ln.strip()), "")
        raise FastActionError(f"关闭失败(退出码 {code}{'：' + first[:60] if first else ''})")
    if k in ("volume_up", "volume_down", "volume_set", "mute", "unmute"):
        return _run_volume(fm, b)
    if k == "lock":
        try:
            rc = b.lock()
        except Exception as e:
            raise FastActionError(f"锁屏调用失败: {type(e).__name__}: {e}")
        if not rc:
            raise FastActionError("锁屏失败（LockWorkStation 返回 0）")
        return 0, "lock", "已锁屏"
    if k == "show_desktop":
        try:
            b.desktop()
        except Exception as e:
            raise FastActionError(f"显示桌面失败: {type(e).__name__}: {e}")
        return 0, "desktop", "已显示桌面"
    if k == "screenshot":
        try:
            img = b.grab()
        except Exception as e:
            raise FastActionError(f"抓屏失败: {type(e).__name__}: {e}")
        path = _shot_path(out_dir)
        try:
            img.save(path, "PNG")
        except Exception as e:
            raise FastActionError(f"保存截图失败: {type(e).__name__}: {e}")
        return 0, f"screenshot {os.path.basename(path)}", path
    raise FastActionError(f"未知动作: {k}")


if __name__ == "__main__":
    import sys
    text = " ".join(sys.argv[1:]).strip()
    if not text:
        print(__doc__)
    else:
        reason = guard_reason(text)
        if reason:
            print(f"[护栏] {reason} → 回退 planner")
        fm = match(text)
        if fm is None:
            print(f"[未命中] {text!r} → 回退 planner")
        else:
            extra = ""
            if fm.app:
                extra = f" app={fm.app.get('name')}({fm.app.get('exe')})"
            if fm.level is not None:
                extra += f" level={fm.level}"
            print(f"[命中] {fm.kind} tag={fm.tag} text={fm.text!r}{extra}")
