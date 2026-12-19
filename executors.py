"""执行器适配层（手眼钩子，decouple-executor-port v0.8.0）。

座舱层（耳朵/闸门/声纹/刹车/记忆/播报）与执行器无关，只通过本模块的契约驱动「手眼」：

    class Executor:
        name: str                 # 适配器名，bridge.toml executor = "<name>"
        capabilities: frozenset   # 声明能力：stdout.events / roi / screenshot.max_edge / dry_run ...
        def run(self, text, bridge) -> int   # 执行任务，返回退出码；期间必须把子进程挂到 bridge.proc 供刹车 kill
                                          # 可选：把动作摘要写入 bridge.last_actions（list[str]，≤3 条短串）
                                          #      供会话工作记忆锚定「刚才那个/再大一点」，不设则只记文本

替换指引：新执行器（如未来升级版 Skydive、其他 GUI agent）只新增一个 Executor 子类并
@register，然后在 bridge.toml 写 executor = "<name>" 即可；语音层零改动。
验收套件：regress_wav.py + --wav-mic 端到端场景按契约回归即可判定新执行器能不能接。
"""
import os
import re
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FREEFFALL_DIR = os.path.join(HERE, "src-freefall")
FREEFFALL_PY = os.path.join(FREEFFALL_DIR, ".venv", "Scripts", "python.exe")
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_CMD_RE = re.compile(r"\bcmd\s+\d+\.\d+\s+(.+?)\s*$")
ACTION_TAG_KEEP = 3      # 每轮最多保留的动作摘要条数
ACTION_MAX_CHARS = 60    # 单条动作摘要最大字符数（会话工作记忆与上云预算友好）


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


@register
class FreefallExecutor(Executor):
    """当前默认执行器：freefall（开源 Skydive 平替）+ qwen3.8-flash 视觉 planner + local decider。

    能力：stdout.events（行式事件流：task:/cmd /result:/turn /error/ROI）、roi（ROI 裁剪补丁经
    roi_hook/ 注入）、screenshot.max_edge（1280 长边档）、dry_run、actions.digest（动作摘要写
    bridge.last_actions 供会话工作记忆用）。
    """

    name = "freefall"
    capabilities = frozenset({"stdout.events", "roi", "screenshot.max_edge", "dry_run",
                              "actions.digest"})

    def build_cmd(self, text, dry_run=False):
        """组装 freefall 命令行（纯函数，便于单测与替换对照）。"""
        cmd = [FREEFFALL_PY, "-m", "freefall", "run",
               "--provider", "openai-compatible:qwen3.8-flash",
               "--decider", "local", "--text", text, "--max-turns", "8"]
        # --max-turns 8：多步长任务 3 轮会被腰斩；planner 判 done 会提前退出，简单任务不受影响
        # --no-confirm：关掉确认闸门，否则 press return / 输入类操作会被拦导致卡住(实测 "press denied")
        cmd += ["--dry-run", "--no-tap"] if dry_run else ["--live", "--yes-live", "--no-confirm"]
        return cmd

    def run(self, text, bridge):
        a = bridge.args
        env = os.environ.copy()
        env["OPENAI_COMPATIBLE_API_KEY"] = os.environ.get("TOKEN_PLAN_API_KEY", "")
        env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] = (
            "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1")
        env["PYTHONUNBUFFERED"] = "1"
        # ROI 裁剪补丁：PYTHONPATH 注入 roi_hook/sitecustomize.py（不改上游源码）
        hook = os.path.join(HERE, "roi_hook")
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = hook + (os.pathsep + prev_pp if prev_pp else "")
        env["FREEFALL_ROI"] = getattr(a, "roi", "on")
        cmd = self.build_cmd(text, dry_run=a.dry_run)
        print("  [执行中] 执行器=freefall 大脑=qwen3.8-flash 上限=8轮", flush=True)
        p = subprocess.Popen(cmd, cwd=FREEFFALL_DIR, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
        bridge.proc = p
        actions = []
        t0 = time.time()
        for line in p.stdout:
            clean = _ANSI_RE.sub("", line.rstrip())
            act = parse_action(clean)
            if act:
                actions.append(act)
            # gate 行只在被拒时展示（allow 太刷屏），其余关键行实时滚动
            if "gate:" in clean and not any(k in clean for k in ("deny", "refus", "blocked")):
                continue
            if any(k in clean for k in ("task:", "cmd ", "result:", "turn ", "error", "Error", "ROI")):
                print("  " + clean[:175], flush=True)
        rc = p.wait(timeout=180)
        bridge.last_actions = actions[-ACTION_TAG_KEEP:]
        bridge.proc = None
        print(f"  [执行完] 退出码 {rc} | 耗时 {time.time()-t0:.1f}s", flush=True)
        return rc
