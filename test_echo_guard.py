"""add-echo-guard 单测：拼音级回声判定 / 双讲剥离 / 播后防自循环 / 记账 TTL / 桥接线。离线。"""
import argparse
import asyncio
import contextlib
import io
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import echo_guard as eg
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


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
    tts_interrupt = "on"
    barge_in = "on"
    trace_file = None
    mouth = "off"


class FakeAnn:
    audible = True

    def __init__(self):
        self.speaking = True
        self.interrupted = False
        self.stop_kind = None
        self.stop_calls = 0
        self.said = []

    def stop(self):
        self.stop_calls += 1
        self.interrupted = True
        self.speaking = False
        return True

    def in_speech(self):
        return self.speaking

    def say(self, text):
        self.said.append(text)
        return text

    def say_stream(self, it, on_partial=None):
        parts = []
        for s in it:
            parts.append(str(s))
            if on_partial is not None:
                on_partial("".join(parts))
        full = "".join(parts)
        self.said.append(full)
        return full


def mk_bridge():
    return vb.Bridge(BArgs())


# ---------- 1. 分词 / 归一化 ----------
chk(eg.normalize_text(" 记事本，已打开！ ") == "记事本已打开", "normalize_text 小写去空白标点")
chk(eg.PINYIN_AVAILABLE, "pypinyin 可用（同音容错）")
tk = eg.tokens("记事本，1.0s")
chk([k for k, _ in tk] == ["ji", "shi", "ben", "1", "0", "s"], f"tokens 拼音+英文数字逐字（{tk}）")
chk("".join(c for _, c in eg.tokens("打开 Calculator!")) == "打开Calculator", "tokens 保留原字符用于残余还原")
tk2 = eg.tokens("银行长大了")
chk([k for k, _ in tk2][:2] == ["yin", "hang"], "整段送 lazy_pinyin（多音字上下文）")

# ---------- 2. classify_texts：纯回声 / 同音错字 / 数字刻度 ----------
chk(eg.classify_texts("", ["任务完成"]).label == "empty", "空 heard → empty")
chk(eg.classify_texts("打开计算器", []).label == "human", "无播报文本 → human")
v = eg.classify_texts("记事本已经给你打开了", ["记事本已经给你打开了"])
chk(v.label == "echo" and v.residual == "" and v.coverage == 1.0, "整句相同 → echo")
v = eg.classify_texts("记事本以经给你打开了", ["记事本已经给你打开了"])
chk(v.label == "echo", "同音错字（已经→以经）→ echo（拼音级容错）")
v = eg.classify_texts("记事本已经", ["记事本已经给你打开了"])
chk(v.label == "echo", "听到是播报片段（截断）→ echo")
v = eg.classify_texts("任务完成耗时十秒", ["任务完成（耗时 1.0s）"])
chk(v.label == "echo", "数字读法差异（1.0s→十秒）→ echo（数字刻度噪声）")
v = eg.classify_texts("停", ["已停止任务"])
chk(v.label == "human" and v.residual == "停", "单字「停」不与播报里的「停」匹配 → 人说的")
v = eg.classify_texts("打开计算器", ["任务完成（耗时 1.0s）"])
chk(v.label == "human" and v.residual == "打开计算器", "无关文本 → human 原文")

# ---------- 3. 双讲（mixed）与防误剥 ----------
v = eg.classify_texts("已经帮你打开了记事本打开计算器", ["已经帮你打开了记事本"])
chk(v.label == "mixed" and v.residual == "打开计算器", f"电脑回声+后续人话 → 残余「打开计算器」（{v}）")
v = eg.classify_texts("打开计算器已经帮你打开了记事本", ["已经帮你打开了记事本"])
chk(v.label == "mixed" and v.residual == "打开计算器", "人话在电脑回声前 → 残余「打开计算器」")
v = eg.classify_texts("已经帮你打开了记事本停", ["已经帮你打开了记事本"])
chk(v.label == "mixed" and v.residual == "停", "电脑回声+人喊停 → 残余「停」")
v = eg.classify_texts("记事本已经给你打开啦", ["记事本已经给你打开了"])
chk(v.label == "mixed" and v.residual == "啦" and v.coverage > 0.85, "同音尾字噪声 → mixed 单字（桥按噪声过滤）")
v = eg.classify_texts("已停止任务打开计算器", ["已停止任务"])
chk(v.label == "mixed" and v.residual == "打开计算器", "短播报回声+人话 → 残余「打开计算器」")
# 防误剥：用户独立命令与电脑长句偶然同词
v = eg.classify_texts("打开音量", ["记事本已经给你打开了"])
chk(v.label == "human" and v.residual == "打开音量",
    "独立命令「打开音量」和电脑长句只偶然同词 → human 不剥（不变成「音量」）")
v = eg.classify_texts("关闭记事本", ["记事本打开了"])
chk(v.label == "human" and v.residual == "关闭记事本",
    "独立命令「关闭记事本」vs 电脑「记事本打开了」→ human 不剥")
v = eg.classify_texts("打开计算器", ["已经帮你打开了记事本"])
chk(v.label == "human" and v.residual == "打开计算器", "用户说「打开计算器」不被电脑「打开…」误剥")
# 多句账本：前一句的回声也能认
v = eg.classify_texts("已经打开了计算器", ["任务完成了", "已经打开了计算器"])
chk(v.label == "echo", "多句播报账本里第二句命中 → echo")

# ---------- 4. EchoGuard 账本：流式更新 / TTL / 上限 ----------
clock = [100.0]
g = eg.EchoGuard(ttl=5.0, max_entries=3, clock=lambda: clock[0])
g.begin("", now=100.0)
g.update("记事本", now=100.5)
g.update("记事本已经给你打开了", now=101.0)
chk(g.recent_texts(now=101.0) == ["记事本已经给你打开了"], "流式 on_partial 更新同一句账本")
g.finish(now=110.0)  # 结束时刻刷新，TTL 从播完算
chk(g.classify("记事本已经给你打开了", now=114.9).label == "echo", "TTL 内仍判回声")
chk(g.classify("记事本已经给你打开了", now=115.1).label == "human", "TTL 过期 → 不再判回声")
g.begin("新的一句", now=120.0)
g.finish("新的一句", now=120.2)
chk(g.recent_texts(now=120.3) == ["新的一句"], "新播报替换前句（旧句超 TTL 清理）")
g.clear()
chk(g.recent_texts(now=120.3) == [] and g.classify("新的一句", now=120.3).label == "human", "clear 清空")
# 上限
gm = eg.EchoGuard(ttl=100.0, max_entries=2, clock=lambda: 200.0)
gm.remember("第一句话", now=1.0)
gm.remember("第二句话内容", now=2.0)
gm.remember("第三句话内容", now=3.0)
chk(len(gm.recent_texts(now=4.0)) == 2 and gm.classify("第一句话", now=4.0).label == "human"
    and gm.classify("第三句话内容", now=4.0).label == "echo", "max_entries 只保留最近 2 句")
# 空 begin 后 finish(text)
gf = eg.EchoGuard(clock=lambda: 5.0)
gf.begin("", now=1.0)
gf.finish("任务完成了", now=5.0)
chk(gf.recent_texts(now=5.0) == ["任务完成了"], "begin 空 + finish(文本) 记账")

# ---------- 5. Bridge：唤醒词前缀 / 播后过滤 / 双讲抢话 / 热停 ----------
b = mk_bridge()
b._echo_guard_obj().remember("记事本已经给你打开了")
chk(b._echo_gate_text("记事本已经给你打开了")[0] == "drop", "播后过滤：整句回声 → drop")
chk(b._echo_gate_text("记事本以经给你打开啦")[0] == "drop", "播后过滤：同音+尾字噪声 → drop")
chk(b._echo_gate_text("任务完成耗时十秒")[0] == "pass", "无相关账本（未播报过这句）→ pass")
b._echo_guard_obj().remember("已经帮你打开了记事本")
act, txt = b._echo_gate_text("已经帮你打开了记事本打开计算器")
chk(act == "replace" and txt == "打开计算器", "播后过滤：回声+人话 → replace 只留人话")
act, txt = b._echo_gate_text("打开音量")
chk(act == "pass" and txt == "打开音量", "播后过滤：独立短命令不被误剥 → pass 原文")
act, txt = b._echo_gate_text("电脑，打开记事本")
chk(act == "pass" and txt == "电脑，打开记事本", "显式唤醒词前缀（电脑没说过）→ 放行原文")
# 若电脑自己刚说过以唤醒词开头的话，则不享受唤醒词豁免
b._echo_guard_obj().remember("电脑，记事本已经给你打开了")
b2 = mk_bridge()
b2.args.wake = ["电脑"]
b2._echo_guard_obj().remember("电脑，记事本已经给你打开了")
chk(b2._echo_gate_text("电脑记事本已经给你打开了")[0] == "drop",
    "电脑自己说过唤醒词开头的话 → 不豁免（仍判回声）")
# TTL 过期后放行
clock2 = [10.0]
b3 = mk_bridge()
b3._echo_guard = eg.EchoGuard(ttl=6.0, clock=lambda: clock2[0])
b3._echo_guard_obj().remember("记事本已经给你打开了", now=10.0)
b3._echo_guard_obj().finish(now=10.0)
chk(b3._echo_gate_text("记事本已经给你打开了")[0] == "drop", "账本 TTL 内 drop")
clock2[0] = 16.5
chk(b3._echo_gate_text("记事本已经给你打开了")[0] == "pass", "账本过期后 pass")

# 双讲抢话：电脑说 + 用户插话（拼音级回声剥离）
b4 = mk_bridge()
b4._echo_guard_obj().remember("已经帮你打开了记事本")
ann4 = FakeAnn()
b4.announcer = ann4
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    r_mix = b4._barge_in_try("已经帮你打开了记事本打开计算器")
out4 = buf.getvalue()
chk(r_mix == "打开计算器" and ann4.stop_calls == 1, "抢话：双讲只取人说的「打开计算器」并打断播报")
chk("[双讲]" in out4 and "打开计算器" in out4 and "[抢话]" in out4, "打印 [双讲] 与 [抢话] 行")
# 纯回声 / 同音噪声不抢话
b5 = mk_bridge()
b5._echo_guard_obj().remember("记事本已经给你打开了")
ann5 = FakeAnn()
b5.announcer = ann5
with contextlib.redirect_stdout(io.StringIO()):
    r_e1 = b5._barge_in_try("记事本已经给你打开了")
    r_e2 = b5._barge_in_try("记事本以经给你打开啦")
    r_e3 = b5._barge_in_try("记事本已经给你打开了停")
chk(r_e1 is None and r_e2 is None, "抢话：纯回声/同音噪声 → 不抢话")
chk(r_e3 is None and ann5.stop_calls == 1 and ann5.stop_kind == "热停",
    "抢话：回声+人喊停 → 转热停（stop_kind=热停）")
# 单字「停」不当抢话（由主循环热停路径先处理）
b6 = mk_bridge()
b6._echo_guard_obj().remember("任务完成（耗时 1.0s）")
ann6 = FakeAnn()
b6.announcer = ann6
with contextlib.redirect_stdout(io.StringIO()):
    r_one = b6._barge_in_try("停")
chk(r_one is None and ann6.stop_calls == 0, "单字「停」不进抢话路径")
# 显式唤醒词抢话不被剥
b7 = mk_bridge()
b7._echo_guard_obj().remember("记事本已经给你打开了")
ann7 = FakeAnn()
b7.announcer = ann7
with contextlib.redirect_stdout(io.StringIO()):
    r_wake = b7._barge_in_try("电脑，打开记事本")
chk(r_wake is not None and "打开记事本" in r_wake, "带唤醒词抢话 → 当人说的保留")

# 热停：同说「停」不被回声盖掉；纯回声不误停
b8 = mk_bridge()
b8._echo_guard_obj().remember("已经帮你打开了记事本")
ann8 = FakeAnn()
b8.announcer = ann8
with contextlib.redirect_stdout(io.StringIO()):
    h1 = b8._hot_stop_try("已经帮你打开了记事本")   # 纯回声
    h2 = b8._hot_stop_try("已经帮你打开了记事本停")  # 回声+人喊停
chk(h1 is None and h2 == "停" and ann8.stop_calls == 1, "热停：纯回声不误掐；回声里夹「停」仍触发")
# 旧式只设 _announce_text 也兼容
b9 = mk_bridge()
b9._announce_text = "已停止任务"
ann9 = FakeAnn()
b9.announcer = ann9
with contextlib.redirect_stdout(io.StringIO()):
    h3 = b9._hot_stop_try("已停止任务")
    h4 = b9._hot_stop_try("停")
chk(h3 is None and h4 == "停", "兼容只设 _announce_text 的旧路径")

# ---------- 6. _announce 记账（固定文案 / 流式 on_partial 更新 / finish） ----------
b10 = mk_bridge()
ann10 = FakeAnn()
b10.announcer = ann10
tr = b10.harness.begin("任务", "文字")
with contextlib.redirect_stdout(io.StringIO()):
    sp1 = asyncio.run(b10._announce(tr, "固定文案"))
chk(sp1 == "固定文案" and b10._echo_guard_obj().recent_texts() == ["固定文案"]
    and b10._echo_guard_obj()._entries[-1]["active"] is False, "固定播报入账并 finish")
b11 = mk_bridge()
ann11 = FakeAnn()
b11.announcer = ann11
tr2 = b11.harness.begin("任务2", "文字")
with contextlib.redirect_stdout(io.StringIO()):
    sp2 = asyncio.run(b11._announce(tr2, "固定", sentence_iter=iter(["记事本已经", "给你打开了。"])))
chk(sp2 == "记事本已经给你打开了。"
    and b11._echo_guard_obj().recent_texts() == ["记事本已经给你打开了。"]
    and b11._echo_gate_text("记事本已经给你打开了。")[0] == "drop",
    "流式播报 on_partial 增量入账，播完可拦同句回声")
chk(b11._echo_guard_obj()._entries[-1]["active"] is False, "流式播报结束 finish 账本")
# 生成空流回退固定文案也入账
b12 = mk_bridge()
ann12 = FakeAnn()
b12.announcer = ann12
tr3 = b12.harness.begin("任务3", "文字")
with contextlib.redirect_stdout(io.StringIO()):
    sp3 = asyncio.run(b12._announce(tr3, "任务完成（耗时 1.0s）", sentence_iter=iter([])))
chk(sp3 == "任务完成（耗时 1.0s）" and b12._echo_guard_obj().recent_texts()
    and b12._echo_gate_text("任务完成耗时十秒")[0] == "drop", "空流回退固定文案也入账（防循回）")

# ---------- 7. 接线检查 ----------
with open(os.path.join(HERE, "voice_bridge.py"), encoding="utf-8") as f:
    src = f.read()
chk("echo_guard" in src and "_echo_gate_text" in src and "[回声拦截]" in src and "[双讲]" in src,
    "voice_bridge 接入回声防火墙与观测日志")
chk("_echo_guard_obj().begin" in src and "_echo_guard_obj().finish" in src
    and "_echo_guard_obj().update" in src, "播报开始/增量/结束均记账")
# 主循环里过滤器在 delta/completed 路径上
chk('if t in ("delta", "completed"):' in src and "self._echo_gate_text(etext)" in src,
    "主循环 delta/completed 经过播后防自循环过滤")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
