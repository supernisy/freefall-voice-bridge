"""Harness 离线编排评测（add-harness-orchestration，v0.13.0）。

用法：
    python eval_harness.py                 # 跑全部内置用例（文字座舱 · 隔离座舱库 · --fake-busy 1s）
    python eval_harness.py --case gate_drop
    python eval_harness.py --list
    python eval_harness.py --json logs/harness-eval.json

设计：
  - 每个用例是若干步文字模式子进程（`--text` / `--text -`）：不碰麦克风、不碰真实座舱库、不需要网络或 key
  - 每步带 `--trace-file` 读 harness JSONL，断言：退出码、关键输出、各轮 outcome、阶段有无/状态/备注/耗时预算
  - 末尾输出用例表（结果 / 墙钟 / 各段平均耗时）与通过率；任一失败非零退出
  - `--json` 导出完整报告（每用例 checks 明细 + 原始 trace），供后续回归对比
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
VB = os.path.join(HERE, "voice_bridge.py")
STAGE_SHOW = ("ear", "gate", "voiceprint", "memory", "hand", "broadcast", "persist")
STAGE_LABEL = {"ear": "耳朵", "gate": "闸门", "voiceprint": "声纹", "memory": "记忆",
               "hand": "执行", "broadcast": "播报", "persist": "落档"}

# 内置用例：全部走文字座舱（--text），fake-busy 占位不真动鼠标
CASES = [
    {
        "name": "gate_drop",
        "title": "未唤醒丢弃",
        "steps": [{
            "args": ["--text", "打开记事本", "--fake-busy", "1", "--mem", "off"],
            "expect_out": ["[原文] 打开记事本", "<未唤醒", "[编排] #1"],
            "expect_not_out": ["[播报]", "[听懂]"],
            "expect_turns": [{
                "outcome": "丢弃·未唤醒",
                "has": ["gate"],
                "absent": ["memory", "hand", "broadcast", "persist"],
                "status": {"gate": "drop"},
                "max_total_ms": 4000,
            }],
        }],
    },
    {
        "name": "followup_workmem",
        "title": "两轮指代（跟进窗口+工作记忆）",
        "steps": [{
            "args": ["--text", "-", "--fake-busy", "1", "--mem", "off"],
            "stdin": "电脑，打开计算器窗口\n把它再放大一点\n\n",
            "expect_out": ["<跟进窗口",
                           "[工作记忆] 携带 1 轮会话上下文（上一句：打开计算器窗口）",
                           "[编排汇总] 2 轮"],
            "expect_turns": [
                {"outcome": "任务成功",
                 "has": ["gate", "memory", "hand", "broadcast", "persist"],
                 "max_ms": {"hand": 3000}, "max_total_ms": 6000},
                {"outcome": "任务成功",
                 "has": ["gate", "memory", "hand", "broadcast", "persist"],
                 "notes": {"memory": "上下文1轮"},
                 "max_ms": {"hand": 3000}, "max_total_ms": 6000},
            ],
        }],
    },
    {
        "name": "remember_recall",
        "title": "口述记住→召回",
        "steps": [
            {
                "args": ["--text", "电脑，记住，以后下载都放D盘", "--mem", "auto"],
                "expect_out": ["已记住偏好：下载都放d盘", "[播报] 记住啦"],
                "expect_turns": [{
                    "outcome": "已记住偏好",
                    "has": ["gate", "memory", "broadcast"],
                    "absent": ["hand", "persist"],
                    "notes": {"broadcast": "记住啦"},
                    "max_total_ms": 8000,
                }],
            },
            {
                "args": ["--text", "电脑，下载文件放哪", "--mem", "auto", "--fake-busy", "1"],
                "expect_out": ["[记忆] 命中 1 条(座舱1)", "[记忆·偏好]", "[播报] 任务完成"],
                "expect_turns": [{
                    "outcome": "任务成功",
                    "has": ["gate", "memory", "hand", "broadcast", "persist"],
                    "notes": {"memory": "召回1条"},
                    "max_ms": {"hand": 3000},
                    "max_total_ms": 8000,
                }],
            },
        ],
    },
    {
        "name": "quiet_mode",
        "title": "关闭编排与播报",
        "steps": [{
            "args": ["--text", "电脑，打开记事本", "--fake-busy", "1", "--mem", "off",
                     "--harness", "off", "--announce", "off"],
            "expect_out": ["[执行中] 假任务占位", "[继续听...]"],
            "expect_not_out": ["[编排]", "[编排汇总]", "[播报]"],
            "expect_no_trace": True,
            "expect_turns": [],
        }],
    },
]


def _run_step(case_name, idx, step, cabin):
    """跑一个用例步骤，返回 (info, checks)。"""
    trace_file = os.path.join(cabin, "traces", f"{case_name}-s{idx + 1}.jsonl")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["FREEFALL_CABIN_DATA"] = os.path.join(cabin, "data-cabin")
    env["FREEFALL_DISTILL_QUEUE"] = os.path.join(cabin, "distill_queue.jsonl")  # 隔离写入蒸馏队列，不碰真实 ~/.freefall-bridge
    env.pop("TOKEN_PLAN_API_KEY", None)   # 文字座舱 fake-busy 不需要 key
    env.update(step.get("env") or {})
    cmd = [sys.executable, VB, "--no-log", "--no-vp", "--trace-file", trace_file] + list(step["args"])
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, input=step.get("stdin"), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env,
                           timeout=step.get("timeout", 90))
        rc, out = r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as e:
        rc = -9
        so = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        out = so + "\n[TIMEOUT]"
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    traces = []
    if os.path.isfile(trace_file):
        with open(trace_file, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    traces.append(json.loads(line))
                except ValueError:
                    pass
    checks = []

    def add(label, cond, detail=""):
        checks.append({"label": label, "ok": bool(cond), "detail": str(detail)[:300]})

    add("退出码 0", rc == 0, f"rc={rc}")
    for sub in step.get("expect_out", []):
        add(f"输出含「{sub}」", sub in out)
    for sub in step.get("expect_not_out", []):
        add(f"输出不含「{sub}」", sub not in out)
    if step.get("expect_no_trace"):
        add("未生成 trace 文件", not os.path.isfile(trace_file), trace_file)
    exp_turns = step.get("expect_turns", [])
    add(f"trace 轮数={len(exp_turns)}", len(traces) == len(exp_turns), f"实际 {len(traces)}")
    for j, exp in enumerate(exp_turns):
        if j >= len(traces):
            continue
        tr = traces[j]
        stages = {sp.get("name"): sp for sp in (tr.get("stages") or [])}
        tag = f"轮#{j + 1}"
        if "outcome" in exp:
            add(f"{tag} 结果={exp['outcome']}", tr.get("outcome") == exp["outcome"], tr.get("outcome"))
        for name in exp.get("has", []):
            add(f"{tag} 含阶段 {STAGE_LABEL.get(name, name)}", name in stages)
        for name in exp.get("absent", []):
            add(f"{tag} 无阶段 {STAGE_LABEL.get(name, name)}", name not in stages)
        for name, st in (exp.get("status") or {}).items():
            add(f"{tag} {STAGE_LABEL.get(name, name)}状态={st}",
                name in stages and stages[name].get("status") == st,
                stages.get(name, {}).get("status"))
        for name, sub in (exp.get("notes") or {}).items():
            add(f"{tag} {STAGE_LABEL.get(name, name)}备注含「{sub}」",
                name in stages and sub in (stages[name].get("note") or ""),
                stages.get(name, {}).get("note"))
        for name, limit in (exp.get("max_ms") or {}).items():
            ms = stages.get(name, {}).get("ms", 0.0)
            add(f"{tag} {STAGE_LABEL.get(name, name)} ≤{limit}ms", ms <= limit, f"{ms}ms")
        if "max_total_ms" in exp:
            add(f"{tag} 总耗时 ≤{exp['max_total_ms']}ms",
                float(tr.get("total_ms") or 0.0) <= exp["max_total_ms"], f"{tr.get('total_ms')}ms")
    info = {"step": idx + 1, "args": step["args"], "rc": rc, "wall_ms": wall_ms,
            "turns": traces, "stdout_tail": out[-2000:]}
    return info, checks


def run_case(case):
    cabin = tempfile.mkdtemp(prefix=f"harness-eval-{case['name']}-")
    t0 = time.perf_counter()
    checks, steps = [], []
    try:
        for i, st in enumerate(case["steps"]):
            info, cs = _run_step(case["name"], i, st, cabin)
            steps.append(info)
            checks.extend(cs)
    finally:
        shutil.rmtree(cabin, ignore_errors=True)
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    # 该用例各阶段均值（跨所有轮次）
    stage_vals = {}
    for st in steps:
        for tr in st["turns"]:
            for sp in (tr.get("stages") or []):
                stage_vals.setdefault(sp.get("name"), []).append(float(sp.get("ms") or 0.0))
    stage_avg = {k: round(sum(v) / len(v), 1) for k, v in stage_vals.items() if v}
    ok = all(c["ok"] for c in checks)
    return {"name": case["name"], "title": case["title"], "ok": ok, "wall_ms": wall_ms,
            "stage_avg_ms": stage_avg, "checks": checks, "steps": steps}


def _fmt_ms(v):
    if v is None:
        return "—"
    return f"{v:.1f}ms" if v < 1000 else f"{v / 1000:.2f}s"


def print_table(results):
    heads = ["用例", "结果", "墙钟", "闸门", "记忆", "执行", "播报", "落档"]
    rows = []
    for r in results:
        sa = r["stage_avg_ms"]
        rows.append([r["title"], "PASS" if r["ok"] else "FAIL",
                     f"{r['wall_ms'] / 1000:.1f}s",
                     _fmt_ms(sa.get("gate")), _fmt_ms(sa.get("memory")),
                     _fmt_ms(sa.get("hand")), _fmt_ms(sa.get("broadcast")),
                     _fmt_ms(sa.get("persist"))])
    def dw(s):
        return sum(2 if ord(ch) > 127 else 1 for ch in str(s))

    widths = [max(dw(h), max([dw(row[i]) for row in rows] or [0])) for i, h in enumerate(heads)]

    def pad(s, n, left=False):
        s = str(s)
        fill = max(0, n - dw(s))
        return (" " * fill + s) if left else (s + " " * fill)

    print("  ".join(pad(h, widths[i]) for i, h in enumerate(heads)))
    print("  ".join("-" * widths[i] for i in range(len(heads))))
    for row in rows:
        print("  ".join(pad(row[i], widths[i]) for i in range(len(row))))
    for r in results:
        if r["ok"]:
            continue
        for c in r["checks"]:
            if not c["ok"]:
                print(f"  [FAIL] {r['title']} · {c['label']}" + (f"（{c['detail']}）" if c["detail"] else ""))


def main():
    ap = argparse.ArgumentParser(description="Harness 离线编排评测（文字座舱 · 隔离库）")
    ap.add_argument("--case", action="append", default=None, help="只跑指定用例（可多次；默认全部）")
    ap.add_argument("--list", action="store_true", help="列出内置用例")
    ap.add_argument("--json", default=None, metavar="PATH", help="导出 JSON 报告到指定路径")
    ap.add_argument("--no-table", action="store_true", help="不打印用例表（配合 --json）")
    args = ap.parse_args()
    if args.list:
        for c in CASES:
            print(f"{c['name']:18s} {c['title']}（{len(c['steps'])} 步）")
        return 0
    cases = CASES
    if args.case:
        want = {x.strip() for x in args.case}
        unknown = want - {c["name"] for c in CASES}
        if unknown:
            print(f"未知用例: {', '.join(sorted(unknown))}（--list 查看）")
            return 2
        cases = [c for c in CASES if c["name"] in want]
    t0 = time.perf_counter()
    print(f"[评测] Harness 编排离线评测 · {len(cases)} 用例（文字座舱 · 隔离库 · fake-busy）")
    results = []
    for c in cases:
        r = run_case(c)
        results.append(r)
        print(f"  [{'PASS' if r['ok'] else 'FAIL'}] {c['title']}（{r['wall_ms'] / 1000:.1f}s）")
    if not args.no_table:
        print_table(results)
    passed = sum(1 for r in results if r["ok"])
    total_wall = time.perf_counter() - t0
    print(f"[评测] {passed}/{len(results)} 通过（总墙钟 {total_wall:.1f}s）")
    report = {"ts": time.time(), "passed": passed, "total": len(results),
              "wall_ms": round(total_wall * 1000.0, 1), "cases": results}
    if args.json:
        d = os.path.dirname(os.path.abspath(args.json))
        if d:
            os.makedirs(d, exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        print(f"[评测] 报告已写入 {args.json}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
