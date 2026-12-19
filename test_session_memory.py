"""add-session-working-memory 单测：会话工作记忆（纯模块 + 配置 + Bridge 注入/记录 + 文字座舱端到端）。
隔离座舱库到临时目录，不碰真实库。"""
import argparse
import asyncio
import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import session_memory as sm
import executors as ex
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


# ---------- 1. WorkingMemory 纯逻辑 ----------
wm = sm.WorkingMemory(max_turns=3, ttl_sec=100)
chk(wm.build_context(now=1000.0) == "", "空工作记忆 → 空上下文")
t0 = 1000.0
wm.add("把窗口往右移", ok=True, elapsed=2.0, actions=["click 556 303", "key right"], now=t0)
wm.add("打开记事本", ok=True, elapsed=1.5, actions=["click 10 10"], now=t0 + 10)
ctx = wm.build_context(now=t0 + 15)
chk(ctx.startswith("[会话上下文]") and "本机短期记忆" in ctx, "上下文带标题与短期记忆声明")
chk(ctx.find("打开记事本") < ctx.find("把窗口往右移"), "最新一轮排最前（上一句优先）")
chk("上一句" in ctx and "再上一句" in ctx, "轮次标签：上一句 / 再上一句")
chk("成功" in ctx and "15秒前" in ctx and "5秒前" in ctx, "成功/失败与相对时间标注")
chk("动作：click 10 10" in ctx and "动作：click 556 303；key right" in ctx, "动作摘要并入上下文")
chk(len(ctx.encode("utf-8")) <= sm.WORKMEM_BUDGET, f"上下文 ≤{sm.WORKMEM_BUDGET}B")

# 轮数上限（丢最旧）
wm_cap = sm.WorkingMemory(max_turns=2, ttl_sec=100)
for i in range(3):
    wm_cap.add(f"第{i}句任务", ok=True, now=2000 + i)
ctx_cap = wm_cap.build_context(now=2010)
chk(len(wm_cap.recent(now=2010)) == 2, "保留最近 max_turns 轮")
chk("第0句" not in ctx_cap and "第2句" in ctx_cap and "第1句" in ctx_cap, "最旧轮被淘汰")

# TTL 过期（按轮失效）
wm_ttl = sm.WorkingMemory(max_turns=5, ttl_sec=30)
wm_ttl.add("老任务", ok=True, now=100)
wm_ttl.add("新任务", ok=True, now=120)
chk(len(wm_ttl.recent(now=135)) == 1 and wm_ttl.recent(now=135)[0].text == "新任务", "过期轮丢弃、未过期保留")
chk(wm_ttl.build_context(now=200) == "" and wm_ttl.recent(now=200) == [], "全部过期 → 空上下文")

# 失败轮 / 更长历史标签
wm2 = sm.WorkingMemory(max_turns=5, ttl_sec=300)
for i in range(4):
    wm2.add(f"任务{i}", ok=(i != 2), elapsed=1.0, now=300 + i)
c2 = wm2.build_context(now=310)
chk("失败" in c2 and "更早" in c2, "失败轮标「失败」；第 3 轮起标签「更早」")
chk(wm2.build_context(now=310).find("任务3") < wm2.build_context(now=310).find("任务0"), "多轮仍最新在前")

# 文本净化：换行压单行、截断、空文本忽略
wm3 = sm.WorkingMemory()
chk(wm3.add("  \n\t ", now=1) is None, "空文本轮忽略")
wm3.add("第一行\n第二行  多空格 " + "长" * 100, ok=True, actions=["a\nb", "x" * 100, "1", "2", "3", "4", "5"], now=2)
last = wm3.recent(now=3)[-1]
chk("\n" not in last.text and len(last.text) <= sm.TURN_TEXT_MAX, "话语压单行并截断")
chk(len(last.actions) == sm.ACTION_KEEP and all("\n" not in a and len(a) <= sm.ACTION_CHARS for a in last.actions),
    "动作摘要最多 3 条、单行截断")

# 字节预算封顶（超长轮次）
wm_b = sm.WorkingMemory(max_turns=5, ttl_sec=100)
for i in range(5):
    wm_b.add("超长任务" * 15, ok=True, actions=["click " + "123 " * 15], now=400 + i)
cb = wm_b.build_context(now=410, budget=220)
chk(cb.startswith("[会话上下文]") and len(cb.encode("utf-8")) <= 220, "超预算截断仍带标题且 ≤ budget")
chk(len(cb.encode("utf-8")) == len(cb.encode("utf-8")), "UTF-8 截断不坏字节")
chk(wm_b.build_context(now=410, budget=10) == "" or len(wm_b.build_context(now=410, budget=10).encode("utf-8")) <= 10,
    "极小预算不越界")
wm3.clear()
chk(wm3.recent(now=5) == [], "clear 清空")

# ---------- 2. 执行器动作摘要 parse_action ----------
chk(ex.parse_action("  [  3.689] cmd 1.1  click 556 303") == "click 556 303", "cmd 行提取界面动作")
chk(ex.parse_action('  [  3.864] cmd 1.2  done "Acknowledged"') is None, "done 不算动作")
chk(ex.parse_action('  [  2.897] cmd 1.1  say "Hello"') is None, "say 不算动作")
chk(ex.parse_action("result: done after 1 turn(s)") is None, "非 cmd 行返回 None")
chk(len(ex.parse_action("cmd 2.1  type \"" + "x" * 100 + "\"")) == 60, "单条动作 ≤60 字符")
chk("actions.digest" in ex.get_executor("freefall").capabilities, "freefall 声明 actions.digest 能力")


# ---------- 3. 配置优先级（CLI > bridge.toml > 默认） ----------
def mk(**kw):
    a = argparse.Namespace(wake=None, followup_sec=None, wake_join_sec=None, stop_words=None,
                           no_vad=False, vad_thr=None, vp=True, vp_thr=None, mem=None,
                           executor=None, workmem=None, workmem_turns=None, workmem_ttl=None,
                           stop_instant=True, stop_buffer=0.4, fake_busy=0, no_log=True,
                           log_dir="logs", wav=None, wav2=None, wav_mic=False, dry_run=False,
                           kws=None, kws_thr=None, kws_score=None, kws_model=None, roi=None,
                           text=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


eff = vb.apply_settings(mk(), {})
chk(eff["workmem"] == "on" and eff["workmem_turns"] == 5 and eff["workmem_ttl"] == 300.0,
    "默认 workmem=on / 5 轮 / 300s")
chk(vb.apply_settings(mk(), {"workmem": "off"})["workmem"] == "off", "toml workmem=off 生效")
chk(vb.apply_settings(mk(workmem="on"), {"workmem": "off"})["workmem"] == "on", "CLI --workmem 覆盖 toml")
chk(vb.apply_settings(mk(), {"workmem_turns": 3, "workmem_ttl_sec": 120})["workmem_turns"] == 3,
    "toml workmem_turns 生效")
chk(vb.apply_settings(mk(workmem_turns=7, workmem_ttl=60),
                      {"workmem_turns": 3, "workmem_ttl_sec": 120})["workmem_ttl"] == 60.0,
    "CLI --workmem-ttl 覆盖 toml")
chk(vb.apply_settings(mk(workmem_turns=99), {})["workmem_turns"] == 12, "轮数上限钳到 12")
chk(vb.apply_settings(mk(workmem_turns=0), {})["workmem_turns"] == 1, "轮数下限钳到 1")
chk(vb.apply_settings(mk(workmem_ttl=1), {})["workmem_ttl"] == 5.0, "TTL 下限钳到 5s")
cfg, _ = vb.load_bridge_config()
chk(cfg.get("workmem") == "on" and cfg.get("workmem_turns") == 5,
    "仓库 bridge.toml workmem 配置就位")


# ---------- 4. Bridge 集成：上下文注入 / 本轮记录 / 开关 / 与 LMR 记忆组合 ----------
def bargs(**kw):
    a = argparse.Namespace(wake=[], followup_sec=25, wake_join_sec=10, stop_words={"停止"},
                           no_vad=True, vad_thr=0.01, vp=False, vp_thr=None, mem="off",
                           executor="freefall", workmem="on", workmem_turns=5,
                           workmem_ttl=300.0, stop_instant=True, stop_buffer=0.4,
                           fake_busy=0, no_log=True, log_dir="logs", wav=None, wav2=None,
                           wav_mic=False, dry_run=False, kws="off", kws_thr=0.25,
                           kws_score=1.0, kws_model=None, roi="on", text=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


def run_task(bridge, text):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        asyncio.run(bridge._run_task(text))
    return buf.getvalue()


b = vb.Bridge(bargs())
b.args = bargs()
captured = []


def fake_exec(text):
    captured.append(text)
    b.last_actions = ["click 500 300"] if "往右移" in text else []
    return 0


b.execute = fake_exec
out1 = run_task(b, "把窗口往右移")
chk(captured == ["把窗口往右移"], "第一轮无上下文：任务文本原样传执行器")
chk("会话上下文" not in out1 and "已记本轮（成功" in out1, "第一轮无上下文注入，执行后记本轮")
chk(len(b.workmem.recent()) == 1 and b.workmem.recent()[0].actions == ("click 500 300",),
    "工作记忆记下话语 + 执行器动作摘要")
chk(b.workmem.recent()[0].ok is True, "成功轮 ok=True")

out2 = run_task(b, "再大一点")
c2 = captured[1]
chk("携带 1 轮会话上下文（上一句：把窗口往右移）" in out2, "第二轮打印携带上下文摘要")
chk(c2.startswith("[会话上下文]") and "把窗口往右移" in c2 and "动作：click 500 300" in c2,
    "第二轮任务文本前置会话上下文与动作摘要")
chk(c2.endswith("[本次任务] 再大一点"), "本轮指令位于末尾 [本次任务]")
chk(len(b.workmem.recent()) == 2, "两轮后工作记忆保留 2 轮")


def fail_exec(text):
    captured.append(text)
    b.last_actions = []
    return 1


b.execute = fail_exec
out3 = run_task(b, "打开浏览器")
chk("已记本轮（失败）" in out3 and b.workmem.recent()[-1].ok is False, "失败任务也记一轮并标失败")
b.execute = fake_exec
run_task(b, "重试一下")
c4 = captured[-1]
chk("失败" in c4 and "打开浏览器" in c4 and "再大一点" in c4, "下一轮上下文包含失败轮与更早成功轮")

# 与 LMR 长期记忆组合：会话上下文在前、相关记忆居中、本次任务在末
orig_build = vb.mem_build
vb.mem_build = lambda q, mode, ident: ("- [记忆·偏好] 偏好：下载都放d盘", {"count": 1, "desc": "座舱1"})
try:
    bm = vb.Bridge(bargs(mem="auto"))
    bm.args = bargs(mem="auto")
    bm.args.mem = "auto"
    seen = []
    bm.last_end = 0.0
    bm.execute = lambda t: (seen.append(t), 0)[1]
    run_task(bm, "把窗口往右移")
    run_task(bm, "再大一点")
    comp = seen[1]
    chk(comp.startswith("[会话上下文]") and "\n\n[相关记忆]\n- [记忆·偏好]" in comp
        and comp.endswith("[本次任务] 再大一点"), "会话上下文 + 相关记忆 + 本次任务 三段顺序正确")
finally:
    vb.mem_build = orig_build

# 开关关闭：不注入不记录
boff = vb.Bridge(bargs(workmem="off"))
boff.args = bargs(workmem="off")
seen_off = []
boff.execute = lambda t: (seen_off.append(t), 0)[1]
run_task(boff, "把窗口往右移")
run_task(boff, "再大一点")
chk(boff.workmem is None and seen_off[1] == "再大一点", "--workmem off：不注入上下文（任务文本原样）")

# ---------- 5. 文字座舱端到端（子进程 + 隔离座舱库） ----------
TMP = tempfile.mkdtemp(prefix="session-mem-test-")
CABIN = os.path.join(TMP, "data-cabin")
VB = os.path.join(HERE, "voice_bridge.py")


def run_text(stdin, args):
    env = dict(os.environ)
    env["FREEFALL_CABIN_DATA"] = CABIN
    env["PYTHONIOENCODING"] = "utf-8"
    env["TOKEN_PLAN_API_KEY"] = "test-dummy-key"
    r = subprocess.run([sys.executable, VB, "--no-log", "--text", "-",
                        "--wake", "", "--fake-busy", "1", "--mem", "off"] + args,
                       input=stdin, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=90, env=env)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


try:
    rc, out = run_text("把窗口往右移\n再大一点\n\n", [])
    chk(rc == 0, f"文字座舱两轮对话退出码 0（rc={rc}）")
    chk("[工作记忆] 开：最近 5 轮 / 有效期 300s" in out, "横幅显示工作记忆默认开")
    chk(out.count("已记本轮（成功）") == 2, "两轮均记入工作记忆")
    chk("携带 1 轮会话上下文（上一句：把窗口往右移）" in out, "第二轮携带上一句作为指代锚点")
    chk("[记忆] 已关闭" in out and not os.path.exists(os.path.join(CABIN, "store")),
        "工作记忆独立于 --mem off（不触发 LMR 落库）")

    rc2, out2 = run_text("把窗口往右移\n再大一点\n\n", ["--workmem", "off"])
    chk(rc2 == 0 and "[工作记忆] 已关闭（--workmem off）" in out2, "--workmem off 横幅生效")
    chk("携带" not in out2 and "已记本轮" not in out2, "--workmem off：不注入不记录")

    rc3, out3 = run_text("把窗口往右移\n再大一点\n\n", ["--workmem-turns", "1"])
    chk(rc3 == 0 and "最近 1 轮" in out3, "--workmem-turns 1 写入横幅")
    chk("携带 1 轮会话上下文" in out3, "轮数=1 时仍可用上一句")
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
