"""add-harness-orchestration 单测：Harness 编排模块 + 配置 + Bridge 接入 + 离线评测入口。
隔离座舱库到临时目录；文字模式子进程（--fake-busy 1），不碰真实库/麦克风/网络。"""
import argparse
import asyncio
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness as hx
import voice_bridge as vb

VB = os.path.join(HERE, "voice_bridge.py")
EVAL = os.path.join(HERE, "eval_harness.py")
TMP = tempfile.mkdtemp(prefix="harness-test-")
CABIN = os.path.join(TMP, "data-cabin")

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += (not cond)


# ---------- 1. Harness 纯模块：计时/状态/digest/汇总/JSONL/开关 ----------
class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t

    def tick(self, sec):
        self.t += sec


c = Clock()
h = hx.Harness(enabled=True, echo=False, clock=c, wall=lambda: 1000.0)
tr = h.begin("电脑，打开 记事本\n换行 " + "长" * 120, "文字", ear_ms=123.4, ear_note="收句")
chk(tr.seq == 1 and tr.text == ("电脑，打开 记事本 换行 " + "长" * 120)[:hx.TEXT_MAX],
    "begin：轮次序号/单行压缩/≤80 字符截断")
chk("\n" not in tr.text and tr.src == "文字", "trace 文本无换行、记录来源")
chk(len(tr.spans) == 1 and tr.spans[0].name == "ear" and tr.spans[0].ms == 123.4,
    "ear_ms 直接补记耳朵段")
with tr.stage("gate") as sp:
    c.tick(0.0125)
    sp.note = "唤醒:电脑"
with tr.stage("memory") as sp:
    c.tick(0.04)
    sp.note = "无相关 / 上下文1轮"
with tr.stage("hand") as sp:
    c.tick(1.25)
    sp.note = "退出码 0"
tr.set_outcome("任务成功")
h.finish(tr)
d = tr.to_dict()
st = {x["name"]: x for x in d["stages"]}
chk(abs(st["gate"]["ms"] - 12.5) < 1e-6 and st["gate"]["note"] == "唤醒:电脑", "gate 段计时 12.5ms + 备注")
chk(abs(st["hand"]["ms"] - 1250.0) < 1e-6, "hand 段计时 1250ms")
chk(abs(tr.total_ms - 1302.5) < 1e-6, f"总耗时含首尾（{tr.total_ms}ms）")
chk(d["outcome"] == "任务成功" and d["turn"] == 1 and d["src"] == "文字", "to_dict 字段齐全")
chk([x["name"] for x in d["stages"]] == ["ear", "gate", "memory", "hand"],
    "阶段按规范顺序输出（耳朵→闸门→记忆→执行）")
dg = tr.digest()
chk(dg.startswith("[编排] #1 文字 总=1302.5ms"), f"digest 头部：{dg[:30]}")
chk("耳朵=123.4ms(收句)" in dg and "闸门=12.5ms(唤醒:电脑)" in dg and "执行=1250.0ms(退出码 0)" in dg,
    "digest 含各段标签/耗时/备注")
chk(dg.endswith("→ 任务成功"), "digest 末尾标结果")
chk(tr.spans[1].status == "ok", "默认阶段状态 ok")

# 异常阶段：标 error 且不吞异常
tr2 = h.begin("异常测试")
tr2.set_outcome("任务失败")
try:
    with tr2.stage("hand"):
        c.tick(0.01)
        raise RuntimeError("boom")
    raised = False
except RuntimeError:
    raised = True
chk(raised, "阶段内异常继续向外抛出")
sp_err = tr2.spans[-1]
chk(sp_err.name == "hand" and sp_err.status == "error" and sp_err.note == "RuntimeError",
    "异常阶段 status=error、note=异常类型")
chk(tr2.digest().endswith("→ 任务失败"), "异常轨迹仍可出 digest")

# 异步 with
c2 = Clock()
ha = hx.Harness(enabled=True, echo=False, clock=c2)
tr3 = ha.begin("异步")


async def _async_stage():
    async with tr3.stage("gate") as sp:
        c2.tick(0.05)
        sp.note = "唤醒拼接"


asyncio.run(_async_stage())
chk(len(tr3.spans) == 1 and abs(tr3.spans[0].ms - 50.0) < 1e-6 and tr3.spans[0].note == "唤醒拼接",
    "async with 阶段计时可用")

# 跳过/拦截/丢弃状态原样记录 + 多阶段同名聚合
tr4 = h.begin("多段")
with tr4.stage("broadcast") as sp:
    sp.status = "skip"
    sp.note = "播报关闭"
with tr4.stage("gate") as sp:
    sp.status = "drop"
    sp.note = "未唤醒"
with tr4.stage("gate") as sp:
    c.tick(0.002)
tr4.set_outcome("丢弃·未唤醒")
chk([s.status for s in tr4.spans] == ["skip", "drop", "ok"], "skip/drop/ok 状态保留")
chk(tr4.digest().count("闸门=") == 1 and "闸门=2.0ms" in tr4.digest(), "同名多阶段聚合为一段")

# 无阶段轨迹
tr5 = h.begin("空")
tr5.set_outcome("空转")
chk("无分段" in tr5.digest(), "无阶段轨迹 digest 标「无分段」")

# 关闭开关：不记录、不打印、不写文件
tmp_trace = os.path.join(TMP, "disabled.jsonl")
hoff = hx.Harness(enabled=False, echo=True, trace_path=tmp_trace)
tro = hoff.begin("x", "文字")
with tro.stage("gate") as sp:
    sp.note = "x"
hoff.finish(tro)
chk(hoff.turns == [] and tro.spans == [] and not os.path.exists(tmp_trace),
    "enabled=False：不记轮次/不打点/不写文件")
chk(hoff.report()["turns"] == 0 and hoff.summary_line() == "", "关闭时报告为空")
chk(hoff.finish_session() is None, "关闭时 finish_session 静默安全")

# JSONL 落盘 + flush + 幂等 finish
jsonl = os.path.join(TMP, "traces.jsonl")
c3 = Clock()
hf = hx.Harness(enabled=True, echo=False, trace_path=jsonl, clock=c3)
t1 = hf.begin("第一句", "文字")
t1.set_outcome("任务成功")
with t1.stage("gate"):
    c3.tick(0.001)
hf.finish(t1)
with open(jsonl, encoding="utf-8") as fp:
    lines = [json.loads(x) for x in fp if x.strip()]
chk(len(lines) == 1 and lines[0]["turn"] == 1 and lines[0]["text"] == "第一句", "JSONL 即时 flush 一行")
hf.finish(t1)  # 重复 finish 幂等
with open(jsonl, encoding="utf-8") as fp:
    lines = [x for x in fp if x.strip()]
chk(len(lines) == 1 and len(hf.turns) == 1, "同一 trace 重复 finish 不重复记账")
t2 = hf.begin("第二句", "文字")
t2.set_outcome("丢弃·未唤醒")
with t2.stage("gate") as sp:
    sp.status = "drop"
hf.finish(t2)
with open(jsonl, encoding="utf-8") as fp:
    lines = [json.loads(x) for x in fp if x.strip()]
chk(len(lines) == 2 and lines[1]["turn"] == 2 and lines[1]["stages"][0]["status"] == "drop",
    "第二轮追加一行且字段完整")
chk(all(k in lines[0] for k in ("ts", "turn", "text", "src", "outcome", "total_ms", "stages")),
    "JSONL 字段齐全")
chk(all(k in lines[0]["stages"][0] for k in ("name", "label", "ms", "status", "note")),
    "span 字段齐全（含中文 label）")
chk(hf.write_errors == 0, "写入无错误")
# 不可写路径静默降级
bad = hx.Harness(enabled=True, echo=False, trace_path=os.path.join(TMP, "no-such-dir", "x", "\x00bad"))
tb = bad.begin("x")
bad.finish(tb)
chk(bad.write_errors >= 1 and len(bad.turns) == 1, "JSONL 写入失败静默降级不抛异常")

# 汇总统计：avg/p95/max/次数/结果分布
c4 = Clock()
hs = hx.Harness(enabled=True, echo=False, clock=c4)
for i, (g, hnd, out) in enumerate([(10, 100, "任务成功"), (20, 300, "任务成功"),
                                   (30, 0, "丢弃·未唤醒")]):
    t = hs.begin(f"句{i + 1}", "文字")
    with t.stage("gate"):
        c4.tick(g / 1000.0)
    if hnd:
        with t.stage("hand"):
            c4.tick(hnd / 1000.0)
    t.set_outcome(out)
    hs.finish(t)
rep = hs.report()
chk(rep["turns"] == 3 and rep["outcomes"] == {"任务成功": 2, "丢弃·未唤醒": 1}, "轮数与结果分布")
chk(rep["stages"]["gate"]["n"] == 3 and abs(rep["stages"]["gate"]["avg_ms"] - 20) < 1e-6,
    "gate 出现 3 次 avg=20")
chk(abs(rep["stages"]["gate"]["p95_ms"] - 30) < 1e-6 and abs(rep["stages"]["gate"]["max_ms"] - 30) < 1e-6,
    "gate p95=30 max=30")
chk(rep["stages"]["hand"]["n"] == 2 and abs(rep["stages"]["hand"]["avg_ms"] - 200) < 1e-6
    and abs(rep["stages"]["hand"]["p95_ms"] - 300) < 1e-6, "hand 只在 2 轮出现 avg=200 p95=300")
chk("任务成功" not in rep["stages"], "统计不混入 outcome")
sl = hs.summary_line()
chk(sl.startswith("[编排汇总] 3 轮（任务成功×2 / 丢弃·未唤醒）") and "总 avg=" in sl, f"汇总行格式：{sl[:44]}")
chk("闸门×3 20.0/30.0ms" in sl and "执行×2 200.0/300.0ms" in sl, "汇总行含各阶段 次数/avg/p95")
chk("闸门×3 20.0/30.0ms" in sl, "汇总行百分比取按轮聚合值")

# finish_session 只打印一次且关文件
c5 = Clock()
hs2 = hx.Harness(enabled=True, echo=True, clock=c5)
t6 = hs2.begin("汇总打印", "文字")
t6.set_outcome("任务成功")
with t6.stage("gate"):
    c5.tick(0.002)
hs2.finish(t6)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    hs2.finish_session()
    hs2.finish_session()
out_s = buf.getvalue()
chk(out_s.count("[编排汇总]") == 1 and "1 轮（任务成功）" in out_s, "finish_session 幂等、打印一次")
chk(hs2._fp is None and hs2._session_done, "finish_session 关闭文件并置完结")

# ---------- 2. 播报器 ----------
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    said = hx.get_announcer("console").say("任务完成（耗时 1.0s）")
chk(said == "任务完成（耗时 1.0s）" and buf.getvalue().strip() == "[播报] 任务完成（耗时 1.0s）",
    "console 播报打印 [播报] 并返回文本")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    long_said = hx.get_announcer("console").say("长" * 300)
chk(len(long_said) == hx.MSG_MAX and len(buf.getvalue().strip()) <= hx.MSG_MAX + 8, "播报文本 ≤120 截断")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    off_said = hx.get_announcer("off").say("不该出现")
chk(off_said == "" and buf.getvalue() == "", "off 播报静默")
chk(hx.get_announcer("weird").name == "console" and hx.get_announcer(None).name == "console",
    "未知/空播报器回退 console")

# ---------- 3. 配置优先级（CLI > bridge.toml > 默认） ----------
def mk(**kw):
    a = argparse.Namespace(
        wake=None, followup_sec=None, wake_join_sec=None, stop_words=None,
        no_vad=False, vad_thr=None, vp=True, vp_thr=None, mem=None,
        executor=None, workmem=None, workmem_turns=None, workmem_ttl=None,
        stop_instant=True, stop_buffer=0.4, fake_busy=0, no_log=True,
        log_dir="logs", wav=None, wav2=None, wav_mic=False, dry_run=False,
        kws=None, kws_thr=None, kws_score=None, kws_model=None, roi=None,
        text=None, asr=None, asr_model=None, realtime_model=None, stt_model=None,
        planner_model=None, planner_base_url=None, planner_key_env=None,
        skydive_cmd=None, harness=None, announce=None, trace_file=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


eff = vb.apply_settings(mk(), {})
chk(eff["harness"] == "on" and eff["announce"] == "console" and eff["trace_file"] is None,
    "默认 harness=on / announce=console / trace_file=None")
eff = vb.apply_settings(mk(), {"harness": "off", "announce": "off", "trace_file": "logs/t.jsonl"})
chk(eff["harness"] == "off" and eff["announce"] == "off" and eff["trace_file"] == "logs/t.jsonl",
    "bridge.toml 三项生效")
eff = vb.apply_settings(mk(harness="on", announce="console", trace_file="cli.jsonl"),
                        {"harness": "off", "announce": "off", "trace_file": "t.jsonl"})
chk(eff["harness"] == "on" and eff["announce"] == "console" and eff["trace_file"] == "cli.jsonl",
    "CLI 覆盖 toml")
eff = vb.apply_settings(mk(), {"harness": "maybe", "announce": "speaker"})
chk(eff["harness"] == "on" and eff["announce"] == "console", "非法值落回默认")
chk(vb.apply_settings(mk(), {"harness": "false"})["harness"] == "off", "字符串 false 视同 off")
cfg, _ = vb.load_bridge_config()
chk(cfg.get("harness") == "on" and cfg.get("announce") == "console", "仓库 bridge.toml 已写 harness/announce")

# ---------- 4. Bridge 文字座舱集成（--trace-file JSONL） ----------
def run_text(args, stdin=None, trace_file=None, timeout=90):
    env = dict(os.environ)
    env["FREEFALL_CABIN_DATA"] = CABIN
    env["PYTHONIOENCODING"] = "utf-8"
    env.pop("TOKEN_PLAN_API_KEY", None)
    cmd = [sys.executable, VB, "--no-log", "--no-vp"]
    if trace_file:
        cmd += ["--trace-file", trace_file]
    cmd += args
    r = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, env=env)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def load_traces(path):
    if not os.path.isfile(path):
        return []
    out = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


try:
    # 4.1 任务一轮：阶段齐全 + 播报 + 汇总
    tf = os.path.join(TMP, "t-task.jsonl")
    rc, out = run_text(["--text", "电脑，打开记事本", "--fake-busy", "1", "--mem", "off"], trace_file=tf)
    trs = load_traces(tf)
    chk(rc == 0, f"任务一轮退出码 0（rc={rc}）")
    chk(len(trs) == 1 and trs[0]["outcome"] == "任务成功", "trace 记录 1 轮且结果=任务成功")
    names = [x["name"] for x in trs[0]["stages"]]
    chk(names == ["gate", "memory", "hand", "broadcast", "persist"],
        f"阶段顺序 闸门→记忆→执行→播报→落档：{names}")
    sb = {x["name"]: x for x in trs[0]["stages"]}
    chk("任务完成" in sb["broadcast"]["note"], "播报段备注=播报文本")
    chk("[播报] 任务完成（耗时 1.0s）" in out, "console 播报输出任务完成")
    chk("[编排] #1 文字" in out and "→ 任务成功" in out, "打印本轮 [编排] 行")
    chk("[编排汇总] 1 轮（任务成功）" in out, "会话结束打印 [编排汇总]")
    chk("耳朵" not in out.split("[编排] #1")[1].split("→")[0], "文字模式不伪造耳朵段")

    # 4.2 未唤醒丢弃：只有 gate 段、无播报
    tf = os.path.join(TMP, "t-drop.jsonl")
    rc, out = run_text(["--text", "打开记事本", "--fake-busy", "1", "--mem", "off"], trace_file=tf)
    trs = load_traces(tf)
    chk(rc == 0 and len(trs) == 1 and trs[0]["outcome"] == "丢弃·未唤醒", "未唤醒记 1 轮 丢弃·未唤醒")
    chk([x["name"] for x in trs[0]["stages"]] == ["gate"], "丢弃句只记闸门段")
    chk(trs[0]["stages"][0]["status"] == "drop", "闸门段 status=drop")
    chk("[播报]" not in out and "[执行中]" not in out, "未唤醒不执行不播报")
    chk("[编排汇总] 1 轮（丢弃·未唤醒）" in out, "汇总结果分布正确")

    # 4.3 口述记住：无 hand、有播报「记住啦」、L1 写入
    tf = os.path.join(TMP, "t-rem.jsonl")
    rc, out = run_text(["--text", "电脑，记住，以后下载都放D盘", "--mem", "auto"], trace_file=tf)
    trs = load_traces(tf)
    chk(rc == 0 and len(trs) == 1 and trs[0]["outcome"] == "已记住偏好", "口述记住记 1 轮 已记住偏好")
    chk([x["name"] for x in trs[0]["stages"]] == ["gate", "memory", "broadcast"],
        "口述记住：闸门→记忆→播报（无执行/落档）")
    chk("记住啦" in trs[0]["stages"][-1]["note"], "播报段备注=记住啦")
    chk("[播报] 记住啦：下载都放d盘" in out, "记住播报输出")
    pref = [f for f in os.listdir(os.path.join(CABIN, "store"))
            if f.startswith("semantic--pref-")] if os.path.isdir(os.path.join(CABIN, "store")) else []
    chk(len(pref) >= 1, "座舱库写入 L1 偏好")

    # 4.4 两轮：跟进窗口 + 工作记忆上下文写进 memory 段备注 + 汇总 2 轮
    tf = os.path.join(TMP, "t-two.jsonl")
    rc, out = run_text(["--text", "-", "--fake-busy", "1", "--mem", "off"],
                       stdin="电脑，打开计算器窗口\n把它再放大一点\n\n", trace_file=tf)
    trs = load_traces(tf)
    chk(rc == 0 and len(trs) == 2 and all(t["outcome"] == "任务成功" for t in trs),
        "两轮均任务成功")
    m2 = {x["name"]: x for x in trs[1]["stages"]}["memory"]
    chk("上下文1轮" in m2["note"], f"第二轮记忆段备注含上下文1轮：{m2['note']}")
    chk("<跟进窗口" in out and "[编排汇总] 2 轮（任务成功×2）" in out, "跟进窗口 + 2 轮汇总")

    # 4.5 --announce off：无播报输出，broadcast 段 skip
    tf = os.path.join(TMP, "t-noann.jsonl")
    rc, out = run_text(["--text", "电脑，打开记事本", "--fake-busy", "1", "--mem", "off",
                        "--announce", "off"], trace_file=tf)
    trs = load_traces(tf)
    sb = {x["name"]: x for x in trs[0]["stages"]}
    chk(rc == 0 and "[播报]" not in out, "--announce off：无 [播报] 输出")
    chk(sb["broadcast"]["status"] == "skip" and sb["broadcast"]["note"] == "播报关闭",
        "播报段 status=skip/note=播报关闭")
    chk("[编排]" in out, "关闭播报仍保留 [编排] 打点")

    # 4.6 --harness off：无编排输出、不写 trace，但任务/播报照常
    tf = os.path.join(TMP, "t-off.jsonl")
    rc, out = run_text(["--text", "电脑，打开记事本", "--fake-busy", "1", "--mem", "off",
                        "--harness", "off"], trace_file=tf)
    chk(rc == 0 and "[执行中]" in out and "[播报] 任务完成" in out, "--harness off：任务与播报照常")
    chk("[编排]" not in out and "[编排汇总]" not in out, "--harness off：无编排输出")
    chk(not os.path.exists(tf), "--harness off：不写 trace 文件")

    # 4.7 启动配置行含 harness/announce（--no-log 时 [配置] 不打印；用单独无 --no-log 会写日志，跳过）
finally:
    shutil.rmtree(CABIN, ignore_errors=True)

# ---------- 5. Bridge 集成（进程内）：耳朵段 ear_ms + 唤醒挂起/拼接无效 + 停止词 ----------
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
    trace_file = None


ba = BArgs()
bp = vb.Bridge(ba)
bp.execute = lambda text: 0
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(bp.on_sentence("电脑，打开记事本", "麦克风", ear_ms=250.0, ear_note="收句"))
out_b = buf.getvalue()
t = bp.harness.turns[0]
spans = {x.name: x for x in t.spans}
chk("ear" in spans and abs(spans["ear"].ms - 250.0) < 1e-6 and spans["ear"].note == "收句",
    "on_sentence 传入 ear_ms → 耳朵段记录 250ms")
chk([x.name for x in t.spans][0] == "ear" and [x.name for x in t.spans][1] == "gate",
    "耳朵段排在闸门之前")
chk(t.outcome == "任务成功" and "[编排] #1 麦克风" in out_b and "耳朵=250.0ms(收句)" in out_b,
    "digest 含耳朵段与来源=麦克风")
chk("[播报] 任务完成" in out_b, "进程内桥播报出口可用")

# 唤醒词挂起 → 拼接无效（「电脑嗯」剥唤醒词后只剩 1 字）
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(bp.on_sentence("电脑", "麦克风"))
chk(bp.pending_wake is not None and bp.harness.turns[-1].outcome == "唤醒挂起",
    "唤醒词单独成句 → 挂起并记 唤醒挂起")
chk(bp.harness.turns[-1].spans[0].status == "skip", "挂起轮闸门段 status=skip")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(bp.on_sentence("电脑嗯", "麦克风"))
chk(bp.harness.turns[-1].outcome == "拼接无效" and bp.harness.turns[-1].spans[0].status == "drop",
    "拼接窗口内无效短句 → 拼接无效")
# 停止词（无任务 → 不播报）
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    asyncio.run(bp.on_sentence("停止", "麦克风"))
chk(bp.harness.turns[-1].outcome == "停止（无任务）" and "[播报]" not in buf.getvalue(),
    "停止词命中但无任务 → 不播报")
chk("停止词：停" in bp.harness.turns[-1].spans[0].note, "闸门段备注含停止词")

# ---------- 6. 离线评测入口（--case/--json/--list） ----------
rep_json = os.path.join(TMP, "eval.json")
r = subprocess.run([sys.executable, EVAL, "--case", "gate_drop", "--json", rep_json, "--no-table"],
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
out_e = (r.stdout or "") + (r.stderr or "")
chk(r.returncode == 0 and "[评测] 1/1 通过" in out_e, f"eval_harness --case gate_drop 通过（rc={r.returncode}）")
rep_e = json.load(open(rep_json, encoding="utf-8")) if os.path.isfile(rep_json) else {}
chk(rep_e.get("passed") == 1 and rep_e["cases"][0]["ok"] is True
    and len(rep_e["cases"][0]["checks"]) >= 4, "评测 JSON 报告含 checks 明细")
r2 = subprocess.run([sys.executable, EVAL, "--list"], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=30)
chk(r2.returncode == 0 and "gate_drop" in r2.stdout and "quiet_mode" in r2.stdout
    and len([x for x in r2.stdout.splitlines() if x.strip()]) == 4, "--list 列出 4 个内置用例")
r3 = subprocess.run([sys.executable, EVAL, "--case", "no_such_case"], capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=30)
chk(r3.returncode == 2 and "未知用例" in (r3.stdout or ""), "未知用例非零退出")

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
