"""add-streaming-tts 单测：分句器 + TtsAnnouncer 流式流水线 + 热停/缓存/失败降级 + 配置/横幅。

全离线：自定义假提供方 + 假 player，不联网、不碰声卡。
"""
import argparse
import contextlib
import io
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness as hx
import stream_tts as st
import tts_providers as tp
import voice_bridge as vb

passed = failed = 0


def chk(cond, label):
    global passed, failed
    print(("PASS" if cond else "FAIL"), label)
    passed += bool(cond)
    failed += not bool(cond)


# ---------- 1. 分句器 split_sentences ----------
chk(st.split_sentences("") == [] and st.split_sentences("   ") == [], "空文本 → []")
chk(st.split_sentences("已停止任务") == ["已停止任务"], "无标点短句原样 1 句")
chk(st.split_sentences("任务完成（耗时 1.0s）") == ["任务完成（耗时 1.0s）"], "含括号数字的原样 1 句")
chk(st.split_sentences("价格是 1.25 元。版本 v2.3.4 已发布。访问 example.com 下载。")
    == ["价格是 1.25 元。", "版本 v2.3.4 已发布。", "访问 example.com 下载。"],
    "小数点/版本号/域名不误切（3 句）")
chk(st.split_sentences("这是第一个句子，内容足够长了。这是第二个句子，内容也足够长了！")
    == ["这是第一个句子，内容足够长了。", "这是第二个句子，内容也足够长了！"], "中文句末标点切分保留标点")
chk(st.split_sentences("好。任务完成。") == ["好。任务完成。"], "相邻短句合并（默认 min=10 → 1 句）")
chk(st.split_sentences("好。任务完成。", min_len=1) == ["好。", "任务完成。"], "min_len=1 时不合并")
chk(st.split_sentences("第一句话说得比较长一点。第二句短。嗯。") == ["第一句话说得比较长一点。第二句短。嗯。"],
    "尾巴太短并回上一句")
long_no_punct = st.split_sentences("长" * 120)
chk(len(long_no_punct) >= 3 and all(len(x) <= st.MAX_SENTENCE_LEN for x in long_no_punct)
    and "".join(long_no_punct) == "长" * 120, f"超长无标点按上限切块（{len(long_no_punct)} 句，均 ≤{st.MAX_SENTENCE_LEN}）")
long_cn = ("这是第一句话，包含逗号，还有更多内容，继续说到超过上限为止，再看看怎么切分比较好呢，后面还有。")
sp_long = st.split_sentences(long_cn)
chk(len(sp_long) >= 2 and all(len(x) <= st.MAX_SENTENCE_LEN for x in sp_long) and "".join(sp_long) == long_cn,
    f"中文超长句在逗号处切块（{[len(x) for x in sp_long]}）")
bracket_seg = ("短" * 20) + "（" + ("甲" * 20) + "，乙）" + ("丁" * 10)
sp_br = st.split_sentences(bracket_seg)
chk(len(sp_br) >= 2 and not sp_br[0].endswith("，"),
    "超长切块不在括号内的逗号处切（括号保护）")
chk(st.split_sentences("Hello world. This is a test of English splitting. Another one!")
    == ["Hello world.", "This is a test of English splitting.", "Another one!"],
    "英文句点切分保留标点")
chk(st.split_sentences("Hi. This is a test of merging short sentences.")
    == ["Hi. This is a test of merging short sentences."],
    "英文短句合并补空格不黏词")
chk(st.split_sentences("x", min_len="bad", max_len=None) == ["x"], "非法 min/max 回退默认不崩")

# ---------- 2. TtsAnnouncer 流式流水线（首句先播 / 边播边合成） ----------
S1 = "第一句话内容足够长一点。"
S2 = "第二句话内容也足够长一点。"
S3 = "第三句话内容同样足够长。"
TEXT3 = S1 + S2 + S3


class FakeProv(tp.TtsProvider):
    """按关键词给不同延迟/样本长度；记录每次合成结束时刻。fail_contains 里的关键词直接抛错。"""

    def __init__(self, delays=None, fail_contains=(), lens=None, name="fakestream"):
        self.name = name
        self.delays = dict(delays or {})
        self.fail_contains = tuple(fail_contains or ())
        self.lens = dict(lens or {"第一": 160, "第二": 320, "第三": 480})
        self.calls = []
        self.events = []   # (text, t_done)

    def available(self):
        return True, "ok"

    def synthesize(self, text, voice=None, rate=None):
        self.calls.append(text)
        for kw in self.fail_contains:
            if kw in text:
                raise RuntimeError("synth-fail-" + kw)
        d = 0.0
        for kw, sec in self.delays.items():
            if kw in text:
                d = max(d, sec)
        if d:
            time.sleep(d)
        n = 300
        for kw, ln in self.lens.items():
            if kw in text:
                n = ln
                break
        self.events.append((text, time.perf_counter()))
        return np.full(n, 0.2, dtype=np.float32), 16000


class PlayLog:
    def __init__(self, on_play=None, play_sec=0.02):
        self.calls = []     # (len, t_start, t_end)
        self.on_play = on_play
        self.play_sec = play_sec

    def __call__(self, samples, sr, ev):
        t0 = time.perf_counter()
        if self.on_play is not None:
            self.on_play(len(samples), ev)
        if self.play_sec:
            time.sleep(self.play_sec)
        self.calls.append((len(samples), t0, time.perf_counter()))
        return self.play_sec


# 2a. 3 句：第一句 0.02s、第二句 0.4s 合成；第一句开播必须早于第二句合成完成（边播边合成）
prov = FakeProv(delays={"第一": 0.02, "第二": 0.40})
pl = PlayLog()
ann = hx.TtsAnnouncer(provider="whatever", player=pl, echo=False, tail_sec=0.2)
ann._chain = [prov]
buf = io.StringIO()
t_all = time.perf_counter()
with contextlib.redirect_stdout(buf):
    said = ann.say(TEXT3)
wall = time.perf_counter() - t_all
t_s2_done = next((t for txt, t in prov.events if "第二" in txt), 9e9)
chk(said == TEXT3 and len(said) == len(TEXT3), "say 返回完整播报文本")
chk(ann.last_sentences == 3 and len(prov.calls) == 3, f"3 句分别合成（last_sentences={ann.last_sentences}）")
chk(len(pl.calls) == 3 and [c[0] for c in pl.calls] == [160, 320, 480],
    "按句序播放（样本长度对应 1→2→3 句）")
chk(pl.calls[0][1] < t_s2_done - 0.1,
    f"首句开播不等第二句合成（首句播于 {pl.calls[0][1]-t_all:.3f}s，第二句合成完于 {t_s2_done-t_all:.3f}s）")
chk(wall < 0.46 + 0.3, f"总耗时 ≈ 首句合成+全部播放（{wall:.2f}s，未等第二句合成 0.4s 串行叠加）")
chk(ann.last_provider == "fakestream" and ann.interrupted is False and ann.speaking is False
    and ann.in_speech() is True, "播完状态：provider 记录 / 未打断 / 有回声尾巴")
time.sleep(0.25)
chk(ann.in_speech() is False, "尾巴过期后 in_speech False")

# 2b. 昼夜缓存按句复用：同文本第二次 0 合成、仍逐句播放
prov2 = FakeProv()
pl2 = PlayLog()
ann2 = hx.TtsAnnouncer(provider="whatever", player=pl2, echo=False, tail_sec=0.1)
ann2._chain = [prov2]
with contextlib.redirect_stdout(io.StringIO()):
    ann2.say(TEXT3)
    ann2.say(TEXT3)
chk(len(prov2.calls) == 3 and len(pl2.calls) == 6 and ann2.last_synth_ms == 0.0,
    "同文本第二次全走句级缓存（合成 3 次 / 播放 6 次 / last_synth_ms=0）")

# 2c. 单句：等价整段（1 句 1 次合成播放）
pl3 = PlayLog()
ann3 = hx.TtsAnnouncer(provider="whatever", player=pl3, echo=False, tail_sec=0.1)
ann3._chain = [FakeProv(lens={"任务": 240})]
with contextlib.redirect_stdout(io.StringIO()):
    ann3.say("已停止任务")
chk(ann3.last_sentences == 1 and len(pl3.calls) == 1 and pl3.calls[0][0] == 240,
    "单句播报：1 句 1 次合成 1 次播放")

# 2d. stream=False 回退：整段一次合成、一次播放（不切句）
prov4 = FakeProv()
pl4 = PlayLog()
ann4 = hx.TtsAnnouncer(provider="whatever", player=pl4, echo=False, stream=False, tail_sec=0.1)
ann4._chain = [prov4]
with contextlib.redirect_stdout(io.StringIO()):
    ann4.say(TEXT3)
chk(ann4.stream is False and ann4.last_sentences == 1 and prov4.calls == [TEXT3] and len(pl4.calls) == 1,
    "stream=False → 整段一次合成一次播放（旧行为）")

# 2e. 多句热停：播第一句时 stop → 只播 1 句、丢弃未播句、立刻返回不等第二句合成
prov5 = FakeProv(delays={"第一": 0.0, "第二": 0.5})
ann5 = hx.TtsAnnouncer(provider="whatever", player=PlayLog(), echo=False, tail_sec=0.2)
ann5._chain = [prov5]
hit = {"stopped": False}


def _on_play5(n, ev):
    if n == 160 and not hit["stopped"]:
        hit["stopped"] = True
        time.sleep(0.03)
        hit["ret"] = ann5.stop()


pl5 = PlayLog(on_play=_on_play5)
ann5._player = pl5
t5 = time.perf_counter()
with contextlib.redirect_stdout(io.StringIO()):
    said5 = ann5.say(TEXT3)
wall5 = time.perf_counter() - t5
chk(hit.get("ret") is True and ann5.interrupted is True and said5 == TEXT3,
    "多句播放中 stop() → interrupted=True 且仍返回播报文本")
chk(len(pl5.calls) == 1 and wall5 < 0.3,
    f"热停立刻返回、只播了第 1 句（{wall5:.2f}s，第二句 0.5s 合成没等）")
chk(ann5.speaking is False and ann5.in_speech() is False and ann5._stop_ev.is_set(),
    "热停后无尾巴、耳朵立刻恢复、停止事件置位")

# 2f. 某句合成失败：跳过该句，其余句照播，不抛异常
prov6 = FakeProv(fail_contains=("第二",))
pl6 = PlayLog()
ann6 = hx.TtsAnnouncer(provider="whatever", player=pl6, echo=False, tail_sec=0.1)
ann6._chain = [prov6]
buf6 = io.StringIO()
with contextlib.redirect_stdout(buf6):
    said6 = ann6.say(TEXT3)
chk(said6 == TEXT3 and [c[0] for c in pl6.calls] == [160, 480] and "[TTS] 播报失败" in buf6.getvalue(),
    "第 2 句合成失败 → 跳过只播 1、3 句并打印失败")
chk(buf6.getvalue().count("[TTS] 播报失败") == 1, "多句失败只打印一次失败提示")

# 2g. 最后一句失败：last_error 保留失败原因
prov7 = FakeProv(fail_contains=("第二",))
ann7 = hx.TtsAnnouncer(provider="whatever", player=PlayLog(), echo=False, tail_sec=0.1)
ann7._chain = [prov7]
with contextlib.redirect_stdout(io.StringIO()):
    ann7.say(S1 + S2)
chk("synth-fail-第二" in ann7.last_error, "末句失败时 last_error 记原因")

# 2h. 全失败：仅文字、不播放、不抛
prov8 = FakeProv(fail_contains=("第一", "第二"))
pl8 = PlayLog()
ann8 = hx.TtsAnnouncer(provider="whatever", player=pl8, echo=False, tail_sec=0.1)
ann8._chain = [prov8]
buf8 = io.StringIO()
with contextlib.redirect_stdout(buf8):
    said8 = ann8.say(S1 + S2)
chk(said8 == S1 + S2 and pl8.calls == [] and "播报失败" in buf8.getvalue()
    and "fakestream" in ann8.last_error, "多句全部失败 → 仅文字兜底")

# ---------- 3. 配置（--tts-stream）与横幅 ----------
def mk(**kw):
    a = argparse.Namespace(
        wake=None, followup_sec=None, wake_join_sec=None, stop_words=None,
        no_vad=False, vad_thr=None, vp=True, vp_thr=None, mem=None, executor=None,
        workmem=None, workmem_turns=None, workmem_ttl=None, stop_instant=True,
        stop_buffer=0.4, fake_busy=0, no_log=True, log_dir="logs", wav=None, wav2=None,
        wav_mic=False, dry_run=False, kws=None, kws_thr=None, kws_score=None, kws_model=None,
        roi=None, text=None, asr=None, asr_model=None, realtime_model=None, stt_model=None,
        planner_model=None, planner_base_url=None, planner_key_env=None, skydive_cmd=None,
        harness=None, announce=None, trace_file=None, tts_provider=None, tts_voice=None,
        tts_rate=None, tts_stream=None, tts_interrupt=None, barge_in=None,
        eyes=None, eyes_camera=None, watch=None, watch_interval=None, watch_leave_sec=None,
        watch_arrive_frames=None, eyes_context=None, mailbox=None, mailbox_max=None,
        mem_distill=None, distill_batch=None, distill_queue=None)
    for k, v in kw.items():
        setattr(a, k, v)
    return a


eff = vb.apply_settings(mk(), {})
chk(eff["tts_stream"] == "on" and "tts_stream" in eff, "默认 tts_stream=on 且进摘要")
eff = vb.apply_settings(mk(), {"tts_stream": "off"})
chk(eff["tts_stream"] == "off", "bridge.toml tts_stream=off 生效")
eff = vb.apply_settings(mk(tts_stream="on"), {"tts_stream": "off"})
chk(eff["tts_stream"] == "on", "CLI --tts-stream 覆盖 toml")
eff = vb.apply_settings(mk(), {"tts_stream": "bogus"})
chk(eff["tts_stream"] == "on", "非法 tts_stream 落回 on")
cfg, _ = vb.load_bridge_config()
chk(cfg.get("tts_stream") == "on", "仓库 bridge.toml 已写 tts_stream=on")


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
    announce = "tts"
    tts_provider = "sapi"
    tts_voice = None
    tts_rate = None
    tts_stream = "on"
    tts_interrupt = "on"
    barge_in = "on"
    trace_file = None
    mailbox = "on"
    mailbox_max = 5
    mem_distill = "off"
    distill_batch = 8
    distill_queue = None
    eyes = "off"
    eyes_camera = 0
    watch = "off"
    watch_interval = 2.0
    watch_leave_sec = 12.0
    watch_arrive_frames = 2
    eyes_context = "off"


bp = vb.Bridge(BArgs())
chk(isinstance(bp.announcer, hx.TtsAnnouncer) and bp.announcer.stream is True,
    "Bridge 默认建流式 TtsAnnouncer（stream=True）")
ba_off = BArgs()
ba_off.tts_stream = "off"
bp_off = vb.Bridge(ba_off)
chk(bp_off.announcer.stream is False, "Bridge 按 tts_stream=off 建非流式 TtsAnnouncer")

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp._print_runtime_banner()
chk("流式逐句" in buf.getvalue(), "横幅（流式开）提示流式逐句")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    bp_off._print_runtime_banner()
chk("整段合成后播放（流式关闭）" in buf.getvalue(), "横幅（流式关）提示整段合成")

vsrc = io.open(os.path.join(HERE, "voice_bridge.py"), encoding="utf-8").read()
hsrc = io.open(os.path.join(HERE, "harness.py"), encoding="utf-8").read()
chk('"--tts-stream"' in vsrc and "tts_stream" in vsrc, "voice_bridge 含 --tts-stream 与配置接线")
chk("split_sentences" in hsrc and "fftts-synth" in hsrc and "stream_tts" in hsrc,
    "harness.py 已接分句器与预取合成线程")

print(f"\n{passed}/{passed + failed} 通过")
sys.exit(0 if failed == 0 else 1)
