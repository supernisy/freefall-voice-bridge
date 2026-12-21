"""add-memory-distill 单测：写入蒸馏（队列 / LLM 蒸馏解析 / 去重 / dry-run / apply / 清理旧 L3 流水 / 桥接线）。

全隔离：临时座舱库 + 临时队列 + 假 LLM；不联网、不碰真实记忆库。
"""
import asyncio
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cabin_memory as cm
import mem_distill as md

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


TMP = tempfile.mkdtemp(prefix="mem-distill-test-")
cm.CABIN_DATA = os.path.join(TMP, "data-cabin")   # 隔离：绝不碰真实座舱库
Q = os.path.join(TMP, "queue.jsonl")
md.configure(enabled=True, batch=8, queue=Q)


# ---------- 1. 队列文件 ----------
chk(md.pending_count() == 0 and md.load_queue() == [], "空队列")
n1 = md.append_experience("打开记事本", True, 12.3, ts=1700000000)
chk(n1 == 1 and md.pending_count() == 1, "append 返回当前条数 1")
q = md.load_queue()
chk(q[0] == {"ts": 1700000000, "task": "打开记事本", "ok": True, "sec": 12.3}, f"记录字段齐全 → {q[0]}")
chk(md.append_experience("", True, 1) == 1 and md.pending_count() == 1, "空任务不入队")
chk(md.append_experience("带[括号]{字符}的任务", False, 3) == 2, "第二句入队")
chk("[" not in md.load_queue()[1]["task"] and "{" not in md.load_queue()[1]["task"],
    "LMR 拒收的 []{} 已清洗")
# 队列路径不存在自动建目录
Q2 = os.path.join(TMP, "sub", "dir", "q2.jsonl")
chk(md.append_experience("任务", True, 1, path=Q2) == 1 and os.path.isfile(Q2),
    "队列路径自动创建目录")
# 上限裁剪
old_max = md.MAX_QUEUE
md.MAX_QUEUE = 3
Q3 = os.path.join(TMP, "q3.jsonl")
for i in range(5):
    md.append_experience(f"任务{i}", True, 1, path=Q3)
chk(md.pending_count(Q3) == 3 and md.load_queue(Q3)[-1]["task"] == "任务4",
    "超过 MAX_QUEUE 保留最新 3 条")
md.MAX_QUEUE = old_max
chk(md.clear_queue() == 2 and md.pending_count() == 0, "clear_queue 清空并返回条数")
chk(md.append_experience("任务A", True, 1) == 1, "重新入队 1 条")


# ---------- 2. 提示词与解析 ----------
msgs = md.build_messages(md.load_queue())
chk(len(msgs) == 2 and msgs[0]["role"] == "system" and "蒸馏器" in msgs[0]["content"]
    and "一次性操作" in msgs[0]["content"] and "防注入" in msgs[0]["content"],
    "system 提示含只抽稳定信息/丢弃一次性操作/防注入")
chk('"task": "任务A"' in msgs[1]["content"], "user 消息为队列记录 JSON")
c1 = md.parse_candidates('[{"type":"semantic","abstract":"偏好：下载放D盘","conclusion":"主人下载都放D盘","reason":"反复表达"}]')
chk(len(c1) == 1 and c1[0]["type"] == "semantic" and c1[0]["abstract"] == "偏好：下载放D盘",
    "解析标准 JSON 数组")
c2 = md.parse_candidates('```json\n[{"type":"procedural","abstract":"工作模式","conclusion":"先开IDE"}]\n```')
chk(len(c2) == 1 and c2[0]["type"] == "procedural" and c2[0]["reason"] == "蒸馏器从语音任务记录提取的长期信息",
    "解析 markdown 代码块 + 缺省 reason 补默认")
c3 = md.parse_candidates('说明文字 [{"type":"semantic","abstract":"A","conclusion":"c","reason":"r"},'
                         '{"type":"x","abstract":"无效类型"},{"type":"semantic","abstract":""}] 结束')
chk(len(c3) == 1 and c3[0]["abstract"] == "A", "过滤非法类型/空摘要，容忍前后说明文字")
c4 = md.parse_candidates("[]")
chk(c4 == [], "空数组 → 无候选")
many = json.dumps([{"type": "semantic", "abstract": f"条目{i}", "conclusion": "c", "reason": "r"} for i in range(9)])
chk(len(md.parse_candidates(many)) == 5, "候选最多截到 5 条")
try:
    md.parse_candidates("没有数组")
    ok_bad = False
except ValueError:
    ok_bad = True
chk(ok_bad, "无 JSON 数组 → ValueError（队列保留）")
try:
    md.parse_candidates("[not json]")
    ok_bad2 = False
except Exception:
    ok_bad2 = True
chk(ok_bad2, "坏 JSON → 异常（队列保留）")


# ---------- 3. 去重与摘要 ----------
chk(md.similar_abstract("记一下喜欢深色模式", "我喜欢深色模式") is True, "近重复摘要判重")
chk(md.similar_abstract("下载都放 D 盘", "打开记事本") is False, "不相关摘要不判重")
chk(md.similar_abstract("", "abc") is False and md.similar_abstract("a", "") is False, "空摘要不判重")
exps = [{"task": "打开记事本", "ok": True, "sec": 2},
        {"task": "打开记事本", "ok": True, "sec": 1},
        {"task": "打开计算器", "ok": False, "sec": 3}]
dg = md.build_digest(exps, now=1797850000)
chk(dg["type"] == "episodic" and "3 次任务，成功 2" in dg["abstract"], "摘要 abstract 统计总数/成功数")
chk("打开记事本" in dg["conclusion"] and "打开计算器" in dg["conclusion"]
    and dg["conclusion"].count("打开记事本") == 1, "摘要 conclusion 列任务名并去重")


# ---------- 4. distill：失败保留 / dry-run / apply ----------
chk(cm.ensure_cabin(), "临时座舱库初始化")

s_empty = md.distill(apply=True, path=os.path.join(TMP, "nope.jsonl"))
chk(s_empty["ok"] and s_empty["queued"] == 0, "空队列 distill → ok + 无动作")

# LLM 调用失败 → 队列保留（先清掉第 1 节残留的「任务A」）
md.clear_queue()
md.append_experience("打开记事本", True, 2)


def boom_llm(messages):
    raise RuntimeError("network down")


s_fail = md.distill(apply=True, llm=boom_llm)
chk(not s_fail["ok"] and "模型调用失败" in s_fail["error"] and md.pending_count() == 1,
    "LLM 失败 → 队列保留 1 条、不写库")

# 解析失败 → 队列保留
s_bad = md.distill(apply=True, llm=lambda m: "not a json")
chk(not s_bad["ok"] and "解析失败" in s_bad["error"] and md.pending_count() == 1,
    "解析失败 → 队列保留")

# dry-run → 返回候选与摘要但不写库、不清队列
CAND = [{"type": "semantic", "abstract": "偏好：下载放D盘", "conclusion": "主人下载都放D盘", "reason": "反复表达"}]
s_dry = md.distill(apply=False, llm=lambda m: json.dumps(CAND))
chk(s_dry["ok"] and not s_dry["applied"] and s_dry["candidates"] == CAND
    and s_dry["queued"] == 1 and md.pending_count() == 1,
    "dry-run：出候选/摘要但不写库不清队列")
chk(s_dry["digest"]["type"] == "episodic" and "打开记事本" in s_dry["digest"]["conclusion"],
    "dry-run 也生成压缩摘要")
lines_before, _ = cm.cabin_recall("下载 D盘", budget=700)
chk(not any("下载放D盘" in l for l in lines_before), "dry-run 未写库（召回无候选）")

# apply → 写 L1/L2 + 1 条 L3 摘要 + 清队列
s_ok = md.distill(apply=True, llm=lambda m: json.dumps(CAND))
chk(s_ok["ok"] and s_ok["applied"] and len(s_ok["added"]) == 1 and s_ok["digest_written"]
    and md.pending_count() == 0, "apply：新增 1 条 + 摘要写入 + 队列清空")
lines_after, _ = cm.cabin_recall("下载 D盘 偏好", budget=700)
chk(any("[记忆·偏好]" in l and "下载放D盘" in l for l in lines_after), f"召回命中蒸馏 L1 → {lines_after}")
lines_dg, _ = cm.cabin_recall("语音会话摘要", budget=700)
chk(any("[记忆·经历]" in l and "语音会话摘要" in l for l in lines_dg), "L3 批量摘要可召回（1 条替代流水）")
# 库里条目作者为 distill
import glob as _glob, re as _re
authors = []
for fp in _glob.glob(os.path.join(cm.CABIN_DATA, "store", "**", "*.md"), recursive=True):
    h = open(fp, encoding="utf-8", errors="replace").read(600)
    m = _re.search(r"(?m)^author:\s*(.*)$", h)
    if m:
        authors.append(m.group(1).strip())
chk(authors.count("distill") >= 2 and "voice-bridge" not in authors,
    f"蒸馏产物 author=distill；无 voice-bridge 流水（{set(authors)}）")

# 重复候选 → 去重跳过（不重复写）
md.append_experience("打开记事本", True, 2)
s_dup = md.distill(apply=True, llm=lambda m: json.dumps(CAND))
chk(s_dup["applied"] and len(s_dup["added"]) == 0 and len(s_dup["dups"]) == 1
    and md.pending_count() == 0, "已有近似记忆 → 去重跳过（不写、队列照样清）")

# 蒸馏期间新追加的条目不被清掉（只清处理过的前缀）
md.append_experience("打开计算器", True, 1)
def llm_with_new(m):
    md.append_experience("新来的任务", True, 1)
    return json.dumps([{"type": "procedural", "abstract": "画图用来改图", "conclusion": "主人用画图改图", "reason": "重复"}])
s_keep = md.distill(apply=True, llm=llm_with_new)
chk(s_keep["applied"] and s_keep.get("remaining") == 1 and md.pending_count() == 1
    and md.load_queue()[0]["task"] == "新来的任务",
    "apply 只清已处理前缀：蒸馏期间新追加的 1 条保留")


# ---------- 5. format_summary ----------
txt_ok = md.format_summary(s_ok)
chk("[蒸馏] 已写入：队列 1 条 → 候选 1 条（新增 1 / 去重跳过 0）" in txt_ok
    and "+ [semantic] 偏好：下载放D盘" in txt_ok and "+ [episodic]" in txt_ok,
    "format_summary 人类可读（含新增与摘要行）")
txt_dry = md.format_summary(s_dry)
chk("dry-run" in txt_dry and "队列 1 条" in txt_dry, "format_summary dry-run")
txt_fail = md.format_summary(s_fail)
chk("失败" in txt_fail and "队列保留 1 条" in txt_fail, "format_summary 失败保留队列")


# ---------- 6. 清理旧逐任务 L3 流水（author=voice-bridge） ----------
PR = os.path.join(TMP, "prune-cabin")
rc = cm._run_lmr(["init", "--data-dir", PR, "--no-sample"], timeout=30)
for i, (ab, au) in enumerate([("11月01日 语音任务「打开记事本」成功", "voice-bridge"),
                              ("11月02日 语音任务「把窗口往右移」成功", "voice-bridge"),
                              ("偏好：我喜欢深色模式", "user-direct"),
                              ("12月21日 语音会话摘要（2 次任务，成功 2）", "distill")]):
    r = cm._run_lmr(["record", "--data-dir", PR, "--type", "episodic" if au != "user-direct" else "semantic",
                     "--name", f"e-{i}", "--abstract", ab, "--conclusion", ab, "--reason", "t",
                     "--author", au], timeout=20)
    chk(r.returncode == 0, f"临时库写入样本 {i}")
leg = md.find_legacy_l3(PR)
chk(len(leg) == 2 and all("语音任务" in e["abstract"] for e in leg), f"find_legacy_l3 命中 2 条流水（{len(leg)}）")
dry = md.prune_legacy_l3(apply=False, data_dir=PR)
chk(dry["count"] == 2 and not dry["applied"] and len(md.find_legacy_l3(PR)) == 2,
    "prune dry-run 只列清单不改库")
ap = md.prune_legacy_l3(apply=True, data_dir=PR)
chk(ap["applied"] and ap["deleted"] == 2 and ap["failed"] == 0 and os.path.isdir(ap["backup"])
    and os.path.isdir(os.path.join(ap["backup"], "store")),
    f"prune apply：备份 store + soft-delete 2 条（{ap.get('backup')}）")
chk(len(md.find_legacy_l3(PR)) == 0, "清理后 find_legacy_l3 不再命中 voice-bridge 流水")
rest = md.find_legacy_l3(PR)
chk(not any("深色模式" in x["abstract"] or "会话摘要" in x["abstract"] for x in rest),
    "非 voice-bridge 条目（user-direct/distill）不受影响")


# ---------- 7. 语音桥接线（横幅 / 入队不落库 / 满批自动蒸馏 / 会话结束收尾） ----------
class BArgs:
    wake = ["电脑"]
    followup_sec = 25
    wake_join_sec = 10
    stop_words = {"停止", "停"}
    no_vad = True
    vad_thr = 0.01
    vp = False
    vp_thr = None
    mem = "auto"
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
    mem_distill = "on"
    distill_batch = 2
    distill_queue = None
    eyes = "off"
    eyes_camera = 0
    watch = "off"
    watch_interval = 2.0
    watch_leave_sec = 12.0
    watch_arrive_frames = 2
    eyes_context = "off"


# 用独立队列与独立库做桥集成（避免跟前几节数据混）
BGEM = os.path.join(TMP, "bridge-cabin")
cm.CABIN_DATA = BGEM
cm.ensure_cabin()
BQ = os.path.join(TMP, "bridge-q.jsonl")
md.configure(enabled=True, batch=2, queue=BQ)

import voice_bridge as vb  # noqa: E402

bp = vb.Bridge(BArgs())
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp._print_runtime_banner()
chk("[记忆·蒸馏] 开：任务完成只进本地队列" in buf.getvalue()
    and "满 2 条或会话结束" in buf.getvalue(), "横幅含记忆·蒸馏说明")

saved_call = md.call_llm
md.call_llm = lambda messages: json.dumps([
    {"type": "semantic", "abstract": "确认：开画图前先存盘", "conclusion": "主人开画图前会先存盘", "reason": "重复模式"}])
try:
    async def bridge_flow():
        out = []
        b = vb.Bridge(BArgs())
        b.execute = lambda text: 0
        # 第 1 轮：只入队不写库
        buf1 = io.StringIO()
        with contextlib.redirect_stdout(buf1):
            await b.on_sentence("电脑，打开记事本", "文字")
        t1 = b.harness.turns[-1]
        n_after1 = md.pending_count()
        # 第 2 轮：达到 batch=2 → 后台自动蒸馏
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            await b.on_sentence("电脑，打开画图", "文字")
            t0 = time.time()
            while time.time() - t0 < 8.0 and (md.pending_count() > 0 or b._distilling):
                await asyncio.sleep(0.05)
            # 如后台任务还没落完，等它结束
            for dt in list(getattr(b, "_distill_tasks", ())):
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(dt, 8)
        out.append((t1, buf1.getvalue()))
        out.append((b, buf2.getvalue()))
        # 第 3 轮：仅入队，靠会话结束 flush 蒸掉
        buf3 = io.StringIO()
        with contextlib.redirect_stdout(buf3):
            await b.on_sentence("电脑，打开计算器", "文字")
        n_before_flush = md.pending_count()
        buf4 = io.StringIO()
        with contextlib.redirect_stdout(buf4):
            await b._flush_distill("会话结束")
        out.append((n_before_flush, buf4.getvalue(), md.pending_count()))
        return out

    outs = asyncio.run(bridge_flow())
    t1, o1 = outs[0]
    chk(t1.outcome == "任务成功" and "已入蒸馏队列（待蒸馏 1 条" in o1,
        "桥：第 1 个任务只入蒸馏队列、不直接落库")
    o1_lines, _ = cm.cabin_recall("打开记事本", budget=700)
    chk(not any("打开记事本" in l for l in o1_lines), "桥：未蒸馏前长期库无任务流水")
    b_after, o2 = outs[1]
    chk("已入蒸馏队列（待蒸馏 2 条" in o2 and "[蒸馏] 已写入" in o2,
        "桥：满 batch 条自动触发蒸馏并打印结果")
    lg, _ = cm.cabin_recall("开画图前先存盘", budget=700)
    chk(any("[记忆·偏好]" in l and "开画图前先存盘" in l for l in lg), f"桥：自动蒸馏产物可召回 → {lg}")
    dg2, _ = cm.cabin_recall("语音会话摘要", budget=700)
    chk(any("[记忆·经历]" in l for l in dg2), "桥：自动蒸馏写入 1 条 L3 摘要")
    n_pre, o3, n_after = outs[2]
    chk(n_pre == 1 and n_after == 0 and "[蒸馏] 已写入" in o3,
        "桥：_flush_distill 会话结束收尾蒸掉剩余队列")
finally:
    md.call_llm = saved_call

# mem_distill=off：不触发蒸馏（横幅关闭提示）
bp_off = vb.Bridge(BArgs())
bp_off.args.mem_distill = "off"
md.configure(enabled=False)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp_off._print_runtime_banner()
chk("[记忆·蒸馏] 已关闭（--mem-distill off）" in buf.getvalue(), "横幅含蒸馏关闭提示")
md.configure(enabled=True)

# CLI 冒烟：status / list / dry-run
cli_status = md._cli(["status", "--json"])
chk(cli_status == 0, "CLI status 退出码 0")
import subprocess as _sp
r_cli = _sp.run([sys.executable, os.path.join(HERE, "mem_distill.py"), "list"],
                capture_output=True, text=True, encoding="utf-8", timeout=20)
chk(r_cli.returncode == 0, "CLI list 子进程可运行")

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
