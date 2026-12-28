# -*- coding: utf-8 -*-
"""换发动机基准评测 bench_engine.py（add-bench-suite，P2-3，v0.39.0）。

换模型/换执行器后用同一把尺子量：固定本机短任务集 + 自动计时（总耗时/首动作/轮数）
+ 本地成败断言（窗口标题 / 文件存在 / 进程，不靠 LLM 自评），输出 runs/bench_<ts>.json
与 markdown 对照表。

用法：
  python bench_engine.py --list
  python bench_engine.py --engine freefall --only open_notepad
  python bench_engine.py --compare freefall,freefall-max --only open_notepad,open_calc
  python bench_engine.py --engine freefall --dry-run --only open_notepad   # 空跑只验计时/判据/落盘

约定：
  - 任务 check 只看本地可见结果：窗口标题、进程名、桌面文件、可见窗口数；
  - 副作用幂等安全（只开应用/截图/显示桌面，不删文件、不改系统设置）；
  - 失败不中断整轮：超时/异常/断言未过都记 ok=False + reason，其余任务继续；
  - 测试用假 executor 与假 check 注入，不启动真桌面（test_bench_suite.py）。
"""
import argparse
import json
import os
import re
import sys
import threading
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import executors as ex_mod

DEFAULT_RUN_DIR = os.path.join(HERE, "runs")
DEFAULT_TASK_TIMEOUT = 60.0
LAST_RUN_FILE = None

_TS_RE = re.compile(r"^\s*\[\s*(\d+(?:\.\d+)?)\s*\]")
_TURN_RE = re.compile(r"\bturn\s+(\d+)\b")
_CMD_RE = re.compile(r"\bcmd\s+(\d+)\.(\d+)\s+")


# ============================================================
# 1) 事件计时解析（纯函数）
# ============================================================
def summarize_events(lines, t0=None, stamps=None):
    """从执行器事件行统计 first_action_sec / turns / cmd_count。

    lines：原始事件行（可带 `[  0.350]` 时间前缀，也可不带）；
    stamps：与 lines 对齐的「到达相对秒数」（tee 记录，优先于前缀）；
    轮数取 turn 行最大编号与 pulse `cmd 轮.动作` 首数字最大值的较大者。"""
    first_action = None
    turns = 0
    cmds = 0
    for i, raw in enumerate(lines or []):
        line = str(raw)
        m = _CMD_RE.search(line)
        if m:
            cmds += 1
            try:
                turns = max(turns, int(m.group(1)))
            except (TypeError, ValueError):
                pass
            if first_action is None:
                val = None
                if stamps is not None and i < len(stamps):
                    try:
                        val = max(0.0, float(stamps[i]))
                    except (TypeError, ValueError):
                        val = None
                if val is None:
                    pm = _TS_RE.match(line)
                    if pm:
                        val = float(pm.group(1))
                    else:
                        try:
                            val = float("%s.%s" % (m.group(1), m.group(2)))
                        except (TypeError, ValueError):
                            val = None
                first_action = val
        tm = _TURN_RE.search(line)
        if tm:
            try:
                turns = max(turns, int(tm.group(1)))
            except (TypeError, ValueError):
                pass
    return {"first_action_sec": first_action, "turns": int(turns), "cmd_count": int(cmds)}


# ============================================================
# 2) 本地可见环境探测（check 的原料；测试可 monkeypatch）
# ============================================================
def list_window_titles():
    """当前所有顶层窗口标题（win32gui；不可用返回 []）。"""
    try:
        import win32gui
    except Exception:
        return []
    out = []

    def _cb(h, _):
        try:
            t = win32gui.GetWindowText(h)
            if t:
                out.append(str(t))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return out


def _window_text_dump():
    """顶层窗口标题 + 其子控件文本（尽量读出计算器显示的数字；不可用返回 []）。"""
    try:
        import win32gui
    except Exception:
        return []
    out = []

    def _cb(h, _):
        try:
            t = win32gui.GetWindowText(h)
            if t:
                out.append(str(t))

            def _c(ch, _2):
                try:
                    ct = win32gui.GetWindowText(ch)
                    if ct:
                        out.append(str(ct))
                except Exception:
                    pass
                return True

            try:
                win32gui.EnumChildWindows(h, _c, None)
            except Exception:
                pass
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return out


def list_process_names():
    """进程名（小写；psutil 不可用返回 []）。"""
    try:
        import psutil
    except Exception:
        return []
    out = []
    try:
        for p in psutil.process_iter(["name"]):
            try:
                n = p.info.get("name")
            except Exception:
                n = None
            if n:
                out.append(str(n).lower())
    except Exception:
        pass
    return out


def list_visible_window_titles():
    """可见、非最小化、带标题的普通 Win32 顶层窗口（「显示桌面」断言；shell 窗口/任务栏排除）。
    UWP 框架窗口（ApplicationFrameWindow / Windows.UI.Core.CoreWindow）一并排除：Win+D
    显示桌面后它们的 IsIconic 仍为 False（Win+D 用 peek/隐藏机制），无法据此判断，且
    设置 / Nahimic 这类常驻 UWP 窗口会误伤「全部最小化」断言。
    win32gui 不可用返回 None（调用方应判 False，不把「测不了」当成功）。"""
    try:
        import win32gui
    except Exception:
        return None
    skip_titles = {"Program Manager", "Shell_TrayWnd", "Windows.UI.Core.CoreWindow", "Start", "search"}
    skip_classes = {"Shell_TrayWnd", "Progman", "WorkerW", "Windows.UI.Core.CoreWindow",
                    "ApplicationFrameWindow", "ForegroundStaging", "MultitaskingViewFrame"}
    out = []

    def _cb(h, _):
        try:
            if not win32gui.IsWindowVisible(h):
                return True
            if win32gui.IsIconic(h):
                return True
            t = str(win32gui.GetWindowText(h) or "").strip()
            cls = str(win32gui.GetClassName(h) or "")
            if not t:
                return True
            if t in skip_titles or cls in skip_classes or t.lower() in ("start", "search"):
                return True
            out.append(t)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        return None
    return out


def desktop_dir():
    """桌面目录（OneDrive 重定向时回退到 OneDrive\\Desktop）。"""
    home = os.path.expanduser("~")
    cands = [os.path.join(home, "Desktop"), os.path.join(home, "OneDrive", "Desktop")]
    for d in cands:
        if os.path.isdir(d):
            return d
    return cands[0]


def _has_title(substrs):
    ts = list_window_titles()
    for t in ts:
        low = str(t).lower()
        for s in substrs:
            if str(s).lower() in low:
                return True
    return False


# ---- 各任务本地断言（签名统一 (bridge) -> bool） ----
def check_open_notepad(bridge=None):
    return _has_title(["记事本", "Notepad"])


def check_open_calc(bridge=None):
    if _has_title(["计算器", "Calculator"]):
        return True
    return any(n in list_process_names() for n in ("calculatorapp.exe", "calculator.exe", "calc.exe"))


def check_calc_2x5(bridge=None):
    if not _has_title(["计算器", "Calculator"]):
        return False
    return any("10" in str(x) for x in _window_text_dump())


def check_open_mspaint(bridge=None):
    if _has_title(["画图", "Paint"]):
        return True
    return "mspaint.exe" in list_process_names()


def check_open_explorer(bridge=None):
    return _has_title(["文件资源管理器", "File Explorer"])


def prepare_screenshot(bridge):
    """跑任务前记下桌面上已有图片文件名（check 只认新增文件，避免误判旧截图）。"""
    ctx = getattr(bridge, "_bench_ctx", None)
    if not isinstance(ctx, dict):
        return
    try:
        names = set(os.listdir(desktop_dir()))
    except Exception:
        names = set()
    ctx.setdefault("state", {})["png_before"] = names


def check_screenshot_desktop(bridge=None):
    ctx = getattr(bridge, "_bench_ctx", None) if bridge is not None else None
    state = ctx.get("state") if isinstance(ctx, dict) else None
    if not isinstance(state, dict) or "png_before" not in state:
        return False  # 没有基线就等于判不了，不误判成功
    before = set(state.get("png_before") or ())
    try:
        now = os.listdir(desktop_dir())
    except Exception:
        return False
    for n in now:
        if str(n).lower().endswith((".png", ".jpg", ".jpeg")) and n not in before:
            return True
    return False


def check_show_desktop(bridge=None):
    wins = list_visible_window_titles()
    return wins is not None and len(wins) == 0


def _task(tid, desc, text, timeout, check, prepare=None):
    t = {"id": tid, "desc": desc, "text": text, "timeout": float(timeout), "check": check}
    if prepare is not None:
        t["prepare"] = prepare
    return t


BENCH_TASKS = [
    _task("open_notepad", "打开记事本", "打开记事本", 45, check_open_notepad),
    _task("open_calc", "打开计算器", "打开计算器", 45, check_open_calc),
    _task("calc_2x5", "计算器算 2×5 得 10", "打开计算器，计算 2 乘以 5", 60, check_calc_2x5),
    _task("open_mspaint", "打开画图", "打开画图", 45, check_open_mspaint),
    _task("open_explorer", "打开文件资源管理器", "打开文件资源管理器", 45, check_open_explorer),
    _task("screenshot_desktop", "截图保存到桌面", "截取当前屏幕并保存到桌面", 50,
          check_screenshot_desktop, prepare=prepare_screenshot),
    _task("show_desktop", "显示桌面（最小化所有窗口）", "显示桌面", 40, check_show_desktop),
]


def task_ids():
    return [t["id"] for t in BENCH_TASKS]


def select_tasks(ids=None, tasks=None):
    """按 id 列表（或逗号串）挑任务；None/空 → 全部；未知 id 抛 ValueError。"""
    pool = list(tasks if tasks is not None else BENCH_TASKS)
    if not ids:
        return pool
    if isinstance(ids, str):
        ids = [x.strip() for x in ids.split(",") if x.strip()]
    by = {t["id"]: t for t in pool}
    unknown = [x for x in ids if x not in by]
    if unknown:
        raise ValueError("未知任务 id: %s（可用: %s）" % (", ".join(unknown), ", ".join(by)))
    return [by[x] for x in ids]


# ============================================================
# 3) 发动机解析 / 执行桥 / 事件 tee
# ============================================================
def _load_cfg(path=None):
    p = path or os.path.join(HERE, "bridge.toml")
    try:
        import tomllib
    except Exception:
        return {}
    try:
        with open(p, "rb") as f:
            return tomllib.load(f)
    except Exception:
        return {}


def resolve_bench_engine(engine, cfg=None):
    """engine（档位名 str 或 dict）→ 规范档位 dict（name/executor/planner_*）。"""
    if isinstance(engine, dict):
        e = dict(engine)
        e.setdefault("name", e.get("executor") or "custom")
        e.setdefault("executor", "freefall")
        return e
    name = str(engine or "freefall").strip().lower()
    cfg = _load_cfg() if cfg is None else cfg
    try:
        return ex_mod.resolve_engine(name, cfg)
    except ValueError:
        if name in ex_mod.EXECUTORS:
            return {"name": name, "executor": name, "source": "执行器名"}
        raise


def make_bench_args(engine_spec, dry_run=False, overrides=None):
    """构造执行器需要的 args（简单命名空间；不接语音/记忆/确认闸）。"""
    e = engine_spec if isinstance(engine_spec, dict) else resolve_bench_engine(engine_spec)
    vals = {
        "executor": e.get("executor") or "freefall",
        "planner_model": e.get("planner_model") or ex_mod.DEFAULT_PLANNER_MODEL,
        "planner_base_url": e.get("planner_base_url") or ex_mod.DEFAULT_PLANNER_BASE_URL,
        "planner_key_env": e.get("planner_key_env") or ex_mod.DEFAULT_PLANNER_KEY_ENV,
        "skydive_cmd": e.get("skydive_cmd"),
        "dry_run": bool(dry_run),
        "roi": "on",
        "confirm": "off",
        "pulse_fps": 3.0,
        "pulse_change_thr": 1.0,
        "pulse_max_turns": 12,
        "pulse_timeout": 60.0,
        "smart_wait": e.get("smart_wait") or "on",
        "max_edge": e.get("max_edge") or 1280,
        "jpeg_quality": e.get("jpeg_quality") or 70,
        "privacy": e.get("privacy") or "on",
    }
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                vals[k] = v
    return types.SimpleNamespace(**vals)


class BenchBridge:
    """最小执行桥：只给执行器需要的字段（args / proc / last_actions / _bench_ctx）。"""

    def __init__(self, args):
        self.args = args
        self.proc = None
        self.last_actions = []
        self._bench_ctx = {"state": {}}


class _LineTee:
    """临时替换 sys.stdout：边透传边记录（到达相对秒, 行）；按行切分，支持分片 write。"""

    def __init__(self, inner, t0):
        self.inner = inner
        self.t0 = t0
        self.lines = []
        self.stamps = []
        self._buf = ""
        self._lock = threading.Lock()

    def write(self, s):
        try:
            txt = str(s)
            with self._lock:
                self._buf += txt
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    self.lines.append(line)
                    self.stamps.append(time.time() - self.t0)
        except Exception:
            pass
        try:
            return self.inner.write(s)
        except Exception:
            return 0

    def flush(self):
        try:
            self.inner.flush()
        except Exception:
            pass

    def isatty(self):
        return False

    def flush_tail(self):
        with self._lock:
            if self._buf:
                self.lines.append(self._buf)
                self.stamps.append(time.time() - self.t0)
                self._buf = ""


# ============================================================
# 4) 单任务评测 + 整轮 + 输出
# ============================================================
def run_one(task, engine="freefall", *, timeout=None, executor=None, args=None,
            bridge=None, cfg=None, dry_run=False, overrides=None, verbose=False):
    """跑一个基准任务 → 结果 dict（不抛异常：超时/异常/断言失败都记 ok=False + reason）。"""
    tid = str(task.get("id") or "?")
    text = task.get("text") or task.get("desc") or tid
    to = float(timeout if timeout is not None else (task.get("timeout") or DEFAULT_TASK_TIMEOUT))
    if to <= 0:
        to = DEFAULT_TASK_TIMEOUT
    spec = None
    if executor is None:
        spec = resolve_bench_engine(engine, cfg)
        if args is None:
            args = make_bench_args(spec, dry_run=dry_run, overrides=overrides)
        executor = ex_mod.get_executor(args.executor)
    else:
        if args is None:
            if isinstance(engine, dict):
                es = resolve_bench_engine(engine, cfg)
            elif isinstance(engine, str) and engine.strip():
                try:
                    es = resolve_bench_engine(engine, cfg)
                except ValueError:
                    es = {"name": engine.strip(), "executor": getattr(executor, "name", "freefall")}
            else:
                es = {"name": getattr(executor, "name", "custom"),
                      "executor": getattr(executor, "name", "freefall")}
            args = make_bench_args(es, dry_run=dry_run, overrides=overrides)
    if bridge is None:
        bridge = BenchBridge(args)
    if getattr(bridge, "args", None) is None:
        bridge.args = args
    if not isinstance(getattr(bridge, "_bench_ctx", None), dict):
        bridge._bench_ctx = {"state": {}}

    prep = task.get("prepare")
    if callable(prep):
        try:
            prep(bridge)
        except Exception:
            pass

    ename = spec.get("name") if spec else (
        engine.get("name") if isinstance(engine, dict) else str(engine))
    t0 = time.time()
    box = {"rc": None, "err": None}
    tee = _LineTee(sys.stdout, t0)

    def _worker():
        old = sys.stdout
        try:
            sys.stdout = tee
            box["rc"] = executor.run(text, bridge)
        except BaseException as e:  # noqa: BLE001 - 评测要把任何异常记成失败而不炸整轮
            box["err"] = "%s: %s" % (type(e).__name__, e)
        finally:
            try:
                # 只还原自己装上的 tee（超时后 run_one 已抢先还原；新一轮可能已装新 tee，绝不覆盖）
                if sys.stdout is tee:
                    sys.stdout = old
            except Exception:
                pass

    th = threading.Thread(target=_worker, name="bench-%s" % tid, daemon=True)
    th.start()
    th.join(to)
    timed_out = False
    if th.is_alive():
        timed_out = True
        proc = getattr(bridge, "proc", None)
        try:
            if proc is not None and callable(getattr(proc, "poll", None)) and proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        th.join(0.5)
    tee.flush_tail()
    try:
        if sys.stdout is tee:
            sys.stdout = tee.inner
    except Exception:
        pass
    total = time.time() - t0

    rc = box["rc"]
    err = box["err"]
    check_ok = False
    reason = ""
    if timed_out:
        reason = "超时 %gs" % to
    elif err is not None:
        reason = "执行器异常: %s" % err
    else:
        chk = task.get("check")
        try:
            check_ok = bool(chk(bridge)) if callable(chk) else False
        except Exception as e:  # noqa: BLE001
            check_ok = False
            reason = "check 异常: %s: %s" % (type(e).__name__, e)
        if not reason:
            if rc != 0:
                reason = "退出码 %s" % rc
            elif not check_ok:
                reason = "检查未通过"
    ok = (not timed_out) and err is None and rc == 0 and check_ok
    sm = summarize_events(tee.lines, t0=t0, stamps=tee.stamps)
    fa = sm["first_action_sec"]
    res = {
        "id": tid, "desc": str(task.get("desc") or ""), "engine": str(ename or "-"),
        "ok": bool(ok), "rc": rc, "check": bool(check_ok), "timed_out": bool(timed_out),
        "total_sec": round(total, 3),
        "first_action_sec": None if fa is None else round(float(fa), 3),
        "turns": sm["turns"], "cmd_count": sm["cmd_count"], "reason": reason,
    }
    if verbose:
        tail = (" · " + reason) if reason else ""
        fa_s = "-" if fa is None else ("%.2fs" % fa)
        print("  [基准] %s @ %s: %s · 总 %.2fs · 首动作 %s · 轮 %d%s" % (
            tid, res["engine"], "✅ 成功" if ok else "❌ 失败", total, fa_s, sm["turns"], tail),
            flush=True)
    return res


def summarize_results(results):
    """按引擎聚合：任务数/成功数/成功率/平均总耗时/平均首动作。"""
    by = {}
    for r in results or []:
        key = str(r.get("engine") or "-")
        g = by.setdefault(key, {"n": 0, "ok": 0, "tot": 0.0, "fa_n": 0, "fa_sum": 0.0})
        g["n"] += 1
        g["ok"] += 1 if r.get("ok") else 0
        try:
            g["tot"] += float(r.get("total_sec") or 0.0)
        except (TypeError, ValueError):
            pass
        if r.get("first_action_sec") is not None:
            try:
                v = float(r["first_action_sec"])
            except (TypeError, ValueError):
                v = None
            if v is not None:
                g["fa_n"] += 1
                g["fa_sum"] += v
    out = {}
    for k, g in by.items():
        n = g["n"] or 1
        out[k] = {
            "tasks": g["n"], "ok": g["ok"],
            "success_rate": round(g["ok"] / n, 3),
            "avg_total_sec": round(g["tot"] / n, 3),
            "avg_first_action_sec": round(g["fa_sum"] / g["fa_n"], 3) if g["fa_n"] else None,
        }
    return out


def format_summary(results):
    sm = summarize_results(results)
    lines = []
    for eng, g in sm.items():
        fa = "-" if g["avg_first_action_sec"] is None else ("%.2fs" % g["avg_first_action_sec"])
        lines.append("- %s: 成功 %d/%d（%.0f%%）· 平均总耗时 %.2fs · 平均首动作 %s" % (
            eng, g["ok"], g["tasks"], g["success_rate"] * 100, g["avg_total_sec"], fa))
    return "\n".join(lines)


def format_table(results):
    """结果列表 → markdown 对照表（每行一个 任务×引擎）。"""
    lines = ["| 任务 | 引擎 | 成功 | 总耗时(s) | 首动作(s) | 轮数 | 备注 |",
             "|---|---|---|---|---|---|---|"]
    for r in results or []:
        tot = "-" if r.get("total_sec") is None else ("%.2f" % float(r["total_sec"]))
        fa = "-" if r.get("first_action_sec") is None else ("%.2f" % float(r["first_action_sec"]))
        ok = "✅" if r.get("ok") else "❌"
        note = str(r.get("reason") or "").replace("|", "/").replace("\n", " ")
        lines.append("| %s | %s | %s | %s | %s | %s | %s |" % (
            r.get("id", ""), r.get("engine", ""), ok, tot, fa, r.get("turns", 0), note))
    if not results:
        lines.append("| （无结果） | - | - | - | - | - | - |")
    return "\n".join(lines)


def run_bench(engine="freefall", ids=None, timeout=None, *, tasks=None, out_dir=None,
              cfg=None, dry_run=False, overrides=None, executor_factory=None,
              bridge_factory=None, verbose=True):
    """整轮评测：跑任务集 → 汇总 → 写 runs/bench_<ts>.json；返回结果列表。
    executor_factory(spec) / bridge_factory(spec, task) 可注入假对象（测试不碰真桌面）。"""
    global LAST_RUN_FILE
    pool = select_tasks(ids, tasks)
    if isinstance(engine, str):
        try:
            spec = resolve_bench_engine(engine, cfg)
        except ValueError:
            if executor_factory is not None:
                spec = {"name": engine, "executor": engine}
            else:
                raise
    else:
        spec = resolve_bench_engine(engine, cfg)
    ename = str(spec.get("name") or "freefall")
    shared_args = None
    if executor_factory is None:
        shared_args = make_bench_args(spec, dry_run=dry_run, overrides=overrides)
    results = []
    for task in pool:
        if executor_factory is not None:
            ex_inst = executor_factory(spec)
        else:
            ex_inst = ex_mod.get_executor(shared_args.executor)
        bridge = bridge_factory(spec, task) if bridge_factory is not None else None
        res = run_one(task, ename, timeout=timeout, executor=ex_inst, args=shared_args,
                      bridge=bridge, cfg=cfg, dry_run=dry_run, overrides=overrides,
                      verbose=verbose)
        results.append(res)

    out_dir = out_dir or DEFAULT_RUN_DIR
    try:
        os.makedirs(out_dir, exist_ok=True)
    except Exception:
        pass
    label = time.strftime("%Y%m%d-%H%M%S")
    path = os.path.join(out_dir, "bench_%s.json" % label)
    n = 1
    while os.path.exists(path):
        path = os.path.join(out_dir, "bench_%s-%d.json" % (label, n))
        n += 1
    spec_out = {}
    for k in ("name", "executor", "planner_model", "planner_base_url", "planner_key_env",
              "skydive_cmd", "smart_wait", "max_edge", "jpeg_quality", "note", "source"):
        if k in spec:
            spec_out[k] = spec.get(k)
    payload = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "engine": ename,
        "engine_spec": spec_out,
        "dry_run": bool(dry_run),
        "results": results,
        "summary": summarize_results(results),
    }
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        LAST_RUN_FILE = path
    except Exception as e:  # noqa: BLE001
        LAST_RUN_FILE = None
        print("[基准] 写 JSON 失败: %s: %s" % (type(e).__name__, e), flush=True)
    if verbose:
        print("[基准] 明细已写入 %s" % (path if LAST_RUN_FILE else "(失败)"), flush=True)
    return results


# ============================================================
# 5) CLI
# ============================================================
def build_parser():
    ap = argparse.ArgumentParser(
        prog="bench_engine.py",
        description="换发动机基准评测：固定任务集 + 计时（总耗时/首动作/轮数）+ 本地成败断言 + markdown 对照表")
    ap.add_argument("--engine", default="freefall",
                    help="发动机档位（内置 freefall / freefall-max / skydive，或 bridge.toml [engines.<name>]；默认 freefall）")
    ap.add_argument("--compare", default=None,
                    help="逗号分隔多个档位依次跑并对照（如 freefall,freefall-max）")
    ap.add_argument("--only", default=None,
                    help="只跑指定任务 id（逗号分隔；--list 看全部）")
    ap.add_argument("--timeout", type=float, default=None,
                    help="单任务超时秒（默认用任务自带超时）")
    ap.add_argument("--list", action="store_true", help="列出全部基准任务并退出")
    ap.add_argument("--dry-run", action="store_true",
                    help="执行器空跑（只验计时/判据/落盘，不真动桌面）")
    ap.add_argument("--out-dir", default=None, help="JSON 输出目录（默认 runs/）")
    ap.add_argument("--json", action="store_true", help="只输出 JSON 结果（机器可读）")
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.list:
        print("基准任务集（%d 个；--only 指定 id 逗号分隔）：" % len(BENCH_TASKS))
        print("| id | 超时(s) | 描述 | 指令 |")
        print("|---|---|---|---|")
        for t in BENCH_TASKS:
            print("| %s | %.0f | %s | %s |" % (t["id"], t["timeout"], t["desc"], t["text"]))
        return 0
    engines = [e.strip() for e in args.compare.split(",") if e.strip()] if args.compare else [args.engine]
    if not engines:
        print("[基准] 没有指定发动机档位", flush=True)
        return 2
    for e in engines:
        try:
            resolve_bench_engine(e)
        except ValueError as err:
            print("[基准] %s" % err, flush=True)
            return 2
    try:
        select_tasks(args.only)
    except ValueError as err:
        print("[基准] %s" % err, flush=True)
        return 2

    runs = []
    files = []
    if args.json:
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            for e in engines:
                runs += run_bench(e, ids=args.only, timeout=args.timeout, out_dir=args.out_dir,
                                  dry_run=args.dry_run, verbose=False)
                files.append(LAST_RUN_FILE)
        print(json.dumps({"runs": runs, "summary": summarize_results(runs), "files": files},
                         ensure_ascii=False))
        return 0
    for e in engines:
        print("\n== 发动机档位 %s ==" % e, flush=True)
        runs += run_bench(e, ids=args.only, timeout=args.timeout, out_dir=args.out_dir,
                          dry_run=args.dry_run, verbose=True)
        files.append(LAST_RUN_FILE)
    print("")
    print(format_table(runs))
    sm_txt = format_summary(runs)
    if sm_txt:
        print("")
        print(sm_txt)
    print("")
    print("[基准] 完成 %d 项；JSON: %s" % (len(runs), ", ".join(str(x) for x in files if x) or "(无)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
