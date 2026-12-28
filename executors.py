"""执行器适配层（手眼钩子，decouple-executor-port v0.8.0）。

座舱层（耳朵/闸门/声纹/刹车/记忆/播报）与执行器无关，只通过本模块的契约驱动「手眼」：

    class Executor:
        name: str                 # 适配器名，bridge.toml executor = "<name>"
        capabilities: frozenset   # 声明能力：stdout.events / roi / screenshot.max_edge / dry_run ...
        def run(self, text, bridge) -> int   # 执行任务，返回退出码；期间必须把子进程挂到 bridge.proc 供刹车 kill
                                          # 可选：把动作摘要写入 bridge.last_actions（list[str]，≤3 条短串）
                                          #      供会话工作记忆锚定「刚才那个/再大一点」，不设则只记文本

内置执行器：
  - freefall（默认）：开源平替，freefall + planner（默认 qwen3.8-flash，模型/网关可配置）
  - pulse（流式看屏，v0.31.0）：后台持续抓帧 + 变化门控 + 多模态 JSON 动作循环（pulse_sense.py），不依赖子进程
  - skydive（升级适配器）：官方/更强 computer-use agent 的接入壳——命令模板可配（bridge.toml `skydive_cmd`），
    本机未安装时执行会安全返回 127 并打印安装指引，不影响其余链路

替换指引：新执行器（其他 GUI agent）只新增一个 Executor 子类并 @register，然后在 bridge.toml 写
executor = "<name>" 即可；语音层零改动。
验收套件：regress_wav.py + --wav-mic 端到端场景按契约回归即可判定新执行器能不能接。
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FREEFFALL_DIR = os.path.join(HERE, "src-freefall")
FREEFFALL_PY = os.path.join(FREEFFALL_DIR, ".venv", "Scripts", "python.exe")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_CMD_RE = re.compile(r"\bcmd\s+\d+\.\d+\s+(.+?)\s*$")
ACTION_TAG_KEEP = 3      # 每轮最多保留的动作摘要条数
ACTION_MAX_CHARS = 60    # 单条动作摘要最大字符数（会话工作记忆与上云预算友好）

# 规划模型默认（手的大脑）：与 voice_bridge / 层2 语义判定共用同一套配置
DEFAULT_PLANNER_MODEL = "qwen3.8-flash"
DEFAULT_PLANNER_BASE_URL = "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
DEFAULT_PLANNER_KEY_ENV = "TOKEN_PLAN_API_KEY"
# 升级执行器 skydive 默认命令模板（可用 bridge.toml skydive_cmd 覆盖）
DEFAULT_SKYDIVE_CMD = ["skydive", "run", "--text", "{text}"]
SKYDIVE_MISSING_RC = 127
CONFIRM_CANCEL_RC = 130   # 确认闸拒绝/超时取消（add-confirm-gate）


def parse_action(line, limit=ACTION_MAX_CHARS):
    """从 freefall 事件行提取动作摘要（cmd 1.1  click 556 303 → 'click 556 303'）。
    过滤 done/say（收尾与播报，不是界面动作）；非 cmd 行返回 None。"""
    m = _CMD_RE.search(str(line or ""))
    if not m:
        return None
    act = m.group(1).strip()
    if not act or re.match(r"^(done|say)\b", act):
        return None
    return act[:limit]


def planner_env(args, base_env=None):
    """解析规划模型配置（模型名 / 兼容网关 / key 环境变量名）→ dict（纯函数便于单测）。
    key 读取顺序：planner_key_env 指定变量 → TOKEN_PLAN_API_KEY。"""
    env = dict(base_env if base_env is not None else os.environ)
    key_env = str(getattr(args, "planner_key_env", None) or DEFAULT_PLANNER_KEY_ENV).strip()
    base_url = str(getattr(args, "planner_base_url", None) or DEFAULT_PLANNER_BASE_URL).strip().rstrip("/")
    model = str(getattr(args, "planner_model", None) or DEFAULT_PLANNER_MODEL).strip()
    key = str(env.get(key_env) or env.get(DEFAULT_PLANNER_KEY_ENV) or "")
    return {"env": env, "key": key, "base_url": base_url, "model": model, "key_env": key_env}


class Executor:
    """执行器契约基类。"""

    name = "base"
    capabilities = frozenset()

    def run(self, text, bridge):
        """执行一条任务文本；流式事件直接打印到 stdout；返回退出码 int。
        期间必须把 Popen 句柄赋给 bridge.proc（刹车靠它 kill），结束时清 None。"""
        raise NotImplementedError


EXECUTORS = {}


def register(cls):
    EXECUTORS[cls.name] = cls
    return cls


def available():
    return sorted(EXECUTORS)


def get_executor(name):
    key = (name or "").strip().lower()
    cls = EXECUTORS.get(key)
    if cls is None:
        raise ValueError("未知执行器 '%s'（可用: %s）" % (name, ", ".join(available())))
    return cls()


# ============================================================
# 1) freefall：默认执行器（开源平替 + 可切换 planner 模型）
# ============================================================
@register
class FreefallExecutor(Executor):
    """当前默认执行器：freefall（开源 Skydive 平替）+ planner（默认 qwen3.8-flash）+ local decider。

    能力：stdout.events（行式事件流：task:/cmd /result:/turn /error/ROI）、roi（ROI 裁剪补丁经
    roi_hook/ 注入）、screenshot.max_edge（1280 长边档）、dry_run、actions.digest（动作摘要写
    bridge.last_actions 供会话工作记忆用）。
    planner 模型/网关/key 环境变量经 --planner-model / --planner-base-url / --planner-key-env 可切换。
    """

    name = "freefall"
    capabilities = frozenset({"stdout.events", "roi", "screenshot.max_edge", "dry_run",
                              "actions.digest"})

    def build_cmd(self, text, dry_run=False, planner_model=None):
        """组装 freefall 命令行（纯函数，便于单测与替换对照）。"""
        model = (str(planner_model).strip() if planner_model else DEFAULT_PLANNER_MODEL)
        cmd = [FREEFFALL_PY, "-m", "freefall", "run",
               "--provider", "openai-compatible:" + model,
               "--decider", "local", "--text", text, "--max-turns", "8"]
        # --max-turns 8：多步长任务 3 轮会被腰斩；planner 判 done 会提前退出，简单任务不受影响
        # --no-confirm：关掉确认闸门，否则 press return / 输入类操作会被拦导致卡住(实测 "press denied")
        cmd += ["--dry-run", "--no-tap"] if dry_run else ["--live", "--yes-live", "--no-confirm"]
        return cmd

    def build_env(self, args):
        """执行环境：规划模型网关/key 注入（可切新 AI 网关）+ ROI hook PYTHONPATH。"""
        plan = planner_env(args)
        env = plan["env"]
        env["OPENAI_COMPATIBLE_API_KEY"] = plan["key"]
        env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] = plan["base_url"]
        env["PYTHONUNBUFFERED"] = "1"
        # ROI 裁剪补丁：PYTHONPATH 注入 roi_hook/sitecustomize.py（不改上游源码）
        hook = os.path.join(HERE, "roi_hook")
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = hook + (os.pathsep + prev_pp if prev_pp else "")
        env["FREEFALL_ROI"] = getattr(args, "roi", "on")
        # S1 加速：智能等待（wait MS → 画面变化并稳定即继续，最多等满）
        sw = str(getattr(args, "smart_wait", "on") or "on").strip().lower()
        env["FREEFALL_SMART_WAIT"] = "on" if sw in ("on", "true", "1", "yes", "开") else "off"
        # 截图减负（freefall 配置读取 FREEFALL_<字段名>）：长边上限 / JPEG 质量
        me = getattr(args, "max_edge", None)
        if me:
            try:
                env["FREEFALL_MAX_EDGE"] = str(int(me))
            except (TypeError, ValueError):
                pass
        jq = getattr(args, "jpeg_quality", None)
        if jq:
            try:
                env["FREEFALL_JPEG_QUALITY"] = str(int(jq))
            except (TypeError, ValueError):
                pass
        # S2 隐私边界：截图脱敏（敏感窗口打码；默认 on，--privacy off 关）
        pv = str(getattr(args, "privacy", None) or "on").strip().lower()
        env["FREEFALL_PRIVACY"] = "off" if pv in ("off", "false", "0", "no", "关") else "on"
        return env, plan

    def run(self, text, bridge):
        a = bridge.args
        env, plan = self.build_env(a)
        cmd = self.build_cmd(text, dry_run=a.dry_run, planner_model=plan["model"])
        print(f"  [执行中] 执行器=freefall 大脑={plan['model']} 上限=8轮", flush=True)
        p = subprocess.Popen(cmd, cwd=FREEFFALL_DIR, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
        bridge.proc = p
        actions = []
        t0 = time.time()
        blocked = False
        for line in p.stdout:
            clean = _ANSI_RE.sub("", line.rstrip())
            act = parse_action(clean)
            if act:
                # 确认闸（add-confirm-gate）：动作级敏感（动作串含删除/发送/关机…或关未保存窗口）
                # → 挂起子进程等主人确认；拒绝/超时 gate 已杀进程，这里收尾为取消码
                gate = getattr(bridge, "confirm_action", None)
                if callable(gate) and not gate(text, act, proc=p):
                    blocked = True
                    break
                actions.append(act)
            # gate 行只在被拒时展示（allow 太刷屏），其余关键行实时滚动
            if "gate:" in clean and not any(k in clean for k in ("deny", "refus", "blocked")):
                continue
            if any(k in clean for k in ("task:", "cmd ", "result:", "turn ", "error", "Error", "ROI", "[等待]", "[隐私]", "input tap", "KILL SWITCH")):
                print("  " + clean[:175], flush=True)
        rc = p.wait(timeout=180)
        if blocked:
            try:
                if p.poll() is None:
                    p.kill()
            except Exception:
                pass
            rc = CONFIRM_CANCEL_RC
            print("  [确认闸] 执行器动作被取消（未确认）→ 终止子进程", flush=True)
        bridge.last_actions = actions[-ACTION_TAG_KEEP:]
        bridge.proc = None
        print(f"  [执行完] 退出码 {rc} | 耗时 {time.time()-t0:.1f}s", flush=True)
        return rc


# ============================================================
# 2) skydive：升级适配器（官方/更强 computer-use agent）
# ============================================================
def split_cmd_template(raw):
    """skydive_cmd 配置（list 或字符串模板）→ token 列表；空值返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, (list, tuple)):
        toks = [str(x) for x in raw if str(x) != ""]
        return toks or None
    s = str(raw).strip()
    if not s:
        return None
    if os.name == "nt":
        # posix=False 保留路径反斜杠；去掉成对引号
        toks = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'" else t
                for t in shlex.split(s, posix=False)]
    else:
        toks = shlex.split(s)
    return [t for t in toks if t] or None


def resolve_executable(token):
    """解析可执行文件（纯本地探测，不启动）：路径存在或 PATH 可找到则返回完整路径，否则 None。"""
    t = os.path.expanduser(os.path.expandvars(str(token or "").strip()))
    if not t:
        return None
    if os.path.isfile(t):
        return t
    return shutil.which(t)


def build_skydive_cmd(text, dry_run=False, template=None):
    """组装 skydive 命令（纯函数）：模板 `{text}` 占位替换；无占位则末尾追加 --text <text>；
    dry_run 且模板未显式写 --dry-run 时追加 --dry-run。"""
    toks = split_cmd_template(template) or list(DEFAULT_SKYDIVE_CMD)
    if any("{text}" in t for t in toks):
        cmd = [t.replace("{text}", text) for t in toks]
    else:
        cmd = list(toks) + ["--text", text]
    if dry_run and "--dry-run" not in cmd:
        cmd.append("--dry-run")
    return cmd


def parse_skydive_line(line, limit=ACTION_MAX_CHARS):
    """skydive 事件行 → (kind, text)。kind: action / result / error / log。
    支持 JSONL（type=action|cmd|step → action；result|done|final → result；error|failed → error）
    与纯文本前缀行（action:/cmd: / result: / error:）；其余按普通日志滚动。"""
    s = _ANSI_RE.sub("", str(line or "")).strip()
    if not s:
        return ("log", "")
    obj = None
    if s.startswith("{"):
        try:
            obj = json.loads(s)
        except Exception:
            obj = None
    if isinstance(obj, dict):
        typ = str(obj.get("type") or obj.get("event") or "").strip().lower()
        body = (obj.get("action") or obj.get("cmd") or obj.get("text")
                or obj.get("content") or obj.get("message") or "")
        body = str(body).strip()
        if typ in ("action", "cmd", "step", "tool"):
            return ("action", body[:limit])
        if typ in ("result", "done", "final", "turn", "assistant"):
            return ("result", body)
        if typ in ("error", "failed", "fail"):
            return ("error", body or s)
        return ("log", body or s)
    low = s.lower()
    for pre in ("action:", "cmd:", "step:"):
        if low.startswith(pre):
            body = s[len(pre):].strip()
            if not body or re.match(r"^(done|say)\b", body):
                return ("log", s[:limit])
            return ("action", body[:limit])
    for pre in ("result:", "assistant:", "final:"):
        if low.startswith(pre):
            return ("result", s[len(pre):].strip())
    if low.startswith("error:") or low.startswith("error "):
        return ("error", s)
    return ("log", s)


@register
class SkydiveExecutor(Executor):
    """升级版 Skydive（官方/更强 computer-use agent）适配器（openspec: add-skydive-executor-adapter）。

    本机未安装也能安全存在：执行时先解析可执行文件，缺失就打印安装/配置指引并返回 127（不崩主流程）。
    CLI 契约（默认，可用 bridge.toml `skydive_cmd` 覆盖为任意升级版命令行模板）：
        skydive run --text <task> [--dry-run]
    事件流（stdout）：JSON 行或 `action:`/`result:`/`error:` 前缀行；动作摘要写 bridge.last_actions。
    环境：SKYDIVE_API_KEY（默认取规划 key）、SKYDIVE_BASE_URL（默认取 planner_base_url）透传。
    子进程挂 bridge.proc 供停止词刹车 kill，退出码原样返回。
    """

    name = "skydive"
    capabilities = frozenset({"stdout.events", "jsonl.events", "actions.digest", "dry_run"})

    def build_cmd(self, text, dry_run=False, template=None):
        return build_skydive_cmd(text, dry_run=dry_run, template=template)

    def build_env(self, args):
        plan = planner_env(args)
        env = plan["env"]
        if plan["key"]:
            env.setdefault("SKYDIVE_API_KEY", plan["key"])
        env.setdefault("SKYDIVE_BASE_URL", plan["base_url"])
        env["PYTHONUNBUFFERED"] = "1"
        return env, plan

    def run(self, text, bridge):
        a = bridge.args
        dry = bool(getattr(a, "dry_run", False))
        template = getattr(a, "skydive_cmd", None)
        cmd = self.build_cmd(text, dry_run=dry, template=template)
        exe = resolve_executable(cmd[0])
        if not exe:
            bridge.last_actions = []
            print(f"  [skydive] 未找到可执行文件「{cmd[0]}」→ 本机未安装官方 Skydive；"
                  f"装上后在 bridge.toml 配 skydive_cmd（如 [\"skydive\", \"run\", \"--text\", \"{{text}}\"]）",
                  flush=True)
            return SKYDIVE_MISSING_RC
        cmd = [exe] + cmd[1:]
        env, plan = self.build_env(a)
        print(f"  [执行中] 执行器=skydive（升级适配器）{'DRY' if dry else 'LIVE'} 命令={' '.join(cmd[:2])}…",
              flush=True)
        actions = []
        t0 = time.time()
        p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, encoding="utf-8", errors="replace", bufsize=1)
        bridge.proc = p
        blocked = False
        try:
            for line in p.stdout:
                kind, body = parse_skydive_line(line)
                if kind == "action":
                    if body:
                        gate = getattr(bridge, "confirm_action", None)
                        if callable(gate) and not gate(text, body, proc=p):
                            blocked = True
                            break
                        actions.append(body)
                        print("  [skydive·动作] " + body[:120], flush=True)
                elif kind == "result":
                    if body:
                        print("  [skydive·结果] " + body[:175], flush=True)
                elif kind == "error":
                    print("  [skydive·错误] " + body[:175], flush=True)
                elif body:
                    print("  [skydive] " + body[:175], flush=True)
            rc = p.wait(timeout=180)
            if blocked:
                if p.poll() is None:
                    p.kill()
                rc = CONFIRM_CANCEL_RC
                print("  [确认闸] skydive 动作被取消（未确认）→ 终止子进程", flush=True)
        except Exception as e:
            try:
                if p.poll() is None:
                    p.kill()
            except Exception:
                pass
            print(f"  [skydive] 执行异常: {type(e).__name__}: {e}", flush=True)
            rc = 1
        finally:
            bridge.proc = None
        bridge.last_actions = actions[-ACTION_TAG_KEEP:]
        print(f"  [执行完] 退出码 {rc} | 耗时 {time.time()-t0:.1f}s", flush=True)
        return rc


# ============================================================
# 2.5) pulse：流式看屏执行器（add-pulse-sense，v0.31.0）
#      持续抓帧 + 变化门控 + JSON 动作循环；不依赖 freefall 子进程，取消经 bridge.proc 契约
# ============================================================
class _CancelToken:
    """把 pulse 循环挂到 bridge.proc 契约上：stop_task 调 poll()/kill() 即可刹车。"""

    def __init__(self):
        self._c = False

    def poll(self):
        return 1 if self._c else None

    def kill(self):
        self._c = True

    @property
    def canceled(self):
        return self._c


class _ConfirmActor:
    """确认闸动作前置检查（add-confirm-gate）：pulse 动作执行前问 Bridge.confirm_action；
    拒绝/超时 → 标记 blocked 并抛错（PulseLoop 记动作失败停步，PulseExecutor 收口为失败）。"""

    def __init__(self, inner, bridge, task_text):
        self.inner = inner
        self.bridge = bridge
        self.task_text = task_text
        self.blocked = False
        self.deny_reason = ""

    def execute(self, act, scale=(1.0, 1.0)):
        try:
            import pulse_sense as _ps
            tag = _ps.format_action(act)
        except Exception:
            tag = str(act)[:60]
        gate = getattr(self.bridge, "confirm_action", None)
        if callable(gate) and not gate(self.task_text, tag, proc=None):
            self.blocked = True
            self.deny_reason = "确认闸已取消"
            raise RuntimeError("确认闸已取消（动作未执行）")
        return self.inner.execute(act, scale)


@register
class PulseExecutor(Executor):
    """流式看屏执行器 pulse（add-pulse-sense）：后台按 fps 抓屏 + 帧差变化门控；每步把最新帧
    交给多模态 planner → 严格 JSON 动作集 → 本地注入（键鼠/剪贴板/等待）。

    能力：stream.sense（持续帧流）/ actions.digest（动作摘要写 bridge.last_actions）/ dry_run /
    stdout.events（`cmd N.N …` / `result: …` 行，与 freefall 同形，兼容 parse_action）。
    取消：bridge.proc 挂 _CancelToken（poll/kill），停止词刹车/改口 → kill() → 循环下一步前退出。
    测试注入：bridge.pulse_frames / pulse_planner / pulse_actor 可替换默认组件。
    """

    name = "pulse"
    capabilities = frozenset({"stream.sense", "actions.digest", "dry_run", "stdout.events"})

    def run(self, text, bridge):
        import pulse_sense
        a = bridge.args
        plan = planner_env(a)
        dry = bool(getattr(a, "dry_run", False))
        fps = float(getattr(a, "pulse_fps", pulse_sense.DEFAULT_FPS) or pulse_sense.DEFAULT_FPS)
        thr = float(getattr(a, "pulse_change_thr", pulse_sense.DEFAULT_CHANGE_THR))
        if thr is None:
            thr = pulse_sense.DEFAULT_CHANGE_THR
        turns = int(getattr(a, "pulse_max_turns", pulse_sense.DEFAULT_MAX_TURNS)
                    or pulse_sense.DEFAULT_MAX_TURNS)
        turns = max(1, min(30, turns))
        print(f"  [执行中] 执行器=pulse 大脑={plan['model']} 抓屏={fps:g}fps "
              f"变化阈值={thr:g} 上限={turns}轮{' DRY' if dry else ''}", flush=True)
        token = _CancelToken()
        frames = getattr(bridge, "pulse_frames", None)
        if frames is None:
            frames = pulse_sense.FrameStream(fps=fps, change_thr=thr)
        planner = getattr(bridge, "pulse_planner", None)
        if planner is None:
            planner = pulse_sense.build_planner(plan["model"], plan["base_url"], plan["key"],
                                                timeout=float(getattr(a, "pulse_timeout", 60.0) or 60.0))
        actor = getattr(bridge, "pulse_actor", None)
        if actor is None:
            actor = pulse_sense.PulseActuator(dry=dry)
        if str(getattr(a, "confirm", "off") or "off").strip().lower() == "on":
            actor = _ConfirmActor(actor, bridge, text)
        try:
            frames.start()
            loop = pulse_sense.PulseLoop(text, planner, actor, frames, max_turns=turns,
                                         cancel=lambda: token.canceled,
                                         log=lambda s: print(s, flush=True))
            res = loop.run()
        except Exception as e:
            print(f"  [pulse·异常] {type(e).__name__}: {e}", flush=True)
            res = {"ok": False, "turns": 0, "actions": [], "say": "",
                   "elapsed_ms": 0, "reason": f"异常: {type(e).__name__}"}
        finally:
            try:
                frames.stop()
            except Exception:
                pass
            bridge.proc = None
        if getattr(actor, "blocked", False):
            res = dict(res)
            res["ok"] = False
            res["reason"] = "确认闸已取消"
        actions = list(res.get("actions") or [])
        bridge.last_actions = actions[-ACTION_TAG_KEEP:]
        if res.get("say") and not res.get("ok"):
            print(f"  result: {str(res['say'])[:175]}", flush=True)
        rc = 0 if res.get("ok") else 1
        print(f"  [执行完] 退出码 {rc} | 耗时 {res.get('elapsed_ms', 0) / 1000.0:.1f}s | "
              f"步数 {res.get('turns', 0)}/{turns} | 原因 {res.get('reason', '')}", flush=True)
        return rc


# ============================================================
# 3) 发动机档位（add-engine-profiles，v0.30.0）
#    换发动机（执行器 + 大脑 + 网关 + key）只改一个档位名，语音层零改动
# ============================================================
_ENGINE_FIELDS = ("executor", "planner_model", "planner_base_url", "planner_key_env",
                  "skydive_cmd", "smart_wait", "max_edge", "jpeg_quality", "note")
DEFAULT_ENGINES = {
    "freefall": {"executor": "freefall", "planner_model": DEFAULT_PLANNER_MODEL,
                 "planner_base_url": DEFAULT_PLANNER_BASE_URL,
                 "planner_key_env": DEFAULT_PLANNER_KEY_ENV,
                 "note": "默认：freefall + qwen3.8-flash 快思考"},
    "freefall-max": {"executor": "freefall", "planner_model": "qwen4-max",
                     "planner_base_url": DEFAULT_PLANNER_BASE_URL,
                     "planner_key_env": DEFAULT_PLANNER_KEY_ENV,
                     "note": "同 freefall 但大脑换 qwen4-max（慢而强，视觉+工具调用）"},
    "pulse": {"executor": "pulse", "planner_model": DEFAULT_PLANNER_MODEL,
              "planner_base_url": DEFAULT_PLANNER_BASE_URL,
              "planner_key_env": DEFAULT_PLANNER_KEY_ENV,
              "note": "流式看屏执行器：持续抓帧+变化门控+JSON 动作循环（add-pulse-sense）"},
    "skydive": {"executor": "skydive", "planner_model": DEFAULT_PLANNER_MODEL,
                "planner_base_url": DEFAULT_PLANNER_BASE_URL,
                "planner_key_env": DEFAULT_PLANNER_KEY_ENV,
                "note": "官方/更强 computer-use agent 适配器（未安装安全返回 127）"},
}


def _custom_engines(cfg):
    raw = (cfg or {}).get("engines")
    out = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if isinstance(v, dict):
                out[str(k).strip().lower()] = v
    return out


def engine_names(cfg=None):
    """可用发动机档位名（内置 + bridge.toml [engines.<name>] 自定义，去重）。"""
    names = list(DEFAULT_ENGINES)
    for k in _custom_engines(cfg):
        if k not in names:
            names.append(k)
    return names


def resolve_engine(name, cfg=None):
    """发动机档位 → dict（纯函数）。name 空 → None；未知档抛 ValueError（列可用档）。
    返回 {name, executor, planner_model, planner_base_url, planner_key_env, skydive_cmd, note, source}。"""
    key = str(name or "").strip().lower()
    if not key:
        return None
    base = dict(DEFAULT_ENGINES.get(key) or {})
    custom = _custom_engines(cfg).get(key)
    if custom:
        for f in _ENGINE_FIELDS:
            if f in custom and custom[f] is not None:
                base[f] = custom[f]
    if not base:
        raise ValueError("未知发动机档 '%s'（可用: %s）" % (name, ", ".join(engine_names(cfg))))
    base.setdefault("executor", "freefall")
    out = {f: base.get(f) for f in _ENGINE_FIELDS}
    out["note"] = out.get("note") or ""
    out["name"] = key
    out["source"] = "bridge.toml[engines]" if custom else "内置"
    return out


def engine_report(cfg=None, args=None):
    """发动机自检（多行文本）：每档的 执行器 / 大脑 / 网关就绪状态（注册、可执行文件、key）。"""
    key_env = str(getattr(args, "planner_key_env", None) or (cfg or {}).get("planner_key_env")
                  or DEFAULT_PLANNER_KEY_ENV)
    lines = []
    for nm in engine_names(cfg):
        e = resolve_engine(nm, cfg)
        ke = str(e.get("planner_key_env") or key_env)
        key_ok = bool(os.environ.get(ke) or os.environ.get(DEFAULT_PLANNER_KEY_ENV))
        ex = e.get("executor") or "freefall"
        st = ["执行器✓" if ex in EXECUTORS else "执行器✗未注册"]
        if ex == "skydive":
            toks = split_cmd_template(e.get("skydive_cmd")) or list(DEFAULT_SKYDIVE_CMD)
            st.append("可执行✓" if resolve_executable(toks[0]) else "可执行✗未安装")
        st.append("key✓" if key_ok else "key✗未设")
        note = (" · " + e["note"]) if e.get("note") else ""
        lines.append("%-13s executor=%-8s 大脑=%-14s 网关=%s  %s%s" % (
            nm, ex, e.get("planner_model") or DEFAULT_PLANNER_MODEL,
            e.get("planner_base_url") or DEFAULT_PLANNER_BASE_URL, " ".join(st), note))
    return "\n".join(lines)
