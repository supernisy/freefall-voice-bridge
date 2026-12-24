# -*- coding: utf-8 -*-
"""add-bench-suite 单测：任务集 / 计时解析 / 本地断言 / run_one / run_bench / JSON / 对照表 / CLI。
全用假执行器、假 check 与临时目录，不启动真桌面、不联网、不打断用户。"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)

import bench_engine as be

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


# ============================================================
# 1. 任务集定义
# ============================================================
chk(len(be.BENCH_TASKS) >= 6, f"任务集 ≥6（{len(be.BENCH_TASKS)}）")
ids = be.task_ids()
chk(len(ids) == len(set(ids)), f"任务 id 唯一（{ids}）")
for need in ("open_notepad", "open_calc", "calc_2x5", "open_mspaint", "open_explorer",
             "screenshot_desktop", "show_desktop"):
    chk(need in ids, f"任务集含 {need}")
for t in be.BENCH_TASKS:
    ok = (set(t.keys()) >= {"id", "desc", "text", "timeout", "check"}
          and callable(t["check"]) and str(t["desc"]).strip() != "" and str(t["text"]).strip() != ""
          and float(t["timeout"]) > 0)
    chk(ok, f"任务字段齐全：{t['id']}")
chk(callable(be.BENCH_TASKS[ids.index("screenshot_desktop")].get("prepare")),
    "截图任务带 prepare（记录基线文件）")
chk([t["id"] for t in be.select_tasks(None)] == ids, "select_tasks(None) → 全部")
chk([t["id"] for t in be.select_tasks("")] == ids, "select_tasks('') → 全部")
chk([t["id"] for t in be.select_tasks(["show_desktop", "open_notepad"])] == ["show_desktop", "open_notepad"],
    "select_tasks 按给定顺序挑")
chk([t["id"] for t in be.select_tasks("open_notepad,calc_2x5")] == ["open_notepad", "calc_2x5"],
    "select_tasks 逗号串")
try:
    be.select_tasks("open_notepad,nope")
    chk(False, "select_tasks 未知 id 抛 ValueError")
except ValueError as e:
    chk("nope" in str(e), f"select_tasks 未知 id 抛 ValueError（{str(e)[:30]}）")


# ============================================================
# 2. 计时解析（纯函数）
# ============================================================
lines = ["  [  0.100] task: 打开记事本", "  [  0.400] turn 1: frame", "  [  0.900] cmd 0.32 click 1 1",
         "  [  1.300] turn 2: frame", "  [  1.600] cmd 0.20 done"]
stamps = [0.05, 0.2, 0.75, 1.1, 1.5]
sm = be.summarize_events(lines, stamps=stamps)
chk(sm["first_action_sec"] is not None and abs(sm["first_action_sec"] - 0.75) < 1e-6,
    f"stamps 优先：首动作=0.75（{sm['first_action_sec']}）")
chk(sm["turns"] == 2, f"turns 取 turn 行最大编号（{sm['turns']}）")
chk(sm["cmd_count"] == 2, f"cmd 计数（{sm['cmd_count']}）")
sm2 = be.summarize_events(lines)
chk(sm2["first_action_sec"] is not None and abs(sm2["first_action_sec"] - 0.900) < 1e-6,
    f"无 stamps 回退前缀时间戳（{sm2['first_action_sec']}）")
pulse_lines = ['  cmd 1.1  type "x"', "  cmd 1.2  click 1 1", "  cmd 2.1  key win"]
sm3 = be.summarize_events(pulse_lines, stamps=[0.3, 0.5, 0.9])
chk(sm3["first_action_sec"] is not None and abs(sm3["first_action_sec"] - 0.3) < 1e-6,
    f"pulse cmd 用到达时间作首动作（{sm3['first_action_sec']}）")
chk(sm3["turns"] == 2 and sm3["cmd_count"] == 3,
    f"pulse cmd 首数字计轮（turns={sm3['turns']}, cmds={sm3['cmd_count']}）")
sm4 = be.summarize_events([])
chk(sm4 == {"first_action_sec": None, "turns": 0, "cmd_count": 0}, f"空行 → 全空（{sm4}）")
sm5 = be.summarize_events(["  废话一行", "[  0.010] task: x"])
chk(sm5["first_action_sec"] is None and sm5["turns"] == 0 and sm5["cmd_count"] == 0,
    f"无关行不计动作/轮数（{sm5}）")
sm6 = be.summarize_events(["  [  0.250] cmd 1.1 key"], stamps=[])
chk(sm6["first_action_sec"] is not None and abs(sm6["first_action_sec"] - 0.250) < 1e-6,
    f"stamps 不足回退前缀（{sm6['first_action_sec']}）")


# ============================================================
# 3. 本地断言（monkeypatch 原料函数，不碰真桌面）
# ============================================================
_orig = (be.list_window_titles, be.list_process_names, be._window_text_dump,
         be.list_visible_window_titles, be.desktop_dir)
try:
    titles = []
    procs = []
    dump = []
    vis = []
    be.list_window_titles = lambda: list(titles)
    be.list_process_names = lambda: list(procs)
    be._window_text_dump = lambda: list(dump)
    be.list_visible_window_titles = lambda: vis

    titles[:] = ["无标题 - 记事本"]
    chk(be.check_open_notepad() is True, "check_notepad：窗口标题含记事本 → True")
    chk(be.check_open_notepad.__name__ == "check_open_notepad", "check_notepad 命名")
    titles[:] = ["计算器"]
    chk(be.check_open_notepad() is False, "check_notepad：只有计算器 → False")
    chk(be.check_open_calc() is True, "check_calc：窗口标题含计算器 → True")
    titles[:] = []
    procs[:] = ["calculatorapp.exe"]
    chk(be.check_open_calc() is True, "check_calc：进程 CalculatorApp.exe → True")
    procs[:] = []
    chk(be.check_open_calc() is False, "check_calc：无窗口无进程 → False")

    titles[:] = ["无标题 - 画图"]
    chk(be.check_open_mspaint() is True, "check_mspaint：标题含画图 → True")
    titles[:] = []
    procs[:] = ["mspaint.exe"]
    chk(be.check_open_mspaint() is True, "check_mspaint：进程 mspaint.exe → True")
    procs[:] = []
    chk(be.check_open_mspaint() is False, "check_mspaint：都没有 → False")

    titles[:] = ["文件资源管理器"]
    chk(be.check_open_explorer() is True, "check_explorer：标题含文件资源管理器 → True")
    titles[:] = []
    chk(be.check_open_explorer() is False, "check_explorer：无窗口 → False")

    titles[:] = ["计算器"]
    dump[:] = ["计算器", "10"]
    chk(be.check_calc_2x5() is True, "check_calc_2x5：窗口文本含 10 → True")
    dump[:] = ["计算器", "标准"]
    chk(be.check_calc_2x5() is False, "check_calc_2x5：窗口文本无 10 → False")
    titles[:] = []
    dump[:] = ["10"]
    chk(be.check_calc_2x5() is False, "check_calc_2x5：没有计算器窗口 → False")

    vis[:] = []
    chk(be.check_show_desktop() is True, "check_show_desktop：没有普通可见窗口 → True")
    vis[:] = ["记事本"]
    chk(be.check_show_desktop() is False, "check_show_desktop：仍有可见窗口 → False")
    be.list_visible_window_titles = lambda: None
    chk(be.check_show_desktop() is False, "check_show_desktop：探测不可用 → False（不误判成功）")

    # 真实枚举函数过滤规则：UWP 框架/核心窗口与 shell 窗口跳过（Win+D 后它们 IsIconic 不可靠）
    class _FakeWin32Gui:
        _T = {1: "设置", 2: "记事本", 3: "Nahimic", 4: "Shell", 5: ""}
        _C = {1: "ApplicationFrameWindow", 2: "Notepad", 3: "Windows.UI.Core.CoreWindow",
              4: "Shell_TrayWnd", 5: "Empty"}
        @staticmethod
        def IsWindowVisible(h):
            return True
        @staticmethod
        def IsIconic(h):
            return False
        @staticmethod
        def GetWindowText(h):
            return _FakeWin32Gui._T[h]
        @staticmethod
        def GetClassName(h):
            return _FakeWin32Gui._C[h]
        @staticmethod
        def EnumWindows(cb, _):
            for h in range(1, 6):
                cb(h, None)
    _old_gui = sys.modules.get("win32gui")
    sys.modules["win32gui"] = _FakeWin32Gui
    try:
        got_vis = _orig[3]()
    finally:
        if _old_gui is None:
            sys.modules.pop("win32gui", None)
        else:
            sys.modules["win32gui"] = _old_gui
    chk(got_vis == ["记事本"], "list_visible_window_titles：跳过 UWP 框架/核心窗口与 shell，只留普通窗口")

    # 截图：临时桌面目录 + 新增文件
    tmpshot = tempfile.mkdtemp(prefix="bench_shot_")
    try:
        be.desktop_dir = lambda: tmpshot
        br = types.SimpleNamespace(_bench_ctx={"state": {}})
        be.prepare_screenshot(br)
        chk(br._bench_ctx["state"]["png_before"] == set(), "prepare_screenshot：空桌面基线")
        chk(be.check_screenshot_desktop(br) is False, "check_screenshot：没有新文件 → False")
        with open(os.path.join(tmpshot, "屏幕截图.png"), "wb") as f:
            f.write(b"x")
        chk(be.check_screenshot_desktop(br) is True, "check_screenshot：新增 png → True")
        br2 = types.SimpleNamespace(_bench_ctx={"state": {}})
        be.prepare_screenshot(br2)
        chk(be.check_screenshot_desktop(br2) is False, "check_screenshot：已有文件不算新增 → False")
        with open(os.path.join(tmpshot, "新的.JPG"), "wb") as f:
            f.write(b"x")
        chk(be.check_screenshot_desktop(br2) is True, "check_screenshot：新增 JPG 大小写不敏感 → True")
        br_none = types.SimpleNamespace()
        chk(be.check_screenshot_desktop(br_none) is False, "check_screenshot：无基线上下文 → False")
    finally:
        shutil.rmtree(tmpshot, ignore_errors=True)
finally:
    (be.list_window_titles, be.list_process_names, be._window_text_dump,
     be.list_visible_window_titles, be.desktop_dir) = _orig


# ============================================================
# 4. run_one：假执行器 + 假 check
# ============================================================
class FakeExec:
    def __init__(self, name="fake", lines=None, rc=0, sleep=0.0, raise_exc=None,
                 bridge_check=None, delay=0.015):
        self.name = name
        self.lines = list(lines or [])
        self.rc = rc
        self.sleep = sleep
        self.raise_exc = raise_exc
        self.bridge_check = bridge_check
        self.delay = delay
        self.calls = []

    def run(self, text, bridge):
        self.calls.append(text)
        if self.raise_exc is not None:
            raise self.raise_exc
        if self.sleep:
            time.sleep(self.sleep)
        for ln in self.lines:
            print(ln, flush=True)
            if self.delay:
                time.sleep(self.delay)
        if self.bridge_check is not None:
            self.bridge_check(bridge)
        bridge.last_actions = ["ok"]
        return self.rc


def mk_task(tid="t1", check=None, timeout=3.0, prepare=None, desc="测试任务", text="做点事"):
    return {"id": tid, "desc": desc, "text": text, "timeout": float(timeout),
            "check": check if check is not None else (lambda b: True),
            **({"prepare": prepare} if prepare is not None else {})}


RESULT_KEYS = {"id", "desc", "engine", "ok", "rc", "check", "timed_out", "total_sec",
               "first_action_sec", "turns", "cmd_count", "reason"}

exec_ok = FakeExec(name="fake", lines=[
    "  [  0.100] task: 打开记事本",
    "  [  0.250] turn 1: frame",
    "  [  0.320] cmd 0.30 click 1 2",
])
seen = {}
res = be.run_one(mk_task("ok1", check=lambda b: seen.setdefault("ctx", isinstance(b._bench_ctx, dict)) and True),
                 "fake-a", timeout=2, executor=exec_ok, verbose=False)
chk(res["ok"] is True and res["rc"] == 0 and res["check"] is True and res["timed_out"] is False,
    f"run_one 成功路径（{res}）")
chk(RESULT_KEYS <= set(res.keys()), f"run_one 结果字段齐全（缺 {RESULT_KEYS - set(res.keys())}）")
chk(res["id"] == "ok1" and res["engine"] == "fake-a" and res["reason"] == "",
    "run_one 标识：id/engine/reason 空")
chk(res["total_sec"] > 0.03 and res["first_action_sec"] is not None and 0 < res["first_action_sec"] <= res["total_sec"] + 0.2,
    f"总耗时/首动作计时合理（total={res['total_sec']}, first={res['first_action_sec']}）")
chk(res["turns"] == 1 and res["cmd_count"] == 1, f"turn/cmd 计数（{res['turns']}/{res['cmd_count']}）")
chk(seen.get("ctx") is True, "check 收到带 _bench_ctx 的执行桥")
chk(exec_ok.calls == ["做点事"], f"执行器收到任务 text（{exec_ok.calls}）")

res_f = be.run_one(mk_task("bad1", check=lambda b: False), "fake-a", timeout=2,
                   executor=FakeExec(rc=0), verbose=False)
chk(res_f["ok"] is False and res_f["check"] is False and res_f["reason"] == "检查未通过",
    f"check=False → ok=False 原因检查未通过（{res_f['reason']}）")

res_rc = be.run_one(mk_task("bad2", check=lambda b: True), "fake-a", timeout=2,
                    executor=FakeExec(rc=2), verbose=False)
chk(res_rc["ok"] is False and res_rc["rc"] == 2 and res_rc["check"] is True
    and res_rc["reason"] == "退出码 2", f"退出码非 0 → ok=False（{res_rc['reason']}）")

res_chk = be.run_one(mk_task("bad3", check=lambda b: (_ for _ in ()).throw(RuntimeError("断言炸"))),
                     "fake-a", timeout=2, executor=FakeExec(rc=0), verbose=False)
chk(res_chk["ok"] is False and res_chk["check"] is False
    and res_chk["reason"].startswith("check 异常") and "RuntimeError" in res_chk["reason"],
    f"check 抛异常 → ok=False（{res_chk['reason']}）")

res_ex = be.run_one(mk_task("bad4", check=lambda b: True), "fake-a", timeout=2,
                    executor=FakeExec(rc=0, raise_exc=RuntimeError("子进程炸了")), verbose=False)
chk(res_ex["ok"] is False and res_ex["rc"] is None and res_ex["timed_out"] is False
    and "执行器异常" in res_ex["reason"] and "子进程炸了" in res_ex["reason"],
    f"执行器抛异常 → ok=False（{res_ex['reason']}）")

res_to = be.run_one(mk_task("slow", check=lambda b: True, timeout=5), "fake-a", timeout=0.2,
                    executor=FakeExec(rc=0, sleep=2.0), verbose=False)
chk(res_to["ok"] is False and res_to["timed_out"] is True and "超时" in res_to["reason"],
    f"超时 → ok=False timed_out=True（{res_to['reason']}）")
chk(res_to["total_sec"] < 1.3 and res_to["rc"] is None,
    f"超时及时返回（total={res_to['total_sec']}，不拖满 sleep）")


class FakeProc:
    def __init__(self):
        self.killed = False

    def poll(self):
        return None if not self.killed else 1

    def kill(self):
        self.killed = True


fproc = FakeProc()
br_to = types.SimpleNamespace(args=None, proc=fproc, _bench_ctx={"state": {}})
res_to2 = be.run_one(mk_task("slow2", check=lambda b: True, timeout=0.12), "fake-a",
                     executor=FakeExec(rc=0, sleep=1.2), bridge=br_to, verbose=False)
chk(res_to2["ok"] is False and res_to2["timed_out"] is True and fproc.killed is True,
    "超时 → 杀掉 bridge.proc 挂着的子进程")

order = []


def _prep(b):
    order.append("prep")
    b._bench_ctx["state"]["x"] = 1


res_pr = be.run_one(mk_task("prep1", prepare=_prep,
                            check=lambda b: order.append("check") or b._bench_ctx["state"].get("x") == 1),
                    "fake-a", timeout=2, executor=FakeExec(rc=0, lines=["  cmd 1.1  key"]), verbose=False)
chk(res_pr["ok"] is True and order == ["prep", "check"], f"prepare 在 check 前执行（{order}）")
chk(res_pr["turns"] == 1 and res_pr["first_action_sec"] is not None, "prepare 任务：cmd 行计轮与首动作")

res_dict = be.run_one(mk_task("dict1", check=lambda b: True), {"name": "dict-eng", "executor": "fake"},
                      timeout=2, executor=FakeExec(rc=0), verbose=False)
chk(res_dict["engine"] == "dict-eng" and res_dict["ok"] is True, f"engine 传 dict（{res_dict['engine']}）")


# ============================================================
# 5. run_bench：整轮 / JSON / 对照表 / 聚合 / 失败不中断
# ============================================================
class RegExec:
    """按引擎名返回不同假执行器：a=快+成功，b=慢+多一轮。"""

    def __init__(self, name="fake-a", lines=None, rc=0, sleep=0.0):
        self.name = name
        self.lines = lines
        self.rc = rc
        self.sleep = sleep
        self.calls = []

    def run(self, text, bridge):
        self.calls.append(text)
        if self.sleep:
            time.sleep(self.sleep)
        for ln in self.lines or []:
            print(ln, flush=True)
        bridge.last_actions = []
        return self.rc


class CallableExec(FakeExec):
    def run(self, text, bridge):
        if callable(self.rc):
            self.calls.append(text)
            for ln in self.lines:
                print(ln, flush=True)
            return self.rc(text, bridge)
        return super().run(text, bridge)


tmpdir = tempfile.mkdtemp(prefix="bench_runs_")
try:
    t_ok = mk_task("ok1", check=lambda b: True, timeout=1.0)
    t_bad = mk_task("bad2", check=lambda b: False, timeout=1.0)
    t_boom = mk_task("boom3", check=lambda b: True, timeout=1.0,
                     text="boom")  # exec 遇 text=boom 抛异常
    pool = [t_ok, t_bad, t_boom]

    def factory(spec):
        def run(text, bridge):
            if text == "boom":
                raise RuntimeError("坏任务")
            return 0
        return CallableExec(name=spec.get("executor", "fake"), lines=[
            "  [  0.050] task: x", "  [  0.120] turn 1: y", "  [  0.200] cmd 0.15 click 1 1"], rc=run)

    r1 = be.run_bench("fake-a", tasks=pool, out_dir=tmpdir, timeout=0.8,
                      executor_factory=factory, verbose=False)
    chk(len(r1) == 3 and [x["id"] for x in r1] == ["ok1", "bad2", "boom3"],
        f"run_bench 跑完 3 项且失败不中断（{[x['id'] for x in r1]}）")
    chk(r1[0]["ok"] is True and r1[1]["ok"] is False and r1[2]["ok"] is False,
        f"run_bench 成败判定（{[x['ok'] for x in r1]}）")
    chk(r1[2]["reason"].startswith("执行器异常") and "坏任务" in r1[2]["reason"],
        f"run_bench 记录异常原因（{r1[2]['reason']}）")
    chk(all(RESULT_KEYS <= set(x.keys()) for x in r1), "run_bench 每项字段齐全")
    chk(all(x["engine"] == "fake-a" for x in r1), "run_bench 结果标 engine")
    files = [f for f in os.listdir(tmpdir) if f.startswith("bench_") and f.endswith(".json")]
    chk(len(files) == 1, f"写出一份 runs/bench_*.json（{files}）")
    jp = os.path.join(tmpdir, files[0])
    with open(jp, encoding="utf-8") as f:
        data = json.load(f)
    chk({"ts", "engine", "engine_spec", "dry_run", "results", "summary"} <= set(data.keys()),
        f"JSON 顶层字段齐全（{sorted(data.keys())}）")
    chk(data["engine"] == "fake-a" and len(data["results"]) == 3 and data["dry_run"] is False,
        "JSON：engine/results/dry_run")
    chk(data["summary"].get("fake-a", {}).get("tasks") == 3
        and data["summary"]["fake-a"]["ok"] == 1
        and abs(data["summary"]["fake-a"]["success_rate"] - 0.333) < 0.002,
        f"JSON summary 聚合正确（{data['summary']}）")
    chk(be.LAST_RUN_FILE == jp, "LAST_RUN_FILE 指向刚写入的 JSON")
    chk(data["results"][0]["first_action_sec"] is not None
        and data["results"][0]["turns"] == 1 and data["results"][0]["cmd_count"] == 1,
        f"JSON 内计时字段非空（{data['results'][0]['first_action_sec']}/{data['results'][0]['turns']}）")

    # --only 过滤 + 顺序
    r_only = be.run_bench("fake-a", ids="boom3,ok1", tasks=pool, out_dir=tmpdir, timeout=0.8,
                          executor_factory=factory, verbose=False)
    chk([x["id"] for x in r_only] == ["boom3", "ok1"], f"--only 过滤与顺序（{[x['id'] for x in r_only]}）")
    try:
        be.run_bench("fake-a", ids="nope", tasks=pool, out_dir=tmpdir, executor_factory=factory, verbose=False)
        chk(False, "run_bench 未知 id 抛 ValueError")
    except ValueError as e:
        chk("nope" in str(e), f"run_bench 未知 id 抛 ValueError（{str(e)[:25]}）")

    # 可复现：同引擎同任务连跑两次结构一致（耗时允许波动）
    r2 = be.run_bench("fake-b", tasks=[t_ok], out_dir=tmpdir, timeout=0.8,
                      dry_run=True, verbose=False,
                      executor_factory=lambda spec: RegExec(name="fake-b", lines=[
                          "  [  0.050] turn 1: a", "  [  0.100] cmd 0.05 click 2 2",
                          "  [  0.300] turn 2: b", "  [  0.400] cmd 0.10 done"], sleep=0.02))
    r3 = be.run_bench("fake-b", tasks=[t_ok], out_dir=tmpdir, timeout=0.8,
                      dry_run=True, verbose=False,
                      executor_factory=lambda spec: RegExec(name="fake-b", lines=[
                          "  [  0.050] turn 1: a", "  [  0.100] cmd 0.05 click 2 2",
                          "  [  0.300] turn 2: b", "  [  0.400] cmd 0.10 done"], sleep=0.02))
    chk(set(r2[0].keys()) == set(r3[0].keys()) and r2[0]["id"] == r3[0]["id"]
        and r2[0]["engine"] == r3[0]["engine"] and r2[0]["turns"] == r3[0]["turns"] == 2
        and r2[0]["cmd_count"] == r3[0]["cmd_count"] == 2
        and r2[0]["ok"] is True and r3[0]["ok"] is True,
        "同一引擎连跑两次：字段/引擎/轮数/动作数一致")
    files2 = sorted(f for f in os.listdir(tmpdir) if f.startswith("bench_") and f.endswith(".json"))
    chk(len(files2) >= 4, f"多次 run_bench 不覆盖旧 JSON（{len(files2)} 份）")
    latest = sorted(files2)[-1] if False else None
    with open(be.LAST_RUN_FILE, encoding="utf-8") as f:
        d2 = json.load(f)
    chk(d2["dry_run"] is True and d2["results"][0]["turns"] == 2, "dry_run 写入 JSON")

    # 带 executor_factory 的 fake 引擎名不在档位表也能跑
    chk(r2[0]["engine"] == "fake-b", "执行器工厂模式引擎名保留")

    # 对照表：同一批任务两个引擎
    tb = be.format_table(r1 + r2)
    blines = tb.splitlines()
    chk(blines[0] == "| 任务 | 引擎 | 成功 | 总耗时(s) | 首动作(s) | 轮数 | 备注 |",
        f"format_table 表头（{blines[0]}）")
    chk(len(blines) == 2 + 4, f"format_table 行数=表头+分隔+4 项（{len(blines)}）")
    chk("| ok1 | fake-a | ✅ |" in tb and "| bad2 | fake-a | ❌ |" in tb and "| ok1 | fake-b | ✅ |" in tb,
        "format_table 两档引擎都在表里且成功/失败标记正确")
    chk("检查未通过" in tb and "执行器异常" in tb, "format_table 备注列带失败原因")
    chk("| （无结果） |" in be.format_table([]), "format_table 空结果不炸")
    chk("| 任务 |" in be.format_table(None), "format_table(None) 不炸")

    sm = be.summarize_results(r1)
    g = sm["fake-a"]
    chk(g["tasks"] == 3 and g["ok"] == 1 and g["avg_total_sec"] >= 0
        and g["avg_first_action_sec"] is not None,
        f"summarize_results 聚合（{g}）")
    chk(be.summarize_results([]) == {}, "summarize_results 空 → {}")
    stxt = be.format_summary(r1)
    chk("fake-a" in stxt and "成功 1/3" in stxt, f"format_summary 文案（{stxt}）")
    sm2 = be.summarize_results([{"engine": "e", "ok": False, "total_sec": 1.0, "first_action_sec": None}])
    chk(sm2["e"]["ok"] == 0 and sm2["e"]["avg_first_action_sec"] is None,
        f"summarize 无首动作 → None（{sm2}）")
finally:
    shutil.rmtree(tmpdir, ignore_errors=True)
    for f in [be.LAST_RUN_FILE]:
        if f and os.path.exists(f) and tempfile.gettempdir() not in f:
            pass


# ============================================================
# 6. CLI
# ============================================================
PY = sys.executable
BENCH = os.path.join(HERE, "bench_engine.py")
env = dict(os.environ)
env["PYTHONIOENCODING"] = "utf-8"


def run_cli(args, timeout=60):
    p = subprocess.run([PY, BENCH] + args, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, cwd=HERE, env=env)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


rc_l, out_l = run_cli(["--list"])
chk(rc_l == 0 and "open_notepad" in out_l and "show_desktop" in out_l and "| id |" in out_l,
    f"CLI --list 列出任务（rc={rc_l}）")
rc_h, out_h = run_cli(["--help"])
chk(rc_h == 0 and all(x in out_h for x in ("--engine", "--compare", "--only", "--timeout", "--list", "--dry-run")),
    f"CLI --help 列出参数（rc={rc_h}）")

clitmp = tempfile.mkdtemp(prefix="bench_cli_")
try:
    rc_r, out_r = run_cli(["--engine", "skydive", "--only", "open_notepad", "--timeout", "5",
                           "--dry-run", "--out-dir", clitmp])
    chk(rc_r == 0, f"CLI 跑 skydive（未安装→127不碰桌面）rc=0（rc={rc_r}）")
    chk("| 任务 | 引擎 | 成功 | 总耗时(s) | 首动作(s) | 轮数 | 备注 |" in out_r,
        "CLI 打印 markdown 对照表")
    chk("| open_notepad | skydive | ❌ |" in out_r and "退出码 127" in out_r,
        f"CLI 表行标失败原因（{[x for x in out_r.splitlines() if 'open_notepad' in x][:1]}）")
    json_files = [f for f in os.listdir(clitmp) if f.startswith("bench_") and f.endswith(".json")]
    chk(len(json_files) == 1, f"CLI 写出 JSON（{json_files}）")
    with open(os.path.join(clitmp, json_files[0]), encoding="utf-8") as f:
        cj = json.load(f)
    chk(cj["engine"] == "skydive" and cj["dry_run"] is True and len(cj["results"]) == 1
        and cj["results"][0]["ok"] is False and cj["results"][0]["rc"] == 127,
        f"CLI JSON 内容（engine={cj['engine']} rc={cj['results'][0]['rc']}）")
    chk("skydive" in out_r and "成功 0/1" in out_r, "CLI 打印按引擎聚合摘要")

    # --compare 同档两次：两行对照 + 两份 JSON
    clitmp2 = tempfile.mkdtemp(prefix="bench_cli2_")
    try:
        rc_c, out_c = run_cli(["--compare", "skydive,skydive", "--only", "open_notepad",
                               "--timeout", "5", "--dry-run", "--out-dir", clitmp2])
        rows = [ln for ln in out_c.splitlines() if ln.startswith("| open_notepad |")]
        chk(rc_c == 0 and len(rows) == 2, f"CLI --compare 两档输出两行（rc={rc_c}, rows={len(rows)}）")
        chk(len([f for f in os.listdir(clitmp2) if f.startswith("bench_")]) == 2,
            "CLI --compare 每档写一份 JSON")
        rc_j, out_j = run_cli(["--engine", "skydive", "--only", "open_notepad", "--timeout", "5",
                               "--dry-run", "--out-dir", clitmp2, "--json"])
        try:
            jd = json.loads(out_j)
            jok = rc_j == 0 and len(jd["runs"]) == 1 and jd["runs"][0]["id"] == "open_notepad" \
                and "summary" in jd and "files" in jd
        except Exception as e:
            jok = False
            jd = str(e)
        chk(jok, f"CLI --json 只输出可解析 JSON（rc={rc_j}）")
    finally:
        shutil.rmtree(clitmp2, ignore_errors=True)

    rc_u, out_u = run_cli(["--engine", "skydive", "--only", "nope", "--out-dir", clitmp])
    chk(rc_u == 2 and "未知任务 id" in out_u, f"CLI 未知任务 → rc=2（rc={rc_u}）")
    rc_e, out_e = run_cli(["--engine", "nope-xyz", "--only", "open_notepad", "--out-dir", clitmp])
    chk(rc_e == 2 and "未知发动机档" in out_e, f"CLI 未知档位 → rc=2（rc={rc_e}）")
finally:
    shutil.rmtree(clitmp, ignore_errors=True)


be.LAST_RUN_FILE = None
print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
